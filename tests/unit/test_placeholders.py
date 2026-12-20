from __future__ import annotations

import pytest

from evals.run_evals import main as evals_main
from ingestion.pipeline import main as pipeline_main


def test_pipeline_placeholder_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert pipeline_main(["--offline"]) == 0
    assert "not implemented yet" in capsys.readouterr().out


def test_evals_never_report_unrun_suites_as_passed(capsys: pytest.CaptureFixture[str]) -> None:
    assert evals_main(["all", "--offline", "--fail-on-gate"]) == 0
    out = capsys.readouterr().out
    assert "pass" not in out
    assert "not run" in out
