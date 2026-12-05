#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic BA -> Gap -> Requirements Specification chain.

This module is deliberately dependency-free.  It provides three things:

1. ``normalize_request``: turns the caller's natural-language request into a
   stable, traceable request object without guessing missing industry/region.
2. ``validate_bundle``: checks the semantic bundle before it is rendered.
3. ``render_bundle`` / ``validate_artifact`` / ``validate_markdown_bundle``:
   emit and verify the three deliverables with stable IDs and headings.

The renderer is a deterministic projection of semantic agent output.  It does
not invent requirements: an invalid bundle is rejected before any file is
written.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

REQUEST_FIELDS = ("user_request", "requirement", "request", "query")
ARTIFACT_KINDS = ("business_analysis", "gap_analysis", "requirements_spec")
BA_ID_RE = re.compile(r"^BA-\d+$")
BA_ID_FIND_RE = re.compile(r"\bBA-\d+\b")
SPEC_ID_RE = re.compile(r"^SPEC-\d+$")
SPEC_ID_FIND_RE = re.compile(r"\bSPEC-\d+\b")
AC_ID_FIND_RE = re.compile(r"\bAC-[A-Za-z0-9-]+\b")
PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\bTBD\b|\[待补充\]|TODO:")

BA_TABLE = "| 条目ID | 原话 | 归一化需求 | 业务理由 | 验收结果 |"
GAP_TABLE = "| 条目ID | 归一化需求 | 匹配结果 | 差距类型 | 业务后果 | 证据锚点 |"
SPEC_TABLE = "| 规格ID | 差距ID | 标题 | 数据契约 | 行为规则 | 验收用例 | 保护范围 |"

HEADINGS: Dict[str, tuple] = {
    "business_analysis": (
        "# 业务分析", "## 1. 用户诉求", "## 2. 业务目标", "## 3. 干系人",
        "## 4. 现状与期望", "## 5. 需求条目", "## 6. 业务规则",
        "## 7. 约束与假设", "## 8. 开放问题", "## 9. 追溯",
    ),
    "gap_analysis": (
        "# 差距分析", "## 1. 对标范围", "## 2. 需求条目比对",
        "## 3. 差距清单", "## 4. 待澄清", "## 5. 追溯",
    ),
    "requirements_spec": (
        "# 需求规格", "## 1. 范围", "## 2. 规格清单", "## 3. 数据契约",
        "## 4. 行为规则", "## 5. 验收用例", "## 6. 保护范围",
        "## 7. 证据与假设", "## 8. 追溯",
    ),
}

MATCH_VALUES = {"covered", "partial", "not_covered", "undecidable"}
GAP_TYPES = {
    "no_gap", "missing_native", "config_insufficient", "process_break",
    "undecidable",
}


def safe_request_id(value: Any) -> str:
    """Restrict request IDs to a path-safe token."""
    text = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value or "")).strip("-")
    return text[:80] or "REQ"


