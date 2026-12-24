HackerRank Manifests
====================

Publish questions, starter projects, private interviewer notes, and ordered interview templates to your HackerRank for Work account from versioned YAML.

Install the wheel from the `GitHub release <https://github.com/adamtheturtle/hackerrank-manifests/releases/latest>`_ with ``uv tool install <wheel-url>`` or ``pip install <wheel-url>``.
Run against a directory containing declarations::

    hackerrank-manifests validate ./interviews
    hackerrank-manifests sync ./interviews --config ./interviews/publishing.toml

Validation runs offline and checks starter files, note files, prompts, and template references.
Sync reads the token from ``HACKERRANK_API_TOKEN``.
It updates records whose IDs are present.
Pass ``--create-missing`` to create missing records or adopt an unambiguous exact-name match, and review and commit the IDs written into the YAML.
Run bootstrap serially for each account.
Use ``--adopt-by-name`` to allow exact name matches explicitly or ``--no-adopt-by-name`` to use only recorded IDs and newly created records.
Both options apply to projects, generated variants, and templates.
Templates publish after questions succeed.
No remote records are deleted.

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

Use the environment name displayed in your account for creation.
Existing projects keep their environment.
The optional ``question_id`` is a quoted numeric ID.
Use ``problem_statement_format: markdown`` for CommonMark, ``internal_notes_file`` for pre-rendered private notes, and ``system_prompt_files`` for optional prompt fragments.
Paths for notes and prompts are relative to the repository.
Alternatively, use ``problem_statement_file`` to read the statement from a file in the question directory.
Design questions with a statement file also read their optional notes from the question directory.
Archive paths are relative to the question manifest and list the exact files candidates receive.
To reuse a starter, set ``archive_files_from`` to the repository-relative path of a question manifest that declares ``archive_files`` directly.
This reuses its file list and the directory those files come from.
The consuming manifest supplies the question settings and any generated native configuration.
For ``archive`` and ``validate-project``, pass ``--root`` if running from outside the repository root.

Use an existing native ``hackerrank.yml`` in the archive or set ``has_webserver`` to generate one from the declared menu, scoring, and default files.

A ``hackerrank-interview-template.yml`` lists question manifest paths relative to the repository root or quoted IDs of independently managed questions, in interview order:

.. code-block:: yaml

   version: 1
   name: Backend interview
   questions:
     - project: greeting/hackerrank-question.yml
     - question_id: "123456"

Optional template fields include ``template_id``, ``role_id``, ``scorecard_id``, and ``shared_teams``.
Each sharing entry takes a ``name`` and a ``role`` of ``viewer`` or ``editor``.

Python applications can use ``hackerrank_manifests.repository.Repository`` and pass their own ``hackerrank.client.HackerRank`` instance to ``publish()``.
For a custom manifest format, use the prepared question and template operations in ``hackerrank_manifests.publishing`` directly.

Configured source trees
-----------------------

Use ``hackerrank-manifests sync --config publishing.toml`` with a TOML file containing these repository-relative paths:

.. code-block:: toml

   source_directory = "questions"
   guideline_directory = "build/notes"
   language_workspaces = "questions/workspaces.yml"

   [publication]
   templates = ["questions/hackerrank-interview-template.yml"]
   standalone_questions = ["questions/practice/hackerrank-question.yml"]

The publication table lists the templates to sync and any questions to publish outside those templates.
The question phase also includes projects referenced directly or through selected guideline variants.
Archive and workspace starters used as inputs do not become publication targets.
Local validation and inspection still discover manifests for review.

Template entries identify their reference type explicitly.
Use ``project`` for a single question manifest, ``question_id`` for an independently managed record, or ``guideline`` with ``languages`` for generated variants:

.. code-block:: yaml

   questions:
     - project: questions/practice/hackerrank-question.yml
     - guideline: guides/example-interviewer-guideline.yml
       languages: [python]
     - guideline: guides/another-interviewer-guideline.yml
       languages: all

Set ``require_guideline_coverage = true`` in ``[publication]`` to have ``hackerrank-manifests validate --config publishing.toml`` require each ``questions`` variant under ``guideline_source_directory`` to be selected by at least one configured publication template.
A template's language selection determines which variants it covers.
Local ``previews`` are excluded from this requirement.

A language list sets the variant order.
Use ``all`` to keep the mapping's declaration order.
Replace bare paths in existing templates with the matching explicit entry when updating the publication configuration.

Set ``require_question_ids = true`` at the top level to have ``hackerrank-manifests validate --config publishing.toml`` require recorded question IDs in the publication targets and in declarations discovered under ``source_directory`` and ``guideline_source_directory``.
This includes guide previews and project manifests beside guides.
Create a question in HackerRank and record the assigned ID before adding its declaration.

Set ``require_fullstack_system_prompts = true`` at the top level to have ``validate --config publishing.toml`` require ``system_prompt_files`` for fullstack declarations in ``source_directory`` and ``guideline_source_directory``, including their resolved guideline variants.
A guideline variant linked to a project uses that project's prompt files.

Combined system prompts are limited to 40,000 characters by default.
Set ``system_prompt_max_chars`` to a positive integer in the publishing TOML to override the limit for validation and publishing.
Pass the same file to ``prompt --config publishing.toml`` to apply the limit when inspecting prompts.

