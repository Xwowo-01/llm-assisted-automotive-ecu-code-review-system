"""Exercise the standalone viewer against both published graph exports."""
import csv
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from graph_explorer.data import Dataset, EDITIONS, KINDS, RELATIONS


class GraphExports(unittest.TestCase):
    def test_no_node_or_relationship_is_lost_in_the_full_view(self):
        for edition, (_, folder) in EDITIONS.items():
            with self.subTest(edition=edition):
                graph = Dataset(edition)
                manifest = json.loads((folder / "manifest.json").read_bytes())
                ids, edges = graph.visible()
                self.assertEqual((len(ids), len(edges)), (manifest["nodes"], manifest["relationships"]))
                self.assertEqual(sum(graph.group_counts.values()), len(ids))
                self.assertFalse(graph.kinds.keys() - KINDS.keys())
                self.assertFalse(graph.relations.keys() - RELATIONS.keys())
                with (folder / "relationships.csv").open(encoding="utf-8-sig", newline="") as file:
                    expected = [(r["start"], r["type"], r["end"], r["edge_id"]) for r in csv.DictReader(file)]
                actual = [(graph.nodes[e.source]["key"], e.kind, graph.nodes[e.target]["key"], e.record["edge_id"])
                          for e in graph.edges]
                self.assertEqual(actual, expected)

    def test_combined_type_and_relation_filters_keep_the_other_endpoint(self):
        graph = Dataset("review")
        nodes, edges = graph.visible("K4", "ReviewCheck", "SUPPORTED_BY")
        self.assertIn(graph.ids["K4-HYS"], nodes)
        self.assertTrue(any(graph.nodes[i]["kind"] == "SourceUnit" for i in nodes))
        for idx in edges:
            edge = graph.edges[idx]
            self.assertEqual(edge.kind, "SUPPORTED_BY")
            self.assertTrue(any(graph.groups[i] == "K4" and graph.nodes[i]["kind"] == "ReviewCheck"
                                for i in (edge.source, edge.target)))
        self.assertEqual(graph.visible(kind="Tool", relation="SUPPORTED_BY", center=graph.ids["K4-HYS"]),
                         ([], []))


class DesktopNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from review_studio.visuals import setup
        from graph_explorer.window import Explorer, STYLE
        cls.app = QApplication.instance() or QApplication([])
        setup(cls.app)
        cls.app.setStyleSheet(cls.app.styleSheet() + STYLE)
        cls.window = Explorer()
        cls.window.resize(1360, 820)
        cls.window.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        cls.app.processEvents()

    def setUp(self):
        self.window.edition.setCurrentIndex(0)
        self.window.reset_all()

    def test_projection_and_drag_controls(self):
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        w = self.window
        c = w.canvas
        for spatial in (False, True):
            w.mode(spatial)
            self.app.processEvents()
            self.assertEqual(len(c.screen), len(w.data.nodes))
            depth = {z for x,y,z in c.screen.values()}
            self.assertEqual(len(depth)>1, spatial)
            old_yaw, old_pan = c.yaw, (c.pan.x(), c.pan.y())
            QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(70,90))
            QTest.mouseMove(c, QPoint(145,116))
            QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(145,116))
            self.assertEqual(old_yaw != c.yaw, spatial)
            self.assertEqual(old_pan != (c.pan.x(), c.pan.y()), not spatial)
            c.change_zoom(2)
            self.assertEqual(c.zoom, 2)
            c.home()
            self.assertEqual(c.zoom, 1)
        w.rotation.setChecked(True)
        old_yaw = c.yaw
        QTest.qWait(130)
        self.assertNotEqual(old_yaw, c.yaw)
        w.mode(False)
        self.assertFalse(w.orbit_timer.isActive())

    def test_follow_source_and_switch_editions_with_active_selection(self):
        from PyQt6.QtCore import Qt
        w = self.window
        w.search.setText("滞回")
        self.assertGreater(w.results.count(), 0)
        w.search.setText("K4-HYS")
        w.choose_search()
        check = w.data.ids["K4-HYS"]
        self.assertEqual(w.selected, check)
        self.assertIn("Verify state-dependent equality", w.detail.toPlainText())
        w.focus_node(check)
        self.assertEqual(set(w.visible_ids), w.data.neighbors[check] | {check})
        self.assertEqual(w.links.count(), len(w.data.incident[check]))
        with patch.object(w, "text_dialog") as dialog:
            w.read_source()
            _, text, line = dialog.call_args.args
            self.assertTrue(text.splitlines()[line-1].startswith("[K4-HYS]"))
        for row in range(w.links.count()):
            item = w.links.item(row)
            idx, other = item.data(Qt.ItemDataRole.UserRole)
            if w.data.edges[idx].kind == "SUPPORTED_BY":
                break
        else:
            self.fail("Review check has no source relation")
        w.links.setCurrentRow(row)
        with patch.object(w, "text_dialog") as dialog:
            w.edge_properties()
            self.assertIn(w.data.edges[idx].record["edge_id"], dialog.call_args.args[1])
        w.follow(item)
        self.assertEqual((w.local, w.selected), (other, other))
        path = w.data.source_file(other)
        self.assertTrue(path.is_file())
        with patch.object(w, "text_dialog") as dialog:
            w.read_source()
            self.assertEqual(dialog.call_args.args[2], int(w.data.nodes[other]["line_start"]))
        w.back()
        self.assertEqual((w.local, w.selected), (check, check))
        w.edition.setCurrentIndex(1)
        self.app.processEvents()
        self.assertIsNone(w.selected)
        self.assertFalse(w.trail)
        self.assertEqual(w.search.text(), "")
        self.assertEqual(len(w.canvas.screen), len(w.data.nodes))
        self.assertEqual(w.data.edition, "baseline")


if __name__ == "__main__":
    unittest.main()
