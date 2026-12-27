from __future__ import annotations

import pytest

from evals import run_evals


@pytest.mark.parametrize("status", ["not run: database unavailable", "fail"])
def test_required_eval_suite_fails_when_not_passed(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    monkeypatch.setattr(
        run_evals,
        "run_suite",
        lambda *_args, **_kwargs: (status, {}, []),
    )

    assert run_evals.main(["retrieval", "--require-run"]) == 1


def test_optional_skipped_suite_remains_non_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        run_evals,
        "run_suite",
        lambda *_args, **_kwargs: ("not run: suite not implemented yet", {}, []),
    )

    assert run_evals.main(["normalisation"]) == 0