Set ``project_upload_timeout_seconds`` to override the SDK timeout for uploading project ZIP files.

Templates can refer to a ``*-interviewer-guideline.yml`` mapping with ``question_type``, ``questions`` with recorded IDs, and ``previews`` resolved by name.
Link a project using ``language`` and ``project`` in a question entry.
The generated HTML lives at ``<mapping-stem>/<language>.html`` under the guideline directory, with the ``-interviewer-guideline`` suffix removed.

A standalone question can reuse generated interviewer notes through ``internal_notes_from``.
The mapping path is relative to the repository and the language selects its HTML fragment.

.. code-block:: yaml

   internal_notes_from:
     mapping: guides/example-interviewer-guideline.yml
     language: python

This supplies just the notes for the standalone question.
Build the guideline artifacts before publishing.
The reference can be validated before the artifacts are built.

A workspace supplies a starter manifest and a code-editor language.
Set ``problem_statement`` on each variant that needs to be created without a project starter.
A variant with a project starter can use the statement in that starter's manifest.
List ``system_prompt_files`` on each question or variant that needs a system prompt.
Paths are relative to the repository and fragments are read in the order declared.

Run ``sync --config publishing.toml --plan`` for a JSON report of missing question and template IDs, unresolved template references, and projects outside the question phase.
Planning only reads declarations and works before building HTML or setting a token.

Set ``guideline_source_directory`` to preserve source subdirectories in the expected HTML paths.
Set ``guideline_index`` to the Sphinx ``interviewer-guidelines/index.json`` to require those paths in the export inventory.
The publisher checks the required fragments before any writes.
Standalone ``publish-guidelines`` reads the same inventory from the configuration.

Run ``sync --config publishing.toml --check-sharding`` to print the sharding decision without credentials or generated HTML.
Run ``--question-shard INDEX COUNT`` in parallel, then ``--templates-only``.
Use serial ``--create-missing`` when question or template identities need to be recorded.

Run ``validate --config publishing.toml`` to check the source manifests, archives, prompts, template references, and workspace starters offline.

Run ``hackerrank-manifests archive <question-manifest>`` to write the same configured starter ZIP to standard output without credentials.

Run ``hackerrank-manifests validate-project <question-manifest>`` to extract that archive to a temporary ``challenge/`` directory and execute its Install and Test commands in Bash.
On POSIX, use ``--ready-command`` to also start Run and poll a project-specific shell check until it succeeds or 60 seconds pass.
Use trusted manifests because their menu commands execute locally.

Use ``inspect --source-directory questions --guides guides`` to read resolved question, template, and guideline metadata as JSON.
Paths are relative to the repository root.
The ``prompt`` command returns the composed prompt, its first fragment, and the linked starter path for a question or guideline language.
Use ``prompt --output configured``, ``--output baseline``, or ``--output project`` to write that value directly to standard output without an added newline.
A missing value produces empty output.
``--exclude-from-baseline PATH`` omits one declared prompt fragment after the first, and is available with both JSON and raw output.

In Python, call ``hackerrank_manifests.inspection.inspect_manifests()`` with the repository root and absolute source and guide paths.
It returns a typed ``ManifestIndex`` with ``template_questions()`` for expanding template references in order.
Use ``inspection.inspect_prompt()`` for the selected prompt and ``hackerrank_manifests.manifests.load_starter()`` for project settings and archive bytes.
These functions run without account credentials or generated HTML.

Pass the resolved mappings you plan to use together to ``hackerrank_manifests.guidelines.validate_guideline_question_ids()`` to check for duplicate question IDs before rendering or publishing.
The validator ignores previews and questions awaiting an ID.

Run ``publish-guidelines --config publishing.toml`` to update the metadata and notes of recorded guideline variants in the selected templates.
Use ``orphans --source-directory questions`` to report active account records whose name matches a declaration and whose ID differs from the recorded ID.
Pass ``--delete-templates`` only after confirming the reported templates are unused.
Both commands use ``HACKERRANK_API_TOKEN``.

Custom publishing workflows
---------------------------

Python integrations that generate question content can build a ``hackerrank_manifests.sync.Publication`` from local question paths and a sequence of ``TemplatePublication`` objects.
Provide the question preparation callback and any ``QuestionVariant`` callbacks.
The publication checks which references have IDs, assigns updates to shards, and keeps template writes in a separate phase.
Use ``run_publication_cli()`` to expose serial publishing, ``--check-sharding``, ``--question-shard INDEX COUNT``, and ``--templates-only``.
Build custom content before running a publishing phase that needs it.


GitHub Actions
--------------

Use the reusable workflow to validate on pull requests and publish on pushes to your default branch.
Configure ``HACKERRANK_API_TOKEN`` as a repository secret.
Use local bootstrap to record IDs before enabling automated publication.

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
       uses: adamtheturtle/hackerrank-manifests/.github/workflows/manifests.yml@2026.12.6
       with:
         directory: interviews
         publish: ${{ github.event_name == 'push' }}
       secrets:
         HACKERRANK_API_TOKEN: ${{ secrets.HACKERRANK_API_TOKEN }}

The test suite requires Bash on ``PATH``.
On Windows, use Git Bash
from Git for Windows. To run the development checks::

    uv sync --locked
    uv run --locked pytest
    uv run --locked prek run --all-files
