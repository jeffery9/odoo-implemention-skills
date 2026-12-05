#!/usr/bin/env python3
"""Requirements-specification capability guard.

Checks that the user-request -> business analysis -> gap analysis ->
requirements specification chain is wired in code, described in the BDD spec,
and fail-closed at the artifact level.  Uses --self-test instead of pytest so
the repository's single-suite baseline stays authoritative.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
ORCHESTRATOR = REPO / "skills" / "capability-twin-orchestrator"
SPEC_PATH = (REPO / "skills" / "gherkin-bdd" / "features" / "framework"
             / "requirements_specification.feature")
EXPECTED_SCENARIO_IDS = (
    "SCN-FWK-006", "SCN-FWK-007", "SCN-FWK-008", "SCN-FWK-009",
)

sys.path.insert(0, str(ORCHESTRATOR / "scripts"))
sys.path.insert(0, str(REPO / "skills" / "gherkin-bdd" / "scripts"))

import requirements_spec as rs  # noqa: E402
import evidence_gate as eg  # noqa: E402
import gherkin_gate  # noqa: E402


def _marker_check(target: Path, markers: tuple, errors: list[str]) -> None:
    if not target.is_file():
        errors.append(f"缺少文件：{target.relative_to(REPO)}")
        return
    text = target.read_text("utf-8")
    missing = [marker for marker in markers if marker not in text]
    if missing:
        errors.append(f"{target.relative_to(REPO)} 缺少标记：{missing}")


def check_static() -> list[str]:
    errors: list[str] = []
    _marker_check(
        ORCHESTRATOR / "scripts" / "main.py",
        (
            "def execute_requirements_specification_workflow",
            '"requirements_specification"',
            "requirements_spec.normalize_request",
            "_requirements_bundle_report",
            '"required_artifact_kinds": ["business_analysis"]',
            '"required_artifact_kinds": ["gap_analysis"]',
            '"required_artifact_kinds": ["requirements_spec"]',
        ),
        errors,
    )
    _marker_check(
        ORCHESTRATOR / "scripts" / "evidence_gate.py",
        (
            "required_artifact_kinds",
            "requirements_spec.validate_artifact",
            "missing_kinds",
        ),
        errors,
    )
    _marker_check(
        ORCHESTRATOR / "agents" / "business-process-agent" / "AGENT.md",
        ("Business Analysis output contract", "BA-001", "acceptance_outcome",
         "## 11. FDE", "user_request"),
        errors,
    )
    _marker_check(
        ORCHESTRATOR / "agents" / "capability-gap-identifier-agent" / "AGENT.md",
        ("Gap Analysis output contract", '"item_id": "BA-001"',
         "clarifications_needed", "## 11. FDE"),
        errors,
    )
    _marker_check(
        ORCHESTRATOR / "agents" / "capability-specification-definer-agent" / "AGENT.md",
        ("Requirements Specification output contract", '"spec_id": "SPEC-001"',
         "acceptance_cases", "protected_behaviors", "## 11. FDE"),
        errors,
    )
    _marker_check(
        ORCHESTRATOR / "SKILL.md",
        ("requirements_specification", "business_analysis", "gap_analysis",
         "requirements_spec"),
        errors,
    )
    _marker_check(REPO / "README.md", ("requirements_specification",), errors)
    _marker_check(REPO / ".github" / "workflows" / "ci.yml",
                  ("check_requirements_spec.py",), errors)
    return errors


def check_spec() -> list[str]:
    errors: list[str] = []
    if not SPEC_PATH.exists():
        return [f"缺少需求规格行为规格：{SPEC_PATH.relative_to(REPO)}"]
    report: dict[str, Any] = gherkin_gate.validate(SPEC_PATH)
    if report.get("status") != "pass":
        errors.append(f"需求规格场景门禁未通过：{report.get('errors')}")
    ids = {row.get("id") for row in report.get("scenario_index", [])}
    missing = [sid for sid in EXPECTED_SCENARIO_IDS if sid not in ids]
    if missing:
        errors.append(f"需求规格场景缺少：{missing}")
    return errors


def check_evidence_gate() -> list[str]:
    """A valid artifact of the wrong kind must not close the step."""
    errors: list[str] = []
    payload = rs._sample_payload()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        rendered = rs.render_markdown(payload, base)
        if rendered["status"] != "pass":
            return [f"样本渲染失败：{rendered['issues']}"]
        contract = eg.build_contract(
            {"step": 2, "name": "Gap Analysis",
             "required_artifact_kinds": ["gap_analysis"]}, [], "wf-spec")
        evidence = {
            "workflow_id": "wf-spec", "step": 2,
            "artifacts": [{
                "path": str(rendered["files"]["business_analysis"]),
                "kind": "business_analysis",
            }],
        }
        report = eg.validate(evidence, contract, base_dir=base)
        if report["status"] != "fail":
            errors.append("错误产物类型未被 evidence_gate 拒绝")
        elif not any("缺少必需产物类型" in issue for issue in report["issues"]):
            errors.append(f"拒绝原因不是产物类型缺失：{report['issues']}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if not args.self_test:
        parser.error("请显式运行 --self-test")

    errors = check_static() + check_spec() + check_evidence_gate()
    if errors:
        print("requirements specification guard: FAIL", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    rs.run_self_test()
    print(
        f"requirements specification guard: PASS "
        f"(scenarios={len(EXPECTED_SCENARIO_IDS)}, artifacts=3, fail-closed=OK)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
