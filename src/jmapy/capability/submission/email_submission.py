# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Self, override

from jmapy.capability.mail import Email
from jmapy.models import ID
from jmapy.orm import QueryChangableData, SettableData
from jmapy.orm.base import (
    DEFAULT,
    DEFAULT_ACCOUNT,
    DataType,
    DictReference,
    ListReference,
    MethodCall,
    MethodChain,
    NullDictReference,
    NullReference,
    Reference,
    bind_arg,
    utc_date,
)
from jmapy.orm.changes import ChangableData
from jmapy.orm.filtering import Comparator, FilterCondition, FilterOperator
from jmapy.orm.get import GettableData
from jmapy.orm.query import QueryableData, QueryResponse
from jmapy.orm.query_changes import QueryChangesResponse
from jmapy.orm.set import Patch, SetResponse, resolve_update


class Address(DataType):
    """
    An SMTP address of an `Envelope`, with its parameters (RFC 8621, section 7).

    The parameters are the MAIL FROM or RCPT TO parameters of RFC 5321, by name,
    such as ``{"HOLDFOR": "3600"}``; one that takes no value is None.
    """

    email: Reference[Self, str] = Reference(str)
    # A parameter that takes no value is null (RFC 8621, section 7)
    parameters: NullDictReference[Self, str, str | None] = NullDictReference(
        str, str | None
    )


class Envelope(DataType):
    """
    The SMTP envelope to send an email with (RFC 8621, section 7).

    Without one, the server makes it from the email's headers: the sender from
    Sender or From, the recipients from To, Cc and Bcc.
    """

    mail_from: Reference[Self, Address] = Reference(Address)
    rcpt_to: ListReference[Self, Address] = ListReference(Address)


class UndoStatus(StrEnum):
    """
    Whether a submission can still be canceled (RFC 8621, section 7).

    A server that can't unsend sets every submission `FINAL`. One that can starts
    it `PENDING`; setting `PENDING` to `CANCELED` cancels it, and the message goes
    to no recipient.
    """

    PENDING = "pending"
    FINAL = "final"
    CANCELED = "canceled"


class Delivered(StrEnum):
    """
    Whether a message reached a recipient's mail store (RFC 8621, section 7).

    `QUEUED` while it waits in a local queue; `YES` or `NO` once that is final;
    `UNKNOWN` when it went somewhere that doesn't say.
    """

    QUEUED = "queued"
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class Displayed(StrEnum):
    """
    Whether the recipient's system says it showed the message (RFC 8621, 7).

    `YES` once a read receipt (an MDN) says so; until then, `UNKNOWN`.
    """

    UNKNOWN = "unknown"
    YES = "yes"


class DeliveryStatus(DataType):
    """
    How sending to one recipient went (RFC 8621, section 7).

    `smtp_reply` is the SMTP reply the server last had for it, such as
    ``"250 2.0.0 Queued"``.
    """

    smtp_reply: Reference[Self, str] = Reference(str)
    delivered: Reference[Self, Delivered] = Reference(Delivered)
    displayed: Reference[Self, Displayed] = Reference(Displayed)


def _sort_by_rfc_names(
    sort: Iterable[Comparator | Reference[Any, Any]] | None,
) -> list[Comparator] | None:
    """
    Name each sort property as RFC 8621 does (section 7.3).

    Its sort properties name the send time "sentAt", not "sendAt" as the property
    is named. Servers sort by "sentAt" only: Stalwart and Cyrus answer "sendAt"
    with unsupportedSort.
    """
    if sort is None:
        return None
    comparators = [
        item if isinstance(item, Comparator) else Comparator(item.attr_name)
        for item in sort
    ]
    return [
        replace(comparator, property="sentAt")
        if comparator.property == "sendAt"
        else comparator
        for comparator in comparators
    ]


