jmapy-submission
================

The JMAP Submission capability (RFC 8621, sections 6 and 7) for `jmapy
<https://jmapy.github.io/jmapy/>`_, the asyncio JMAP client, and its mail
capability, `jmapy-mail <https://jmapy.github.io/jmapy-mail/>`_. It adds the
data types for sending email, `.Identity` and `.EmailSubmission`, with their
methods, filters and models, typed like the rest of jmapy.

.. code-block:: python

   async with start_session(
       login,
       MailCapability,
       SubmissionCapability
   ) as session:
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
                       Email.mailbox_ids[sent_id]: True
                   }
               }
           )
       )

That sends a draft and, once it has gone, moves it from Drafts to Sent.

Install
-------

.. code-block:: console

   $ pip install jmapy-submission

This installs jmapy and jmapy-mail too, and ``uv add jmapy-submission`` works
the same. It needs Python 3.12 or later, and installs as
``jmapy.capability.submission``.

.. toctree::
   :maxdepth: 2

   usage
   examples
   api

.. toctree::
   :caption: Other jmapy packages

   jmapy <https://jmapy.github.io/jmapy/>
   jmapy-mail <https://jmapy.github.io/jmapy-mail/>
   jmapy-vacationresponse <https://jmapy.github.io/jmapy-vacationresponse/>
   jmapy-mdn <https://jmapy.github.io/jmapy-mdn/>
   jmapy-quota <https://jmapy.github.io/jmapy-quota/>
   jmapy-contacts <https://jmapy.github.io/jmapy-contacts/>
   jmapy-sieve <https://jmapy.github.io/jmapy-sieve/>
   jmapy-stalwart <https://jmapy.github.io/jmapy-stalwart/>