def normalize_request(params: Dict[str, Any]) -> Dict[str, Any]:
    """Build the canonical request object; never invent missing context."""
    verbatim = ""
    source_field = None
    for key in REQUEST_FIELDS:
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            verbatim = value.strip()
            source_field = key
            break
    if not verbatim:
        raise ValueError(
            "缺少用户诉求：请提供 user_request / requirement / request / query")

    digest = hashlib.sha256(verbatim.encode("utf-8")).hexdigest()[:10]
    request_id = safe_request_id(params.get("request_id") or f"REQ-{digest}")
    industry = params.get("industry")
    region = params.get("region")
    return {
        "request_id": request_id,
        "verbatim": verbatim,
        "source_field": source_field,
        "target_module": str(params.get("target_module") or "{target_module}"),
        "industry": str(industry) if industry else "unspecified",
        "region": str(region) if region else "unspecified",
        "analysis_depth": str(
            params.get("analysis_depth") or params.get("detail_level") or "standard"),
        "unspecified_fields": [
            key for key, value in (("industry", industry), ("region", region))
            if not value
        ],
    }


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _placeholder_hits(value: Any) -> List[str]:
    """Scan string leaves only; JSON punctuation must not look like a template."""
    hits: List[str] = []
    if isinstance(value, str):
        hits.extend(match.group(0) for match in PLACEHOLDER_RE.finditer(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            hits.extend(_placeholder_hits(key))
            hits.extend(_placeholder_hits(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            hits.extend(_placeholder_hits(item))
    return hits


def _id_set(items: Iterable[Any], key: str, pattern: re.Pattern) -> tuple:
    ids: Set[str] = set()
    issues: List[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            issues.append(f"requirement_items[{index}] 必须是对象")
            continue
        raw = item.get(key)
        identifier = str(raw or "").strip()
        if not pattern.fullmatch(identifier):
            issues.append(f"requirement_items[{index}].{key} 无效：{raw!r}")
            continue
        if identifier in ids:
            issues.append(f"重复条目 ID：{identifier}")
        ids.add(identifier)
    return ids, issues


def validate_bundle(payload: Any) -> Dict[str, Any]:
    """Validate semantic output before rendering; fail closed on any issue."""
    issues: List[str] = []
    if not isinstance(payload, dict):
        return {"status": "fail", "issues": ["需求规格 bundle 必须是对象"]}

    request = payload.get("request") or {}
    if not isinstance(request, dict) or not _nonempty(request.get("verbatim")):
        issues.append("缺少 request.verbatim（用户诉求原话）")
    request_id = safe_request_id(request.get("request_id"))
    if not request_id:
        issues.append("缺少 request.request_id")

    ba = payload.get("business_analysis") or {}
    gap = payload.get("gap_analysis") or {}
    spec = payload.get("requirements_spec") or {}
    for name, value in (("business_analysis", ba), ("gap_analysis", gap),
                        ("requirements_spec", spec)):
        if not isinstance(value, dict):
            issues.append(f"{name} 必须是对象")

    ba_items = _as_list(ba.get("requirement_items")) if isinstance(ba, dict) else []
    gap_items = _as_list(gap.get("requirement_items")) if isinstance(gap, dict) else []
    specs = _as_list(spec.get("specs")) if isinstance(spec, dict) else []

    ba_ids, id_issues = _id_set(ba_items, "item_id", BA_ID_RE)
    issues.extend(id_issues)
    for index, item in enumerate(ba_items):
        if not isinstance(item, dict):
            continue
        for field in ("verbatim", "normalized", "business_reason", "acceptance_outcome"):
            if not _nonempty(item.get(field)):
                issues.append(
                    f"business_analysis.requirement_items[{index}].{field} 缺失或为空")

    gap_ids, gap_id_issues = _id_set(gap_items, "item_id", BA_ID_RE)
    issues.extend(gap_id_issues)
    if ba_ids and gap_ids and ba_ids != gap_ids:
        issues.append(
            "差距条目与业务分析条目不一致："
            f"缺少 {sorted(ba_ids - gap_ids)}，多出 {sorted(gap_ids - ba_ids)}")
    gap_by_id: Dict[str, Dict[str, Any]] = {}
    undecidable = False
    for index, item in enumerate(gap_items):
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("item_id") or "").strip()
        gap_by_id[item_id] = item
        match = item.get("match")
        gap_type = item.get("gap_type")
        if match not in MATCH_VALUES:
            issues.append(f"gap_analysis.requirement_items[{index}].match 无效：{match!r}")
        if gap_type not in GAP_TYPES:
            issues.append(f"gap_analysis.requirement_items[{index}].gap_type 无效：{gap_type!r}")
        if match == "undecidable":
            undecidable = True
        if gap_type != "no_gap":
            if not _nonempty(item.get("business_consequence")):
                issues.append(f"{item_id} 缺少 business_consequence")
            if not _as_list(item.get("evidence")):
                issues.append(f"{item_id} 缺少 evidence（检索范围/源码锚点）")
    if undecidable and not _as_list(gap.get("clarifications_needed")):
        issues.append("存在 undecidable 条目但 clarifications_needed 为空")

    covered_gaps = {
        item_id for item_id, item in gap_by_id.items()
        if item.get("gap_type") not in ("no_gap", "undecidable")
    }
    seen_spec_ids: Set[str] = set()
    covered_by_spec: Set[str] = set()
    for index, item in enumerate(specs):
        if not isinstance(item, dict):
            issues.append(f"requirements_spec.specs[{index}] 必须是对象")
            continue
        spec_id = str(item.get("spec_id") or "").strip()
        if not SPEC_ID_RE.fullmatch(spec_id):
            issues.append(f"requirements_spec.specs[{index}].spec_id 无效：{spec_id!r}")
        if spec_id in seen_spec_ids:
            issues.append(f"重复规格 ID：{spec_id}")
        seen_spec_ids.add(spec_id)

        gap_id = str(item.get("gap_id") or "").strip()
        if gap_id not in gap_by_id:
            issues.append(f"{spec_id}.gap_id 未指向差距条目：{gap_id!r}")
        elif gap_id not in covered_gaps:
            issues.append(f"{spec_id} 指向无需定制的差距条目：{gap_id}")
        covered_by_spec.add(gap_id)

        contract = item.get("data_contract")
        if not isinstance(contract, (dict, list)) or not contract:
            issues.append(f"{spec_id}.data_contract 缺失或为空")
        if not _as_list(item.get("behavior_rules")):
            issues.append(f"{spec_id}.behavior_rules 缺失或为空")
        cases = _as_list(item.get("acceptance_cases"))
        if not cases:
            issues.append(f"{spec_id}.acceptance_cases 缺失或为空")
        for case_index, case in enumerate(cases):
            if not isinstance(case, dict):
                issues.append(f"{spec_id}.acceptance_cases[{case_index}] 必须是对象")
                continue
            for field in ("case_id", "given", "expect", "verify"):
                if not _nonempty(case.get(field)):
                    issues.append(
                        f"{spec_id}.acceptance_cases[{case_index}].{field} 缺失或为空")
        if not _as_list(item.get("protected_behaviors")):
            issues.append(f"{spec_id}.protected_behaviors 缺失或为空")
    if covered_gaps - covered_by_spec:
        issues.append(f"以下差距缺少规格覆盖：{sorted(covered_gaps - covered_by_spec)}")

    if _placeholder_hits(payload):
        issues.append("bundle 中存在未替换占位符（{{...}} / TBD / TODO / [待补充]）")

    report: Dict[str, Any] = {
        "status": "pass" if not issues else "fail",
        "issues": issues,
        "request_id": request_id,
        "counts": {
            "business_items": len(ba_ids),
            "gap_items": len(gap_ids),
            "specs": len(seen_spec_ids),
            "gaps_requiring_spec": len(covered_gaps),
        },
    }
    return report


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _bullets(values: Any, formatter=None) -> List[str]:
    items = _as_list(values)
    if not items:
        return ["- （无）"]
    formatter = formatter or (lambda value: str(value))
    return [f"- {formatter(item)}" for item in items]


def _evidence_text(value: Any) -> str:
    items = _as_list(value)
    parts: List[str] = []
    for item in items:
        if isinstance(item, dict):
            parts.append(
                ":".join(str(item.get(key)) for key in ("file", "lines") if item.get(key)))
        else:
            parts.append(str(item))
    return "; ".join(part for part in parts if part)


def _contract_text(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(f"{key}={_md_cell(val)}" for key, val in value.items())
    if isinstance(value, list):
        return ", ".join(_md_cell(item) for item in value)
    return _md_cell(value)


def render_markdown(payload: Dict[str, Any], output_dir: Path) -> Dict[str, Any]:
    """Render the three stable Markdown deliverables after validation."""
    report = validate_bundle(payload)
    if report["status"] != "pass":
        return {"status": "fail", "issues": report["issues"], "files": {}}

    request = payload["request"]
    ba = payload["business_analysis"]
    gap = payload["gap_analysis"]
    spec = payload["requirements_spec"]
    request_id = report["request_id"]

    ba_lines = [
        f"# 业务分析：{request_id}", "", "## 1. 用户诉求",
        f"- request_id：{request_id}",
        f"- 原话：{request['verbatim']}",
        f"- 目标模块：{request.get('target_module', '{target_module}')}",
        f"- 行业：{request.get('industry', 'unspecified')}",
        f"- 地区：{request.get('region', 'unspecified')}",
        "",
        "## 2. 业务目标",
    ]
    ba_lines.extend(_bullets(ba.get("objectives")))
    ba_lines.extend(["", "## 3. 干系人"])
    ba_lines.extend(_bullets(ba.get("stakeholders"), lambda item: (
        f"{item.get('role')}：{item.get('need')}" if isinstance(item, dict)
        else str(item))))
    ba_lines.extend(["", "## 4. 现状与期望",
                     f"- 现状：{ba.get('as_is', '未记录')}",
                     f"- 期望：{ba.get('to_be', '未记录')}",
                     "", "## 5. 需求条目", BA_TABLE,
                     "| --- | --- | --- | --- | --- |"])
    for item in ba["requirement_items"]:
        ba_lines.append(
            f"| {item['item_id']} | {_md_cell(item['verbatim'])} "
            f"| {_md_cell(item['normalized'])} | {_md_cell(item['business_reason'])} "
            f"| {_md_cell(item['acceptance_outcome'])} |")
    ba_lines.extend(["", "## 6. 业务规则"])
    ba_lines.extend(_bullets(ba.get("business_rules"), lambda item: (
        f"{item.get('rule_id')}：{item.get('statement')}" if isinstance(item, dict)
        else str(item))))
    ba_lines.extend(["", "## 7. 约束与假设", "### 约束"])
    ba_lines.extend(_bullets(ba.get("constraints")))
    ba_lines.extend(["", "### 假设"])
    ba_lines.extend(_bullets(ba.get("assumptions")))
    ba_lines.extend(["", "## 8. 开放问题"])
    ba_lines.extend(_bullets(ba.get("open_questions")))
    ba_lines.extend(["", "## 9. 追溯",
                     f"- 用户诉求 `{request_id}` → BA 条目："
                     f"{', '.join(item['item_id'] for item in ba['requirement_items'])}",
                     ""])

    gap_lines = [
        f"# 差距分析：{request_id}", "", "## 1. 对标范围",
        f"- 用户诉求：{request['verbatim']}",
        f"- 目标模块：{request.get('target_module', '{target_module}')}",
        f"- 业务分析条目数：{len(ba['requirement_items'])}",
        "", "## 2. 需求条目比对", GAP_TABLE,
        "| --- | --- | --- | --- | --- | --- |"]
    for item in gap["requirement_items"]:
        gap_lines.append(
            f"| {item['item_id']} | {_md_cell(item.get('normalized', ''))} "
            f"| {item.get('match', '')} | {item.get('gap_type', '')} "
            f"| {_md_cell(item.get('business_consequence', ''))} "
            f"| {_md_cell(_evidence_text(item.get('evidence')))} |")
    gap_lines.extend(["", "## 3. 差距清单"])
    gaps = [item for item in gap["requirement_items"]
            if item.get("gap_type") not in ("no_gap", "undecidable")]
    gap_lines.extend(_bullets(gaps, lambda item: (
        f"{item['item_id']}（{item['gap_type']}）：{item.get('gap_statement', '')}")))
    gap_lines.extend(["", "## 4. 待澄清"])
    gap_lines.extend(_bullets(gap.get("clarifications_needed"), lambda item: (
        f"{item.get('item_id', '')}：{item.get('question', item)}"
        if isinstance(item, dict) else str(item))))
    gap_lines.extend(["", "## 5. 追溯",
                     f"- BA 条目与本次对标条目一一对应："
                     f"{', '.join(item['item_id'] for item in gap['requirement_items'])}",
                     ""])

    spec_lines = [
        f"# 需求规格：{request_id}", "", "## 1. 范围",
        f"- 用户诉求：{request['verbatim']}",
        f"- 目标模块：{request.get('target_module', '{target_module}')}",
        f"- 规格数：{len(spec['specs'])}",
        "", "## 2. 规格清单", SPEC_TABLE,
        "| --- | --- | --- | --- | --- | --- | --- |"]
    for item in spec["specs"]:
        spec_lines.append(
            f"| {item['spec_id']} | {item['gap_id']} | {_md_cell(item.get('title', ''))} "
            f"| {_md_cell(_contract_text(item.get('data_contract')))} "
            f"| {len(_as_list(item.get('behavior_rules')))} 条 "
            f"| {len(_as_list(item.get('acceptance_cases')))} 例 "
            f"| {len(_as_list(item.get('protected_behaviors')))} 项 |")
    spec_lines.extend(["", "## 3. 数据契约"])
    for item in spec["specs"]:
        spec_lines.append(f"### {item['spec_id']}（gap={item['gap_id']}）")
        spec_lines.append(f"- 数据契约：{_contract_text(item.get('data_contract'))}")
    spec_lines.extend(["", "## 4. 行为规则"])
    for item in spec["specs"]:
        spec_lines.append(f"### {item['spec_id']}")
        spec_lines.extend(_bullets(item.get("behavior_rules"), lambda rule: (
            f"{rule.get('trigger', '')} → {rule.get('rule', rule)}"
            if isinstance(rule, dict) else str(rule))))
    spec_lines.extend(["", "## 5. 验收用例"])
    for item in spec["specs"]:
        spec_lines.append(f"### {item['spec_id']}")
        for case in item["acceptance_cases"]:
            spec_lines.append(
                f"- {case['case_id']}：Given {case['given']} / When 执行目标动作 "
                f"/ Then {case['expect']}；验证：{case['verify']}")
    spec_lines.extend(["", "## 6. 保护范围"])
    for item in spec["specs"]:
        spec_lines.append(f"### {item['spec_id']}")
        spec_lines.extend(_bullets(item.get("protected_behaviors")))
    spec_lines.extend(["", "## 7. 证据与假设"])
    for item in spec["specs"]:
        spec_lines.append(
            f"- {item['spec_id']} 证据：{_md_cell(_evidence_text(item.get('evidence')))}；"
            f"假设：{_md_cell(item.get('assumption', '无'))}")
    trace_pairs = ", ".join(
        "{}→{}".format(item["gap_id"], item["spec_id"]) for item in spec["specs"])
    spec_lines.extend(["", "## 8. 追溯",
                       f"- 差距条目 → 规格：{trace_pairs}",
                       ""])

    target = output_dir.resolve() / request_id
    target.mkdir(parents=True, exist_ok=True)
    files = {
        "business_analysis": target / "business_analysis.md",
        "gap_analysis": target / "gap_analysis.md",
        "requirements_spec": target / "requirements_spec.md",
    }
    files["business_analysis"].write_text("\n".join(ba_lines), encoding="utf-8")
    files["gap_analysis"].write_text("\n".join(gap_lines), encoding="utf-8")
    files["requirements_spec"].write_text("\n".join(spec_lines), encoding="utf-8")
    index = {
        "schema": "requirements-spec/1.0",
        "request": request,
        "validation": report,
        "artifacts": {kind: str(path) for kind, path in files.items()},
    }
    files["index"] = target / "requirements_index.json"
    files["index"].write_text(
        json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"status": "pass", "issues": [], "files": files, "validation": report}


def validate_artifact(kind: str, text: str) -> Dict[str, Any]:
    """Validate one rendered artifact by kind; headings are the stable schema."""
    issues: List[str] = []
    if kind not in ARTIFACT_KINDS:
        return {"status": "fail", "issues": [f"未知产物类型：{kind}"]}
    if not isinstance(text, str) or not text.strip():
        return {"status": "fail", "issues": [f"{kind} 产物为空"]}
    for heading in HEADINGS[kind]:
        if heading not in text:
            issues.append(f"{kind} 缺少章节：{heading}")
    if PLACEHOLDER_RE.search(text):
        issues.append(f"{kind} 存在未替换占位符")

    ids = set(BA_ID_FIND_RE.findall(text))
    if kind == "business_analysis":
        if BA_TABLE not in text:
            issues.append("业务分析缺少需求条目表头")
        if not ids:
            issues.append("业务分析缺少 BA-* 条目 ID")
    elif kind == "gap_analysis":
        if GAP_TABLE not in text:
            issues.append("差距分析缺少比对表头")
        if not ids:
            issues.append("差距分析缺少 BA-* 条目 ID")
    else:
        if SPEC_TABLE not in text:
            issues.append("需求规格缺少规格清单表头")
        if not SPEC_ID_FIND_RE.search(text):
            issues.append("需求规格缺少 SPEC-* ID")
        if not AC_ID_FIND_RE.search(text):
            issues.append("需求规格缺少 AC-* 验收用例 ID")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def validate_markdown_bundle(paths: Dict[str, Path]) -> Dict[str, Any]:
    """Cross-check the three artifacts after all step evidence is submitted."""
    issues: List[str] = []
    texts: Dict[str, str] = {}
    for kind in ARTIFACT_KINDS:
        path = paths.get(kind)
        if not path or not Path(path).is_file():
            issues.append(f"缺少 {kind} 产物")
            continue
        texts[kind] = Path(path).read_text(encoding="utf-8", errors="replace")
        report = validate_artifact(kind, texts[kind])
        issues.extend(report["issues"])
    if issues:
        return {"status": "fail", "issues": issues}

    ba_ids = set(BA_ID_FIND_RE.findall(texts["business_analysis"]))
    gap_ids = set(BA_ID_FIND_RE.findall(texts["gap_analysis"]))
    if ba_ids != gap_ids:
        issues.append(
            f"差距分析未与业务分析逐条对齐：缺少 {sorted(ba_ids - gap_ids)}，"
            f"多出 {sorted(gap_ids - ba_ids)}")

    gap_rows: Dict[str, Dict[str, str]] = {}
    for line in texts["gap_analysis"].splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 5 and BA_ID_RE.fullmatch(cells[0]):
            gap_rows[cells[0]] = {"match": cells[2], "gap_type": cells[3]}
    spec_text = texts["requirements_spec"]
    for item_id, row in gap_rows.items():
        if row["gap_type"] not in ("no_gap", "undecidable") and item_id not in spec_text:
            issues.append(f"规格未覆盖差距条目：{item_id}（{row['gap_type']}）")

    spec_ids = set(SPEC_ID_FIND_RE.findall(spec_text))
    ac_ids = set(AC_ID_FIND_RE.findall(spec_text))
    if not spec_ids:
        issues.append("需求规格缺少 SPEC-* 条目")
    if len(ac_ids) < len(spec_ids):
        issues.append(
            f"验收用例不足：{len(spec_ids)} 个规格仅有 {len(ac_ids)} 个 AC-* 用例")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def _sample_payload() -> Dict[str, Any]:
    request = normalize_request({
        "user_request": "库存模块需要增加负库存控制，仅在授权仓库允许负库存并留下审计记录",
        "target_module": "stock",
        "industry": "manufacturing",
        "region": "CN",
    })
    return {
        "request": request,
        "business_analysis": {
            "objectives": ["防止未授权仓库出现负库存", "为授权例外保留可追溯审计记录"],
            "stakeholders": [{"role": "仓库主管", "need": "控制例外并复核原因"}],
            "as_is": "库存移动可导致负库存，缺少统一授权边界",
            "to_be": "按仓库授权控制负库存，例外必须记录原因与操作者",
            "requirement_items": [{
                "item_id": "BA-001",
                "verbatim": "库存模块需要增加负库存控制，仅在授权仓库允许负库存并留下审计记录",
                "normalized": "系统应在库存移动导致负库存时，按仓库授权决定是否放行",
                "business_reason": "避免未授权仓库账实不符",
                "acceptance_outcome": "未授权仓库的负库存移动被拒绝",
            }],
            "business_rules": [{
                "rule_id": "BR-001",
                "statement": "仅授权仓库可放行负库存移动，并记录原因与操作者",
            }],
            "constraints": ["不得改变已有正向库存移动路径"],
            "assumptions": ["授权范围由仓库主数据承载"],
            "open_questions": ["授权由谁维护尚未确认"],
        },
        "gap_analysis": {
            "requirement_items": [{
                "item_id": "BA-001",
                "verbatim": "库存模块需要增加负库存控制，仅在授权仓库允许负库存并留下审计记录",
                "normalized": "系统应在库存移动导致负库存时，按仓库授权决定是否放行",
                "match": "partial",
                "gap_type": "missing_native",
                "gap_statement": "原生库存缺少按仓库粒度的负库存授权与审计记录",
                "evidence": [{"file": "addons/stock/models/stock_move.py", "lines": "1-80"}],
                "business_consequence": "未授权仓库可能出现账实不符且无法追溯",
            }],
            "clarifications_needed": [],
        },
        "requirements_spec": {
            "specs": [{
                "spec_id": "SPEC-001",
                "gap_id": "BA-001",
                "title": "仓库级负库存授权控制",
                "assumption": "授权落点为仓库主数据，架构层待确认",
                "data_contract": {"model": "stock.warehouse", "action": "extend"},
                "behavior_rules": [{
                    "trigger": "库存移动将造成负库存",
                    "rule": "仅当目标仓库已授权时放行并写入审计记录",
                }],
                "acceptance_cases": [{
                    "case_id": "AC-001-1",
                    "given": "仓库未授权负库存",
                    "expect": "移动被拒绝并提示原因",
                    "verify": "查询移动记录与审计记录",
                }],
                "protected_behaviors": ["正向库存移动结果不变"],
                "evidence": [{"file": "addons/stock/models/stock_move.py", "lines": "1-80"}],
            }],
        },
    }


def run_self_test() -> None:
    payload = _sample_payload()
    assert validate_bundle(payload)["status"] == "pass", validate_bundle(payload)
    with tempfile.TemporaryDirectory() as tmp:
        rendered = render_markdown(payload, Path(tmp))
        assert rendered["status"] == "pass", rendered
        for kind in ARTIFACT_KINDS:
            report = validate_artifact(kind, rendered["files"][kind].read_text("utf-8"))
            assert report["status"] == "pass", (kind, report)
        bundle = validate_markdown_bundle(rendered["files"])
        assert bundle["status"] == "pass", bundle

    bad_gap = copy.deepcopy(payload)
    bad_gap["gap_analysis"]["requirement_items"] = []
    assert validate_bundle(bad_gap)["status"] == "fail"

    bad_spec = copy.deepcopy(payload)
    bad_spec["requirements_spec"]["specs"][0]["acceptance_cases"] = []
    assert validate_bundle(bad_spec)["status"] == "fail"

    bad_placeholder = copy.deepcopy(payload)
    bad_placeholder["business_analysis"]["requirement_items"][0]["normalized"] = "TBD"
    assert validate_bundle(bad_placeholder)["status"] == "fail"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    if args.self_test:
        run_self_test()
        print("requirements specification self-test: PASS")
        return 0
    if args.render:
        if not args.payload or not args.out:
            parser.error("--render 需要 --payload 与 --out")
        try:
            payload = json.loads(args.payload.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"payload 读取失败：{exc}", file=sys.stderr)
            return 1
        report = render_markdown(payload, args.out)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report["status"] == "pass" else 1
    parser.error("请显式运行 --self-test 或 --render")


if __name__ == "__main__":
    raise SystemExit(main())
