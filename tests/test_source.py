"""Exercise the CLI source configuration with generated content."""

import json
from io import BytesIO
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from click.testing import CliRunner
from hackerrank.client import HackerRank
from hackerrank.types import Question, QuestionChanges
from ruamel.yaml import YAML

from hackerrank_manifests.cli import main
from hackerrank_manifests.inspection import inspect_manifests
from hackerrank_manifests.manifests import load_starter
from hackerrank_manifests.source import PublicationTargets, Source, load_config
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
            publication = { templates = ["questions/hackerrank-interview-template.yml"] }
        """
        ),
        "prompts/base.md": "Base instructions.\n",
        "prompts/extra.md": "Use examples.\r\n",
        "build/notes/guide/general.html": "<p>Example guidance.</p>",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data=content.encode(encoding="utf-8"))
    (tmp_path / "questions").mkdir()
    yaml = YAML()
    yaml.dump(
        data={
            "version": 1,
            "template_id": "91",
            "name": "Discussion",
            "role_id": "role-example",
            "questions": [
                {
                    "guideline": "guide-interviewer-guideline.yml",
                    "languages": "all",
                }
            ],
        },
        stream=tmp_path / "questions/hackerrank-interview-template.yml",
    )
    yaml.dump(
        data={
            "version": 1,
            "question_type": "whiteboard",
            "questions": [
                {
                    "language": "general",
                    "name": "Discussion",
                    "question_id": "35",
                },
            ],
        },
        stream=tmp_path / "guide-interviewer-guideline.yml",
    )
    return tmp_path


@pytest.mark.parametrize(
    argnames=("recorded_template_id", "expected"),
    argvalues=[(True, "true"), (False, "false")],
)
def test_check_sharding_without_built_notes_or_credentials(
    *, tree: Path, recorded_template_id: bool, expected: str
) -> None:
    if not recorded_template_id:
        template = tree / "questions/hackerrank-interview-template.yml"
        yaml = YAML()
        data = yaml.load(stream=template)
        del data["template_id"]
        yaml.dump(data=data, stream=template)
    (tree / "build/notes/guide/general.html").unlink()
    result = CliRunner().invoke(
        cli=main,
        args=[
            "sync",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
            "--check-sharding",
        ],
        env={"HACKERRANK_API_TOKEN": None},
    )
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{expected}\n"


def test_publish_plan_explains_missing_template_id(*, tree: Path) -> None:
    template = tree / "questions/hackerrank-interview-template.yml"
    yaml = YAML()
    data = yaml.load(stream=template)
    del data["template_id"]
    yaml.dump(data=data, stream=template)
    (tree / "build/notes/guide/general.html").unlink()
    result = CliRunner().invoke(
        cli=main,
        args=[
            "sync",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
            "--plan",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(s=result.stdout) == {
        "can_shard": False,
        "missing_question_ids": [],
        "missing_template_ids": [str(template)],
        "unresolved_templates": [],
        "unresolved_variants": [],
        "external_projects": [],
    }


def test_publish_plan_names_unprovisioned_variants(*, tree: Path) -> None:
    mapping = tree / "guide-interviewer-guideline.yml"
    yaml = YAML()
    data = yaml.load(stream=mapping)
    del data["questions"][0]["question_id"]
    yaml.dump(data=data, stream=mapping)
    plan = (
        Source(root=tree, config=load_config(path=tree / "settings.toml"))
        .publication()
        .plan()
    )
    [variant] = plan.unresolved_variants
    assert variant.manifest == mapping
    assert variant.language == "general"
    assert variant.name == "Discussion"


def test_validate_source_without_built_notes(*, tree: Path) -> None:
    (tree / "build/notes/guide/general.html").unlink()
    result = CliRunner().invoke(
        cli=main,
        args=["validate", str(tree), "--config", str(tree / "settings.toml")],
    )
    assert result.exit_code == 0, result.output
    assert "Validated HackerRank question declarations" in result.stdout


@pytest.mark.parametrize(argnames="require_ids", argvalues=[False, True])
def test_validate_can_require_recorded_question_ids(
    *, tree: Path, require_ids: bool
) -> None:
    config = tree / "settings.toml"
    config.write_text(
        data=config.read_text(encoding="utf-8")
        + '\nguideline_source_directory = "."\n'
        + f"require_question_ids = {str(require_ids).lower()}\n",
        encoding="utf-8",
    )
    yaml = YAML()
    project_manifest = {
        "version": 1,
        "question_type": "whiteboard",
        "name": "New question",
        "problem_statement": "Discuss the design.",
        "recommended_duration": 30,
    }
    for directory in (tree / "questions/project", tree / "beside-guide"):
        directory.mkdir()
        yaml.dump(
            data=project_manifest, stream=directory / "hackerrank-question.yml"
        )

    mapping = tree / "guide-interviewer-guideline.yml"
    guide = yaml.load(stream=mapping)
    del guide["questions"][0]["question_id"]
    yaml.dump(data=guide, stream=mapping)
    yaml.dump(
        data={
            "version": 1,
            "question_type": "whiteboard",
            "previews": [{"language": "draft", "name": "Local draft"}],
        },
        stream=tree / "unreferenced-interviewer-guideline.yml",
    )

    result = CliRunner().invoke(
        cli=main,
        args=["validate", str(tree), "--config", str(config)],
        env={"HACKERRANK_API_TOKEN": None},
    )

    if require_ids:
        assert result.exit_code == 1
        assert "Missing HackerRank question_id" in result.stderr
        assert "questions/project/hackerrank-question.yml" in result.stderr
        assert "beside-guide/hackerrank-question.yml" in result.stderr
        assert (
            result.stderr.count("guide-interviewer-guideline.yml (general)")
            == 1
        )
        assert (
            "unreferenced-interviewer-guideline.yml (draft)" in result.stderr
        )
    else:
        assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    argnames=("reference", "error"),
    argvalues=[
        ({"project": "questions/missing/hackerrank-question.yml"}, "missing"),
        (
            {"project": "../outside/hackerrank-question.yml"},
            "Expected a repository-relative path",
        ),
        (
            {
                "guideline": "guide-interviewer-guideline.yml",
                "languages": "all",
            },
            "Unknown language workspace: general",
        ),
    ],
)
def test_validate_source_reports_bad_references(
    *,
    tree: Path,
    reference: dict[str, str],
    error: str,
) -> None:
    template = tree / "questions/hackerrank-interview-template.yml"
    yaml = YAML()
    yaml.dump(
        data={"version": 1, "name": "Example", "questions": [reference]},
        stream=template,
    )
    guide = tree / "guide-interviewer-guideline.yml"
    data = yaml.load(stream=guide)
    data["question_type"] = "code"
    yaml.dump(data=data, stream=guide)
    yaml.dump(
        data={"version": 1, "languages": {}},
        stream=tree / "questions/workspaces.yml",
    )
    result = CliRunner().invoke(
        cli=main,
        args=[
            "validate",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
        ],
    )
    assert result.exit_code == 1
    assert error in result.stderr


def test_validate_source_reports_invalid_question_assets(
    *, tree: Path
) -> None:
    design = tree / "questions/design"
    design.mkdir()
    YAML().dump(
        data={
            "version": 1,
            "name": "Design",
            "question_type": "design",
            "recommended_duration": 30,
            "problem_statement_file": "missing.html",
        },
        stream=design / "hackerrank-question.yml",
    )
    project = tree / "questions/project"
    project.mkdir()
    YAML().dump(
        data={
            "version": 1,
            "name": "Project",
            "question_type": "fullstack",
            "recommended_duration": 30,
            "problem_statement": "Build it.",
            "archive_files": ["missing.py"],
        },
        stream=project / "hackerrank-question.yml",
    )
    result = CliRunner().invoke(
        cli=main,
        args=[
            "validate",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
        ],
    )
    assert result.exit_code == 1
    errors = result.stderr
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
    YAML().dump(
        data={
            "version": 1,
            "question_id": "35",
            "name": "Design",
            "question_type": "design",
            "languages": ["html"],
            "recommended_duration": 30,
            "problem_statement_file": "../statement.html",
        },
        stream=question,
    )
    settings = load_config(path=tree / "settings.toml")
    settings.publication = PublicationTargets(
        standalone_questions=[question.relative_to(tree).as_posix()]
    )
    source = Source(root=tree, config=settings)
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
    YAML().dump(
        data={
            "version": 1,
            "question_type": "whiteboard",
            "previews": [
                {
                    "language": "general",
                    "name": "Discussion",
                    "problem_statement": "Describe your design.",
                },
            ],
        },
        stream=tree / "guide-interviewer-guideline.yml",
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
            ["prompts/base.md", "prompts/extra.md"],
            "Base instructions.\n\nUse examples.\r\n",
        ),
        (None, None),
    ],
)
def test_bootstrap_generated_project_with_workspace_and_prompt(
    *, tree: Path, prompt_files: list[str] | None, expected_prompt: str | None
) -> None:
    preview: dict[str, str | list[str]] = {
        "language": "general",
        "name": "Discussion",
    }
    if prompt_files is not None:
        preview["system_prompt_files"] = prompt_files
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "previews": [preview],
        },
        stream=tree / "guide-interviewer-guideline.yml",
    )
    YAML().dump(
        data={
            "version": 1,
            "languages": {
                "general": {
                    "starter": "project/starter.yml",
                    "code_language": "python3",
                }
            },
        },
        stream=tree / "questions/workspaces.yml",
    )
    project = tree / "project"
    project.mkdir()
    (project / "app.py").write_bytes(data=b"pass\n")
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "name": "Starter",
            "problem_statement": "Build it.",
            "recommended_duration": 30,
            "environment_name": "Python",
            "archive_files": ["app.py"],
            "system_prompt_files": ["prompts/base.md"],
        },
        stream=project / "starter.yml",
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
    *, tree: Path
) -> None:
    shared = tree / "questions/shared"
    shared.mkdir()
    (shared / "solution.py").write_bytes(data=b"pass\n")
    YAML().dump(
        data={
            "version": 1,
            "name": "Shared",
            "question_type": "fullstack",
            "problem_statement": "Shared question.",
            "recommended_duration": 30,
            "archive_files": ["solution.py"],
            "configuration": {
                "has_webserver": False,
                "menu": {"run": "shared_command"},
            },
        },
        stream=shared / "hackerrank-question.yml",
    )
    pilot = tree / "questions/pilot"
    pilot.mkdir()
    manifest = pilot / "hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "name": "Pilot",
            "question_type": "fullstack",
            "problem_statement": "Pilot question.",
            "recommended_duration": 30,
            "archive_files_from": "questions/shared/hackerrank-question.yml",
            "configuration": {
                "has_webserver": False,
                "menu": {"run": "pilot_command"},
            },
        },
        stream=manifest,
    )
    result = CliRunner().invoke(
        cli=main,
        args=[
            "validate",
            str(tree),
            "--config",
            str(tree / "settings.toml"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert not result.stderr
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
        ({"archive_files_from": "../external.yml"}, "repository-relative"),
        (
            {
                "archive_files": ["solution.py"],
                "archive_files_from": "source.yml",
            },
            "Choose archive_files or archive_files_from",
        ),
        (
            {"archive_files_from": "hackerrank-question.yml"},
            "declare archive_files directly",
        ),
    ],
)
def test_reject_invalid_starter_file_references(
    *, tmp_path: Path, fields: dict[str, str | list[str]], expected: str
) -> None:
    manifest = tmp_path / "hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "name": "Pilot",
            "question_type": "fullstack",
            "recommended_duration": 30,
            **fields,
        },
        stream=manifest,
    )
    with pytest.raises(ValueError, match=expected):
        load_starter(manifest=manifest, root=tmp_path)


def test_standalone_question_publishes_existing_guide_fragment(
    *, tmp_path: Path
) -> None:
    questions = tmp_path / "questions"
    questions.mkdir()
    manifest = questions / "hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_id": "702",
            "name": "Pilot",
            "question_type": "fullstack",
            "problem_statement": "Build it.",
            "recommended_duration": 30,
            "internal_notes_from": {
                "mapping": "guides/example-interviewer-guideline.yml",
                "language": "python",
            },
        },
        stream=manifest,
    )
    guides = tmp_path / "guides"
    guides.mkdir()
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "questions": [
                {
                    "language": "python",
                    "question_id": "701",
                    "name": "Original question",
                },
            ],
        },
        stream=guides / "example-interviewer-guideline.yml",
    )
    settings = tmp_path / "settings.toml"
    settings.write_text(
        data=dedent(
            text="""\
            source_directory = "questions"
            guideline_directory = "build/notes"
            guideline_source_directory = "guides"
            language_workspaces = "questions/workspaces.yml"
            publication = { standalone_questions = ["questions/hackerrank-question.yml"] }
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


