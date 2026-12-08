"""Exercise the CLI source configuration with generated content."""

import json
from io import BytesIO
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from hackerrank.client import HackerRank
from hackerrank.types import Question, QuestionChanges

from hackerrank_manifests.cli import main
from hackerrank_manifests.manifests import load_starter
from hackerrank_manifests.source import Source, load_config
from hackerrank_manifests.sync import Shard


@pytest.fixture
def tree(*, tmp_path: Path) -> Path:
    """A source tree with a generated question and an opaque template role."""
    files = {
        "settings.toml": dedent(
            text="""
            source_directory = "questions"
            guideline_directory = "build/notes"
            language_workspaces = "questions/workspaces.yml"
        """
        ),
        "prompts/base.md": "Base instructions.\n",
        "prompts/extra.md": "Use examples.\r\n",
        "questions/hackerrank-interview-template.yml": dedent(
            text="""
            version: 1
            template_id: '91'
            name: Discussion
            role_id: role-example
            questions: [guide-interviewer-guideline.yml]
        """
        ),
        "guide-interviewer-guideline.yml": dedent(
            text="""
            version: 1
            question_type: whiteboard
            questions:
              - {language: general, name: Discussion, question_id: '35'}
        """
        ),
        "build/notes/guide/general.html": "<p>Example guidance.</p>",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data=content.encode(encoding="utf-8"))
    return tmp_path


def test_check_sharding_without_built_notes(
    *, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tree / "build/notes/guide/general.html").unlink()
    main(
        argv=[
            "sync",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
            "--check-sharding",
        ]
    )
    assert capsys.readouterr().out == "true\n"


