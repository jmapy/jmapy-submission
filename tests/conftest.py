# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

import pytest

from tests.fakes import FakeSubmissionServer


@pytest.fixture
def server() -> FakeSubmissionServer:
    """Give each test a fresh fake server: the usual mailboxes, Alice's identity."""
    return FakeSubmissionServer()
