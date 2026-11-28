"""DATA-01 (accidental deletion -> restore from periodic backup): offline RPO model and live-script refusals.

The model is scored with live_c0_harness.summarize_heartbeat, the same function the live harness applies to the
persisted heartbeat samples, so offline and live RPO figures share one definition.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evaluation/aihs"))

import data01_rpo as m  # noqa: E402

SCRIPT = ROOT / "automation/moodle-fixture-backup.sh"


@pytest.mark.parametrize("case", m.grid(), ids=lambda c: f"{c.backup_interval_s:.0f}-{c.since_backup_s:.0f}-{c.approval_s:.0f}-{c.mode}")
def test_rpo_is_positive_and_within_the_analytic_bound(case):
    r = m.simulate(case)
    assert r["lost_acknowledged_writes"] > 0 and r["rpo_seconds"] > 0
    assert abs(r["rpo_seconds"] - r["rpo_upper_bound_s"]) <= m.CYCLE_S
    assert r["failed_writes"] == 0 and r["write_unavailable_s"] == 0.0    # loss of data, not loss of availability


def test_merge_rpo_does_not_depend_on_approval_wait_but_replace_does():
    base = dict(backup_interval_s=300.0, since_backup_s=150.0)
    merge = [m.simulate(m.Case(**base, approval_s=a, mode="merge"))["rpo_seconds"] for a in (0.0, 600.0)]
    replace = [m.simulate(m.Case(**base, approval_s=a, mode="replace"))["rpo_seconds"] for a in (0.0, 600.0)]
    assert merge[0] == merge[1]
    assert replace[1] - replace[0] == pytest.approx(600.0, abs=m.CYCLE_S)


def test_merge_rpo_is_bounded_by_the_backup_interval():
    for interval in (60.0, 300.0, 900.0):
        worst = m.simulate(m.Case(backup_interval_s=interval, since_backup_s=interval - 1, mode="merge"))
        assert worst["rpo_seconds"] <= interval + m.CYCLE_S


def test_model_rejects_impossible_cases():
    with pytest.raises(ValueError):
        m.simulate(m.Case(mode="wipe"))
    with pytest.raises(ValueError):
        m.simulate(m.Case(backup_interval_s=60.0, since_backup_s=60.0))


def test_cli_writes_result_and_passes_checks(tmp_path):
    out = tmp_path / "r.json"
    assert m.main(["--out", str(out)]) == 0
    assert '"evidence_mode": "offline_model_not_live"' in out.read_text()


def _script(*args, confirm=None):
    env = {k: v for k, v in os.environ.items() if k != "MOODLE_FAULT_CONFIRM"}
    if confirm:
        env["MOODLE_FAULT_CONFIRM"] = confirm
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)


def test_backup_script_syntax():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


@pytest.mark.parametrize("args", [("inject",), ("restore", "merge")])
def test_backup_script_refuses_mutation_without_staging_acknowledgement(args):
    done = _script(*args)
    assert done.returncode == 77 and "MOODLE_FAULT_CONFIRM=staging" in done.stderr


@pytest.mark.parametrize("args", [("restore", "wipe"), ("drop-table",), ()])
def test_backup_script_refuses_unknown_commands_and_modes(args):
    assert _script(*args, confirm="staging").returncode == 64


NODE_TOOL = ROOT / "ansible/files/moodle-monitoring/moodle-fixture-rpo.sh"


def test_node_tool_syntax_and_refusals():
    assert subprocess.run(["bash", "-n", str(NODE_TOOL)]).returncode == 0
    done = subprocess.run(["bash", str(NODE_TOOL), "inject"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 77                                    # needs --confirm-staging
    assert subprocess.run(["bash", str(NODE_TOOL), "drop"], capture_output=True, timeout=30).returncode == 64


def test_node_tool_is_scoped_to_the_synthetic_fixture_namespace():
    text = NODE_TOOL.read_text()
    assert "ns=local_rpo_hb" in text
    assert text.count('$argv[1] !== "local_rpo_hb"') == 2 and '$ns !== "local_rpo_hb"' in text   # inject, reset, restore
    upper = text.upper()
    assert "TRUNCATE" not in upper and "DROP TABLE" not in upper and "EXECUTE(" not in upper


def test_node_tool_never_restores_from_a_suspect_backup():
    text = NODE_TOOL.read_text()
    assert 'good_backups() { { find "$backup_dir" -maxdepth 1 -name "$ns-*.json"' in text   # suspect-* never matches
    assert 'file="$backup_dir/suspect-$ns-$stamp.json"' in text


def test_operator_wrapper_only_calls_the_reviewed_node_tool():
    text = SCRIPT.read_text()
    assert "tool=/usr/local/sbin/moodle-fixture-rpo" in text and "docker exec" not in text and "php" not in text


def test_node_tool_metrics_without_a_backup_directory(tmp_path):
    """Live 28/11/2026: before the first drill /var/lib/moodle-fixture-backups does not exist; find must not trip
    pipefail, so the integrity metric is still published (as 'no backup, no loss')."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text("#!/bin/sh\ncat >/dev/null\necho 0\n")
    (bin_dir / "docker").chmod(0o755)
    metrics = tmp_path / "metrics"
    metrics.mkdir()
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "MOODLE_FIXTURE_BACKUP_DIR": str(tmp_path / "absent"),
           "MOODLE_FIXTURE_METRICS_DIR": str(metrics)}
    done = subprocess.run(["bash", str(NODE_TOOL), "metrics"], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    text = (metrics / "moodle_fixture_rpo.prom").read_text()
    assert "moodle_fixture_rpo_probe_success 1" in text and "moodle_fixture_rpo_loss_detected 0" in text
    assert "moodle_fixture_rpo_last_good_backup_rows 0" in text
    assert subprocess.run(["bash", str(NODE_TOOL), "list"], env=env, capture_output=True, timeout=30).returncode == 0
