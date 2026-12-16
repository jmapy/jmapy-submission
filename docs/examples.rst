Examples
========

Each example runs in a session started as in :doc:`usage`, with these imports:

.. code-block:: python

   from datetime import UTC, datetime, timedelta

   from jmapy.capability.mail import Email, Mailbox
   from jmapy.capability.mail.email import (
       EmailAddress,
       EmailBodyPart,
       EmailBodyValue,
       Keywords
   )
   from jmapy.orm import SetResponse
   from jmapy.orm.filtering import Comparator

   from jmapy.capability.submission import EmailSubmission, Identity
   from jmapy.capability.submission.email_submission import (
       Address,
       Envelope,
       UndoStatus
   )

Find the identity and the mailboxes
-----------------------------------

.. code-block:: python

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

An account has an identity for its own address, and may have more, such as
aliases. The other examples send as ``identity``, and file what they send in the
mailbox whose role is ``"sent"``.

Write an email and send it
--------------------------

.. code-block:: python

   draft = Email(
       mailbox_ids={drafts_id: True},
       keywords={Keywords.DRAFT: True, Keywords.SEEN: True},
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
                       Email.mailbox_ids[sent_id]: True,
                       Email.keywords[Keywords.DRAFT]: None
                   }
               }
           )
       )
   )
   _, sending = response.expect_all()
   assert sending.created is not None
   submission_id = sending.created["send"].id
   filed = response.implicit(SetResponse[Email])
   print("Filed in Sent:", filed.updated)

It is one request. ``Email.set`` saves the email in Drafts, and ``"#draft"``
stands for its id in the ``EmailSubmission.set`` that sends it. Once it has
gone, the server moves it to Sent and clears its ``$draft`` keyword, and
``response.implicit`` reads its answer for that. If the server refuses to send
it, ``sending.not_created["send"]`` says why, and the email stays in Drafts.

To destroy the email once it has gone, rather than keep it, pass
``on_success_destroy_email=["#send"]`` instead.

See how sending went
--------------------

.. code-block:: python

   response = await session.execute(
       EmailSubmission.get(
           [submission_id]
       )
   )
   (submission,) = response.expect_first().list
   print(submission.undo_status, submission.send_at)
   for address, status in (submission.delivery_status or {}).items():
       print(address, status.delivered, status.smtp_reply)

``delivered`` is ``QUEUED`` while the message waits in the server's queue, then
``YES`` once it has reached the recipient's mail store, or ``NO`` if it
couldn't. ``delivery_status`` is None from a server that doesn't track delivery.
The delivery and read reports that came back are blobs, in ``dsn_blob_ids`` and
``mdn_blob_ids``, which ``session.download`` fetches.

Send later, and cancel
----------------------

.. code-block:: python

   envelope = Envelope(
       mail_from=Address(
           email=identity.email,
           parameters={"HOLDFOR": "3600"}
       ),
       rcpt_to=[Address(email="bob@example.com")]
   )
   response = await session.execute(
       EmailSubmission.set(
           create={
               "later": EmailSubmission(
                   identity_id=identity.id,
                   email_id=draft_id,
                   envelope=envelope
               )
           }
       )
   )
   created = response.expect_first().created
   assert created is not None
   later_id = created["later"].id

   response = await session.execute(
       EmailSubmission.set(
           update={
               later_id: {
                   EmailSubmission.undo_status: UndoStatus.CANCELED
               }
           }
       )
   )
   canceled = response.expect_first()
   if canceled.not_updated:
       print("Too late:", canceled.not_updated[later_id].type)

``draft_id`` is an email in Drafts, saved as above. ``HOLDFOR`` asks the server
to hold the message for that many seconds, by the FUTURERELEASE extension of
RFC 4865, which a server has when its account settings' ``submission_extensions``
name it, up to their ``max_delayed_send``. With an envelope, the server sends to
its recipients, whatever the headers say. Until the message goes, its
submission is ``PENDING``; once canceled, the message goes to no one.

List what was sent this week
----------------------------

.. code-block:: python

   week_ago = datetime.now(UTC) - timedelta(days=7)
   response = await session.execute(
       EmailSubmission.query(
           filter=EmailSubmission.after(week_ago),
           sort=[
               Comparator(
                   EmailSubmission.send_at.attr_name,
                   is_ascending=False
               )
           ]
       ).then(
           lambda found: EmailSubmission.get(found.ids)
       )
   )
   _, submissions = response.expect_all()
   for submission in submissions.list:
       print(submission.send_at, submission.email_id, submission.undo_status)

The newest come first. For the sends still waiting instead, filter on
``EmailSubmission.undo_status == UndoStatus.PENDING``; for those of one email or
thread, on ``EmailSubmission.email_ids(email_id)`` or
``EmailSubmission.thread_ids(thread_id)``.

Add an identity with a signature
--------------------------------

.. code-block:: python

   response = await session.execute(
       Identity.set(
           create={
               "support": Identity(
                   email="support@example.com",
                   name="Example Support",
                   reply_to=[EmailAddress(email="help@example.com")],
                   text_signature="-- \nExample Support"
               )
           }
       )
   )
   result = response.expect_first()
   if result.not_created:
       print("Refused:", result.not_created["support"].type)

The server refuses an address the user may not send from, with
``forbiddenFrom``. ``Identity.set(update=...)`` changes an identity's name,
reply-to and bcc addresses and signatures, but not its address. ``destroy``
removes one, unless its ``may_delete`` is False, as it may be for the account's
own address.
