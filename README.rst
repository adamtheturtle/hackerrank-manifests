HackerRank Manifests
===================

Publish questions, starter projects, private interviewer notes, and ordered
interview templates to your HackerRank for Work account from versioned YAML.

Install the wheel from the
`GitHub release <https://github.com/adamtheturtle/hackerrank-manifests/releases/latest>`_
with ``uv tool install <wheel-url>`` or ``pip install <wheel-url>``.
Run against a directory containing declarations::

    hackerrank-manifests validate ./interviews
    hackerrank-manifests sync ./interviews

Validation runs offline and checks starter files, note files, prompts, and
template references. Sync reads the token from ``HACKERRANK_API_TOKEN``.
It updates records whose IDs are present. Pass ``--create-missing`` to create
missing records or adopt an unambiguous exact-name match, and review and
commit the IDs written into the YAML. Run bootstrap serially for each account.
Templates publish after questions succeed. No remote records are deleted.

A directory can contain a ``hackerrank-question.yml`` and its starter files:

.. code-block:: yaml

   version: 1
   question_type: fullstack
   name: Greeting service
   problem_statement: Implement the greeting endpoint.
   recommended_duration: 30
   environment_name: Python
   archive_files:
     - app.py
   configuration:
     has_webserver: true
     menu:
       run: python app.py

Use the environment name displayed in your account for creation. Existing
projects keep their environment. The optional ``question_id`` is a quoted
numeric ID. Use ``problem_statement_format: markdown`` for CommonMark,
``internal_notes_file`` for pre-rendered private notes, and
``system_prompt_files`` for optional prompt fragments. Paths for notes and
prompts are relative to the repository. Alternatively, use ``problem_statement_file`` to
read the statement from a file in the question directory. Design questions
with a statement file also read their optional notes from the question
directory. Archive paths are relative to the
question manifest and list the exact files candidates receive. Use an
existing native ``hackerrank.yml`` in the archive or set ``has_webserver``
to generate one from the declared menu, scoring, and default files.

A ``hackerrank-interview-template.yml`` lists question manifest paths
relative to the repository root or quoted IDs of independently managed
questions, in interview order:

.. code-block:: yaml

   version: 1
   name: Backend interview
   questions:
     - greeting/hackerrank-question.yml
     - question_id: "123456"

Optional template fields include ``template_id``, ``role_id``,
``scorecard_id``, and ``shared_teams``. Each sharing entry takes a
``name`` and a ``role`` of ``viewer`` or ``editor``.

Python applications can use ``hackerrank_manifests.repository.Repository`` and
pass their own ``hackerrank.client.HackerRank`` instance to ``publish()``.
For a custom manifest format, use the prepared question and template
operations in ``hackerrank_manifests.publishing`` directly.

Custom publishing workflows
---------------------------

Python integrations that generate question content can build a
``hackerrank_manifests.sync.Publication`` from local question paths and a
sequence of ``TemplatePublication`` objects. Provide the question preparation
callback and any ``QuestionVariant`` callbacks. The publication checks which
references have IDs, assigns updates to shards, and keeps template writes
in a separate phase. Use ``run_publication_cli()`` to expose serial publishing,
``--check-sharding``, ``--question-shard INDEX COUNT``, and
``--templates-only``. Build custom content before running a publishing phase
that needs it.


GitHub Actions
--------------

Use the reusable workflow to validate on pull requests and publish on pushes
to your default branch. Configure ``HACKERRANK_API_TOKEN`` as a repository
secret. Use local bootstrap to record IDs before enabling automated
publication.

.. code-block:: yaml

   name: Interview manifests
   on:
     pull_request:
     push:
       branches: [main]
   permissions:
     contents: read
   jobs:
     manifests:
       uses: adamtheturtle/hackerrank-manifests/.github/workflows/manifests.yml@2026.12.4.5
       with:
         directory: interviews
         publish: ${{ github.event_name == 'push' }}
       secrets:
         HACKERRANK_API_TOKEN: ${{ secrets.HACKERRANK_API_TOKEN }}

Development::

    uv sync --locked
    uv run --locked pytest
    uv run --locked prek run --all-files
