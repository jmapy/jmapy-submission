# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""The calls EmailSubmission builds, and the answers its models read."""

import datetime as dt

import pytest
from jmapy.capability.mail import Email
from jmapy.capability.mail.email import Keywords
from jmapy.orm import GetResponse, and_
from jmapy.orm.base import DEFAULT
from jmapy.orm.filtering import Comparator
from jmapy.orm.query import QueryResponse
from jmapy.orm.query_changes import QueryChangesResponse
from jmapy.orm.set import SetResponse
from pydantic import TypeAdapter

from jmapy.capability.submission.email_submission import (
    Address,
    Delivered,
    Displayed,
    EmailSubmission,
    Envelope,
    UndoStatus,
)

CEST = dt.timezone(dt.timedelta(hours=2))

SUBMISSION: dict[str, object] = {
    "id": "S1",
    "identityId": "I1",
    "emailId": "E1",
    "threadId": "T1",
    "envelope": None,
    "sendAt": "2026-10-07T09:30:00Z",
    "undoStatus": "final",
    "deliveryStatus": {
        "bob@example.com": {
            "smtpReply": "250 2.0.0 Queued",
            "delivered": "queued",
            "displayed": "unknown",
        },
    },
    "dsnBlobIds": [],
    "mdnBlobIds": [],
}
"""An EmailSubmission as RFC 8621 (section 7) has a server send it."""


def parse(**changes: object) -> EmailSubmission:
    """Read SUBMISSION, with `changes`, as the library does an answer's."""
    answer = TypeAdapter(GetResponse[EmailSubmission]).validate_python(
        {
            "accountId": "a1",
            "state": "1",
            "notFound": [],
            "list": [SUBMISSION | changes],
        },
    )
    (submission,) = answer.list
    return submission


def test_set_sends_every_argument() -> None:
    (call,) = EmailSubmission.set(
        if_in_state="4",
        create={"send": EmailSubmission(identity_id="I1", email_id="#draft")},
        update={"S1": {EmailSubmission.undo_status: "canceled"}},
        destroy=["S2"],
        account_id="a1",
        on_success_update_email={"#send": {"keywords/$draft": None}},
        on_success_destroy_email=["S2"],
    ).calls
    assert call.method_name == "EmailSubmission/set"
    assert call.resp_cls is SetResponse[EmailSubmission]
    assert call.args == {
        "accountId": "a1",
        "ifInState": "4",
        "create": {"send": {"identityId": "I1", "emailId": "#draft"}},
        # The patch names the property as the server does
        "update": {"S1": {"undoStatus": "canceled"}},
        "destroy": ["S2"],
        "onSuccessUpdateEmail": {"#send": {"keywords/$draft": None}},
        "onSuccessDestroyEmail": ["S2"],
    }


def test_set_patches_by_property_or_by_path() -> None:
    # As every type's /set in jmapy: a string is the path the patch sends
    (call,) = EmailSubmission.set(
        update={
            "S1": {EmailSubmission.undo_status: UndoStatus.CANCELED},
            "S2": {"undoStatus": "canceled"},
        },
    ).calls
    assert call.args["update"] == {
        "S1": {"undoStatus": "canceled"},
        "S2": {"undoStatus": "canceled"},
    }


def test_the_email_patches_name_email_properties_or_paths() -> None:
    (call,) = EmailSubmission.set(
        on_success_update_email={
            "#c": {
                Email.mailbox_ids["M1"]: None,
                Email.keywords[Keywords.DRAFT]: None,
                "mailboxIds/M2": True,
            },
        },
    ).calls
    assert call.args["onSuccessUpdateEmail"] == {
        "#c": {"mailboxIds/M1": None, "keywords/$draft": None, "mailboxIds/M2": True},
    }


