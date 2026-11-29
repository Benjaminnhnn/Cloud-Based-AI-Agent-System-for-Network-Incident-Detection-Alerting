"""DATA-01 (RPO drill) through the Agent path: integrity alert -> diagnosis -> planner -> Gate-bound candidate.

DATA-01 is not a thesis7 scenario (RPO_DRILL_SCENARIO_IDS). The locked AIHS model has no restore action, so this
scenario is driven by the Agent's own planner; these tests pin that path and its fail-closed edges.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.moodle.adapter import MoodlePlatformAdapter
from core.moodle.diagnosis import diagnose_moodle_alert
from core.moodle.planner import SCENARIO_REMEDIATION_DISPOSITION, plan_moodle_s3_3_remediation
from core.safety.action_catalog import RPO_DRILL_SCENARIO_IDS, ActionCatalog
from core.verification.live_contracts import MOODLE_LIVE_CONTRACTS

ALERT = "MoodleFixtureDataLoss"


def _metric(query_id, value, instance, suffix):
    return SimpleNamespace(
        source="prometheus", evidence_id=f"ev-{suffix}", collected_at=datetime.now(timezone.utc),
        metadata={"payload_json": json.dumps({"query_id": query_id, "sample_value": value, "labels": {"instance": instance}})})


def _evidence(loss_a=1, loss_b=0, probe_a=1, probe_b=1, web_a=1, web_b=1):
    rows = [("moodle_fixture_rpo_loss_detected", loss_a, "moodle-app-a"), ("moodle_fixture_rpo_loss_detected", loss_b, "moodle-app-b"),
            ("moodle_fixture_rpo_probe_success", probe_a, "moodle-app-a"), ("moodle_fixture_rpo_probe_success", probe_b, "moodle-app-b"),
            ("moodle_node_web_running", web_a, "moodle-app-a"), ("moodle_node_web_running", web_b, "moodle-app-b")]
    return [_metric(q, v, i, f"d01-{n}") for n, (q, v, i) in enumerate(rows)]


def _plan(evidence):
    diagnosis = diagnose_moodle_alert(ALERT, evidence)
    return diagnosis, plan_moodle_s3_3_remediation(incident_id="inc-data01", alert_name=ALERT, diagnosis=diagnosis,
                                                   evidence=evidence)


def test_data01_is_an_rpo_drill_scenario_with_an_approval_gated_merge_restore():
    assert RPO_DRILL_SCENARIO_IDS == ("DATA-01",)
    disposition = SCENARIO_REMEDIATION_DISPOSITION["DATA-01"]
    assert disposition["catalog_action_id"] == "restore_fixture_namespace_from_backup"
    entry = ActionCatalog.load_moodle_s3_3_execution_catalog().lookup("restore_fixture_namespace_from_backup")
    assert entry is not None and entry.rollback_action == "reconcile_data01_safe_baseline" and entry.forbidden_in_production
    assert MOODLE_LIVE_CONTRACTS["DATA-01"]["related"] == ["scenario_alert_resolved", "fixture_rows_restored"]


def test_integrity_alert_reaches_the_agent_with_reviewed_queries():
    adapter = MoodlePlatformAdapter()
    queries = dict(adapter.get_alert_queries(ALERT))
    assert {"moodle_fixture_rpo_loss_detected", "moodle_fixture_rpo_probe_success", "moodle_node_web_running"} <= set(queries)


def test_exact_evidence_yields_one_data01_candidate_that_still_needs_approval():
    diagnosis, proposal = _plan(_evidence())
    assert diagnosis["status"] == "hypothesis" and diagnosis["cause_code"] == "fixture_data_below_good_backup"
    assert proposal is not None and proposal["scenario_id"] == "DATA-01"
    assert proposal["execution_permitted"] is False and proposal["approval_required"] is True


@pytest.mark.parametrize("change", [
    {"loss_a": 0},                       # no loss on node A: the alert conflicts with the metric
    {"loss_b": 1},                       # node B has no backups, so a loss there is not this contract
    {"probe_a": 0},                      # integrity check unreadable
    {"web_b": 0},                        # a web container is down: a different incident
])
def test_inexact_evidence_never_produces_a_restore(change):
    _, proposal = _plan(_evidence(**change))
    assert proposal is None


def test_monitoring_playbook_never_stops_the_backup_timer_mid_drill() -> None:
    """Live 29/11/2026: the drill reruns this playbook to switch the Agent live; ``state: stopped`` ended the
    backup schedule, and OnActiveSec re-fired on every daemon-reload."""
    import yaml
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    playbook = repo / "ansible/playbooks/configure-moodle-monitoring.yml"
    tasks = [t for play in yaml.safe_load(playbook.read_text(encoding="utf-8")) for t in play.get("tasks", [])]
    for task in tasks:
        unit = task.get("ansible.builtin.systemd") or {}
        if unit.get("name") == "moodle-fixture-rpo-backup.timer":
            assert "state" not in unit
    units = next(t for t in tasks if t.get("name") == "Install DATA-01 fixture units")["loop"]
    timer = next(u["content"] for u in units if u["name"] == "moodle-fixture-rpo-backup.timer")
    assert not any(line.startswith("OnActiveSec") for line in timer.splitlines())
    assert "[Install]" not in timer
    wrapper = (repo / "automation/moodle-fixture-backup.sh").read_text(encoding="utf-8")
    assert "systemctl start moodle-fixture-rpo-backup.service && sudo systemctl start moodle-fixture-rpo-backup.timer" in wrapper
