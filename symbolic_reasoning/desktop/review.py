"""Source-bound editor for entry, input choices and KLEE output observations."""
from copy import deepcopy
import json
from uuid import uuid4

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..headless.harness import validate
from .ui import btn, card, fill_table, label, row, table

SCOPE = {"parameter": "函数参数", "file_static": "文件级 static", "block_static": "函数内 static",
         "global": "全局变量", "local": "局部变量"}
ROLE = {"entry_input": "入口输入", "initialization_input": "初始化输入", "persistent_state": "持久状态",
        "output_storage": "输出存储", "internal": "内部变量"}
MODES = {"symbolic": "符号化", "fixed": "固定值", "preserve": "保留原值"}


class ReviewPage(QWidget):
    source_line = pyqtSignal(int)
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.plan = None
        self.current = None
        self.loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        entry_box, entry_layout = card()
        self.entry_label = label("", "section", True)
        self.reason = label("", "muted", True)
        self.reason.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.pairs = QComboBox()
        self.issue = label("", "notice", True)
        entry_layout.addWidget(self.entry_label)
        entry_layout.addWidget(self.reason)
        entry_layout.addWidget(self.pairs)
        entry_layout.addWidget(self.issue)
        layout.addWidget(entry_box)
        box, body = card()
        self.all_vars = QCheckBox("显示全部变量")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索变量或函数")
        self.search.setMaximumWidth(215)
        self.count = label("", "muted")
        body.addLayout(row(label("符号变量", "section"), self.count, None, self.search, self.all_vars))
        self.grid = table(["变量名", "C 类型", "作用域", "用途", "设置", "行"], [180, 100, 88, 80, 112, 42], 0)
        body.addWidget(self.grid, 1)
        self.object_name = label("选择变量以查看设置", "section")
        self.mode = QComboBox()
        self.fixed = QLineEdit()
        self.low = QLineEdit()
        self.high = QLineEdit()
        self.mode.setAccessibleName("符号化方式")
        self.fields = {}
        self.editors = QWidget()
        editors = QHBoxLayout(self.editors)
        editors.setContentsMargins(0, 0, 0, 0)
        editors.setSpacing(5)
        editors.addWidget(self.mode)
        for key, title, edit in (("value", "固定值", self.fixed), ("min", "下限", self.low), ("max", "上限", self.high)):
            heading = label(title)
            self.fields[key] = (heading, edit)
            edit.setMaximumWidth(190)
            edit.setAccessibleName(title)
            edit.setPlaceholderText("必填" if key == "value" else "可留空")
            editors.addWidget(heading)
            editors.addWidget(edit)
            edit.textChanged.connect(self.edited)
        editors.addStretch()
        self.hint = label("", "muted", True)
        self.locate = btn("定位到源码", self.locate_variable)
        body.addLayout(row(self.object_name, None, self.locate))
        body.addWidget(self.editors)
        body.addWidget(self.hint)
        self.model_tabs = QTabWidget()
        self.model_tabs.addTab(box, "输入与变量")
        obs, panel = card()
        self.obs_count = label("", "muted")
        self.obs_reset = btn("恢复自动选择", self.default_observations)
        panel.addLayout(row(label("用例输出观测", "section"), self.obs_count, None, self.obs_reset))
        panel.addWidget(label("在每次入口调用返回时读取所选数值。勾选状态变量不会改变其初值。", "muted", True))
        self.obs_list = QListWidget()
        self.obs_list.setAccessibleName("输出观测项")
        panel.addWidget(self.obs_list, 1)
        self.obs_list.itemChanged.connect(self.observations_changed)
        self.model_tabs.addTab(obs, "输出观测")
        layout.addWidget(self.model_tabs, 1)
        self.grid.itemSelectionChanged.connect(self.show_row)
        self.grid.cellDoubleClicked.connect(self.locate_variable)
        self.all_vars.toggled.connect(self.filter_rows)
        self.search.textChanged.connect(self.filter_rows)
        self.mode.currentIndexChanged.connect(self.edited)
        self.pairs.activated.connect(lambda _: self.changed.emit())

    def locate_variable(self, *_):
        index = self.grid.currentRow()
        if 0 <= index < len(self.visible_vars):
            self.source_line.emit(self.visible_vars[index]["line"])

    def selected_observations(self):
        items = (self.obs_list.item(i) for i in range(self.obs_list.count()))
        return [item.data(Qt.ItemDataRole.UserRole) for item in items if item.checkState() == Qt.CheckState.Checked]

    def load_observations(self, selected):
        self.obs_list.blockSignals(True)
        self.obs_list.clear()
        roles = {"return": "函数返回值", "output_storage": "输出参数", "persistent_state": "调用后的文件级状态"}
        for o in self.plan.get("observation_candidates", []):
            item = QListWidgetItem(f"{o['name']}    ·    {roles[o['role']]}    ·    {o['type']}    ·    L{o['line']}")
            item.setData(Qt.ItemDataRole.UserRole, o["id"])
            item.setCheckState(Qt.CheckState.Checked if o["id"] in selected else Qt.CheckState.Unchecked)
            self.obs_list.addItem(item)
        self.obs_list.blockSignals(False)
        self.obs_list.setEnabled(not self.readonly)
        self.obs_reset.setEnabled(not self.readonly and self.obs_list.count() > 0)
        self.obs_count.setText(f"已选 {len(selected)} / {self.obs_list.count()}" if self.obs_list.count() else "无可识别观测项")

    def default_observations(self):
        self.load_observations([o["id"] for o in self.plan.get("observation_candidates", []) if o["default"]])
        self.changed.emit()

    def observations_changed(self, _):
        self.obs_count.setText(f"已选 {len(self.selected_observations())} / {self.obs_list.count()}")
        self.changed.emit()

    def load(self, plan, readonly=False):
        if plan.get("schema") != "c-review-plan/2":
            raise ValueError("该计划版本不支持复核，请从原始 C 文件重新准备。")
        self.plan = plan
        self.readonly = readonly
        self.load_observations(plan.get("observations", []))
        self.editors.setVisible(not readonly)
        self.drafts = {key: {k: str(v) for k, v in choice.items()} for key, choice in plan["selection"].items()}
        entry = plan["entry"]
        step, init = entry.get("step"), entry.get("init")
        self.entry_label.setText("分析入口    " + ("  →  ".join(filter(None, (init, step))) or "待确定"))
        details = ["候选根函数 " + "、".join(entry["roots"])] if entry.get("roots") else []
        if entry.get("ignored_private_roots"):
            details.append("已排除未引用的 static 函数 " + "、".join(entry["ignored_private_roots"]))
        if entry.get("shared_objects"):
            details.append("共享状态 " + "、".join(entry["shared_objects"]))
        self.reason.setText("   ·   ".join(details))
        self.reason.setVisible(bool(details))
        self.pairs.clear()
        self.needs_pair = bool(entry.get("review_pairs") and not step and not plan["blockers"])
        self.pairs.setVisible(self.needs_pair)
        self.pairs.setEnabled(not readonly)
        if self.needs_pair:
            self.pairs.addItem("请选择实际调用顺序…", None)
            for pair in entry["review_pairs"]:
                self.pairs.addItem("  →  ".join(filter(None, (pair["init"], pair["step"]))), pair)
                if pair == plan.get("entry_choice"):
                    self.pairs.setCurrentIndex(self.pairs.count() - 1)
        self.current = None
        self.update_issue()
        self.loading = True
        self.search.clear()
        self.all_vars.setChecked(False)
        self.loading = False
        self.filter_rows()

    def update_issue(self):
        missing = [v["name"] for v in self.plan["variables"] if v["role"] == "initialization_input"
                   and self.drafts[v["id"]] == {"mode": "fixed"}]
        issue = "\n".join(self.plan["blockers"])
        if not issue and self.needs_pair:
            issue = "请按模块接口约定确认入口。确认后，工具会重新识别初始化参数。"
        if not issue and missing:
            issue = "请填写初始化参数的固定值：" + "、".join(missing)
        self.issue.setText(issue)
        self.issue.setVisible(bool(issue))

    def setting(self, v):
        conf = self.drafts.get(v["id"])
        if not conf:
            return "工具分配" if v["role"] == "output_storage" else "只读"
        if conf["mode"] == "fixed":
            return "固定 · " + (conf.get("value") or "待填写")
        if conf["mode"] == "symbolic" and (conf.get("min") or conf.get("max")):
            return f"符号化 [{conf.get('min') or '…'}, {conf.get('max') or '…'}]"
        return MODES[conf["mode"]]

    def filter_rows(self):
        if self.loading or self.plan is None:
            return
        old = self.current
        query = self.search.text().strip().casefold()
        self.visible_vars = [v for v in self.plan["variables"] if
                             (self.all_vars.isChecked() or v["id"] in self.drafts)
                             and query in v["id"].casefold()]
        self.visible_vars.sort(key=lambda v: (v["role"] != "initialization_input", v["role"] != "entry_input", v["line"]))
        self.loading = True
        fill_table(self.grid, [(v["name"], v["type"], SCOPE.get(v["scope"], v["scope"]),
                               ROLE.get(v["role"], v["role"]), self.setting(v), v["line"]) for v in self.visible_vars])
        self.count.setText(f"{len(self.visible_vars)} / {len(self.plan['variables'])}")
        if self.visible_vars:
            idx = next((i for i, v in enumerate(self.visible_vars) if v["id"] == old), 0)
            self.grid.selectRow(idx)
        self.loading = False
        self.show_row()

    def show_row(self):
        if self.loading:
            return
        self.loading = True
        idx = self.grid.currentRow()
        v = self.visible_vars[idx] if 0 <= idx < len(self.visible_vars) else None
        self.current = v["id"] if v else None
        self.object_name.setText(self.current or "当前没有匹配变量")
        self.mode.clear()
        conf = self.drafts.get(self.current, {})
        if v:
            for option in v["options"]:
                self.mode.addItem(MODES[option], option)
            self.mode.setCurrentIndex(self.mode.findData(conf.get("mode", "preserve")))
        self.locate.setEnabled(v is not None)
        self.mode.setEnabled(not self.readonly and bool(conf) and len(v["options"]) > 1)
        for key, (_, edit) in self.fields.items():
            edit.setReadOnly(self.readonly)
            edit.setText(conf.get(key, ""))
        hint = ""
        if v:
            if v["enum"]:
                hint = "可用枚举值   " + "  /  ".join(f"{p['name']} = {p['value']}" for p in v["enum_values"])
            elif v["role"] == "initialization_input" and "symbolic" in v["options"]:
                hint = "默认探索可能的初始值。要限定启动状态，可设置符号化范围或选择固定值。"
            elif v["role"] == "persistent_state":
                hint = "默认保留原初始化。覆盖该状态会改变本次分析的起始条件。"
            elif v["floating"] and conf.get("mode") == "fixed":
                hint = "该浮点参数在本次分析中使用填写的固定值。"
            elif conf:
                hint = "符号化范围可以留空。整数与布尔量使用整数，布尔量取 0 或 1。"
            else:
                hint = "该变量由源码或驱动管理。"
        if self.readonly and v:
            hint = "本次设置（只读）　" + self.setting(v)
        self.hint.setText(hint)
        self.loading = False
        self.field_visibility()

    def field_visibility(self):
        mode = self.mode.currentData()
        for key, widgets in self.fields.items():
            visible = (mode == "fixed" if key == "value" else mode == "symbolic")
            for widget in widgets:
                widget.setVisible(visible)

    def edited(self):
        if self.loading or self.readonly or self.current not in self.drafts:
            return
        mode = self.mode.currentData()
        conf = {"mode": mode}
        keys = {"fixed": ["value"], "symbolic": ["min", "max"], "preserve": []}[mode]
        for key in keys:
            value = self.fields[key][1].text().strip()
            if value:
                conf[key] = value
        self.drafts[self.current] = conf
        self.changed.emit()
        self.update_issue()
        self.field_visibility()
        idx = self.grid.currentRow()
        self.grid.item(idx, 4).setText(self.setting(self.visible_vars[idx]))

    def save_copy(self, folder):
        plan = deepcopy(self.plan)
        if "observation_candidates" in plan:
            plan["observations"] = self.selected_observations()
        if self.needs_pair:
            plan["entry_choice"] = self.pairs.currentData()
            if plan["entry_choice"] is None:
                raise ValueError("请选择实际调用顺序。")
        for key, draft in self.drafts.items():
            choice = {"mode": draft["mode"]}
            for name, raw in draft.items():
                if name != "mode":
                    try:
                        choice[name] = json.loads(raw)
                    except ValueError:
                        raise ValueError(f"{key} 的数值格式无效：{raw}") from None
            plan["selection"][key] = choice
        validate(plan, allow_missing_init=bool(plan["blockers"]))
        # Resume requires the original snapshot/checkpoint as siblings of the submitted plan.
        dest = folder / ("gui_review_" + uuid4().hex[:12] + ".json")
        with dest.open("x", encoding="utf8") as f:
            json.dump(plan, f, indent=2, ensure_ascii=True, allow_nan=False)
        return dest
