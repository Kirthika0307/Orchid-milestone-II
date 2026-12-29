from __future__ import annotations

import pytest

from app.core import ops


@pytest.fixture(autouse=True)
def _fresh_rate_limit_windows() -> None:
    """Start every test with empty per-minute rate-limit counters.

    All TestClient requests come from the same address ("testclient"), and the
    process-local windows outlive each module's app, so without this the whole
    integration run shares one 30-searches-a-minute budget and later tests get 429.
    """
    with ops._local_lock:
        ops._local_windows.clear()
