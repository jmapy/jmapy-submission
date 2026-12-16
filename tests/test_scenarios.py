# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
Submission scenarios, run through jmapy against the fake server.

Each starts a session the way an application does, so the requests this
library builds go over HTTP and their answers come back through its models.
"""

import datetime as dt
from typing import cast

from jmapy.capability.mail import Email, Mailbox
from jmapy.capability.mail.email import EmailAddress, EmailBodyPart, EmailBodyValue
from jmapy.orm import SetResponse, and_
from jmapy.orm.filtering import Comparator
from jmapy.session import JMAPSession

from jmapy.capability.submission.email_submission import (
    Address,
    Delivered,
    EmailSubmission,
    Envelope,
    UndoStatus,
)
from jmapy.capability.submission.identity import Identity
from tests.fakes import EMAIL, NOW, FakeSubmissionServer, run

HOUR = dt.timedelta(hours=1)
CEST = dt.timezone(dt.timedelta(hours=2))


async def send(session: JMAPSession, server: FakeSubmissionServer, draft: str) -> str:
    """Send `draft` as Alice; return the submission's id."""
    submission = EmailSubmission(identity_id=server.identity_id, email_id=draft)
    response = await session.execute(EmailSubmission.set(create={"c": submission}))
    created = response.expect_first().created
    assert created is not None
    return created["c"].id


def test_send_a_draft_and_file_it_in_sent(server: FakeSubmissionServer) -> None:
    # What a mail app does: write a draft, send it, and move it from Drafts to
    # Sent once it has gone
    async def scenario(session: JMAPSession) -> None:
        mailbox_result = await session.execute(
            Mailbox.query(filter=Mailbox.name == "drafts").then(
                Mailbox.query(filter=Mailbox.name == "sent"),
            ),
        )
        drafts, sent = mailbox_result.expect_all()
        draft_id = drafts.ids[0]
        sent_id = sent.ids[0]

        default_id_resp = await session.execute(Identity.get(properties=[Identity.id]))
        identity_id = default_id_resp.expect_first().list[0].id

        response = await session.execute(
            Email.set(
                create={
                    "a": Email(
                        mailbox_ids={draft_id: True},
                        to=[EmailAddress(name="Bob", email="bob@example.com")],
                        subject="JMAP test",
                        body_values={
                            "b": EmailBodyValue(value="This is a test email!")
                        },
                        text_body=[EmailBodyPart(part_id="b", type="text/plain")],
                    ),
                },
            ).then(
                EmailSubmission.set(
                    create={
                        "c": EmailSubmission(identity_id=identity_id, email_id="#a")
                    },
                    on_success_update_email={
                        "#c": {
                            Email.mailbox_ids[draft_id]: None,
                            Email.mailbox_ids[sent_id]: True,
                        },
                    },
                ),
            ),
        )
        made, submitted = response.expect_all()
        assert made.created is not None
        email_id = made.created["a"].id
        assert submitted.created is not None
        submission = submitted.created["c"]
        assert submission.undo_status is UndoStatus.FINAL
        assert submission.send_at == NOW
        assert submission.delivery_status is not None
        status = submission.delivery_status["bob@example.com"]
        assert status.delivered is Delivered.QUEUED
        # The server moved the email, and answered for that too
        moved = response.implicit(SetResponse[Email])
        assert moved.updated == {email_id: None}
        assert server.emails[email_id]["mailboxIds"] == {sent_id: True}
        # The draft has no From, so the identity's address sent it
        assert server.outbox == [
            {
                "emailId": email_id,
                "envelope": {
                    "mailFrom": {"email": EMAIL, "parameters": None},
                    "rcptTo": [{"email": "bob@example.com", "parameters": None}],
                },
            },
        ]

    run(server, scenario)
    (identities,) = server.calls("Identity/get")
    assert identities["properties"] == ["id"]


def test_send_a_draft_and_destroy_it(server: FakeSubmissionServer) -> None:
    draft = server.add_draft()

    async def scenario(session: JMAPSession) -> None:
        submission = EmailSubmission(identity_id=server.identity_id, email_id=draft)
        response = await session.execute(
            EmailSubmission.set(
                create={"c": submission},
                on_success_destroy_email=["#c"],
            ),
        )
        assert response.expect_first().created is not None
        assert response.implicit(SetResponse[Email]).destroyed == [draft]

    run(server, scenario)
    assert draft not in server.emails
    assert [sent["emailId"] for sent in server.outbox] == [draft]


