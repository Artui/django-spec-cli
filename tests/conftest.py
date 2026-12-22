from __future__ import annotations

import pytest


@pytest.fixture
def keep_the_test_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the test transaction's connection, which ``run_from_argv`` closes when it ends."""
    monkeypatch.setattr("django.db.connections.close_all", lambda: None)
