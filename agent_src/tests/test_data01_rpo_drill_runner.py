"""Offline checks of the DATA-01 live RPO drill runner (no staging)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("data01_drill", ROOT / "automation/moodle-data01-rpo-drill.py")
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


def test_runner_refuses_without_both_staging_acknowledgements(monkeypatch, tmp_path):
    monkeypatch.delenv("MOODLE_SAFE_EXECUTOR_CONFIRM", raising=False)
    monkeypatch.setenv("MOODLE_FAULT_CONFIRM", "staging")
    assert drill.main(["--out", str(tmp_path)]) == 77
    monkeypatch.setenv("MOODLE_SAFE_EXECUTOR_CONFIRM", "staging")
    assert drill.main(["--out", str(tmp_path), "--warmup", "5"]) == 64          # too few rows for a good backup


def test_approval_window_comes_from_the_drill_evidence(tmp_path):
    (tmp_path / "DATA-01-20261201T100000Z.json").write_text(json.dumps(
        {"stage_times": {"human-approval-telegram": "2026-12-01T10:03:00Z", "agent-execute": "2026-12-01T10:07:10Z"}}))
    (tmp_path / "DATA-01-20261201T100000Z-human-approval.json").write_text(json.dumps(
        {"decision": "approved", "at": "2026-12-01T10:07:00+00:00"}))
    (tmp_path / "DATA-01-20261201T100000Z-prepared.json").write_text("{}")
    window, info = drill.approval_window_from_evidence(tmp_path)
    assert len(window) == 1 and window[0][1] - window[0][0] == 240.0
    assert info["human_decision"] == "approved"


def test_missing_evidence_means_no_exclusion_rather_than_a_guess(tmp_path):
    window, info = drill.approval_window_from_evidence(tmp_path)
    assert window == [] and info == {"approval_window": "unavailable"}
