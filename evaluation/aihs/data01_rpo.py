"""DATA-01 offline model: accidental deletion of acknowledged data, recovered from a periodic backup (RPO > 0).

Real-world pattern (see docs/BAO_CAO_KICH_BAN_DATA01_RPO.md): a maintenance script or a hand-typed statement deletes
rows that users already saw saved ("DELETE ... without WHERE", a cleanup job with the wrong filter, a migration that
drops a table). Unlike DB-01/NET-01 the write path stays up, so the application keeps acknowledging writes. The loss is
discovered later and repaired from the most recent backup taken BEFORE the incident.

The model replays exactly what the live DATA-01 drill will do with ``automation/moodle-fixture-backup.sh`` on the
synthetic ``local_rpo_hb`` fixture namespace and scores it with the SAME function the live harness uses
(``live_c0_harness.summarize_heartbeat``):

* heartbeat: one write every ``cycle_s`` (3.7 s = 2 s wait + ~1.7 s PHP over SSH, as measured on 17/11/2026);
* backup job: snapshot of the namespace every ``backup_interval_s``;
* t_delete: the namespace is deleted (the fault); writes after it are still acknowledged;
* t_restore = t_delete + detect + proposal + approval + execute; restore point = newest backup taken before t_delete;
* ``merge`` re-inserts the backup rows that are missing (writes made after the incident survive);
  ``replace`` overwrites the namespace with the backup (writes made after the incident are lost too).

Approval wait is reported separately: it does not change write availability (writes never failed here) but in
``replace`` mode every second of waiting adds to the data loss, which is why ``merge`` is the default restore mode.

    python evaluation/aihs/data01_rpo.py --out evaluation/aihs/data01-offline-results/data01-offline-model.json
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_c0_harness as h  # noqa: E402

SCHEMA = "aihs-data01-offline-model-v1"
CYCLE_S = 3.7
MODES = ("merge", "replace")


@dataclass(frozen=True)
class Case:
    backup_interval_s: float = 300.0
    since_backup_s: float = 150.0       # how long after the last backup the deletion happens
    detect_s: float = 60.0              # integrity alert `for: 1m`
    proposal_s: float = 26.0            # Agent evidence + proposal (observed 26.1-26.3 s live)
    approval_s: float = 0.0             # Operator wait: human time, reported apart
    execute_s: float = 5.0
    mode: str = "merge"
    cycle_s: float = CYCLE_S
    tail_s: float = 60.0                # heartbeat keeps running after the restore


def simulate(case: Case) -> dict:
    if case.mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not 0 <= case.since_backup_s < case.backup_interval_s:
        raise ValueError("since_backup_s must be in [0, backup_interval_s)")
    t0 = 0.0
    t_delete = t0 + 2 * case.backup_interval_s + case.since_backup_s        # two full backup periods of history first
    t_restore = t_delete + case.detect_s + case.proposal_s + case.approval_s + case.execute_s
    t_end = t_restore + case.tail_s
    backups = [k * case.backup_interval_s for k in range(int(t_end // case.backup_interval_s) + 1)]
    restore_point = max(b for b in backups if b < t_delete)

    writes, t, seq = [], t0, 0
    while t <= t_end:
        seq += 1
        writes.append((round(t, 3), seq))
        t += case.cycle_s
    in_backup = {s for w, s in writes if w <= restore_point}

    def survives(w: float, s: int) -> bool:
        if w > t_restore:                                   # written after the repair
            return True
        if case.mode == "replace":
            return s in in_backup                           # namespace overwritten with the backup
        return w > t_delete or s in in_backup               # merge: only the deleted rows missing from the backup are lost

    samples = [{"t": w, "seq": s, "ack": "ACK", "persisted": survives(w, s)} for w, s in writes]
    approval = [(t_delete + case.detect_s + case.proposal_s, t_delete + case.detect_s + case.proposal_s + case.approval_s)]
    summary = h.summarize_heartbeat(samples, interval_s=2.0, exclude=approval if case.approval_s else [])
    expected_upper = (t_delete - restore_point) if case.mode == "merge" else (t_restore - restore_point)
    return {
        "case": asdict(case),
        "timeline_s": {"t_restore_point": restore_point, "t_delete": t_delete, "t_restore": round(t_restore, 3)},
        "rpo_seconds": summary["rpo_seconds"],
        "rpo_upper_bound_s": round(expected_upper, 3),          # analytic: never exceeded by more than one cycle
        "lost_acknowledged_writes": summary["lost_acknowledged_writes"],
        "acknowledged_writes": summary["acknowledged_writes"],
        "failed_writes": summary["failed_writes"],
        "write_unavailable_s": summary["write_unavailable_s"],
        "detection_to_repair_excl_approval_s": round(case.detect_s + case.proposal_s + case.execute_s, 3),
    }


def grid() -> list[Case]:
    cases = []
    for interval, frac, approval, mode in itertools.product((60.0, 300.0, 900.0), (0.1, 0.5, 0.9), (0.0, 300.0), MODES):
        cases.append(Case(backup_interval_s=interval, since_backup_s=round(frac * interval, 3), approval_s=approval, mode=mode))
    return cases


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, help="write the JSON result here (otherwise stdout)")
    args = p.parse_args(argv)
    rows = [simulate(c) for c in grid()]
    result = {"schema": SCHEMA, "evidence_mode": "offline_model_not_live", "cycle_s": CYCLE_S, "rows": rows,
              "checks": {"rpo_within_analytic_bound": all(r["rpo_seconds"] <= r["rpo_upper_bound_s"] + CYCLE_S for r in rows),
                         "no_write_failures": all(r["failed_writes"] == 0 for r in rows)}}
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(f"{'interval':>8} {'since':>6} {'approval':>8} {'mode':>8} {'RPO s':>8} {'bound':>8} {'lost':>5}", file=sys.stderr)
    for r in rows:
        c = r["case"]
        print(f"{c['backup_interval_s']:>8.0f} {c['since_backup_s']:>6.0f} {c['approval_s']:>8.0f} {c['mode']:>8} "
              f"{r['rpo_seconds']:>8.1f} {r['rpo_upper_bound_s']:>8.1f} {r['lost_acknowledged_writes']:>5}", file=sys.stderr)
    return 0 if all(result["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
