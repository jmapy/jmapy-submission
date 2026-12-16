# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from jmapy.capability.mail.email import EmailAddress
from jmapy.orm import GetResponse
from jmapy.orm.base import DEFAULT
from jmapy.orm.set import SetResponse
from pydantic import TypeAdapter

from jmapy.capability.submission.identity import Identity


def test_get_by_property() -> None:
    (call,) = Identity.get(ids=["I1"], properties=[Identity.email, Identity.name]).calls
    assert call.method_name == "Identity/get"
    assert call.resp_cls is GetResponse[Identity]
    assert call.args == {
        "accountId": DEFAULT,
        "ids": ["I1"],
        "properties": ["email", "name"],
    }


def test_create_sends_only_what_is_given() -> None:
    # The server fills in the rest (RFC 8621, section 6)
    alias = Identity(
        email="sales@example.com",
        reply_to=[EmailAddress(name="Sales", email="sales@example.com")],
    )
    (call,) = Identity.set(
        create={"alias": alias},
        update={"I1": {Identity.text_signature: "Alice"}},
    ).calls
    assert call.method_name == "Identity/set"
    assert call.resp_cls is SetResponse[Identity]
    assert call.args == {
        "accountId": DEFAULT,
        "create": {
            "alias": {
                "email": "sales@example.com",
                "replyTo": [{"name": "Sales", "email": "sales@example.com"}],
            },
        },
        "update": {"I1": {"textSignature": "Alice"}},
    }


def test_read_an_identity() -> None:
    answer = TypeAdapter(GetResponse[Identity]).validate_python(
        {
            "accountId": "a1",
            "state": "1",
            "notFound": [],
            "list": [
                {
                    "id": "I1",
                    "name": "Alice",
                    "email": "alice@example.com",
                    "replyTo": None,
                    "bcc": None,
                    "textSignature": "-- \nAlice",
                    "htmlSignature": "<p>Alice</p>",
                    "mayDelete": False,
                },
            ],
        },
    )
    (identity,) = answer.list
    assert (identity.id, identity.name, identity.email) == (
        "I1",
        "Alice",
        "alice@example.com",
    )
    assert (identity.reply_to, identity.bcc) == (None, None)
    assert identity.text_signature == "-- \nAlice"
    assert identity.html_signature == "<p>Alice</p>"
    assert not identity.may_delete
