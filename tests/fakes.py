# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
A fake JMAP server with mail submission, for the scenario tests.

`FakeSubmissionServer` keeps one account's mailboxes, emails, identities and
email submissions in memory. `serve` runs it on 127.0.0.1, so jmapy's own
session and request code sends it the requests this library builds, as it would
to a real server. It answers what the scenarios use (RFC 8620 and RFC 8621):
Mailbox/query; Email/set; Identity/get, /set and /changes; EmailSubmission/get,
/set, /query and /changes, with the Email/set that an EmailSubmission/set's
onSuccessUpdateEmail or onSuccessDestroyEmail asks for; creation id references
("#a") and result references between calls. Like a real server it wants basic
auth on every endpoint, refuses a method whose capability the request doesn't
name in `using`, and refuses properties, filters and sorts it doesn't know, so a
misspelt property name fails a test. Nothing it sends leaves the process:
`outbox` records the envelope of each message that went out.
"""

import asyncio
import datetime as dt
import itertools
import re
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, cast

from aiohttp import encode_basic_auth, web
from aiohttp.test_utils import TestServer
from jmapy.auth import BasicLogin
from jmapy.capability.mail import MailCapability
from jmapy.session import JMAPSession, start_session

from jmapy.capability.submission import SubmissionCapability

type JSON = dict[str, Any]
type SortKey = str | dt.datetime

ACCOUNT = "a1"
EMAIL = "alice@example.com"
PASSWORD = "hunter2"  # noqa: S105
CORE_URN = "urn:ietf:params:jmap:core"
MAIL_URN = MailCapability.URN
SUBMISSION_URN = SubmissionCapability.URN

NOW = dt.datetime(2026, 10, 7, 9, 30, tzinfo=dt.UTC)
"""The server's clock, until a test moves it."""

CORE_SETTINGS: JSON = {
    "maxSizeUpload": 50_000_000,
    "maxConcurrentUpload": 4,
    "maxSizeRequest": 10_000_000,
    "maxConcurrentRequests": 4,
    "maxCallsInRequest": 16,
    "maxObjectsInGet": 500,
    "maxObjectsInSet": 500,
    "collationAlgorithms": ["i;ascii-casemap"],
}

MAIL_ACCOUNT_SETTINGS: JSON = {
    "maxMailboxesPerEmail": None,
    "maxMailboxDepth": 10,
    "maxSizeMailboxName": 255,
    "maxSizeAttachmentsPerEmail": 50_000_000,
    "emailQuerySortOptions": ["receivedAt", "size", "subject"],
    "mayCreateTopLevelMailbox": True,
}

MAX_DELAYED_SEND = 30 * 24 * 60 * 60
"""How far ahead a send can be held: 30 days, in seconds."""

SUBMISSION_ACCOUNT_SETTINGS: JSON = {
    "maxDelayedSend": MAX_DELAYED_SEND,
    "submissionExtensions": {
        "FUTURERELEASE": [str(MAX_DELAYED_SEND)],
        "SIZE": ["50000000"],
    },
}
"""The submission capability's settings: the account's (RFC 8621, 1.3.2)."""

TYPES = ("Mailbox", "Email", "Identity", "EmailSubmission")

EMAIL_SETTABLE = frozenset(
    {
        "mailboxIds",
        "keywords",
        "receivedAt",
        "messageId",
        "inReplyTo",
        "references",
        "sender",
        "from",
        "to",
        "cc",
        "bcc",
        "replyTo",
        "subject",
        "sentAt",
        "bodyStructure",
        "bodyValues",
        "textBody",
        "htmlBody",
        "attachments",
        "headers",
    },
)
"""The Email properties a client may set (RFC 8621, section 4.6)."""

IDENTITY_DEFAULTS: JSON = {
    "name": "",
    "replyTo": None,
    "bcc": None,
    "textSignature": "",
    "htmlSignature": "",
}
"""An Identity's properties a client may leave out, as the server fills them (6)."""

IDENTITY_PROPERTIES = frozenset({"id", "email", "mayDelete", *IDENTITY_DEFAULTS})

SUBMISSION_SETTABLE = frozenset({"identityId", "emailId", "envelope"})
"""The EmailSubmission properties a client sets when it creates one (7)."""

SUBMISSION_PROPERTIES = frozenset(
    {
        *SUBMISSION_SETTABLE,
        "id",
        "threadId",
        "sendAt",
        "undoStatus",
        "deliveryStatus",
        "dsnBlobIds",
        "mdnBlobIds",
    },
)


class MethodError(Exception):
    """A method call's error response (RFC 8620, section 3.6.2)."""

    def __init__(self, kind: str, description: str | None = None) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.description: str | None = description

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.description is not None:
            answer["description"] = self.description
        return answer