class EmailSubmission(  # pyright: ignore[reportUnsafeMultipleInheritance]
    GettableData,
    ChangableData,
    QueryableData,
    QueryChangableData,
    SettableData,
    DataType,
):
    """
    The sending of an email, and how it went (RFC 8621, section 7).

    Creating one sends the email `email_id` as the `Identity` `identity_id`, to the
    recipients of `envelope`, or of its headers without one. The server sets the
    rest: `send_at` is when it went or will go, and `delivery_status` has each
    recipient's progress, by address, or is None from a server that doesn't track
    it. `dsn_blob_ids` and `mdn_blob_ids` are the delivery and read reports that
    came back, oldest first.
    """

    id: Reference[Self, ID] = Reference(ID, init=False)
    identity_id: Reference[Self, ID] = Reference(ID)
    email_id: Reference[Self, ID] = Reference(ID)
    thread_id: Reference[Self, ID] = Reference(ID, init=False)
    envelope: NullReference[Self, Envelope] = NullReference(Envelope, default=None)
    send_at: Reference[Self, datetime] = Reference(datetime, init=False)
    undo_status: Reference[Self, UndoStatus] = Reference(UndoStatus, default=None)
    # Null from a server that doesn't track delivery (RFC 8621, section 7)
    delivery_status: NullDictReference[Self, str, DeliveryStatus] = NullDictReference(
        str, DeliveryStatus, default=None
    )
    # The delivery and read reports received for it, oldest first (RFC 8621,
    # section 7)
    dsn_blob_ids: ListReference[Self, ID] = ListReference(ID, init=False)
    mdn_blob_ids: ListReference[Self, ID] = ListReference(ID, init=False)

    # Filter dates are UTCDates (RFC 8620, section 1.4), with any fraction of a
    # second kept: "before" and "after" compare to the instant given.
    @classmethod
    def before(cls, dt: datetime) -> FilterCondition:
        """Match submissions whose `send_at` is before `dt`, which has a timezone."""
        return FilterCondition("before", utc_date(dt))

    @classmethod
    def after(cls, dt: datetime) -> FilterCondition:
        """Match submissions whose `send_at` is `dt` or later, which has a timezone."""
        return FilterCondition("after", utc_date(dt))

    # The id filters each take a list (RFC 8621, section 7.3). A comparison
    # such as EmailSubmission.email_id == "E1" would send "emailId", which no
    # server knows. EmailSubmission.undo_status == UndoStatus.PENDING is the
    # RFC's undoStatus filter.
    @classmethod
    def identity_ids(cls, *identity_ids: ID) -> FilterCondition:
        """Match submissions sent as any of these identities."""
        return FilterCondition("identityIds", identity_ids)

    @classmethod
    def email_ids(cls, *email_ids: ID) -> FilterCondition:
        """Match submissions of any of these emails."""
        return FilterCondition("emailIds", email_ids)

    @classmethod
    def thread_ids(cls, *thread_ids: ID) -> FilterCondition:
        """Match submissions of an email in any of these threads."""
        return FilterCondition("threadIds", thread_ids)

    @override
    @classmethod
    def query(
        cls,
        filter: FilterOperator | FilterCondition | None = None,
        sort: Iterable[Comparator | QueryableData.QSortableReference] | None = None,
        position: int | None = None,
        anchor: ID | None = None,
        anchor_offset: int | None = None,
        limit: int | None = None,
        calculate_total: bool | None = None,
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
    ) -> MethodChain[QueryResponse]:
        """
        Find submissions (``EmailSubmission/query``, RFC 8621, section 7.3).

        Sort by `email_id`, `thread_id` or `send_at`. RFC 8621 names the sort by
        send time ``sentAt``, and servers know it only by that name, so
        ``EmailSubmission.send_at`` and ``Comparator("sendAt")`` are sent as it.
        """
        return super().query(
            filter=filter,
            sort=_sort_by_rfc_names(sort),
            position=position,
            anchor=anchor,
            anchor_offset=anchor_offset,
            limit=limit,
            calculate_total=calculate_total,
            account_id=account_id,
        )

    @override
    @classmethod
    def query_changes(
        cls,
        since_query_state: str,
        filter: FilterOperator | FilterCondition | None = None,
        # QueryChangableData.QCSortableReference, spelt out: named from here, its
        # Self would be QueryChangableData, not this class
        sort: Iterable[
            Comparator
            | Reference[Self, str]
            | Reference[Self, int]
            | Reference[Self, bool]
            | Reference[Self, datetime]
        ]
        | None = None,
        max_changes: int | None = None,
        up_to_id: ID | None = None,
        calculate_total: bool | None = None,
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
    ) -> MethodChain[QueryChangesResponse[Self]]:
        """
        Get how a query's results changed (``EmailSubmission/queryChanges``).

        Pass the filter and sort the query had; the sort is sent as `query` sends it.
        """
        return super().query_changes(
            since_query_state,
            filter=filter,
            sort=_sort_by_rfc_names(sort),
            max_changes=max_changes,
            up_to_id=up_to_id,
            calculate_total=calculate_total,
            account_id=account_id,
        )

    @override
    @classmethod
    def set(  # pyright: ignore[reportIncompatibleMethodOverride]
        cls,
        if_in_state: str | Reference[Any, str] | None = None,
        create: Mapping[ID, Self] | DictReference[Any, ID, Self] | None = None,
        update: Mapping[ID, Patch[Self]] | None = None,
        destroy: Iterable[ID] | ListReference[Any, ID] | None = None,
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
        on_success_update_email: Mapping[ID, Patch[Email]] | None = None,
        on_success_destroy_email: list[str]
        | ListReference[Any, str | ID]
        | None = None,
    ) -> MethodChain[SetResponse[Self]]:
        """
        Send emails, or cancel sending them (``EmailSubmission/set``, RFC 8621, 7.5).

        Creating a submission sends its email. Updates are patches, as for every
        type's ``set`` in jmapy, and the one RFC 8621 allows sets `undo_status` to
        ``"canceled"``, to cancel a send that is still pending.

        When a submission is created, updated or destroyed, its email can be
        patched, by ``on_success_update_email``, or destroyed, by
        ``on_success_destroy_email``: to move a sent draft to the Sent mailbox, say.
        Both name the submission by id, or one created here by its creation id
        with a ``#``, such as ``"#c"``. Patches name `Email` properties, such as
        ``Email.mailbox_ids[sent_id]``, or their paths, ``"mailboxIds/..."``. The
        server answers for the Email/set it makes as well, which
        ``response.implicit(SetResponse[Email])`` reads.
        """
        model_name = getattr(cls, "__data_type_name__", cls.__name__)
        method_name = f"{model_name}/set"

        resolved_updates = None if update is None else resolve_update(update)
        email_updates = (
            None
            if on_success_update_email is None
            else resolve_update(on_success_update_email)
        )

        return MethodChain(
            [
                MethodCall(
                    method_name,
                    {
                        **bind_arg("accountId", account_id),
                        **bind_arg("ifInState", if_in_state),
                        **bind_arg("create", create),
                        **bind_arg("update", resolved_updates),
                        **bind_arg("destroy", destroy),
                        **bind_arg("onSuccessUpdateEmail", email_updates),
                        **bind_arg("onSuccessDestroyEmail", on_success_destroy_email),
                    },
                    cls.__new_call_id__(),
                    SetResponse[cls],
                    None,
                )
            ]
        )
