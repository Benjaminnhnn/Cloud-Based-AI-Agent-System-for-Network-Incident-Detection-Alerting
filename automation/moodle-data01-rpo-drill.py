#!/usr/bin/env python3
"""DATA-01 live RPO drill on Moodle staging (Operator host, repository root). Never in CI.

Sequence (each step is a reviewed script; this runner only orders them and measures):
  1. start the RPO heartbeat (one acknowledged write every ~3.7 s into the fixture namespace);
  2. warm up, then start the node A backup schedule (first backup at once, then every --interval seconds);
  3. wait --since-backup seconds (how long after the last good backup the "accident" happens);
  4. run ``moodle-safe-executor-drill.sh DATA-01``: inject (deletion) -> integrity alert -> Agent planner ->
     Safety Gate -> Operator approval on Telegram (by the human) -> Safe Executor merge restore -> Independent Verifier;
  5. always: reset DATA-01 (stop schedule, archive backups), stop the heartbeat, score with the SAME function the
     AIHS harness uses (``live_c0_harness.summarize_heartbeat``), the Operator approval wait taken out.

    MOODLE_SAFE_EXECUTOR_CONFIRM=staging MOODLE_FAULT_CONFIRM=staging \\
      python3 automation/moodle-data01-rpo-drill.py --out terraform/.artifacts/data01-rpo/run-1 --since-backup 150
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for extra in (REPO / "agent_src", REPO / "evaluation/aihs", REPO / "lab/moodle-local"):
    sys.path.insert(0, str(extra))

SCHEMA = "moodle-data01-rpo-drill-v1"
WEB_CONTAINER = "release-moodle-web-1"


def epoch(text: str | None) -> float | None:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def approval_window_from_evidence(evidence_dir: Path) -> tuple[list[tuple[float, float]], dict]:
    """Operator wait = start of the Telegram approval stage -> the human decision ``at`` (both from drill evidence)."""
    drills = sorted(p for p in evidence_dir.glob("DATA-01-*.json") if re.fullmatch(r"DATA-01-\d{8}T\d{6}Z", p.stem))
    approvals = sorted(evidence_dir.glob("DATA-01-*-human-approval.json"))
    if not drills or not approvals:
        return [], {"approval_window": "unavailable"}
    stages = json.loads(drills[-1].read_text()).get("stage_times") or {}
    human = json.loads(approvals[-1].read_text())
    start, end = epoch(stages.get("human-approval-telegram")), epoch(human.get("at"))
    info = {"approval_stage_started_at": stages.get("human-approval-telegram"), "human_decision_at": human.get("at"),
            "human_decision": human.get("decision"), "stage_times": stages}
    return ([(start, end)] if start and end and end > start else []), info


CLEANUP_GRACE_SECONDS = 300


def run(cmd: list[str], *, timeout: int, env: dict | None = None) -> dict:
    """Run a reviewed script in its own process group; on timeout send SIGTERM so its EXIT trap runs.

    Live 28/11/2026: subprocess.run SIGKILLed the drill after the runner timeout, its trap never ran and BOTH live
    switches stayed ON. Same pattern as automation/thesis-campaign-trial.py ``_run``.
    """
    started = time.time()
    process = subprocess.Popen(cmd, cwd=REPO, env={**os.environ, **(env or {})}, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=True)
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(process.pid, signal.SIGTERM)
        try:
            stdout, stderr = process.communicate(timeout=CLEANUP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
    return {"cmd": " ".join(cmd[1:3]), "rc": process.returncode, "timed_out": timed_out,
            "seconds": round(time.time() - started, 1), "tail": ((stdout or "") + (stderr or ""))[-600:]}


def force_live_switches_off(agent_image: str) -> list[dict]:
    """Belt and braces after every drill: both live switches OFF, whatever happened above."""
    return [run(["bash", "automation/configure-moodle-safe-executor-api.sh"], timeout=1800,
                env={"SAFE_EXECUTOR_LIVE_ENABLED": "false"}),
            run(["bash", "automation/configure-moodle-monitoring.sh", "--agent-image", agent_image], timeout=2400,
                env={"MOODLE_SAFE_ACTION_LIVE_ENABLED": "false"})]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--interval", type=int, default=300, help="backup interval configured on node A (s), recorded only")
    p.add_argument("--since-backup", type=float, default=150.0, help="seconds between the schedule start and the drill")
    p.add_argument("--warmup", type=float, default=60.0, help="heartbeat writes before the first backup (>= 10 rows)")
    p.add_argument("--approval-timeout", type=int, default=3600,
                   help="Operator decision timeout passed to the drill; it then exits cleanly (switches off, no action)")
    p.add_argument("--agent-image", required=True, help="the deployed Agent image, used to force the live switch off")
    args = p.parse_args(argv)
    for var in ("MOODLE_SAFE_EXECUTOR_CONFIRM", "MOODLE_FAULT_CONFIRM"):
        if os.environ.get(var) != "staging":
            print(f"Set {var}=staging to run the DATA-01 drill.", file=sys.stderr)
            return 77
    if args.warmup < 40:
        print("--warmup must be >= 40 s so the first good backup holds >= 10 rows.", file=sys.stderr)
        return 64
    import live_c0_harness as h
    from live_c0_live import Heartbeat

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    steps, timeline = [], {}
    stamp = lambda name: timeline.__setitem__(name, datetime.now(timezone.utc).isoformat(timespec="milliseconds"))  # noqa: E731
    beat = Heartbeat(web_container=WEB_CONTAINER)
    drill_rc = None
    try:
        beat.start()
        stamp("t_heartbeat_start")
        time.sleep(args.warmup)
        steps.append(run(["bash", "automation/moodle-fixture-backup.sh", "schedule", "start"], timeout=120))
        stamp("t_backup_schedule_start")
        time.sleep(args.since_backup)
        stamp("t_drill_start")
        drill = run(["bash", "automation/moodle-safe-executor-drill.sh", "DATA-01"], timeout=args.approval_timeout + 1800,
                    env={"MOODLE_DRILL_EVIDENCE_DIR": str(out / "drill"),
                         "MOODLE_APPROVAL_TIMEOUT_SECONDS": str(args.approval_timeout)})
        steps.append(drill)
        drill_rc = drill["rc"]
        stamp("t_drill_end")
    finally:
        steps.extend(force_live_switches_off(args.agent_image))
        stamp("t_live_switches_forced_off")
        steps.append(run(["bash", "automation/moodle-fault-reset.sh", "DATA-01"], timeout=600))
        stamp("t_reset_done")
        raw = beat.stop()
        stamp("t_heartbeat_stop")
        samples = raw.pop("samples", [])
        (out / "heartbeat.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in samples), encoding="utf-8")
        exclude, approval = approval_window_from_evidence(out / "drill")
        summary = h.summarize_heartbeat(samples, interval_s=raw.get("interval_s", 2.0), exclude=exclude)
        restored = any(p.name.endswith("-execute-result.json") for p in (out / "drill").glob("DATA-01-*"))
        result = {"schema": SCHEMA, "scenario": "DATA-01", "restore_mode": "merge", "restore_executed": restored, "backup_interval_s": args.interval,
                  "since_backup_s": args.since_backup, "drill_rc": drill_rc, "timeline": timeline, "steps": steps,
                  "approval": approval, "heartbeat_error": raw.get("error"), "rpo": summary}
        (out / "result.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({k: summary[k] for k in ("acknowledged_writes", "failed_writes", "lost_acknowledged_writes",
                                                  "rpo_seconds", "write_unavailable_s")}, indent=2))
    return 0 if drill_rc == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