def test_publish_plan_explains_missing_template_id(
    *, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    template = tree / "questions/hackerrank-interview-template.yml"
    template.write_text(
        data=template.read_text(encoding="utf-8").replace(
            "template_id: '91'\n", ""
        ),
        encoding="utf-8",
    )
    (tree / "build/notes/guide/general.html").unlink()
    main(
        argv=[
            "sync",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
            "--plan",
        ]
    )
    assert json.loads(s=capsys.readouterr().out) == {
        "can_shard": False,
        "missing_question_ids": [],
        "missing_template_ids": [str(template)],
        "unresolved_templates": [],
        "unresolved_variants": [],
        "external_projects": [],
    }


def test_publish_plan_names_unprovisioned_variants(*, tree: Path) -> None:
    mapping = tree / "guide-interviewer-guideline.yml"
    mapping.write_text(
        data=mapping.read_text(encoding="utf-8").replace(
            ", question_id: '35'", ""
        ),
        encoding="utf-8",
    )
    plan = (
        Source(root=tree, config=load_config(path=tree / "settings.toml"))
        .publication()
        .plan()
    )
    [variant] = plan.unresolved_variants
    assert variant.manifest == mapping
    assert variant.language == "general"
    assert variant.name == "Discussion"


def test_validate_source_without_built_notes(
    *, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tree / "build/notes/guide/general.html").unlink()
    main(argv=["validate", str(tree), "--config", str(tree / "settings.toml")])
    assert (
        "Validated HackerRank question declarations" in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    argnames=("reference", "error"),
    argvalues=[
        ("questions/missing/hackerrank-question.yml", "missing"),
        (
            "../outside/hackerrank-question.yml",
            "Expected a repository-relative path",
        ),
        (
            "guide-interviewer-guideline.yml",
            "Unknown language workspace: general",
        ),
    ],
)
def test_validate_source_reports_bad_references(
    *,
    tree: Path,
    reference: str,
    error: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    template = tree / "questions/hackerrank-interview-template.yml"
    template.write_text(
        data=f"version: 1\nname: Example\nquestions: [{reference}]\n",
        encoding="utf-8",
    )
    guide = tree / "guide-interviewer-guideline.yml"
    guide.write_text(
        data=guide.read_text(encoding="utf-8").replace("whiteboard", "code"),
        encoding="utf-8",
    )
    (tree / "questions/workspaces.yml").write_text(
        data="version: 1\nlanguages: {}\n", encoding="utf-8"
    )
    with pytest.raises(SystemExit) as failure:
        main(
            argv=[
                "validate",
                str(tree),
                "--config",
                str(tree / "settings.toml"),
            ]
        )
    assert failure.value.code == 1
    assert error in capsys.readouterr().err


def test_validate_source_reports_invalid_question_assets(
    *, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    design = tree / "questions/design"
    design.mkdir()
    (design / "hackerrank-question.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            name: Design
            question_type: design
            recommended_duration: 30
            problem_statement_file: missing.html
        """
        ),
        encoding="utf-8",
    )
    project = tree / "questions/project"
    project.mkdir()
    (project / "hackerrank-question.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            name: Project
            question_type: fullstack
            recommended_duration: 30
            problem_statement: Build it.
            archive_files: [missing.py]
        """
        ),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as failure:
        main(
            argv=[
                "validate",
                str(tree),
                "--config",
                str(tree / "settings.toml"),
            ]
        )
    assert failure.value.code == 1
    errors = capsys.readouterr().err
    assert "missing.html" in errors
    assert "missing.py" in errors


@pytest.mark.parametrize(
    argnames="key",
    argvalues=["project_upload_timeout_seconds", "project_upload_timeout"],
)
def test_load_project_upload_timeout_in_seconds(
    *, tree: Path, key: str
) -> None:
    config = tree / "settings.toml"
    with config.open("a", encoding="utf-8") as settings:
        settings.write(f"{key} = 3.5\n")

    assert load_config(path=config).project_upload_timeout_seconds == 3.5


def test_publish_generated_notes_in_question_phase(*, tree: Path) -> None:
    source = Source(root=tree, config=load_config(path=tree / "settings.toml"))
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.get.return_value = Question(
        id="35",
        name="Discussion",
        type="whiteboard",
        status="active",
        recommended_duration=30,
        problem_statement="Discuss.",
    )
    source.publication().publish(client=client)
    client.questions.update_metadata.assert_called_once_with(
        question_id="35",
        changes=QuestionChanges(
            name="Discussion", internal_notes="<p>Example guidance.</p>"
        ),
    )
    client.interview_templates.update.assert_called_once_with(
        template_id="91",
        name="Discussion",
        role_id="role-example",
        scorecard_id=None,
    )
    client.interview_templates.reconcile_question_order.assert_called_once_with(
        template_id="91",
        question_ids=[35],
    )


def test_option_question_can_share_html_within_the_source_tree(
    *,
    tree: Path,
) -> None:
    (tree / "questions/hackerrank-interview-template.yml").unlink()
    question = tree / "questions/option/hackerrank-question.yml"
    question.parent.mkdir()
    (tree / "questions/statement.html").write_bytes(
        data=b"<p>Design it.</p>\r\n"
    )
    question.write_text(
        data=dedent(
            text="""\
            version: 1
            question_id: '35'
            name: Design
            question_type: design
            languages: [html]
            recommended_duration: 30
            problem_statement_file: ../statement.html
        """
        ),
        encoding="utf-8",
    )
    source = Source(root=tree, config=load_config(path=tree / "settings.toml"))
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    source.publication().publish(client=client, shard=Shard(index=1, count=2))
    assert (
        client.questions.update_metadata.call_args_list[0]
        .kwargs["changes"]
        .problem_statement
        == "<p>Design it.</p>\r\n"
    )


def test_bootstrap_generated_whiteboard_question(*, tree: Path) -> None:
    (tree / "guide-interviewer-guideline.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            question_type: whiteboard
            previews:
              - language: general
                name: Discussion
                problem_statement: Describe your design.
        """
        ),
        encoding="utf-8",
    )
    current = Question(
        id="35",
        name="Discussion",
        type="whiteboard",
        status="active",
        recommended_duration=60,
        problem_statement="Describe your design.",
    )
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.iter_all.return_value = []
    client.questions.create.return_value = current
    client.questions.wait_until_readable.return_value = current
    Source(
        root=tree,
        config=load_config(path=tree / "settings.toml"),
        adopt_by_name=False,
    ).publication().publish(client=client, create_missing=True)

    client.questions.iter_all.assert_not_called()
    assert (
        client.questions.create.call_args.kwargs["problem_statement"]
        == "Describe your design."
    )

    assert "question_id: '35'" in (
        tree / "guide-interviewer-guideline.yml"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    argnames=("prompt_files", "expected_prompt"),
    argvalues=[
        (
            "    system_prompt_files: [prompts/base.md, prompts/extra.md]\n",
            "Base instructions.\n\nUse examples.\r\n",
        ),
        ("", None),
    ],
)
def test_bootstrap_generated_project_with_workspace_and_prompt(
    *, tree: Path, prompt_files: str, expected_prompt: str | None
) -> None:
    (tree / "guide-interviewer-guideline.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            question_type: fullstack
            previews:
              - language: general
                name: Discussion
        """
        )
        + prompt_files,
        encoding="utf-8",
    )
    (tree / "questions/workspaces.yml").write_text(
        data="version: 1\nlanguages: {general: {starter: project/starter.yml, code_language: python3}}\n",
        encoding="utf-8",
    )
    project = tree / "project"
    project.mkdir()
    (project / "app.py").write_bytes(data=b"pass\n")
    (project / "starter.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            question_type: fullstack
            name: Starter
            problem_statement: Build it.
            recommended_duration: 30
            environment_name: Python
            archive_files: [app.py]
            system_prompt_files: [prompts/base.md]
        """
        ),
        encoding="utf-8",
    )
    current = Question(
        id="35",
        name="Discussion",
        type="fullstack",
        status="active",
        recommended_duration=30,
        problem_statement="Build it.",
    )
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.iter_all.return_value = []
    client.questions.create.return_value = current
    client.questions.wait_until_readable.return_value = current
    client.environments.get_by_name.return_value.id = 7
    Source(
        root=tree, config=load_config(path=tree / "settings.toml")
    ).publication().publish(client=client, create_missing=True)
    assert (
        client.questions.create.call_args.kwargs["custom_system_prompt"]
        == expected_prompt
    )
    assert client.questions.upload_project_zip.call_count == 2
    assert (
        client.questions.update_metadata.call_args.kwargs[
            "changes"
        ].internal_notes
        == "<p>Example guidance.</p>"
    )


@pytest.mark.parametrize(argnames="inventory", argvalues=[None, "[]"])
def test_missing_guideline_artifacts_prevent_remote_writes(
    *, tree: Path, inventory: str | None
) -> None:
    if inventory is None:
        (tree / "build/notes/guide/general.html").unlink()
        expected = "general.html"
    else:
        (tree / "build/notes/index.json").write_text(
            data=inventory, encoding="utf-8"
        )
        with (tree / "settings.toml").open("a", encoding="utf-8") as settings:
            settings.write('guideline_index = "build/notes/index.json"\n')
        expected = "missing guideline export notes/guide/general.html"
    source = Source(root=tree, config=load_config(path=tree / "settings.toml"))
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    with pytest.raises((OSError, ValueError), match=expected):
        source.publication().publish(client=client)
    assert not client.mock_calls


def test_reuse_starter_files_with_independent_configuration(
    *, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shared = tree / "questions/shared"
    shared.mkdir()
    (shared / "solution.py").write_bytes(data=b"pass\n")
    (shared / "hackerrank-question.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            name: Shared
            question_type: fullstack
            problem_statement: Shared question.
            recommended_duration: 30
            archive_files: [solution.py]
            configuration:
              has_webserver: false
              menu: {run: shared_command}
            """
        ),
        encoding="utf-8",
    )
    pilot = tree / "questions/pilot"
    pilot.mkdir()
    manifest = pilot / "hackerrank-question.yml"
    manifest.write_text(
        data=dedent(
            text="""\
            version: 1
            name: Pilot
            question_type: fullstack
            problem_statement: Pilot question.
            recommended_duration: 30
            archive_files_from: questions/shared/hackerrank-question.yml
            configuration:
              has_webserver: false
              menu: {run: pilot_command}
            """
        ),
        encoding="utf-8",
    )
    main(
        argv=[
            "validate",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
        ]
    )
    assert not capsys.readouterr().err
    starter = load_starter(manifest=manifest, root=tree)
    assert starter.archive is not None
    assert starter.archive.filename == "pilot.zip"
    with ZipFile(
        file=BytesIO(initial_bytes=starter.archive.content)
    ) as archive:
        assert set(archive.namelist()) == {"solution.py", "hackerrank.yml"}
        assert archive.read(name="solution.py") == b"pass\n"
        native = archive.read(name="hackerrank.yml")
        assert b"pilot_command" in native
        assert b"shared_command" not in native


@pytest.mark.parametrize(
    argnames=("fields", "expected"),
    argvalues=[
        ("archive_files_from: ../external.yml\n", "repository-relative"),
        (
            "archive_files: [solution.py]\narchive_files_from: source.yml\n",
            "Choose archive_files or archive_files_from",
        ),
        (
            "archive_files_from: hackerrank-question.yml\n",
            "declare archive_files directly",
        ),
    ],
)
def test_reject_invalid_starter_file_references(
    *, tmp_path: Path, fields: str, expected: str
) -> None:
    manifest = tmp_path / "hackerrank-question.yml"
    manifest.write_text(
        data=dedent(
            text="""\
            version: 1
            name: Pilot
            question_type: fullstack
            recommended_duration: 30
            """
        )
        + fields,
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=expected):
        load_starter(manifest=manifest, root=tmp_path)


def test_standalone_question_publishes_existing_guide_fragment(
    *, tmp_path: Path
) -> None:
    questions = tmp_path / "questions"
    questions.mkdir()
    manifest = questions / "hackerrank-question.yml"
    manifest.write_text(
        data=dedent(
            text="""\
            version: 1
            question_id: '702'
            name: Pilot
            question_type: fullstack
            problem_statement: Build it.
            recommended_duration: 30
            internal_notes_from:
              mapping: guides/example-interviewer-guideline.yml
              language: python
            """
        ),
        encoding="utf-8",
    )
    guides = tmp_path / "guides"
    guides.mkdir()
    (guides / "example-interviewer-guideline.yml").write_text(
        data=dedent(
            text="""\
            version: 1
            question_type: fullstack
            questions:
              - language: python
                question_id: '701'
                name: Original question
            """
        ),
        encoding="utf-8",
    )
    settings = tmp_path / "settings.toml"
    settings.write_text(
        data=dedent(
            text="""\
            source_directory = "questions"
            guideline_directory = "build/notes"
            guideline_source_directory = "guides"
            language_workspaces = "questions/workspaces.yml"
            """
        ),
        encoding="utf-8",
    )
    source = Source(root=tmp_path, config=load_config(path=settings))
    source.validate()
    publication = source.publication()
    assert publication.plan().can_shard

    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    with pytest.raises(FileNotFoundError, match=r"python\.html"):
        publication.publish(client=client)
    client.questions.update_metadata.assert_not_called()

    fragment = tmp_path / "build/notes/example/python.html"
    fragment.parent.mkdir(parents=True)
    notes = "<p>Shared interviewer guidance.</p>\n"
    fragment.write_text(data=notes, encoding="utf-8")

    publication.publish(client=client)
    client.questions.update_metadata.assert_called_once()
    update = client.questions.update_metadata.call_args.kwargs
    assert update["question_id"] == "702"
    assert update["changes"].internal_notes == notes
    assert update["changes"].name == "Pilot"