class Refused(Exception):  # noqa: N818
    """Why a /set refused to create, update or destroy one object (RFC 8620, 5.3)."""

    def __init__(
        self,
        kind: str,
        properties: list[str] | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.properties: list[str] | None = properties
        self.description: str | None = description

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.properties is not None:
            answer["properties"] = self.properties
        if self.description is not None:
            answer["description"] = self.description
        return answer


@dataclass
class Change:
    """One change to an object of a type, logged for /changes."""

    state: int
    kind: Literal["created", "updated", "destroyed"]
    id: str


@dataclass
class SetOutcome:
    """What a /set did, by object, to answer with."""

    created: JSON
    not_created: JSON
    updated: JSON
    not_updated: JSON
    destroyed: list[str]
    not_destroyed: JSON


class FakeSubmissionServer:
    """An in-memory JMAP server, with mail and submission, for one account: EMAIL's."""

    def __init__(self) -> None:
        self.now: dt.datetime = NOW
        self.tracks_delivery: bool = True
        """Whether it reports deliveryStatus; a server that doesn't gives null (7)."""
        self.objects: dict[str, dict[str, JSON]] = {name: {} for name in TYPES}
        self.states: dict[str, int] = dict.fromkeys(TYPES, 0)
        self.log: dict[str, list[Change]] = {name: [] for name in TYPES}
        self.outbox: list[JSON] = []
        """Each message that went out: its emailId and the envelope it went with."""
        self.api_requests: list[JSON] = []
        """Every API request body, as the server got it."""
        self._ids: itertools.count[int] = itertools.count(1)
        for name in ("Inbox", "Drafts", "Sent", "Trash"):
            mailbox = {
                "name": name,
                "role": name.lower(),
                "sortOrder": len(self.objects["Mailbox"]),
            }
            _ = self._add("Mailbox", "M", mailbox)
        # The account's own address, which can't be deleted
        self.identity_id: str = self._add(
            "Identity",
            "I",
            {**IDENTITY_DEFAULTS, "name": "Alice", "email": EMAIL, "mayDelete": False},
        )

    @property
    def emails(self) -> dict[str, JSON]:
        return self.objects["Email"]

    @property
    def identities(self) -> dict[str, JSON]:
        return self.objects["Identity"]

    @property
    def submissions(self) -> dict[str, JSON]:
        return self.objects["EmailSubmission"]

    def mailbox_id(self, name: str) -> str:
        mailboxes = self.objects["Mailbox"].items()
        return next(i for i, box in mailboxes if box["name"] == name)

    def add_draft(
        self,
        subject: str = "Lunch",
        *,
        to: Iterable[str] = ("bob@example.com",),
    ) -> str:
        """Add a draft to Drafts, as a mail client would have; return its id."""
        return self._add(
            "Email",
            "E",
            self._new_email(
                {
                    "mailboxIds": {self.mailbox_id("Drafts"): True},
                    "keywords": {"$draft": True},
                    "from": [{"name": "Alice", "email": EMAIL}],
                    "to": [{"name": None, "email": address} for address in to],
                    "subject": subject,
                }
            ),
        )

    def hold(self, email_id: str, *, seconds: int) -> str:
        """
        Hold `email_id` to send in `seconds`; return the pending submission's id.

        As a client that used FUTURERELEASE (RFC 4865) would have.
        """
        email = self.emails[email_id]
        envelope = self._envelope(email, self.identities[self.identity_id])
        envelope["mailFrom"]["parameters"] = {"HOLDFOR": str(seconds)}
        return self._add(
            "EmailSubmission",
            "S",
            self._new_submission(self.identity_id, email_id, envelope, seconds),
        )

    def calls(self, method: str) -> list[JSON]:
        """Return the arguments of every call of `method` the server got."""
        return [
            args
            for request in self.api_requests
            for name, args, _ in cast(
                "list[tuple[str, JSON, str]]",
                request["methodCalls"],
            )
            if name == method
        ]

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def _add(self, data_type: str, prefix: str, obj: JSON) -> str:
        object_id = self._new_id(prefix)
        self.objects[data_type][object_id] = {"id": object_id, **obj}
        self._changed(data_type, "created", object_id)
        return object_id

    def _changed(
        self,
        data_type: str,
        kind: Literal["created", "updated", "destroyed"],
        object_id: str,
    ) -> None:
        self.states[data_type] += 1
        self.log[data_type].append(Change(self.states[data_type], kind, object_id))

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._auth])
        _ = app.router.add_get("/.well-known/jmap", self._session)
        _ = app.router.add_post("/api", self._api)
        return app

    @web.middleware
    async def _auth(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Any],
    ) -> web.StreamResponse:
        if request.headers.get("Authorization") != encode_basic_auth(EMAIL, PASSWORD):
            return web.Response(status=401)
        return cast("web.StreamResponse", await handler(request))

    async def _session(self, request: web.Request) -> web.Response:
        base = str(request.url.origin())
        return web.json_response(
            {
                # The submission capability's session value is an empty object; its
                # settings are the account's (RFC 8621, section 1.3.2)
                "capabilities": {
                    CORE_URN: CORE_SETTINGS,
                    MAIL_URN: {},
                    SUBMISSION_URN: {},
                },
                "accounts": {
                    ACCOUNT: {
                        "name": EMAIL,
                        "isPersonal": True,
                        "isReadOnly": False,
                        "accountCapabilities": {
                            CORE_URN: {},
                            MAIL_URN: MAIL_ACCOUNT_SETTINGS,
                            SUBMISSION_URN: SUBMISSION_ACCOUNT_SETTINGS,
                        },
                    },
                },
                "primaryAccounts": dict.fromkeys(
                    (CORE_URN, MAIL_URN, SUBMISSION_URN), ACCOUNT
                ),
                "username": EMAIL,
                "apiUrl": f"{base}/api",
                "downloadUrl": (
                    f"{base}/download/{{accountId}}/{{blobId}}/{{name}}?accept={{type}}"
                ),
                "uploadUrl": f"{base}/upload/{{accountId}}/",
                "eventSourceUrl": (
                    f"{base}/events?types={{types}}&closeafter={{closeafter}}"
                    "&ping={ping}"
                ),
                "state": "s1",
            },
        )

    async def _api(self, request: web.Request) -> web.Response:
        body = cast("JSON", await request.json())
        self.api_requests.append(body)
        using = set(cast("list[str]", body["using"]))
        if unknown := using - {CORE_URN, MAIL_URN, SUBMISSION_URN}:
            # The whole request is refused (RFC 8620, section 3.6.1)
            return web.json_response(
                {
                    "type": "urn:ietf:params:jmap:error:unknownCapability",
                    "status": 400,
                    "detail": f"Unknown capabilities: {', '.join(sorted(unknown))}",
                },
                status=400,
                content_type="application/problem+json",
            )
        # The server ids of the objects the request's calls create, by creation id
        created_ids = dict(cast("dict[str, str]", body.get("createdIds") or {}))
        responses: list[list[object]] = []
        for name, args, call_id in cast(
            "list[tuple[str, JSON, str]]",
            body["methodCalls"],
        ):
            try:
                answers = self._call(name, args, responses, using, created_ids)
            except MethodError as error:
                answers = [("error", error.response())]
            responses.extend([answer, data, call_id] for answer, data in answers)
        return web.json_response({"methodResponses": responses, "sessionState": "s1"})

    def _call(
        self,
        name: str,
        args: JSON,
        responses: list[list[object]],
        using: set[str],
        created_ids: dict[str, str],
    ) -> list[tuple[str, JSON]]:
        methods: dict[str, tuple[str, Callable[[JSON, dict[str, str]], JSON]]] = {
            "Mailbox/query": (MAIL_URN, self._query_mailboxes),
            "Email/set": (MAIL_URN, self._set_emails),
            "Identity/get": (SUBMISSION_URN, self._get_identities),
            "Identity/set": (SUBMISSION_URN, self._set_identities),
            "Identity/changes": (SUBMISSION_URN, self._changes("Identity")),
            "EmailSubmission/get": (SUBMISSION_URN, self._get_submissions),
            "EmailSubmission/query": (SUBMISSION_URN, self._query_submissions),
            "EmailSubmission/changes": (
                SUBMISSION_URN,
                self._changes("EmailSubmission"),
            ),
        }
        resolved = _resolve(args, responses)
        if name == "EmailSubmission/set" and SUBMISSION_URN in using:
            self._check_account(resolved)
            answer, email_set = self._set_submissions(resolved, created_ids)
            answers = [(name, {"accountId": ACCOUNT, **answer})]
            if email_set is not None:
                # The Email/set it asked for, answered after it under its call id
                # (RFC 8621, section 7.5)
                answers.append(("Email/set", {"accountId": ACCOUNT, **email_set}))
            return answers
        capability, method = methods.get(name, (None, None))
        # Without the method's capability in `using`, the server acts as if it had
        # no such method (RFC 8620, section 1.8)
        if method is None or capability not in using:
            raise MethodError(kind="unknownMethod")
        self._check_account(resolved)
        return [(name, {"accountId": ACCOUNT, **method(resolved, created_ids)})]

    @staticmethod
    def _check_account(args: JSON) -> None:
        if args.get("accountId") != ACCOUNT:
            raise MethodError(kind="accountNotFound")

    def _changes(self, data_type: str) -> Callable[[JSON, dict[str, str]], JSON]:
        def changes(args: JSON, _created_ids: dict[str, str]) -> JSON:
            since = int(cast("str", args["sinceState"]))
            entries = [c for c in self.log[data_type] if c.state > since]
            created = {c.id for c in entries if c.kind == "created"}
            destroyed = {c.id for c in entries if c.kind == "destroyed"}
            # Made and gone again since: nothing the client needs to hear of
            gone = created & destroyed
            created -= gone
            destroyed -= gone
            updated = {
                c.id
                for c in entries
                if c.kind == "updated" and c.id not in created | destroyed | gone
            }
            return {
                "oldState": str(since),
                "newState": str(self.states[data_type]),
                "hasMoreChanges": False,
                "created": sorted(created),
                "updated": sorted(updated),
                "destroyed": sorted(destroyed),
            }

        return changes

    # Mailboxes and emails, as far as sending a draft needs them

    def _query_mailboxes(self, args: JSON, _created_ids: dict[str, str]) -> JSON:
        def matches(mailbox: JSON, condition: JSON) -> bool:
            match condition:
                case {"name": str(name)}:
                    # Contains the text, case-insensitively (RFC 8621, section 2.3)
                    return name.lower() in cast("str", mailbox["name"]).lower()
                case {"role": str() | None as role}:
                    return cast("str | None", mailbox["role"]) == role
                case _:
                    raise MethodError(
                        kind="unsupportedFilter", description=str(condition)
                    )

        mailboxes = sorted(
            self.objects["Mailbox"].values(),
            key=lambda box: cast("int", box["sortOrder"]),
        )
        found = _filtered(mailboxes, cast("JSON | None", args.get("filter")), matches)
        ids = [cast("str", box["id"]) for box in found]
        return _query_result(ids, args, self.states["Mailbox"])

    def _new_email(self, props: JSON) -> JSON:
        blob_id = self._new_id("B")
        return {
            "keywords": {},
            **props,
            "blobId": blob_id,
            "threadId": self._new_id("T"),
            "size": 512 + len(str(props)),
            "receivedAt": _utc_date(self.now),
        }

    def _set_emails(self, args: JSON, created_ids: dict[str, str]) -> JSON:
        old_state = self.states["Email"]
        outcome = SetOutcome({}, {}, {}, {}, [], {})
        creations = cast("dict[str, JSON]", args.get("create") or {})
        for creation_id, props in creations.items():
            if unknown := set(props) - EMAIL_SETTABLE:
                outcome.not_created[creation_id] = Refused(
                    kind="invalidProperties", properties=sorted(unknown)
                ).response()
                continue
            if not self._mailboxes_exist(props.get("mailboxIds")):
                outcome.not_created[creation_id] = Refused(
                    kind="invalidProperties", properties=["mailboxIds"]
                ).response()
                continue
            email_id = self._add("Email", "E", self._new_email(props))
            created_ids[creation_id] = email_id
            email = self.emails[email_id]
            outcome.created[creation_id] = {
                key: email[key] for key in ("id", "blobId", "threadId", "size")
            }
        patches = cast("dict[str, JSON]", args.get("update") or {})
        for email_id, patch in patches.items():
            email = self.emails.get(email_id)
            if email is None:
                outcome.not_updated[email_id] = {"type": "notFound"}
                continue
            try:
                patched = _patch(email, patch, EMAIL_SETTABLE)
            except Refused as refused:
                outcome.not_updated[email_id] = refused.response()
                continue
            if not self._mailboxes_exist(patched.get("mailboxIds")):
                outcome.not_updated[email_id] = Refused(
                    kind="invalidProperties", properties=["mailboxIds"]
                ).response()
                continue
            self.emails[email_id] = patched
            self._changed("Email", "updated", email_id)
            outcome.updated[email_id] = None
        for email_id in cast("list[str]", args.get("destroy") or []):
            if self.emails.pop(email_id, None) is None:
                outcome.not_destroyed[email_id] = {"type": "notFound"}
                continue
            self._changed("Email", "destroyed", email_id)
            outcome.destroyed.append(email_id)
        return _set_result(old_state, self.states["Email"], outcome)

    def _mailboxes_exist(self, mailbox_ids: object) -> bool:
        """Tell whether an email's mailboxIds name one mailbox or more, all here."""
        if not isinstance(mailbox_ids, dict) or not mailbox_ids:
            return False
        return set(cast("dict[str, bool]", mailbox_ids)) <= set(self.objects["Mailbox"])

    # Identities

    def _get_identities(self, args: JSON, _created_ids: dict[str, str]) -> JSON:
        return _get(
            self.identities,
            args,
            state=self.states["Identity"],
            known=IDENTITY_PROPERTIES,
        )

    def _set_identities(self, args: JSON, created_ids: dict[str, str]) -> JSON:
        old_state = self.states["Identity"]
        outcome = SetOutcome({}, {}, {}, {}, [], {})
        settable = frozenset({"email", *IDENTITY_DEFAULTS})
        creations = cast("dict[str, JSON]", args.get("create") or {})
        for creation_id, props in creations.items():
            try:
                identity_id = self._create_identity(props, settable)
            except Refused as refused:
                outcome.not_created[creation_id] = refused.response()
                continue
            created_ids[creation_id] = identity_id
            # The server-set properties, and the defaults of those left out
            identity = self.identities[identity_id]
            outcome.created[creation_id] = {
                key: value
                for key, value in identity.items()  # pyright: ignore[reportAny]
                if key not in props
            }
        patches = cast("dict[str, JSON]", args.get("update") or {})
        for identity_id, patch in patches.items():
            identity = self.identities.get(identity_id)
            if identity is None:
                outcome.not_updated[identity_id] = {"type": "notFound"}
                continue
            try:
                # The address can't change (RFC 8621, section 6)
                patched = _patch(identity, patch, settable - {"email"})
            except Refused as refused:
                outcome.not_updated[identity_id] = refused.response()
                continue
            self.identities[identity_id] = patched
            self._changed("Identity", "updated", identity_id)
            outcome.updated[identity_id] = None
        for identity_id in cast("list[str]", args.get("destroy") or []):
            identity = self.identities.get(identity_id)
            if identity is None:
                outcome.not_destroyed[identity_id] = {"type": "notFound"}
            elif not identity["mayDelete"]:
                outcome.not_destroyed[identity_id] = {"type": "forbidden"}
            else:
                del self.identities[identity_id]
                self._changed("Identity", "destroyed", identity_id)
                outcome.destroyed.append(identity_id)
        return _set_result(old_state, self.states["Identity"], outcome)

    def _create_identity(self, props: JSON, settable: frozenset[str]) -> str:
        if unknown := set(props) - settable:
            raise Refused(kind="invalidProperties", properties=sorted(unknown))
        address = props.get("email")
        if not isinstance(address, str):
            raise Refused(kind="invalidProperties", properties=["email"])
        if not address.endswith("@example.com"):
            # Not an address of this account's (RFC 8621, section 6.3)
            raise Refused(kind="forbiddenFrom")
        return self._add(
            "Identity",
            "I",
            {**IDENTITY_DEFAULTS, **props, "mayDelete": True},
        )

    # Email submissions

    def _get_submissions(self, args: JSON, _created_ids: dict[str, str]) -> JSON:
        return _get(
            self.submissions,
            args,
            state=self.states["EmailSubmission"],
            known=SUBMISSION_PROPERTIES,
        )

    def _query_submissions(self, args: JSON, _created_ids: dict[str, str]) -> JSON:
        def key(submission: JSON, prop: str) -> SortKey:
            match prop:
                case "emailId" | "threadId":
                    return cast("str", submission[prop])
                # RFC 8621 (section 7.3) names the sort by the send time "sentAt",
                # though the property is sendAt; Stalwart and Cyrus refuse
                # "sendAt" with unsupportedSort, as this does
                case "sentAt":
                    return _parse_utc_date(cast("str", submission["sendAt"]))
                case _:
                    raise MethodError(kind="unsupportedSort", description=prop)

        found = _filtered(
            list(self.submissions.values()),
            cast("JSON | None", args.get("filter")),
            _submission_matches,
        )
        found = _sorted(found, cast("list[JSON]", args.get("sort", [])), key)
        ids = [cast("str", submission["id"]) for submission in found]
        return _query_result(ids, args, self.states["EmailSubmission"])

    def _set_submissions(
        self,
        args: JSON,
        created_ids: dict[str, str],
    ) -> tuple[JSON, JSON | None]:
        """Answer an EmailSubmission/set, and the Email/set it asks for, if any."""
        old_state = self.states["EmailSubmission"]
        outcome = SetOutcome({}, {}, {}, {}, [], {})
        done: dict[str, str] = {}
        """The email of each submission this call made, changed or destroyed."""
        creations = cast("dict[str, JSON]", args.get("create") or {})
        for creation_id, props in creations.items():
            try:
                submission_id = self._create_submission(props, created_ids)
            except Refused as refused:
                outcome.not_created[creation_id] = refused.response()
                continue
            created_ids[creation_id] = submission_id
            submission = self.submissions[submission_id]
            done[submission_id] = cast("str", submission["emailId"])
            outcome.created[creation_id] = {
                key: value
                for key, value in submission.items()  # pyright: ignore[reportAny]
                if key not in props
            }
        patches = cast("dict[str, JSON]", args.get("update") or {})
        for submission_id, patch in patches.items():
            try:
                self._cancel(submission_id, patch)
            except Refused as refused:
                outcome.not_updated[submission_id] = refused.response()
                continue
            done[submission_id] = cast(
                "str", self.submissions[submission_id]["emailId"]
            )
            outcome.updated[submission_id] = None
        for submission_id in cast("list[str]", args.get("destroy") or []):
            submission = self.submissions.pop(submission_id, None)
            if submission is None:
                outcome.not_destroyed[submission_id] = {"type": "notFound"}
                continue
            self._changed("EmailSubmission", "destroyed", submission_id)
            done[submission_id] = cast("str", submission["emailId"])
            outcome.destroyed.append(submission_id)
        answer = _set_result(old_state, self.states["EmailSubmission"], outcome)

        # Then the emails of those that succeeded, by submission id or "#" and its
        # creation id (RFC 8621, section 7.5)
        def emails_of(keys: Iterable[str]) -> dict[str, str]:
            submissions = {
                key: created_ids.get(key[1:], "") if key.startswith("#") else key
                for key in keys
            }
            return {key: done[s] for key, s in submissions.items() if s in done}

        to_update = cast("dict[str, JSON]", args.get("onSuccessUpdateEmail") or {})
        to_destroy = cast("list[str]", args.get("onSuccessDestroyEmail") or [])
        update = {
            email_id: to_update[key] for key, email_id in emails_of(to_update).items()
        }
        destroy = list(emails_of(to_destroy).values())
        if not (update or destroy):
            return answer, None
        email_set = {"accountId": ACCOUNT, "update": update, "destroy": destroy}
        return answer, self._set_emails(email_set, created_ids)

    def _create_submission(self, props: JSON, created_ids: dict[str, str]) -> str:
        if unknown := set(props) - SUBMISSION_SETTABLE:
            raise Refused(kind="invalidProperties", properties=sorted(unknown))
        identity_id = _created(props.get("identityId"), created_ids)
        identity = self.identities.get(identity_id)
        if identity is None:
            raise Refused(kind="invalidProperties", properties=["identityId"])
        email_id = _created(props.get("emailId"), created_ids)
        email = self.emails.get(email_id)
        if email is None:
            raise Refused(kind="invalidProperties", properties=["emailId"])
        given = cast("JSON | None", props.get("envelope"))
        envelope = (
            self._envelope(email, identity) if given is None else _check_envelope(given)
        )
        if not envelope["rcptTo"]:
            raise Refused(kind="noRecipients")
        parameters = cast(
            "dict[str, str | None]",
            cast("JSON", envelope["mailFrom"]).get("parameters") or {},
        )
        # FUTURERELEASE's HOLDFOR, in seconds (RFC 4865)
        delay = int(parameters.get("HOLDFOR") or 0)
        if delay > MAX_DELAYED_SEND:
            raise Refused(
                kind="invalidProperties",
                properties=["envelope"],
                description=f"Can't hold a send longer than {MAX_DELAYED_SEND}s",
            )
        submission = self._new_submission(identity_id, email_id, envelope, delay)
        if not delay:
            self.outbox.append({"emailId": email_id, "envelope": envelope})
        return self._add("EmailSubmission", "S", submission)

    def _new_submission(
        self,
        identity_id: str,
        email_id: str,
        envelope: JSON,
        delay: int,
    ) -> JSON:
        recipients = cast("list[JSON]", envelope["rcptTo"])
        delivery: JSON | None = None
        if self.tracks_delivery:
            delivery = {
                cast("str", recipient["email"]): {
                    "smtpReply": "250 2.0.0 Queued",
                    "delivered": "queued",
                    "displayed": "unknown",
                }
                for recipient in recipients
            }
        return {
            "identityId": identity_id,
            "emailId": email_id,
            "threadId": self.emails[email_id]["threadId"],
            "envelope": envelope,
            "sendAt": _utc_date(self.now + dt.timedelta(seconds=delay)),
            "undoStatus": "pending" if delay else "final",
            "deliveryStatus": delivery,
            "dsnBlobIds": [],
            "mdnBlobIds": [],
        }

    @staticmethod
    def _envelope(email: JSON, identity: JSON) -> JSON:
        """Make the envelope of a submission that gives none (RFC 8621, section 7)."""
        senders = cast("list[JSON]", email.get("sender") or email.get("from") or [])
        found = senders[0]["email"] if senders else None
        # An address the identity doesn't allow gives way to the identity's own
        mail_from = found if found == identity["email"] else identity["email"]
        recipients: list[str] = []
        for field in ("to", "cc", "bcc"):
            for address in cast("list[JSON]", email.get(field) or []):
                if address["email"] not in recipients:
                    recipients.append(cast("str", address["email"]))
        return {
            "mailFrom": {"email": mail_from, "parameters": None},
            "rcptTo": [{"email": r, "parameters": None} for r in recipients],
        }

    def _cancel(self, submission_id: str, patch: JSON) -> None:
        """Apply an update to a submission: only cancelling a pending one can be."""
        submission = self.submissions.get(submission_id)
        if submission is None:
            raise Refused(kind="notFound")
        if unknown := set(patch) - {"undoStatus"}:
            # Every other property is immutable or server-set
            raise Refused(kind="invalidProperties", properties=sorted(unknown))
        if patch["undoStatus"] != "canceled":
            raise Refused(kind="invalidProperties", properties=["undoStatus"])
        if submission["undoStatus"] != "pending":
            raise Refused(kind="cannotUnsend")
        submission["undoStatus"] = "canceled"
        self._changed("EmailSubmission", "updated", submission_id)


