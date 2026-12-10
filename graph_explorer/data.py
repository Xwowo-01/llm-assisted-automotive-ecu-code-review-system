"""Read published graphs without merging releases or synthesizing relationships."""
from collections import Counter, deque
from dataclasses import dataclass
from hashlib import sha256
import csv
import io
import json
from pathlib import Path
import re

from review_studio import graph_text as zh

ROOT = Path(__file__).resolve().parents[1]
EDITIONS = {
    "review": ("审查检索图谱", ROOT / "knowledge_graph/v2/export"),
    "baseline": ("K1–K8 基础资料图谱", ROOT / "knowledge_graph/export"),
}
DOMAINS = {
    "K1": ("C 语义与基础缺陷", "#64d6ce"),
    "K2": ("C 编码规范与规则", "#83abff"),
    "K3": ("嵌入式执行与接口", "#ba9dfa"),
    "K4": ("数值与控制算法", "#ef9fcb"),
    "K5": ("故障与安全机制", "#f79683"),
    "K6": ("汽车电控应用", "#f5c279"),
    "K7": ("功能安全与 ASIL", "#c4d785"),
    "K8": ("验证、修复与证据", "#7ac9ea"),
    "shared": ("跨域共用", "#b2c4d2"),
    "other": ("未关联领域", "#8899a8"),
}
KINDS = zh.KINDS | {
    "AlgorithmPattern": "算法模式", "ApplicabilityCondition": "适用条件", "AutomotiveFunction": "汽车功能",
    "Concept": "概念", "DefectPattern": "缺陷模式", "EvidencePassage": "证据段落", "FailureMode": "失效模式",
    "KnowledgeClaim": "知识陈述", "KnowledgeRecord": "知识条目", "ReviewMethod": "审查方法",
    "SafetyMechanism": "安全机制", "SourceResource": "来源资料",
}
RELATIONS = zh.RELATIONS | {
    "APPLIES_WHEN": "适用条件", "CAN_DETECT": "可检测", "CAN_LEAD_TO": "可能导致",
    "CAN_MITIGATE": "可缓解", "CAN_REPAIR": "可修复", "CHECK_REPAIR_WITH": "修复验证方法",
    "DEFINED_IN": "定义于", "HAS_PASSAGE": "包含段落", "HAS_SUBJECT": "涉及对象",
    "INDEX_RELATED": "索引关联", "MENTIONS_RECORD": "提及条目", "MENTIONS_TERM": "提及术语",
    "MENTIONS_TOOL": "提及工具", "POINTS_TO": "指向", "SELECTS_METHOD": "选用方法", "USES": "使用",
}


@dataclass(frozen=True)
class Edge:
    source: int
    target: int
    kind: str
    record: dict


def _rows(directory, manifest, filename):
    raw = (directory / filename).read_bytes()
    if sha256(raw).hexdigest() != manifest["sha256"][filename]:
        raise ValueError(f"{filename} 的校验值与该版本清单不一致。")
    return [{k: v for k, v in row.items() if v}
            for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))]


