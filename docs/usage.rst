Using it with jmapy
===================

jmapy-submission adds only the data types for sending. The rest is jmapy's:
logins, sessions, method chains and result references, paging and push. The
emails themselves are jmapy-mail's. If you are new to jmapy, its `quickstart
<https://jmapy.github.io/jmapy/guide/quickstart.html>`_ explains those, and
`jmapy-mail's guide <https://jmapy.github.io/jmapy-mail/usage.html>`_ the mail
types. This page covers what jmapy-submission adds.

Starting a session
------------------

Pass `.SubmissionCapability` to ``start_session``, along with jmapy-mail's
``MailCapability``, which the emails you send need. A request about an identity
or a submission then names the submission capability in its ``using`` by
itself.

.. code-block:: python

   import asyncio

   from jmapy.auth import BasicLogin
   from jmapy.capability.mail import MailCapability
   from jmapy.session import start_session

   from jmapy.capability.submission import Identity, SubmissionCapability


   async def main() -> None:
       login = BasicLogin("me@example.com", "secret")
       async with start_session(
           login,
           MailCapability,
           SubmissionCapability
       ) as session:
           response = await session.execute(
               Identity.get()
           )
           for identity in response.expect_first().list:
               print(identity.name, identity.email)


   asyncio.run(main())

The server's limits for an account are in its `.SubmissionAccountSettings`: how
long it can hold a send, and the SMTP extensions an envelope can use.

.. code-block:: python

   account_id = session.primary_account(SubmissionCapability)
   assert account_id is not None
   limits = session.capability(SubmissionCapability).account_settings(account_id)
   print(limits.max_delayed_send)
   print("FUTURERELEASE" in limits.submission_extensions)

The data types
--------------

Each data type is a class with a class method for each of its JMAP methods:

.. list-table::
   :header-rows: 1

   * - Type
     - Methods
   * - `.Identity`
     - ``get``, ``changes``, ``set``
   * - `.EmailSubmission`
     - ``get``, ``changes``, ``query``, ``query_changes``, ``set``

A method returns a method chain, which ``.then`` adds calls to and
``session.execute`` sends, as for any jmapy type. The properties are class
attributes in snake_case, such as ``Identity.text_signature`` and
``EmailSubmission.undo_status``.

Sending an email
----------------

Creating an `.EmailSubmission` sends an email: the one ``email_id`` names,
which jmapy-mail's ``Email.set`` made, as the `.Identity` ``identity_id``
names. The server sends it to the addresses in its To, Cc and Bcc headers,
unless the submission has an `.Envelope` of its own.

The email stays where it was, in Drafts say, unless the same call says what to
do with it once it has gone. ``on_success_update_email`` patches it, as
``Email.set`` would, and ``on_success_destroy_email`` destroys it. Each names
the submission whose email it means: by id, or, for one the same call creates,
by its creation id after a ``#``.

.. code-block:: python

   from jmapy.capability.mail import Email
   from jmapy.capability.mail.email import Keywords

   from jmapy.capability.submission import EmailSubmission

   response = await session.execute(
       EmailSubmission.set(
           create={
               "send": EmailSubmission(
                   identity_id=identity_id,
                   email_id=draft_id
               )
           },
           on_success_update_email={
               "#send": {
                   Email.mailbox_ids[drafts_id]: None,
                   Email.mailbox_ids[sent_id]: True,
                   Email.keywords[Keywords.DRAFT]: None
               }
           }
       )
   )

The server answers for the ``Email/set`` it makes as well as for the
submission, and ``response.implicit(SetResponse[Email])`` reads its answer. An
email created earlier in the same request can be sent too: its creation id
after a ``#``, such as ``email_id="#draft"``, stands for its id.
:doc:`examples` writes an email and sends it in one request.

Canceling a send
----------------

A server that can hold a send makes a submission's `.UndoStatus` ``PENDING``
until it goes, then ``FINAL``. While it is pending, setting it to ``CANCELED``
cancels the send:

.. code-block:: python

   from jmapy.capability.submission.email_submission import UndoStatus

   response = await session.execute(
       EmailSubmission.set(
           update={
               submission_id: {
                   EmailSubmission.undo_status: UndoStatus.CANCELED
               }
           }
       )
   )

Once it is ``FINAL``, the server refuses, with ``cannotUnsend``. A server that
can't hold a send makes each submission ``FINAL`` from the start.

Filters and sorting
-------------------

RFC 8621's filter conditions for submissions are class methods:
``EmailSubmission.identity_ids(...)``, ``email_ids(...)`` and
``thread_ids(...)``, which each take any number of ids; and ``before(moment)``
and ``after(moment)``, which compare `.EmailSubmission.send_at` to a
timezone-aware datetime. ``EmailSubmission.undo_status == UndoStatus.PENDING``
is the last. ``and_``, ``or_`` and ``not_`` from ``jmapy.orm`` combine them.

A query sorts by ``email_id``, ``thread_id`` or ``send_at``. RFC 8621 names the
sort by send time ``sentAt``, not ``sendAt`` as the property is, and servers
know it only by that name, so ``EmailSubmission.send_at`` and
``Comparator("sendAt")`` are sent as ``sentAt``.

When the server refuses
-----------------------

When the server refuses a ``set`` for one object, ``not_created``,
``not_updated`` or ``not_destroyed`` gives the reason, by id, as a SetError. Its
``type`` is one of RFC 8620's, such as ``invalidProperties``, or one RFC 8621
adds:

.. list-table::
   :header-rows: 1

   * - Type
     - When
   * - ``forbiddenFrom``
     - The user may not send as the email's From address, or create an identity
       for that address.
   * - ``forbiddenMailFrom``
     - The user may not send with the envelope's MAIL FROM address.
   * - ``forbiddenToSend``
     - The user may not send at all, for now.
   * - ``noRecipients``
     - The envelope, given or made from the headers, has no recipients.
   * - ``invalidRecipients``
     - Some recipients' addresses aren't valid.
   * - ``tooManyRecipients``
     - The envelope has more recipients than the server allows.
   * - ``invalidEmail``
     - The email can't be sent as it is, as its ``properties`` may say.
   * - ``cannotUnsend``
     - The send has gone, and can't be canceled.

Keeping up with changes
-----------------------

``session.state_changes(EmailSubmission)`` tells you when submissions change,
such as when a message is delivered or a read receipt comes back; then
``EmailSubmission.changes(state)`` says which. jmapy's guide to `push
<https://jmapy.github.io/jmapy/guide/push.html>`_ has the details.