def test_publication_follows_selected_templates_and_variants(
    *, tree: Path
) -> None:
    yaml = YAML()
    guide = tree / "guide-interviewer-guideline.yml"
    data = yaml.load(stream=guide)
    selected = "questions/selected/hackerrank-question.yml"
    standalone = "questions/standalone/hackerrank-question.yml"
    data["questions"] = [
        {"language": "unused", "name": "Unused", "question_id": "99"},
        {"language": "general", "project": selected},
    ]
    yaml.dump(data=data, stream=guide)
    for reference, question_id in [
        (selected, "35"),
        (standalone, "51"),
        ("questions/ignored/hackerrank-question.yml", "91"),
    ]:
        item = tree / reference
        item.parent.mkdir()
        yaml.dump(
            data={
                "version": 1,
                "question_type": "design",
                "name": item.parent.name,
                "question_id": question_id,
                "problem_statement": "Discuss the design.",
                "recommended_duration": 30,
            },
            stream=item,
        )
    template = "questions/hackerrank-interview-template.yml"
    selected_reference = {"guideline": guide.name, "languages": ["general"]}
    yaml.dump(
        data={
            "version": 1,
            "template_id": "91",
            "name": "Discussion",
            "questions": [
                {"question_id": "13"},
                selected_reference,
                selected_reference,
            ],
        },
        stream=tree / template,
    )
    ignored_template = (
        tree / "questions/hackerrank-interview-template-unused.yml"
    )
    ignored_template.write_text(data="invalid", encoding="utf-8")
    settings = load_config(path=tree / "settings.toml")
    settings.publication.standalone_questions = [standalone]
    source = Source(root=tree, config=settings)
    with pytest.raises(ValueError, match=ignored_template.name):
        source.validate()
    ignored_template.unlink()

    publication = source.publication()
    assert list(publication.question_ids) == [
        tree / selected,
        tree / standalone,
    ]
    (published_template,) = publication.templates
    assert published_template.path == tree / template
    assert list(published_template.questions().known_ids) == [13, 35]
    assert publication.plan().can_shard
    assert publication.preflight is not None
    publication.preflight()  # The unused language has no rendered artifact.

    index = inspect_manifests(
        root=tree, source=tree / "questions", guides=tree
    )
    external, linked = index.template_questions(template=template)
    assert external.question_id == "13"
    assert linked.question_id == "35"
    assert "questions/ignored/hackerrank-question.yml" in index.questions

    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.get.return_value = Question(
        id="35",
        name="selected",
        type="design",
        status="active",
        recommended_duration=30,
        problem_statement="Discuss the design.",
    )
    source.publish_guidelines(client=client)
    client.questions.update_metadata.assert_called_once()
    assert (
        client.questions.update_metadata.call_args.kwargs["question_id"]
        == "35"
    )


