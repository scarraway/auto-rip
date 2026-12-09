"""Pytest configuration and per-test hang-protection timeout."""
from __future__ import annotations

import faulthandler
import os
from collections.abc import Iterator

import pytest

_DEFAULT_TIMEOUT_SEC = float(os.environ.get("RIPUTILS_PYTEST_TIMEOUT", "30"))


@pytest.fixture(autouse=True)
def _per_test_timeout() -> Iterator[None]:
    """Abort the test process with a full thread traceback if any single test hangs."""
    if _DEFAULT_TIMEOUT_SEC > 0:
        faulthandler.dump_traceback_later(_DEFAULT_TIMEOUT_SEC, exit=True)
    try:
        yield
    finally:
        if _DEFAULT_TIMEOUT_SEC > 0:
            faulthandler.cancel_dump_traceback_later()
