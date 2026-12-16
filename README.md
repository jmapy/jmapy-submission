# jmapy-submission

The JMAP Submission capability (RFC 8621, sections 6 and 7) for
[jmapy](https://github.com/jmapy/jmapy), the asyncio JMAP client, and its mail
capability, [jmapy-mail](https://github.com/jmapy/jmapy-mail). Pass
`SubmissionCapability` to `start_session`, with `MailCapability`, and a
session's requests can send email, with the `Identity` and `EmailSubmission`
data types:

 - Every method of RFC 8621's sending types: `Identity/get`, `/changes` and
   `/set`; `EmailSubmission/get`, `/changes`, `/query`, `/queryChanges` and
   `/set`.
 - Sending an email and filing it in Sent, or destroying it, once it has gone,
   with `EmailSubmission.set(..., on_success_update_email=...)`, in the same
   request that writes it.
 - Holding a send and canceling it, delivery status for each recipient, and
   every filter condition, such as `EmailSubmission.after(date)`.

It installs under the `jmapy.capability` namespace, as
`jmapy.capability.submission`.

## Quick Example

```py
import asyncio

from jmapy.auth import BasicLogin
from jmapy.capability.mail import Email, MailCapability, Mailbox
from jmapy.capability.mail.email import (
    EmailAddress,
    EmailBodyPart,
    EmailBodyValue
)
from jmapy.session import start_session

from jmapy.capability.submission import (
    EmailSubmission,
    Identity,
    SubmissionCapability
)


async def main() -> None:
    login = BasicLogin("me@example.com", "secret")
    async with start_session(
        login,
        MailCapability,
        SubmissionCapability
    ) as session:
        response = await session.execute(
            Identity.get().then(
                Mailbox.query(
                    filter=Mailbox.with_role("drafts")
                )
            ).then(
                Mailbox.query(
                    filter=Mailbox.with_role("sent")
                )
            )
        )
        identities, drafts, sent = response.expect_all()
        identity = identities.list[0]
        drafts_id, sent_id = drafts.ids[0], sent.ids[0]

        draft = Email(
            mailbox_ids={drafts_id: True},
            from_=[EmailAddress(name=identity.name, email=identity.email)],
            to=[EmailAddress(name="Bob", email="bob@example.com")],
            subject="Lunch on Friday?",
            body_values={"body": EmailBodyValue(value="Are you free at noon?")},
            text_body=[EmailBodyPart(part_id="body", type="text/plain")]
        )
        response = await session.execute(
            Email.set(
                create={"draft": draft}
            ).then(
                EmailSubmission.set(
                    create={
                        "send": EmailSubmission(
                            identity_id=identity.id,
                            email_id="#draft"
                        )
                    },
                    on_success_update_email={
                        "#send": {
                            Email.mailbox_ids[drafts_id]: None,
                            Email.mailbox_ids[sent_id]: True
                        }
                    }
                )
            )
        )
        _, sending = response.expect_all()
        if sending.not_created:
            print("Not sent:", sending.not_created["send"].type)
        else:
            print("Sent, and filed in Sent")


asyncio.run(main())
```

The first request finds the identity to send as and the mailboxes whose roles
are `drafts` and `sent`. The second writes an email in Drafts and sends it, and
once it has gone, the server moves it to Sent. That is one round trip:
`"#draft"` stands for the id the email is given, and `"#send"` for the
submission's. jmapy's [documentation](https://jmapy.github.io/jmapy/) explains
sessions, logins and requests, and jmapy-mail's
[documentation](https://jmapy.github.io/jmapy-mail/) the emails.

## Installation

```sh
pip install jmapy-submission
```

This installs jmapy and jmapy-mail too. jmapy-submission needs Python 3.12 or
later. It is pure Python, so the same wheel installs on every platform.

## Documentation

The documentation is at <https://jmapy.github.io/jmapy-submission/>: how to use
it with jmapy, examples of common operations, and the API reference.

## License

jmapy-submission is released under the
[MIT License](https://github.com/jmapy/jmapy-submission/blob/main/LICENSE).
Copyright (c) 2026 Nathan Zilora.

## Contributing

Bug reports and pull requests are welcome: open an
[issue](https://github.com/jmapy/jmapy-submission/issues) or a
[pull request](https://github.com/jmapy/jmapy-submission/pulls) on GitHub. A
pull request needs CI to pass, which includes every test at 100% line and
branch coverage, so a change comes with tests for what it adds.

### Setting up

The easiest way is the Nix flake, which takes Python from nixpkgs at the
version in `.python-version` and builds every dependency from `uv.lock`. With
direnv, run `direnv allow` once; without it, use `nix develop`. The dev shell
provides Python, uv and nixfmt, runs `uv sync` if there is no `.venv` yet, and
points git at `.githooks`. Its pre-commit hook runs `nix fmt`, the ruff,
basedpyright and docs checks and the tests, and stages the fixes.

```sh
nix flake check   # sandboxed: every test with 100% coverage, ruff, basedpyright, the docs
nix fmt           # ruff's safe fixes and formatting, nixfmt
nix build         # Python with the library installed, in ./result
nix build .#dist  # the wheel and sdist, in ./result
nix flake update  # upgrade the flake inputs; `uv sync --upgrade` for Python packages
```

Nix only sees files tracked by git, so `git add` new files before running these.

Without Nix, uv is enough: `uv sync` installs the dependencies from `uv.lock`.

```sh
uv run pytest --cov     # the tests, in parallel, with the coverage report
uv run ruff check .     # lint, and `uv run ruff format .` to format
uv run basedpyright     # type-check
uv run --group docs sphinx-build -W docs docs/_build   # the docs
```

The tests never reach a real server. `tests/fakes.py` has an in-memory JMAP
server with mail submission that keeps mailboxes, emails, identities and email
submissions, and answers the methods the library sends as RFC 8620 and 8621
specify, down to the Email/set an EmailSubmission/set asks for on success. It
records each message it would have sent in its `outbox`. The scenario tests in
`tests/test_scenarios.py` run it on 127.0.0.1 and drive it through a real jmapy
session, so the requests go over HTTP and their answers come back through this
library's models. The other test files check the arguments each method sends
and the models that read the answers. `uv run pytest -n0` runs them in one
process, for a debugger.

### CI and releases

GitHub Actions runs `.github/workflows/ci.yml` for every pull request and every
push. It runs Build (`build.yml`), which makes the sdist and the wheel, then
Test (`test.yml`), which runs ruff, basedpyright and every test at 100%
coverage, builds the docs, and installs the wheel on its own under each
supported Python to run the suite against it. jmapy-submission is pure Python,
so the one wheel is for every platform. A push to `main` also deploys the docs
to GitHub Pages.

To release, bump `version` in `pyproject.toml`, merge it to `main`, and push a
tag of the same version, such as `1.0.1`, on that commit. CI then builds and
tests it again, checks that the tag is the version and is on `main`, and
publishes the sdist and the wheel to PyPI through trusted publishing.