def test_publication_reports_unknown_explicit_language(*, tree: Path) -> None:
    template = tree / "questions/hackerrank-interview-template.yml"
    yaml = YAML()
    data = yaml.load(stream=template)
    data["questions"][0]["languages"] = ["unknown"]
    yaml.dump(data=data, stream=template)
    source = Source(root=tree, config=load_config(path=tree / "settings.toml"))

    with pytest.raises(
        ValueError, match="unknown guideline language 'unknown'"
    ):
        source.publication()


@pytest.mark.parametrize(
    argnames=("configured_languages", "require_coverage", "expect_missing"),
    argvalues=[
        (["general"], False, False),
        (["general"], True, True),
        ("all", True, False),
    ],
)
def test_validate_can_require_configured_template_coverage(
    *,
    tree: Path,
    configured_languages: list[str] | str,
    require_coverage: bool,
    expect_missing: bool,
) -> None:
    config = tree / "settings.toml"
    config.write_text(
        data='source_directory = "questions"\n'
        'guideline_directory = "build/notes"\n'
        'guideline_source_directory = "."\n'
        'language_workspaces = "questions/workspaces.yml"\n'
        "[publication]\n"
        'templates = ["questions/hackerrank-interview-template.yml"]\n'
        f"require_guideline_coverage = {str(require_coverage).lower()}\n",
        encoding="utf-8",
    )
    mapping = tree / "guide-interviewer-guideline.yml"
    yaml = YAML()
    guide = yaml.load(stream=mapping)
    guide["questions"].append(
        {"language": "another", "name": "Another view", "question_id": "36"}
    )
    guide["previews"] = [{"language": "draft", "name": "Local draft"}]
    yaml.dump(data=guide, stream=mapping)

    configured = tree / "questions/hackerrank-interview-template.yml"
    template = yaml.load(stream=configured)
    yaml.dump(
        data=template,
        stream=tree / "questions/hackerrank-interview-template-unused.yml",
    )
    template["questions"][0]["languages"] = configured_languages
    yaml.dump(data=template, stream=configured)

    result = CliRunner().invoke(
        cli=main,
        args=["validate", str(tree), "--config", str(config)],
        env={"HACKERRANK_API_TOKEN": None},
    )

    if expect_missing:
        assert result.exit_code == 1
        assert "missing from configured publication templates" in result.stderr
        assert "guide-interviewer-guideline.yml (another)" in result.stderr
        assert "(general)" not in result.stderr
        assert "(draft)" not in result.stderr
    else:
        assert result.exit_code == 0, result.output


