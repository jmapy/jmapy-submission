# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from typing import Self

from jmapy.capability.mail.email import EmailAddress
from jmapy.models import ID
from jmapy.orm.base import DataType, NullListReference, Reference
from jmapy.orm.changes import ChangableData
from jmapy.orm.get import GettableData
from jmapy.orm.set import SettableData


class Identity(GettableData, ChangableData, SettableData, DataType):  # pyright: ignore[reportUnsafeMultipleInheritance]
    """
    An address the user may send as, and how (RFC 8621, section 6).

    An email sent as it has `email` and `name` in its From header, and should have
    `reply_to`, `bcc` and a signature as given. An `email` of the form
    ``*@example.com`` allows any address at that domain. The server refuses to
    create an identity for an address the user may not send from
    (``forbiddenFrom``), and to destroy one whose `may_delete` is False.
    """

    id: Reference[Self, ID] = Reference(ID, init=False)
    email: Reference[Self, str] = Reference(str)
    name: Reference[Self, str] = Reference(str, default="")
    reply_to: NullListReference[Self, EmailAddress] = NullListReference(
        EmailAddress, default=None
    )
    bcc: NullListReference[Self, EmailAddress] = NullListReference(
        EmailAddress, default=None
    )
    text_signature: Reference[Self, str] = Reference(str, default="")
    html_signature: Reference[Self, str] = Reference(str, default="")
    may_delete: Reference[Self, bool] = Reference(bool, init=False)