def test_follow_a_send_through_the_changes(server: FakeSubmissionServer) -> None:
    draft = server.add_draft(to=["bob@example.com", "carol@example.com"])

    async def scenario(session: JMAPSession) -> None:
        before = await session.execute(EmailSubmission.get(ids=[]))
        state = before.expect_first().state
        submission_id = await send(session, server, draft)
        response = await session.execute(
            EmailSubmission.changes(state).then(
                lambda changes: EmailSubmission.get(ids=changes.created),
            ),
        )
        changes, got = response.expect_all()
        assert changes.created == [submission_id]
        (submission,) = got.list
        assert submission.identity_id == server.identity_id
        # The id of the email, not the creation id it may have been given by
        assert submission.email_id == draft
        # The server sets the thread from the email's
        assert submission.thread_id == server.emails[draft]["threadId"]
        assert submission.send_at == NOW
        assert submission.undo_status is UndoStatus.FINAL
        # No delivery or read report has come back yet
        assert (submission.dsn_blob_ids, submission.mdn_blob_ids) == ([], [])
        assert submission.delivery_status is not None
        assert sorted(submission.delivery_status) == [
            "bob@example.com",
            "carol@example.com",
        ]
        # The envelope the server made from the email, as none was given
        assert submission.envelope is not None
        assert [a.email for a in submission.envelope.rcpt_to] == [
            "bob@example.com",
            "carol@example.com",
        ]

    run(server, scenario)


def test_find_the_sends_of_an_hour(server: FakeSubmissionServer) -> None:
    drafts = [server.add_draft(subject) for subject in ("One", "Two", "Three")]

    async def scenario(session: JMAPSession) -> None:
        for hour, draft in enumerate(drafts):
            server.now = NOW + hour * HOUR
            _ = await send(session, server, draft)
        # 12:00 and 13:30 in Central European Summer Time
        start = dt.datetime(2026, 10, 7, 12, tzinfo=CEST)
        window = and_(
            EmailSubmission.after(start),
            EmailSubmission.before(start + 1.5 * HOUR),
        )
        latest_first = [Comparator("sentAt", is_ascending=False)]
        response = await session.execute(
            EmailSubmission.query(filter=window)
            .then(lambda found: EmailSubmission.get(ids=found.ids))
            .then(EmailSubmission.query(sort=latest_first))
            .then(lambda found: EmailSubmission.get(ids=found.ids))
            .then(
                EmailSubmission.query(filter=EmailSubmission.undo_status == "pending")
            ),
        )
        _, in_window, _, every, pending = response.expect_all()
        assert [s.email_id for s in in_window.list] == [drafts[1]]
        assert [s.email_id for s in every.list] == drafts[::-1]
        assert pending.ids == []

    run(server, scenario)
    window, *_ = server.calls("EmailSubmission/query")
    # As UTCDates, which the server would refuse a date in any other form as
    assert window["filter"] == {
        "operator": "AND",
        "conditions": [
            {"after": "2026-10-07T10:00:00Z"},
            {"before": "2026-10-07T11:30:00Z"},
        ],
    }


def test_find_the_sends_of_an_email_a_thread_and_an_identity(
    server: FakeSubmissionServer,
) -> None:
    drafts = [server.add_draft(subject) for subject in ("One", "Two", "Three")]

    async def scenario(session: JMAPSession) -> None:
        sent: list[str] = []
        for hour, draft in enumerate(drafts):
            server.now = NOW + hour * HOUR
            sent.append(await send(session, server, draft))
        thread = cast("str", server.emails[drafts[1]]["threadId"])
        # The server sorts by "sentAt" only, which this becomes
        by_send_time = [EmailSubmission.send_at]
        response = await session.execute(
            EmailSubmission.query(
                filter=EmailSubmission.email_ids(drafts[2], drafts[0]),
                sort=by_send_time,
            )
            .then(EmailSubmission.query(filter=EmailSubmission.thread_ids(thread)))
            .then(
                EmailSubmission.query(
                    filter=EmailSubmission.identity_ids(server.identity_id),
                    sort=by_send_time,
                ),
            ),
        )
        by_email, by_thread, by_identity = response.expect_all()
        assert by_email.ids == [sent[0], sent[2]]
        assert by_thread.ids == [sent[1]]
        assert by_identity.ids == sent

    run(server, scenario)


def test_a_message_already_sent_cannot_be_canceled(
    server: FakeSubmissionServer,
) -> None:
    draft = server.add_draft()

    async def scenario(session: JMAPSession) -> None:
        submission_id = await send(session, server, draft)
        response = await session.execute(
            EmailSubmission.set(
                update={submission_id: {EmailSubmission.undo_status: "canceled"}},
            ),
        )
        answer = response.expect_first()
        assert answer.updated is None
        assert answer.not_updated is not None
        assert answer.not_updated[submission_id].type == "cannotUnsend"

    run(server, scenario)


def test_a_draft_without_recipients_is_not_sent(server: FakeSubmissionServer) -> None:
    draft = server.add_draft(to=[])

    async def scenario(session: JMAPSession) -> None:
        submission = EmailSubmission(identity_id=server.identity_id, email_id=draft)
        response = await session.execute(EmailSubmission.set(create={"c": submission}))
        answer = response.expect_first()
        assert answer.created is None
        assert answer.not_created is not None
        assert answer.not_created["c"].type == "noRecipients"

    run(server, scenario)
    assert server.outbox == []