def test_validate_can_require_fullstack_system_prompts(*, tree: Path) -> None:
    yaml = YAML()
    config = tree / "settings.toml"
    config.write_text(
        data=config.read_text(encoding="utf-8")
        + '\nguideline_source_directory = "guides"\n'
        + "require_fullstack_system_prompts = true\n",
        encoding="utf-8",
    )
    questions = tree / "guides"
    questions.mkdir()
    project = questions / "hackerrank-question.yml"
    declaration = {
        "version": 1,
        "question_type": "fullstack",
        "name": "Project",
        "problem_statement": "Build it.",
        "recommended_duration": 30,
    }
    yaml.dump(data=declaration, stream=project)
    mapping = questions / "interview-interviewer-guideline.yml"
    ruby: dict[str, object] = {"language": "ruby", "name": "Ruby project"}
    draft: dict[str, object] = {
        "language": "typescript",
        "name": "Draft project",
    }
    guide = {
        "version": 1,
        "question_type": "fullstack",
        "questions": [
            {
                "language": "python",
                "project": "guides/hackerrank-question.yml",
            },
            ruby,
        ],
        "previews": [draft],
    }
    yaml.dump(data=guide, stream=mapping)
    args = ["validate", str(tree), "--config", str(config)]
    invalid = CliRunner().invoke(cli=main, args=args)
    assert invalid.exit_code == 1
    assert "need system_prompt_files" in invalid.stderr
    assert "guides/hackerrank-question.yml" in invalid.stderr
    for language in ("python", "ruby", "typescript"):
        assert (
            f"guides/interview-interviewer-guideline.yml ({language})"
            in invalid.stderr
        )

    declaration["system_prompt_files"] = ["prompts/base.md"]
    yaml.dump(data=declaration, stream=project)
    ruby["system_prompt_files"] = ["prompts/base.md"]
    draft["system_prompt_files"] = ["prompts/base.md"]
    yaml.dump(data=guide, stream=mapping)
    valid = CliRunner().invoke(cli=main, args=args)
    assert valid.exit_code == 0, valid.output