class Dataset:
    def __init__(self, edition):
        self.edition = edition
        self.title, directory = EDITIONS[edition]
        manifest = json.loads((directory / "manifest.json").read_bytes())
        self.release = manifest["release"]
        self.nodes = _rows(directory, manifest, "nodes.csv")
        self.ids = {n["key"]: i for i, n in enumerate(self.nodes)}
        by_key = {n["key"]: n for n in self.nodes}
        self.names = []
        self.search_text = []
        self.edges = []
        self.incident = [[] for _ in self.nodes]
        self.neighbors = [set() for _ in self.nodes]
        self.kinds = Counter(n["kind"] for n in self.nodes)
        self.relations = Counter()
        for n in self.nodes:
            key = n["key"]
            if edition == "review" or n["kind"] in {"ReviewMethod", "AssuranceLevel"}:
                title = zh.caption(key, by_key)
            elif n["kind"] in {"EvidencePassage", "KnowledgeClaim"}:
                section = n.get("section") or n["name"]
                title = f"{n.get('record_id', key)} · {zh.SECTIONS.get(section, section)}"
            else:
                title = n["name"]
            self.names.append(title)
            self.search_text.append(" ".join((key, title, n["name"], n.get("aliases", ""),
                                             n.get("rule_id", ""))).casefold())
        for row in _rows(directory, manifest, "relationships.csv"):
            s, t = self.ids[row["start"]], self.ids[row["end"]]
            idx = len(self.edges)
            self.edges.append(Edge(s, t, row["type"], row))
            self.relations[row["type"]] += 1
            self.incident[s].append(idx)
            if s != t:
                self.incident[t].append(idx)
            self.neighbors[s].add(t)
            self.neighbors[t].add(s)
        if (len(self.ids) != len(self.nodes) or len(self.nodes) != manifest["nodes"]
                or len(self.edges) != manifest["relationships"]):
            raise ValueError("图谱实体或关系数量与发布清单不一致。")
        self.direct = [self._domain(n) for n in self.nodes]
        self.groups, self.affinities = self._groups()
        self.group_counts = Counter(self.groups)

    @staticmethod
    def _domain(node):
        domain = node.get("domain", "")
        if domain in DOMAINS:
            return domain
        for value in (node["key"], node.get("record_id", ""), node.get("passage_id", "")):
            match = re.match(r"(?:claim/)?(K[1-8])-", value)
            if match:
                return match[1]
        return None

    def _groups(self):
        # The shortest paths are undirected only for positioning. Stored edges stay directed.
        distances = {}
        for d in DOMAINS:
            seeds = [i for i, group in enumerate(self.direct) if group == d]
            if not seeds:
                continue
            queue = deque(seeds)
            dist = {i: 0 for i in seeds}
            while queue:
                i = queue.popleft()
                for j in self.neighbors[i]:
                    if j not in dist:
                        dist[j] = dist[i] + 1
                        queue.append(j)
            distances[d] = dist
        groups, affinities = [], []
        for i in range(len(self.nodes)):
            candidates = {d: dist[i] for d, dist in distances.items() if i in dist}
            closest = min(candidates.values(), default=None)
            domains = tuple(d for d, distance in candidates.items() if distance == closest)
            affinities.append(domains)
            groups.append(domains[0] if len(domains) == 1 else "shared" if domains else "other")
        return groups, affinities

    def visible(self, domain="", kind="", relation="", center=None):
        ids = {i for i, node in enumerate(self.nodes)
               if (not domain or self.groups[i] == domain) and (not kind or node["kind"] == kind)}
        if center is not None:
            ids.intersection_update(self.neighbors[center] | {center})
        if relation:
            scope = (self.neighbors[center] | {center}) if center is not None else None
            edges = [i for i, e in enumerate(self.edges) if e.kind == relation
                     and (e.source in ids or e.target in ids)
                     and (scope is None or (e.source in scope and e.target in scope))]
            ids = {node for i in edges for node in (self.edges[i].source, self.edges[i].target)}
        else:
            edges = [i for i, e in enumerate(self.edges) if e.source in ids and e.target in ids]
        return sorted(ids), edges

    def search(self, text, visible):
        words = text.casefold().split()
        if not words:
            return []
        query = " ".join(words)
        found = [i for i in visible if all(w in self.search_text[i] for w in words)]
        def rank(i):
            key = self.nodes[i]["key"].casefold()
            name = self.names[i].casefold()
            return (query not in (key, name), not (key.startswith(query) or name.startswith(query)),
                    -len(self.incident[i]), key)
        return sorted(found, key=rank)

    def source_file(self, i):
        n = self.nodes[i]
        if not n.get("path"):
            return None
        base = ROOT / ("knowledge_graph/v2/materials" if n["kind"] == "ReviewCheck" else "knowledge_materials")
        path = (base / n["path"]).resolve()
        return path if path.is_relative_to(base) and path.suffix.lower() == ".txt" and path.is_file() else None