@asynccontextmanager
async def serve(server: FakeSubmissionServer) -> AsyncGenerator[str]:
    """Run `server` on 127.0.0.1 and give the URL of its session resource."""
    async with TestServer(server.app(), host="127.0.0.1") as http:
        yield str(http.make_url("/.well-known/jmap"))


@asynccontextmanager
async def connected(server: FakeSubmissionServer) -> AsyncGenerator[JMAPSession]:
    """Start a mail and submission session on `server`, as an application would."""
    async with (
        serve(server) as endpoint,
        start_session(
            BasicLogin(EMAIL, PASSWORD),
            MailCapability,
            SubmissionCapability,
            jmap_session_endpoint=endpoint,
        ) as session,
    ):
        yield session


def run(
    server: FakeSubmissionServer,
    scenario: Callable[[JMAPSession], Coroutine[Any, Any, None]],
) -> None:
    """Run `scenario` in a session on `server`, served for the while."""

    async def main() -> None:
        async with connected(server) as session:
            await scenario(session)

    asyncio.run(main())


def _created(value: object, created_ids: dict[str, str]) -> str:
    """Read an id, which "#" and a creation id stand for (RFC 8620, section 5.3)."""
    if not isinstance(value, str):
        return ""
    return created_ids.get(value[1:], "") if value.startswith("#") else value


