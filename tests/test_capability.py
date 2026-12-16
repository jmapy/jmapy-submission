# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from jmapy.session import JMAPSession

from jmapy.capability.submission import SubmissionCapability
from jmapy.capability.submission.email_submission import EmailSubmission
from jmapy.capability.submission.identity import Identity
from tests.fakes import (
    ACCOUNT,
    MAX_DELAYED_SEND,
    SUBMISSION_URN,
    FakeSubmissionServer,
    run,
)


def test_the_capability() -> None:
    assert SubmissionCapability.URN == "urn:ietf:params:jmap:submission"
    assert tuple(SubmissionCapability.DATA_TYPES) == (Identity, EmailSubmission)


def test_the_session_runs_the_capability(server: FakeSubmissionServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        submission = session.capabilities[SUBMISSION_URN]
        assert isinstance(submission, SubmissionCapability)
        assert submission.session is session
        # The session's value of the capability is an empty object
        assert submission.settings.model_dump() == {}

    run(server, scenario)


def test_the_account_has_the_submission_limits(server: FakeSubmissionServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        submission = session.capabilities[SUBMISSION_URN]
        assert isinstance(submission, SubmissionCapability)
        settings = submission.account_settings(ACCOUNT)
        assert settings.max_delayed_send == MAX_DELAYED_SEND
        assert "FUTURERELEASE" in settings.submission_extensions

    run(server, scenario)
