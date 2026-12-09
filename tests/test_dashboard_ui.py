"""Headless UI verification of the Streamlit monitoring and control dashboard."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from dataharvest.config import PlatformConfig


def test_streamlit_dashboard_renders_cleanly(tmp_path: Path, monkeypatch) -> None:
    cfg_path = tmp_path / "dash_config.yaml"
    cfg = PlatformConfig(
        db_path=str(tmp_path / "dash.db"),
        log_dir=str(tmp_path / "logs"),
        export_dir=str(tmp_path / "exports"),
    )
    cfg.to_yaml(cfg_path)
    monkeypatch.setenv("DATAHARVEST_CONFIG", str(cfg_path))

    app_file = Path(__file__).resolve().parents[1] / "dataharvest" / "dashboard" / "app.py"
    at = AppTest.from_file(str(app_file), default_timeout=20)
    at.run()
    assert not at.exception
    titles = [t.value for t in at.title]
    assert any("DataHarvest Pro" in t for t in titles)
    metric_labels = [m.label for m in at.metric]
    assert "Throughput (Pages/sec)" in metric_labels
    assert "Estimated Completion (ETA)" in metric_labels
    assert "Extraction Success Rate" in metric_labels
    assert "Measured Record Accuracy" in metric_labels