ID_FILTERS = {
    "identityIds": "identityId",
    "emailIds": "emailId",
    "threadIds": "threadId",
}
"""The filter conditions on a submission's ids: each matches one of a list."""


def _submission_matches(submission: JSON, condition: JSON) -> bool:
    """Tell whether `submission` meets `condition` (RFC 8621, section 7.3)."""
    for name, prop in ID_FILTERS.items():
        if name in condition:
            ids = cast("list[str]", condition[name])
            return cast("str", submission[prop]) in ids
    send_at = _parse_utc_date(cast("str", submission["sendAt"]))
    match condition:
        case {"undoStatus": str(status)}:
            return cast("str", submission["undoStatus"]) == status
        case {"before": str(moment)}:
            return send_at < _parse_utc_date(moment)
        case {"after": str(moment)}:
            return send_at >= _parse_utc_date(moment)
        case _:
            raise MethodError(kind="unsupportedFilter", description=str(condition))


def _check_envelope(envelope: JSON) -> JSON:
    """Refuse an Envelope that isn't one (RFC 8621, section 7)."""
    addresses = [
        cast("JSON", envelope.get("mailFrom")),
        *cast("list[JSON]", envelope.get("rcptTo") or []),
    ]
    unknown = set(envelope) - {"mailFrom", "rcptTo"}
    for address in addresses:
        unknown |= set(address or {}) - {"email", "parameters"}
    if unknown or not all(addresses) or "rcptTo" not in envelope:
        raise Refused(
            kind="invalidProperties",
            properties=["envelope"],
            description=f"Not an Envelope: unknown {sorted(unknown)}",
        )
    return envelope