def test_find_a_held_send(server: FakeSubmissionServer) -> None:
    _ = server.add_draft("Sent already")
    held = server.hold(server.add_draft("Later"), seconds=3600)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            EmailSubmission.query(filter=EmailSubmission.undo_status == "pending").then(
                lambda found: EmailSubmission.get(ids=found.ids),
            ),
        )
        _, got = response.expect_all()
        (submission,) = got.list
        assert submission.id == held
        assert submission.undo_status is UndoStatus.PENDING
        assert submission.send_at == NOW + HOUR

    run(server, scenario)
    assert server.outbox == []


def test_hold_a_send_for_an_hour(server: FakeSubmissionServer) -> None:
    draft = server.add_draft()

    async def scenario(session: JMAPSession) -> None:
        # FUTURERELEASE's HOLDFOR (RFC 4865), which the server's
        # submissionExtensions name
        envelope = Envelope(
            mail_from=Address(email=EMAIL, parameters={"HOLDFOR": "3600"}),
            rcpt_to=[Address(email="bob@example.com", parameters={})],
        )
        held = EmailSubmission(
            identity_id=server.identity_id,
            email_id=draft,
            envelope=envelope,
        )
        response = await session.execute(EmailSubmission.set(create={"later": held}))
        created = response.expect_first().created
        assert created is not None
        got = await session.execute(EmailSubmission.get(ids=[created["later"].id]))
        (submission,) = got.expect_first().list
        assert submission.undo_status is UndoStatus.PENDING
        assert submission.send_at == NOW + HOUR
        assert submission.envelope is not None
        assert submission.envelope.mail_from.email == EMAIL

    run(server, scenario)
    assert server.outbox == []


def test_cancel_a_held_send(server: FakeSubmissionServer) -> None:
    held = server.hold(server.add_draft(), seconds=3600)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            EmailSubmission.set(
                update={held: {EmailSubmission.undo_status: UndoStatus.CANCELED}},
            ).then(EmailSubmission.get(ids=[held])),
        )
        answer, got = response.expect_all()
        assert answer.updated == {held: None}
        assert got.list[0].undo_status is UndoStatus.CANCELED

    run(server, scenario)


def test_send_through_a_server_that_does_not_track_delivery(
    server: FakeSubmissionServer,
) -> None:
    server.tracks_delivery = False
    draft = server.add_draft()

    async def scenario(session: JMAPSession) -> None:
        submission_id = await send(session, server, draft)
        got = await session.execute(EmailSubmission.get(ids=[submission_id]))
        (submission,) = got.expect_first().list
        assert submission.undo_status is UndoStatus.FINAL
        assert submission.delivery_status is None

    run(server, scenario)


def test_add_change_and_remove_an_identity(server: FakeSubmissionServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        before = await session.execute(Identity.get(ids=[]))
        state = before.expect_first().state
        made = await session.execute(
            Identity.set(
                create={"sales": Identity(email="sales@example.com", name="Sales")},
            ),
        )
        created = made.expect_first().created
        assert created is not None
        sales = created["sales"].id
        assert created["sales"].may_delete

        changed = await session.execute(
            Identity.set(
                update={sales: {Identity.text_signature: "-- \nThe sales team"}},
            ).then(Identity.get(ids=[sales])),
        )
        answer, got = changed.expect_all()
        assert answer.updated == {sales: None}
        (identity,) = got.list
        assert (identity.email, identity.name, identity.text_signature) == (
            "sales@example.com",
            "Sales",
            "-- \nThe sales team",
        )

        removed = await session.execute(
            Identity.set(destroy=[sales, server.identity_id]).then(
                Identity.changes(state),
            ),
        )
        answer, changes = removed.expect_all()
        assert answer.destroyed == [sales]
        # The account's own address stays
        assert answer.not_destroyed is not None
        assert answer.not_destroyed[server.identity_id].type == "forbidden"
        # Made and gone since: nothing to hear of
        assert (changes.created, changes.updated, changes.destroyed) == ([], [], [])

    run(server, scenario)
    assert list(server.identities) == [server.identity_id]


def test_an_identity_for_another_domain_is_refused(
    server: FakeSubmissionServer,
) -> None:
    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            Identity.set(create={"other": Identity(email="mallory@example.net")}),
        )
        answer = response.expect_first()
        assert answer.not_created is not None
        assert answer.not_created["other"].type == "forbiddenFrom"

    run(server, scenario)


def test_an_identity_with_a_reply_to_address(server: FakeSubmissionServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        reply_to = [EmailAddress(name="Sales", email="sales@example.com")]
        made = await session.execute(
            Identity.set(
                create={
                    "sales": Identity(email="sales@example.com", reply_to=reply_to)
                },
            ),
        )
        created = made.expect_first().created
        assert created is not None
        got = await session.execute(Identity.get(ids=[created["sales"].id]))
        (identity,) = got.expect_first().list
        assert identity.reply_to is not None
        assert [a.email for a in identity.reply_to] == ["sales@example.com"]

    run(server, scenario)