def test_configured_system_prompt_limit(*, tree: Path) -> None:
    """Validation and prompt inspection apply the limit to the joined text."""
    project = tree / "questions/hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "name": "Project",
            "problem_statement": "Build it.",
            "recommended_duration": 30,
            "system_prompt_files": ["prompts/base.md", "prompts/extra.md"],
        },
        stream=project,
    )
    (tree / "prompts/base.md").write_text(data="x" * 20_000, encoding="utf-8")
    (tree / "prompts/extra.md").write_text(data="y" * 19_998, encoding="utf-8")
    config = tree / "settings.toml"
    args = ["validate", str(tree), "--config", str(config)]
    runner = CliRunner()
    valid = runner.invoke(cli=main, args=args)
    assert valid.exit_code == 0, valid.output
    with config.open(mode="a", encoding="utf-8") as stream:
        stream.write("\nsystem_prompt_max_chars = 39999\n")
    invalid = runner.invoke(cli=main, args=args)
    assert invalid.exit_code == 1
    assert "at most 39,999 characters" in invalid.stderr
    inspected = runner.invoke(
        cli=main,
        args=[
            "prompt",
            project.relative_to(tree).as_posix(),
            "--root",
            str(tree),
            "--config",
            str(config),
        ],
    )
    assert inspected.exit_code == 1
    assert "at most 39,999 characters" in inspected.stderr