def _patch(obj: JSON, patch: JSON, settable: frozenset[str]) -> JSON:
    """
    Return `obj` with `patch`, a PatchObject (RFC 8620, section 5.3), applied.

    Each key is a path, from a property `settable` names; null removes what a
    path inside a property names.
    """
    patched = cast("JSON", _copy(obj))
    for path, value in patch.items():  # pyright: ignore[reportAny]
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")]
        if parts[0] not in settable:
            raise Refused(kind="invalidProperties", properties=[parts[0]])
        target = patched
        for part in parts[:-1]:
            inner = target.get(part)
            if not isinstance(inner, dict):
                raise Refused(kind="invalidPatch", description=path)
            target = cast("JSON", inner)
        if value is None and len(parts) > 1:
            if parts[-1] in target:
                del target[parts[-1]]
        else:
            target[parts[-1]] = value
    return patched


def _copy(value: object) -> object:
    """Copy the dicts and lists of a JSON value, so a refused patch changes nothing."""
    if isinstance(value, dict):
        items = cast("dict[str, object]", value).items()
        return {key: _copy(inner) for key, inner in items}
    if isinstance(value, list):
        return [_copy(inner) for inner in cast("list[object]", value)]
    return value


def _set_result(old_state: int, new_state: int, outcome: SetOutcome) -> JSON:
    """Answer a /set; each map or list null when empty (RFC 8620, section 5.3)."""
    return {
        "oldState": str(old_state),
        "newState": str(new_state),
        "created": outcome.created or None,
        "updated": outcome.updated or None,
        "destroyed": outcome.destroyed or None,
        "notCreated": outcome.not_created or None,
        "notUpdated": outcome.not_updated or None,
        "notDestroyed": outcome.not_destroyed or None,
    }


