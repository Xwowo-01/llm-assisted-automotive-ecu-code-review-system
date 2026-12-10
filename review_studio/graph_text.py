"""Chinese display vocabulary. Archive identifiers and original text are never rewritten."""
from hashlib import sha256
from pathlib import Path


RELATIONS = {
    "ABOUT": "涉及主题", "ADDRESSES": "应对风险", "APPLIES_RULE": "适用规则",
    "CHECKS_FOR": "检查风险", "CITES": "引用资料", "CONSIDERS_REPAIR": "候选修复",
    "DEPENDS_ON": "依赖", "EXCLUDES": "排除条件", "IDENTIFIES": "识别出",
    "INTERPRETS": "解释证据", "MAY_LEAD_TO": "可能导致", "NEEDS_EVIDENCE": "需要证据",
    "PART_OF": "属于", "PRODUCES": "产生证据", "RATED_FOR": "对应等级",
    "REFINES": "细化建议", "REQUIRES": "适用前提", "SEEKS_REQUIREMENT": "查找需求线索",
    "SUPPORTED_BY": "依据来源", "USES_METHOD": "验证方法", "VERIFIED_BY": "验证手段",
}
KINDS = {
    "Term": "专业术语", "RecognitionPattern": "识别特征", "ReviewCheck": "审查建议",
    "Method": "验证方法", "RiskPattern": "风险模式", "EvidenceType": "证据类型",
    "Rule": "编码规则", "RepairPattern": "修复方案", "Tool": "分析工具",
    "AssuranceLevel": "汽车安全完整性等级", "SourceUnit": "知识来源",
}
SECTIONS = {
    "Allocation": "等级分配", "Applicability": "适用范围", "Array parameter": "数组参数",
    "Checker scope": "检查器范围", "Decision criterion": "判定准则", "Engineering basis": "工程依据",
    "Evidence meaning": "证据含义", "Method ratings": "方法推荐等级", "Narrow integer input": "窄整数输入",
    "Required evidence": "所需证据", "Review criteria": "审查准则", "Review criterion": "审查准则",
    "Selected methods": "选定的验证方法",
}
FIELDS = {
    "address": "来源地址", "basis": "依据", "channel": "检索来源", "condition": "适用条件",
    "criterion": "覆盖准则", "group": "条件组", "locator": "原文定位", "passage_id": "段落编号",
    "rating": "方法推荐等级", "rating_source": "评级依据", "standard": "标准",
    "grade": "ASIL", "method": "验证方法", "source": "来源", "origin": "评级出处",
    "requirement_line": "需求行", "source_line": "源码行", "evidence_id": "证据编号",
}
VALUES = {"source": "源码", "document": "功能说明", "run": "工具证据", "coverage": "MC/DC 目标",
          "statements": "语句", "branches": "分支", "project-edited vocabulary": "项目整理的术语表",
          "project-edited recognition condition": "项目整理的识别条件"}


def _catalog():
    names = {}
    bodies = {}
    try:
        text = Path(__file__).with_name("graph_zh.txt").read_text(encoding="utf8")
    except FileNotFoundError:
        return names, bodies
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        key, name, *body = line.split("|")
        if name:
            names[key] = name
        if body:
            digest, chinese = body
            bodies[(key, digest)] = chinese
    return names, bodies


NAMES, BODIES = _catalog()


def caption(key, nodes):
    node = nodes.get(key, {})
    if node.get("role") == "passage":
        section = node.get("section", "")
        return f"{key} · {SECTIONS.get(section, section)}"
    return NAMES.get(key.removeprefix("lex/"), node.get("name", key))


def advice(key, original):
    # A supplement and a general check can share an ID while giving different guidance.
    # Only translate an exact, reviewed source revision; historical or shortened text stays intact.
    digest = sha256(original.encode("utf8")).hexdigest()[:16]
    return BODIES.get((key, digest), original)
