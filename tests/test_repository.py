"""Exercise the same repository entry points as the command line."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from click.testing import CliRunner
from hackerrank.client import HackerRank
from hackerrank.exceptions import HackerRankError
from hackerrank.transports import TransportResponse
from hackerrank.types import Question
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from hackerrank_manifests.cli import main
from hackerrank_manifests.manifests import render_problem_statement
from hackerrank_manifests.repository import Repository
from hackerrank_manifests.source import (
    PublicationTargets,
    Source,
    SourceConfig,
)


@pytest.fixture
def declaration(*, tmp_path: Path) -> Path:
    """Create an independent repository with a project and a template."""
    project = tmp_path / "greeting"
    project.mkdir()
    (project / "app.py").write_bytes(data=b"print('hello')\n")
    (project / "private.txt").write_text(
        data="Exclude this file", encoding="utf-8"
    )
    (tmp_path / "guide.html").write_text(
        data="<p>Private guide</p>", encoding="utf-8"
    )
    question = CommentedMap(
        {
            "version": 1,
            "question_type": "fullstack",
            "name": "Greeting service",
            "problem_statement": "Greet **the caller**.",
            "problem_statement_format": "markdown",
            "recommended_duration": 30,
            "internal_notes_file": "guide.html",
            "environment_name": "Python",
            "archive_files": ["app.py"],
            "configuration": {
                "has_webserver": False,
                "menu": {"run": "python app.py"},
            },
        }
    )
    question.yaml_set_start_comment(comment="Greeting exercise")
    yaml = YAML()
    yaml.explicit_start = True
    yaml.dump(data=question, stream=project / "hackerrank-question.yml")
    YAML().dump(
        data={
            "version": 1,
            "name": "Backend interview",
            "questions": [
                {"question_id": "13"},
                {"project": "greeting/hackerrank-question.yml"},
            ],
        },
        stream=tmp_path / "hackerrank-interview-template.yml",
    )
    return tmp_path


def test_validate(*, declaration: Path) -> None:
    result = CliRunner().invoke(cli=main, args=["validate", str(declaration)])
    assert result.exit_code == 0, result.output
    assert result.stdout == "Validated 1 questions and 1 templates.\n"


def test_validate_displays_question_preparation_context(
    *, declaration: Path
) -> None:
    project = declaration / "greeting"
    (project / "app.py").unlink()

    result = CliRunner().invoke(cli=main, args=["validate", str(declaration)])

    assert result.exit_code == 1
    assert (
        f"Failed to prepare question from {project / 'hackerrank-question.yml'}"
        in result.stderr
    )


def test_reject_outside_repository(*, declaration: Path) -> None:
    template = declaration / "hackerrank-interview-template.yml"
    YAML().dump(
        data={
            "version": 1,
            "name": "Example",
            "questions": [{"project": "../../hackerrank-question.yml"}],
        },
        stream=template,
    )
    with pytest.raises(ValueError, match="repository-relative"):
        Repository.load(root=declaration)


def test_validate_archive_and_notes(*, declaration: Path) -> None:
    (project,) = Repository.load(root=declaration).questions
    assert project.changes.internal_notes == "<p>Private guide</p>"
    assert (
        project.changes.problem_statement
        == "<p>Greet <strong>the caller</strong>.</p>"
    )
    assert project.archive is not None
    with ZipFile(
        file=BytesIO(initial_bytes=project.archive.content)
    ) as archive:
        assert set(archive.namelist()) == {"app.py", "hackerrank.yml"}
        assert archive.read(name="app.py") == b"print('hello')\n"


@pytest.fixture
def publishing_client() -> MagicMock:
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    active = Question(
        id="21", name="Greeting service", type="fullstack", status="active"
    )
    client.questions.get.return_value = active
    client.questions.wait_until_readable.return_value = active
    client.questions.iter_all.return_value = []
    client.questions.create.return_value = active
    client.environments.get_by_name.return_value = SimpleNamespace(
        id=42, name="Python"
    )
    client.interview_templates.iter_all.return_value = []
    client.interview_templates.create.return_value.id = "37"
    return client


@pytest.fixture
def source(*, declaration: Path) -> Source:
    return Source(
        root=declaration,
        config=SourceConfig(
            source_directory=".",
            guideline_directory="notes",
            language_workspaces="workspaces.yml",
            publication=PublicationTargets(
                templates=["hackerrank-interview-template.yml"]
            ),
        ),
    )


def test_bootstrap_then_sync(
    *, declaration: Path, publishing_client: MagicMock, source: Source
) -> None:
    client = publishing_client
    source.publication().publish(client=client, create_missing=True)
    client.interview_templates.create.assert_called_once_with(
        name="Backend interview", role_id=None, question_ids=[13, 21]
    )
    client.environments.get_by_name.assert_called_once_with(name="Python")
    assert client.questions.create.call_args.kwargs["environment_id"] == 42
    assert (
        client.questions.upload_project_zip.call_args.kwargs["question_id"]
        == "21"
    )
    calls = [call[0] for call in client.mock_calls]
    assert calls.index("questions.upload_project_zip") < calls.index(
        "interview_templates.create"
    )
    text = (declaration / "greeting/hackerrank-question.yml").read_text(
        encoding="utf-8"
    )
    assert text.startswith(
        "---\n# Greeting exercise\nversion: 1\nquestion_id: '21'\n"
    )

    source.publication().publish(client=client)
    client.questions.create.assert_called_once()
    client.interview_templates.create.assert_called_once()
    client.interview_templates.reconcile_question_order.assert_called_with(
        template_id="37", question_ids=[13, 21]
    )


@pytest.mark.parametrize(
    argnames=("operation", "context"),
    argvalues=[
        ("wait_until_readable", "Failed to verify visibility of question 21"),
        (
            "upload_project_zip",
            "Failed to upload project archive for question 21",
        ),
        (
            "update_metadata",
            "Failed to update metadata for question 21 after the project archive upload succeeded",
        ),
    ],
)
def test_retries_partial_publication_using_recorded_id(
    *,
    declaration: Path,
    publishing_client: MagicMock,
    source: Source,
    operation: str,
    context: str,
) -> None:
    action = getattr(publishing_client.questions, operation)
    action.side_effect = HackerRankError(
        response=TransportResponse(status_code=503, headers={}, content=b"")
    )
    manifest = declaration / "greeting/hackerrank-question.yml"

    with pytest.raises(HackerRankError) as failure:
        source.publication().publish(
            client=publishing_client, create_missing=True
        )

    assert failure.value.__notes__ == [
        context,
        f"Question manifest: {manifest}",
    ]
    assert "question_id: '21'" in manifest.read_text(encoding="utf-8")
    publishing_client.interview_templates.create.assert_not_called()

    action.side_effect = None
    source.publication().publish(client=publishing_client, create_missing=True)

    publishing_client.questions.create.assert_called_once()
    publishing_client.questions.wait_until_readable.assert_called_once()
    assert (
        publishing_client.questions.upload_project_zip.call_args.kwargs[
            "question_id"
        ]
        == "21"
    )
    assert (
        publishing_client.questions.update_metadata.call_args.kwargs[
            "question_id"
        ]
        == "21"
    )
    publishing_client.interview_templates.create.assert_called_once()


def test_design_html_files(*, tmp_path: Path) -> None:
    """Load standalone design content from files without building an archive."""
    design = tmp_path / "design"
    design.mkdir()
    statement = b"<p>Design a page.</p>\r\n"
    notes = b"<p>Review the responsive layout.</p>\r\n"
    (design / "statement.html").write_bytes(data=statement)
    (design / "notes.html").write_bytes(data=notes)
    YAML().dump(
        data={
            "version": 1,
            "question_type": "design",
            "name": "Responsive layout",
            "languages": ["html", "css"],
            "recommended_duration": 20,
            "problem_statement_file": "statement.html",
            "internal_notes_file": "notes.html",
        },
        stream=design / "hackerrank-question.yml",
    )
    (question,) = Repository.load(root=tmp_path).questions
    assert question.changes.problem_statement == statement.decode(
        encoding="utf-8"
    )
    assert question.changes.internal_notes == notes.decode(encoding="utf-8")
    assert question.archive is None


def test_render_problem_statement_treats_raw_html_as_text() -> None:
    """Markdown formatting preserves markup as literal text when requested."""
    text = "**Example** <b>HTML</b>"
    assert render_problem_statement(statement=text) == text
    assert (
        render_problem_statement(statement=text, format="markdown")
        == "<p><strong>Example</strong> &lt;b&gt;HTML&lt;/b&gt;</p>"
    )


def test_archive_command_outputs_zip(*, declaration: Path) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=[
            "archive",
            str(declaration / "greeting/hackerrank-question.yml"),
        ],
    )
    assert result.exit_code == 0, result.output
    with ZipFile(file=BytesIO(initial_bytes=result.stdout_bytes)) as archive:
        assert set(archive.namelist()) == {"app.py", "hackerrank.yml"}