def _resolve(args: JSON, responses: list[list[object]]) -> JSON:
    """Replace result references ("#ids": {"resultOf": ...}) with their values."""
    resolved: JSON = {}
    for key, value in args.items():  # pyright: ignore[reportAny]
        if not key.startswith("#"):
            resolved[key] = value
            continue
        reference = cast("dict[str, str]", value)
        result = next(
            (
                response
                for name, response, call_id in responses
                if call_id == reference["resultOf"] and name == reference["name"]
            ),
            None,
        )
        if result is None:
            raise MethodError(kind="invalidResultReference")
        resolved[key[1:]] = _pointer(result, reference["path"].split("/")[1:])
    return resolved


def _pointer(value: object, parts: list[str]) -> object:
    """Evaluate a JSON pointer, where * maps over a list (RFC 8620, 3.7)."""
    if not parts:
        return value
    head, *rest = parts
    head = head.replace("~1", "/").replace("~0", "~")
    if head == "*":
        items = [_pointer(item, rest) for item in cast("list[object]", value)]
        # A list from each item is flattened into one
        return [
            leaf
            for item in items
            for leaf in (
                cast("list[object]", item) if isinstance(item, list) else [item]
            )
        ]
    if isinstance(value, list):
        return _pointer(cast("list[object]", value)[int(head)], rest)
    return _pointer(cast("dict[str, object]", value)[head], rest)


