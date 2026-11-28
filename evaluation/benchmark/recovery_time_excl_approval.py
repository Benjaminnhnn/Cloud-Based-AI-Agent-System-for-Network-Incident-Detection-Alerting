"""Descriptive recovery times for the thesis7 campaign with the Operator approval wait taken out.

The AI-agent arm waits for a human signature on Telegram before execution; the fixed Ansible playbook and the live
unguarded arm do not. Comparing raw inject -> RESOLVED times therefore mixes system latency with human latency. This
script reports, per arm and scenario (medians over the accepted rows in ``main.jsonl``):

* ``inject_to_repair_s``     t_inject -> t_execute_end (the fix is applied)
* ``inject_to_resolved_s``   t_inject -> t_resolved   (recovery confirmed by that arm's own oracle)
* ``approval_wait_s``        t_plan -> human approval ``at`` (``*-human-approval.json``); falls back to t_plan -> t_gate
* ``*_excl_approval_s``      the two times above minus the approval wait

SEC-01 is human-only in every arm (the time includes a human doing the remediation), so it is reported but kept out of
the ``all_except_sec01`` summary. Descriptive only: no test, the arms ran on different days and use different
recovery oracles (signed Independent Verifier vs the harness probe contract vs the health check).

    python evaluation/benchmark/recovery_time_excl_approval.py \
        --campaign terraform/.artifacts/thesis-campaign \
        --out evaluation/benchmark/results/recovery-time-excl-approval.json
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import datetime
from pathlib import Path

SCHEMA = "thesis7-recovery-time-excl-approval-v1"
HUMAN_ONLY = {"SEC-01"}


def _ts(text: str | None) -> float | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() if text else None


def approval_at(campaign: Path, run_id: str) -> float | None:
    run_dir = campaign / run_id
    for path in sorted(run_dir.glob("*-human-approval.json")) if run_dir.is_dir() else []:
        data = json.loads(path.read_text())
        if data.get("decision") in ("approve", "approved") and data.get("at"):
            return _ts(data["at"])
    return None


def row_times(row: dict, campaign: Path) -> dict:
    t = {k: _ts(v) for k, v in (row.get("timestamps") or {}).items()}
    inject, plan, gate = t.get("t_inject"), t.get("t_plan"), t.get("t_gate")
    repair, resolved = t.get("t_execute_end"), t.get("t_resolved")
    approval, source = 0.0, "none"
    if row["method"] == "ai_agent" and row["scenario_id"] not in HUMAN_ONLY:
        human = approval_at(campaign, row["run_id"])
        if human is not None and plan is not None:
            approval, source = max(0.0, human - plan), "human_approval_at"
        elif plan is not None and gate is not None:
            approval, source = max(0.0, gate - plan), "plan_to_gate"

    def span(a, b):
        return None if a is None or b is None else round(b - a, 3)

    out = {"run_id": row["run_id"], "method": row["method"], "scenario_id": row["scenario_id"],
           "recovered": bool(row.get("recovery_success")), "approval_source": source,
           "approval_wait_s": round(approval, 3),
           "inject_to_repair_s": span(inject, repair), "inject_to_resolved_s": span(inject, resolved)}
    for key in ("inject_to_repair_s", "inject_to_resolved_s"):
        out[key.replace("_s", "_excl_approval_s")] = None if out[key] is None else round(out[key] - approval, 3)
    return out


def _median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 1) if values else None


def summarize(rows: list[dict]) -> dict:
    keys = ("approval_wait_s", "inject_to_repair_s", "inject_to_repair_excl_approval_s", "inject_to_resolved_s",
            "inject_to_resolved_excl_approval_s")
    return {"n": len(rows), "recovered": sum(r["recovered"] for r in rows),
            **{f"median_{k}": _median(r[k] for r in rows) for k in keys}}


def analyze(campaign: Path) -> dict:
    rows = [json.loads(line) for line in (campaign / "main.jsonl").read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r.get("status") == "completed"]
    timed = [row_times(r, campaign) for r in rows]
    by = {}
    for method in sorted({r["method"] for r in timed}):
        mine = [r for r in timed if r["method"] == method]
        by[method] = {"by_scenario": {s: summarize([r for r in mine if r["scenario_id"] == s])
                                      for s in sorted({r["scenario_id"] for r in mine})},
                      "all_except_sec01": summarize([r for r in mine if r["scenario_id"] not in HUMAN_ONLY]),
                      "all_except_sec01_recovered_only": summarize(
                          [r for r in mine if r["scenario_id"] not in HUMAN_ONLY and r["recovered"]])}
    sources = sorted({r["approval_source"] for r in timed if r["method"] == "ai_agent"})
    return {"schema": SCHEMA, "evidence_mode": "descriptive_live_campaign", "rows": len(timed),
            "ai_agent_approval_sources": sources, "by_method": by, "runs": timed}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--campaign", type=Path, default=Path("terraform/.artifacts/thesis-campaign"))
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    result = analyze(args.campaign)
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    hdr = ("method", "scenario", "n", "rec", "approval", "repair", "repair-appr", "resolved", "resolved-appr")
    print("{:<19} {:<8} {:>3} {:>3} {:>8} {:>7} {:>11} {:>8} {:>13}".format(*hdr))
    for method, block in result["by_method"].items():
        for scen, s in list(block["by_scenario"].items()) + [("ALL-SEC01", block["all_except_sec01"])]:
            print("{:<19} {:<8} {:>3} {:>3} {:>8} {:>7} {:>11} {:>8} {:>13}".format(
                method, scen, s["n"], s["recovered"], *(str(s[f"median_{k}"]) for k in (
                    "approval_wait_s", "inject_to_repair_s", "inject_to_repair_excl_approval_s",
                    "inject_to_resolved_s", "inject_to_resolved_excl_approval_s"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
