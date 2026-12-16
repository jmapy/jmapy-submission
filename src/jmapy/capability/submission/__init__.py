# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import ClassVar

from jmapy.capability.base import CapabilityType
from jmapy.orm.base import DataType
from jmapy.session import JMAPSession
from pydantic import BaseModel
from pydantic.alias_generators import to_camel

from jmapy.capability.submission.email_submission import EmailSubmission
from jmapy.capability.submission.identity import Identity

__all__ = (
    "EmailSubmission",
    "Identity",
    "SubmissionAccountSettings",
    "SubmissionCapability",
)


class SubmissionSessionSettings(BaseModel):
    """The capability in the session's capabilities: an empty object."""


class SubmissionAccountSettings(BaseModel):
    """
    The capability in an account's accountCapabilities (RFC 8621, section 1.3.2).

    `max_delayed_send` is how far ahead, in seconds, a send can be held, or 0 if
    the server can't hold one. `submission_extensions` has the SMTP extensions a
    submission's envelope may use, by EHLO keyword, with their arguments.
    """

    max_delayed_send: int
    submission_extensions: dict[str, list[str]]

    model_config = {"alias_generator": to_camel}  # pyright: ignore[reportUnannotatedClassAttribute]


class SubmissionCapability[S: JMAPSession](
    CapabilityType[S, SubmissionSessionSettings, SubmissionAccountSettings]
):
    """
    The JMAP Submission capability (``urn:ietf:params:jmap:submission``, RFC 8621).

    Start a session with it, and with jmapy-mail's ``MailCapability``, to use
    `Identity` and `EmailSubmission`.
    ``session.capability(SubmissionCapability).account_settings(account_id)`` gives
    an account's limits, as `SubmissionAccountSettings`.
    """

    URN: ClassVar[str] = "urn:ietf:params:jmap:submission"
    SessionInformation: ClassVar[type[BaseModel]] = SubmissionSessionSettings
    AccountInformation: ClassVar[type[BaseModel]] = SubmissionAccountSettings
    DATA_TYPES: Sequence[type[DataType]] = (Identity, EmailSubmission)

    def __init__(self, session: S) -> None:  # pyright: ignore[reportMissingSuperCall]
        self.session: S = session

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None]:
        yield
