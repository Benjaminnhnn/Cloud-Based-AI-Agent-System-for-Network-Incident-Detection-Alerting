"""Descriptive thesis7 recovery times with the Operator approval wait removed."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evaluation/benchmark"))

import recovery_time_excl_approval as r  # noqa: E402


def _row(method, scenario, run_id, **ts):
    base = {"t_inject": "2026-11-18T00:00:00Z", "t_plan": "2026-11-18T00:01:00Z", "t_gate": "2026-11-18T00:04:00Z",
            "t_execute_end": "2026-11-18T00:04:10Z", "t_resolved": "2026-11-18T00:07:00Z"}
    base.update(ts)
    return {"method": method, "scenario_id": scenario, "run_id": run_id, "status": "completed",
            "recovery_success": scenario != "SEC-01", "timestamps": base}


def _campaign(tmp_path, rows, approvals):
    (tmp_path / "main.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    for run_id, at in approvals.items():
        (tmp_path / run_id).mkdir()
        (tmp_path / run_id / "X-human-approval.json").write_text(json.dumps({"decision": "approve", "at": at}))
    return tmp_path


def test_human_approval_time_is_removed_only_for_the_ai_agent(tmp_path):
    camp = _campaign(tmp_path, [_row("ai_agent", "DB-01", "a1"), _row("ansible", "DB-01", "b1"),
                                _row("ai_agent", "DB-01", "a2")], {"a1": "2026-11-18T00:03:30+00:00"})
    out = {x["run_id"]: x for x in r.analyze(camp)["runs"]}
    assert out["a1"]["approval_source"] == "human_approval_at" and out["a1"]["approval_wait_s"] == 150.0
    assert out["a1"]["inject_to_resolved_s"] == 420.0 and out["a1"]["inject_to_resolved_excl_approval_s"] == 270.0
    assert out["a1"]["inject_to_repair_excl_approval_s"] == 100.0
    assert out["a2"]["approval_source"] == "plan_to_gate" and out["a2"]["approval_wait_s"] == 180.0
    assert out["b1"]["approval_wait_s"] == 0.0 and out["b1"]["inject_to_resolved_excl_approval_s"] == 420.0


def test_sec01_is_human_only_and_kept_out_of_the_summary(tmp_path):
    camp = _campaign(tmp_path, [_row("ai_agent", "SEC-01", "s1"), _row("ai_agent", "RES-01", "x1")], {})
    res = r.analyze(camp)
    sec = next(x for x in res["runs"] if x["run_id"] == "s1")
    assert sec["approval_wait_s"] == 0.0 and sec["approval_source"] == "none"
    assert res["by_method"]["ai_agent"]["all_except_sec01"]["n"] == 1