def _get(
    found: dict[str, JSON],
    args: JSON,
    *,
    state: int,
    known: frozenset[str],
) -> JSON:
    """Answer a /get of `found`, by `ids` (all without) and `properties`."""
    ids = cast("list[str] | None", args.get("ids"))
    properties = cast("list[str] | None", args.get("properties"))
    if properties is not None and (unknown := set(properties) - known):
        raise MethodError(
            kind="invalidArguments",
            description=f"Unknown properties: {sorted(unknown)}",
        )
    picked = [found[i] for i in (found if ids is None else ids) if i in found]
    return {
        "state": str(state),
        "list": [
            obj
            if properties is None
            else {k: v for k, v in obj.items() if k in {*properties, "id"}}  # pyright: ignore[reportAny]
            for obj in picked
        ],
        "notFound": [i for i in ids or [] if i not in found],
    }


def _filtered(
    items: list[JSON],
    query: JSON | None,
    matches: Callable[[JSON, JSON], bool],
) -> list[JSON]:
    """Keep the items `query`, a FilterCondition or a FilterOperator, matches."""

    def check(item: JSON, condition: JSON) -> bool:
        if "operator" not in condition:
            return matches(item, condition)
        results = [check(item, c) for c in cast("list[JSON]", condition["conditions"])]
        match cast("str", condition["operator"]):
            case "AND":
                return all(results)
            case "OR":
                return any(results)
            case _:
                return not any(results)

    return [item for item in items if query is None or check(item, query)]


def _sorted(
    items: list[JSON],
    comparators: list[JSON],
    key: Callable[[JSON, str], SortKey],
) -> list[JSON]:
    """Sort by each comparator in turn, the first deciding (RFC 8620, 5.5)."""
    for comparator in reversed(comparators):
        prop = cast("str", comparator["property"])
        items = sorted(
            items,
            key=lambda item, prop=prop: key(item, prop),
            reverse=not comparator.get("isAscending", True),
        )
    return items


def _query_result(ids: list[str], args: JSON, state: int) -> JSON:
    position = cast("int", args.get("position", 0))
    limit = cast("int | None", args.get("limit"))
    window = ids[position:] if limit is None else ids[position : position + limit]
    answer: JSON = {
        "queryState": str(state),
        "canCalculateChanges": False,
        "position": position,
        "ids": window,
    }
    if args.get("calculateTotal"):
        answer["total"] = len(ids)
    return answer


def _parse_utc_date(text: str) -> dt.datetime:
    """Read a UTCDate, which must be in UTC, written Z (RFC 8620, 1.4)."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", text):
        raise MethodError(kind="invalidArguments", description=f"Not a UTCDate: {text}")
    return dt.datetime.fromisoformat(text)


def _utc_date(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
