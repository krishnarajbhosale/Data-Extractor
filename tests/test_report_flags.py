"""The run's own self-description must be true.

parts.json and run_report.txt are written inside run_folder(). A flag the caller sets
afterwards arrives too late and the outputs claim Layer 2 was unavailable on a run where
Layer 2 did the work - which would mislead exactly the person auditing which rows rest
on a scan.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from extractor.batch import run_folder
from extractor.config import Config

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN = REPO_ROOT / "Proforma invoices" / "033_Proforma Invoice LLC Chempack.pdf"


@dataclass
class FakeLayer2:
    """Stands in for a reachable Ollama without needing one."""

    available: bool
    note: str = "fake"

    def __call__(self, items, cfg):
        return {"checked": 0, "agreed": 0, "disagreed": 0}


def _cfg_with_output(tmp_path: Path) -> Config:
    cfg = Config.load()
    out = tmp_path / "out"
    cfg.settings["output"] = {
        "parts_json": str(out / "parts.json"),
        "review_csv": str(out / "review.csv"),
        "run_report": str(out / "run_report.txt"),
        "processed_log": str(out / ".processed.json"),
        "images_dir": str(out / "images"),
    }
    return cfg


def _one_file_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / GOLDEN.name).write_bytes(GOLDEN.read_bytes())
    return folder


@pytest.mark.parametrize("available", [True, False])
def test_layer2_availability_is_recorded_in_the_outputs(tmp_path, available):
    if not GOLDEN.exists():
        pytest.skip("golden PDF not present")

    cfg = _cfg_with_output(tmp_path)
    stats = run_folder(
        _one_file_folder(tmp_path),
        cfg,
        resume=False,
        layer2=FakeLayer2(available=available, note="probe result"),
    )

    assert stats.layer2_available is available

    parts = json.loads(Path(cfg.settings["output"]["parts_json"]).read_text(encoding="utf-8"))
    assert parts["layer2_available"] is available, (
        "parts.json must state truthfully whether the second read was available"
    )

    report = Path(cfg.settings["output"]["run_report"]).read_text(encoding="utf-8")
    assert f"available                {'yes' if available else 'no'}" in report
    assert "probe result" in report


def test_no_layer2_runner_is_reported_as_unavailable(tmp_path):
    if not GOLDEN.exists():
        pytest.skip("golden PDF not present")

    cfg = _cfg_with_output(tmp_path)
    stats = run_folder(_one_file_folder(tmp_path), cfg, resume=False, layer2=None)

    assert stats.layer2_available is False
    parts = json.loads(Path(cfg.settings["output"]["parts_json"]).read_text(encoding="utf-8"))
    assert parts["layer2_available"] is False