def test_an_envelope_goes_by_the_names_of_rfc_8621() -> None:
    envelope = Envelope(
        mail_from=Address(
            email="alice@example.com",
            parameters={"HOLDFOR": "60", "SMTPUTF8": None},
        ),
        rcpt_to=[Address(email="bob@example.com", parameters={})],
    )
    submission = EmailSubmission(identity_id="I1", email_id="E1", envelope=envelope)
    (call,) = EmailSubmission.set(create={"later": submission}).calls
    assert call.args["create"] == {
        "later": {
            "identityId": "I1",
            "emailId": "E1",
            "envelope": {
                "mailFrom": {
                    "email": "alice@example.com",
                    "parameters": {"HOLDFOR": "60", "SMTPUTF8": None},
                },
                "rcptTo": [{"email": "bob@example.com", "parameters": {}}],
            },
        },
    }


def test_set_sends_only_what_is_given() -> None:
    assert EmailSubmission.set(destroy=["S1"]).calls[0].args == {
        "accountId": DEFAULT,
        "destroy": ["S1"],
    }


def test_set_takes_ids_from_an_earlier_result() -> None:
    chain = EmailSubmission.query(filter=EmailSubmission.undo_status == "final").then(
        lambda found: EmailSubmission.set(on_success_destroy_email=found.ids),
    )
    query, destroy = chain.calls
    assert destroy.args["#onSuccessDestroyEmail"] == {
        "resultOf": query.call_id,
        "name": "EmailSubmission/query",
        "path": "/ids",
    }


def test_filter_dates_are_sent_as_utc_dates() -> None:
    # Filters travel as JSON, which has no dates; RFC 8620 (1.4) writes them so
    noon = dt.datetime(2026, 10, 7, 12, tzinfo=CEST)
    assert EmailSubmission.before(noon).to_dict() == {"before": "2026-10-07T10:00:00Z"}
    assert EmailSubmission.after(noon).to_dict() == {"after": "2026-10-07T10:00:00Z"}


def test_filter_dates_keep_a_fraction_of_a_second() -> None:
    # "before" compares to the instant given: cut to the second, it would miss
    # what was sent in the half second before it
    moment = dt.datetime(2026, 10, 7, 12, 0, 0, 500000, tzinfo=CEST)
    assert EmailSubmission.before(moment).to_dict() == {
        "before": "2026-10-07T10:00:00.500000Z",
    }


def test_filter_dates_must_have_a_time_zone() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _ = EmailSubmission.after(dt.datetime(2026, 10, 7, 12))  # noqa: DTZ001


def test_query_by_date_and_status_sorted_by_send_time() -> None:
    since = dt.datetime(2026, 10, 1, tzinfo=dt.UTC)
    (call,) = EmailSubmission.query(
        filter=and_(
            EmailSubmission.after(since),
            EmailSubmission.undo_status == UndoStatus.FINAL,
        ),
        sort=[EmailSubmission.send_at],
        limit=10,
    ).calls
    assert call.method_name == "EmailSubmission/query"
    assert call.args == {
        "accountId": DEFAULT,
        "filter": {
            "operator": "AND",
            "conditions": [
                {"after": "2026-10-01T00:00:00Z"},
                {"undoStatus": "final"},
            ],
        },
        # The name RFC 8621 (7.3) gives the sort by send time, not sendAt
        "sort": [{"property": "sentAt"}],
        "limit": 10,
    }


def test_query_sends_every_argument() -> None:
    (call,) = EmailSubmission.query(
        filter=EmailSubmission.undo_status == UndoStatus.PENDING,
        sort=[EmailSubmission.email_id],
        position=2,
        anchor="S1",
        anchor_offset=-1,
        limit=5,
        calculate_total=True,
        account_id="a1",
    ).calls
    assert call.resp_cls is QueryResponse
    assert call.args == {
        "accountId": "a1",
        "filter": {"undoStatus": "pending"},
        "sort": [{"property": "emailId"}],
        "position": 2,
        "anchor": "S1",
        "anchorOffset": -1,
        "limit": 5,
        "calculateTotal": True,
    }


def test_sort_by_the_properties_rfc_8621_names() -> None:
    (call,) = EmailSubmission.query(
        sort=[
            EmailSubmission.email_id,
            EmailSubmission.thread_id,
            # Written as the property is named, still sent as the RFC sorts
            Comparator("sendAt", is_ascending=False),
            Comparator("sentAt"),
        ],
    ).calls
    assert call.args["sort"] == [
        {"property": "emailId"},
        {"property": "threadId"},
        {"property": "sentAt", "isAscending": False},
        {"property": "sentAt"},
    ]


def test_query_changes_sorts_by_the_same_names() -> None:
    (call,) = EmailSubmission.query_changes(
        "q1",
        filter=EmailSubmission.email_ids("E1"),
        sort=[EmailSubmission.send_at],
        max_changes=5,
        up_to_id="S9",
        calculate_total=True,
        account_id="a1",
    ).calls
    assert call.method_name == "EmailSubmission/queryChanges"
    assert call.resp_cls is QueryChangesResponse[EmailSubmission]
    assert call.args == {
        "accountId": "a1",
        "sinceQueryState": "q1",
        "filter": {"emailIds": ["E1"]},
        "sort": [{"property": "sentAt"}],
        "maxChanges": 5,
        "upToId": "S9",
        "calculateTotal": True,
    }


def test_query_without_a_sort_sends_none() -> None:
    (call,) = EmailSubmission.query().calls
    assert call.args == {"accountId": DEFAULT}


def test_the_id_filters_take_lists() -> None:
    # RFC 8621 (7.3) has no single-id filter: "emailId" would be unknown
    (call,) = EmailSubmission.query(
        filter=and_(
            EmailSubmission.identity_ids("I1"),
            EmailSubmission.email_ids("E1", "E2"),
            EmailSubmission.thread_ids("T1"),
        ),
    ).calls
    assert call.args["filter"] == {
        "operator": "AND",
        "conditions": [
            {"identityIds": ["I1"]},
            {"emailIds": ["E1", "E2"]},
            {"threadIds": ["T1"]},
        ],
    }


def test_read_a_submission() -> None:
    submission = parse()
    assert (submission.id, submission.identity_id, submission.email_id) == (
        "S1",
        "I1",
        "E1",
    )
    assert submission.thread_id == "T1"
    assert submission.envelope is None
    assert submission.send_at == dt.datetime(2026, 10, 7, 9, 30, tzinfo=dt.UTC)
    assert submission.undo_status is UndoStatus.FINAL
    assert submission.delivery_status is not None
    status = submission.delivery_status["bob@example.com"]
    assert status.smtp_reply == "250 2.0.0 Queued"
    assert status.delivered is Delivered.QUEUED
    assert status.displayed is Displayed.UNKNOWN
    assert (submission.dsn_blob_ids, submission.mdn_blob_ids) == ([], [])


def test_read_the_reports_a_submission_has_received() -> None:
    # The DSNs and MDNs are the submission's, not a recipient's (RFC 8621, 7)
    submission = parse(dsnBlobIds=["B1", "B2"], mdnBlobIds=["B3"])
    assert submission.dsn_blob_ids == ["B1", "B2"]
    assert submission.mdn_blob_ids == ["B3"]


def test_read_a_pending_submission() -> None:
    assert parse(undoStatus="pending").undo_status is UndoStatus.PENDING


def test_read_a_canceled_submission() -> None:
    assert parse(undoStatus="canceled").undo_status is UndoStatus.CANCELED


def test_read_a_submission_from_a_server_that_does_not_track_delivery() -> None:
    assert parse(deliveryStatus=None).delivery_status is None


def test_read_a_delivered_message() -> None:
    delivered = {"smtpReply": "250 OK", "delivered": "yes", "displayed": "yes"}
    status = parse(deliveryStatus={"bob@example.com": delivered}).delivery_status
    assert status is not None
    assert status["bob@example.com"].delivered is Delivered.YES


def test_read_an_address_with_a_parameter_without_a_value() -> None:
    address = TypeAdapter(Address).validate_python(
        {"email": "alice@example.com", "parameters": {"SMTPUTF8": None, "SIZE": "800"}},
    )
    assert address.parameters == {"SMTPUTF8": None, "SIZE": "800"}
