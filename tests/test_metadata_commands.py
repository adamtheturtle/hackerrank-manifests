"""Verify the shared metadata commands with synthetic manifests."""

import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner
from hackerrank.client import HackerRank
from hackerrank.types import InterviewTemplate, Question, QuestionChanges
from ruamel.yaml import YAML

from hackerrank_manifests.artifacts import GuidelineArtifacts
from hackerrank_manifests.cli import main
from hackerrank_manifests.guidelines import (
    publish_guidelines,
    resolve_guideline,
    validate_guideline_question_ids,
)
from hackerrank_manifests.inspection import inspect_manifests, inspect_prompt
from hackerrank_manifests.orphans import report_orphans


@pytest.fixture
def tree(*, tmp_path: Path) -> Path:
    manifests = {
        "projects/hackerrank-question.yml": {
            "version": 1,
            "question_id": "13",
            "name": "Example",
            "question_type": "fullstack",
            "problem_statement": "Build it.",
            "recommended_duration": 30,
            "system_prompt_files": ["prompts/base.md", "prompts/hints.md"],
        },
        "projects/hackerrank-interview-template.yml": {
            "version": 1,
            "template_id": "42",
            "name": "Example template",
            "questions": [
                {
                    "guideline": "guides/guide-interviewer-guideline.yml",
                    "languages": "all",
                }
            ],
        },
        "guides/guide-interviewer-guideline.yml": {
            "version": 1,
            "question_type": "fullstack",
            "questions": [
                {
                    "language": "python",
                    "project": "projects/hackerrank-question.yml",
                },
            ],
            "previews": [{"language": "java", "name": "Preview"}],
        },
    }
    yaml = YAML()
    for name, manifest in manifests.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        yaml.dump(data=manifest, stream=path)

    files = {
        "output/guide/python.html": "<p>Example guidance.</p>",
        "prompts/base.md": "Base.\n",
        "prompts/hints.md": "Use examples.\r\n",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data=content.encode())
    return tmp_path


@pytest.fixture
def client() -> MagicMock:
    with HackerRank(api_key="synthetic") as sdk:
        return MagicMock(spec=sdk)


def test_inspect_includes_linked_identity_and_previews(*, tree: Path) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=[
            "inspect",
            "--root",
            str(tree),
            "--source-directory",
            "projects",
            "--guides",
            "guides",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(s=result.stdout)
    assert (
        data["templates"]["projects/hackerrank-interview-template.yml"]["name"]
        == "Example template"
    )
    guide = data["guidelines"]["guides/guide-interviewer-guideline.yml"]
    assert guide["questions"][0]["question_id"] == "13"
    assert (
        guide["questions"][0]["project"] == "projects/hackerrank-question.yml"
    )
    assert guide["previews"][0]["name"] == "Preview"


def test_inspect_follows_a_template_project_outside_the_source_tree(
    *, tree: Path
) -> None:
    original = tree / "projects/hackerrank-question.yml"
    reference = "guides/pilot/hackerrank-question.yml"
    pilot = tree / reference
    pilot.parent.mkdir()
    original.rename(target=pilot)
    template_path = "projects/hackerrank-interview-template.yml"
    template = tree / template_path
    yaml = YAML()
    data = yaml.load(stream=template)
    data["questions"] = [{"project": reference}]
    yaml.dump(data=data, stream=template)

    index = inspect_manifests(root=tree, source=tree / "projects", guides=None)

    assert set(index.questions) == {reference}
    assert index.questions[reference].name == "Example"
    assert index.template_questions(template=template_path) == [
        index.questions[reference]
    ]


def test_prompt_uses_selected_variant_and_preserves_fragment_bytes(
    *, tree: Path
) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=[
            "prompt",
            "--root",
            str(tree),
            "guides/guide-interviewer-guideline.yml",
            "--language",
            "python",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(s=result.stdout) == {
        "baseline": "Base.\n",
        "prompt": "Base.\n\nUse examples.\r\n",
        "project": "projects/hackerrank-question.yml",
    }


@pytest.mark.parametrize(argnames="override_starter", argvalues=[False, True])
def test_replay_prompt_uses_manifest_inputs(
    *, tree: Path, override_starter: bool
) -> None:
    project = tree / "projects/hackerrank-question.yml"
    yaml = YAML()
    manifest = yaml.load(stream=project)
    manifest["archive_files"] = ["app.py"]
    manifest["configuration"] = {
        "has_webserver": False,
        "menu": {"run": "python app.py"},
    }
    yaml.dump(data=manifest, stream=project)
    (project.parent / "app.py").write_text(data="pass\n", encoding="utf-8")
    bin_dir = tree / "bin"
    bin_dir.mkdir()
    record = tree / "codex-args.json"
    shim = tree / "record_args.py"
    shim.write_text(
        data="\n".join(
            (
                "import json, os, sys",
                "from pathlib import Path",
                "record = Path(os.environ['REPLAY_RECORD'])",
                "record.write_text(json.dumps(sys.argv[1:]), encoding='utf-8')",
                "sys.exit(7)",
            )
        ),
        encoding="utf-8",
    )
    if os.name == "nt":
        (bin_dir / "codex.cmd").write_text(
            data='@"%REPLAY_PYTHON%" "%REPLAY_SHIM%" %*\n',
            encoding="utf-8",
        )
    else:
        codex = bin_dir / "codex"
        codex.write_text(
            data='#!/bin/sh\nexec "$REPLAY_PYTHON" "$REPLAY_SHIM" "$@"\n',
            encoding="utf-8",
        )
        codex.chmod(mode=0o755)
    args = [
        "replay-prompt",
        "guides/guide-interviewer-guideline.yml",
        "--root",
        str(tree),
        "--language",
        "python",
        "--baseline",
        "--exclude-prompt",
        "prompts/hints.md",
    ]
    starter = tree / "starter" if override_starter else None
    if starter is not None:
        starter.mkdir()
        (starter / "app.py").write_text(data="# override\n", encoding="utf-8")
        args.extend(["--starter", str(starter)])

    result = CliRunner().invoke(
        cli=main,
        args=args,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get(key='PATH', default='')}",
            "REPLAY_RECORD": str(record),
            "REPLAY_PYTHON": sys.executable,
            "REPLAY_SHIM": str(shim),
        },
    )

    assert result.exit_code == 7, result.output
    argv = json.loads(s=record.read_text(encoding="utf-8"))
    assert argv[0] == "-C"
    assert argv[-1] == 'developer_instructions="Base.\\n"'
    workspace = Path(argv[1])
    expected = "# override\n" if override_starter else "pass\n"
    assert (workspace / "app.py").read_text(encoding="utf-8") == expected


def test_replay_exclusion_requires_a_baseline_or_scenario(
    *, tree: Path
) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=[
            "replay-prompt",
            str(tree / "projects/hackerrank-question.yml"),
            "--exclude-prompt",
            "prompts/hints.md",
        ],
    )
    assert result.exit_code == 2
    assert (
        "--exclude-prompt requires --baseline or --scenario." in result.stderr
    )


@pytest.mark.parametrize(
    argnames=("manifest", "language"),
    argvalues=[
        ("projects/hackerrank-question.yml", None),
        ("guides/guide-interviewer-guideline.yml", "python"),
    ],
)
def test_prompt_baseline_excludes_only_the_named_draft(
    *, tree: Path, manifest: str, language: str | None
) -> None:
    question = tree / "projects/hackerrank-question.yml"
    yaml = YAML()
    data = yaml.load(stream=question)
    data["system_prompt_files"].insert(1, "prompts/draft.md")
    yaml.dump(data=data, stream=question)
    (tree / "prompts/draft.md").write_text(data="Draft.", encoding="utf-8")

    selection = inspect_prompt(
        root=tree,
        manifest=manifest,
        language=language,
        exclude_from_baseline="prompts/draft.md",
    )
    assert selection.prompt == "Base.\n\nDraft.\n\nUse examples.\r\n"
    assert selection.baseline == "Base.\n\nUse examples.\r\n"


@pytest.mark.parametrize(
    argnames="exclusion", argvalues=["prompts/base.md", "prompts/missing.md"]
)
def test_prompt_baseline_rejects_invalid_exclusions(
    *, tree: Path, exclusion: str
) -> None:
    with pytest.raises(
        ValueError, match="configured prompt file after the first"
    ):
        inspect_prompt(
            root=tree,
            manifest="projects/hackerrank-question.yml",
            language=None,
            exclude_from_baseline=exclusion,
        )


@pytest.mark.parametrize(
    argnames="question_type", argvalues=["code", "fullstack"]
)
def test_publish_guidelines_updates_existing_metadata_only(
    *, tree: Path, client: MagicMock, question_type: str
) -> None:
    client.questions.get.return_value = Question(
        id="13",
        name="Example",
        type=question_type,
        status="active",
        recommended_duration=30,
        problem_statement="Build it.",
    )
    publish_guidelines(
        client=client,
        root=tree,
        guides={
            path: resolve_guideline(root=tree, path=path)
            for path in [tree / "guides/guide-interviewer-guideline.yml"]
        },
        artifacts=GuidelineArtifacts(
            mappings=tree / "guides", output=tree / "output"
        ),
    )
    client.questions.update_metadata.assert_called_once_with(
        question_id="13",
        changes=QuestionChanges(
            name="Example",
            problem_statement="Build it.",
            internal_notes="<p>Example guidance.</p>",
            custom_system_prompt="Base.\n\nUse examples.\r\n"
            if question_type == "fullstack"
            else None,
        ),
    )
    client.questions.upload_project_zip.assert_not_called()
    client.interview_templates.update.assert_not_called()


def test_validate_guideline_question_ids_ignores_unclaimed_targets(
    *, tree: Path
) -> None:
    """Preview and unresolved variants do not reserve an existing ID."""
    guide = tree / "guides/guide-interviewer-guideline.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "questions": [
                {
                    "language": "python",
                    "project": "projects/hackerrank-question.yml",
                },
                {"language": "ruby", "name": "Unresolved"},
            ],
            "previews": [
                {"language": "java", "name": "Preview", "question_id": "13"}
            ],
        },
        stream=guide,
    )
    index = inspect_manifests(
        root=tree, source=tree / "projects", guides=tree / "guides"
    )
    validate_guideline_question_ids(guidelines=index.guidelines)


def test_publish_guidelines_rejects_duplicate_targets_before_reading_artifacts(
    *, tree: Path, client: MagicMock
) -> None:
    """Direct IDs and project-linked IDs share a publishing target."""
    second = tree / "guides/second-interviewer-guideline.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_type": "code",
            "questions": [
                {"language": "go", "name": "Second", "question_id": "13"}
            ],
        },
        stream=second,
    )
    expected_message = f"{second}: duplicate question 13"
    with pytest.raises(
        ValueError,
        match=rf"\A{re.escape(pattern=expected_message)}\Z",
    ):
        publish_guidelines(
            client=client,
            root=tree,
            guides={
                path: resolve_guideline(root=tree, path=path)
                for path in [
                    tree / "guides/guide-interviewer-guideline.yml",
                    second,
                ]
            },
            artifacts=GuidelineArtifacts(
                mappings=tree / "guides", output=tree / "output"
            ),
        )
    assert not client.mock_calls


@pytest.mark.parametrize(
    argnames=("previews", "error"),
    argvalues=[
        ([], "requires questions or previews"),
        (
            [
                {"language": "java", "name": "One"},
                {"language": "java", "name": "Two"},
            ],
            "Duplicate interviewer guideline language",
        ),
    ],
)
def test_inspect_rejects_empty_or_ambiguous_mappings(
    *,
    tree: Path,
    previews: list[dict[str, str]],
    error: str,
) -> None:
    data: dict[str, int | str | list[dict[str, str]]] = {
        "version": 1,
        "question_type": "code",
    }
    if previews:
        data["previews"] = previews
    YAML().dump(
        data=data,
        stream=tree / "guides/guide-interviewer-guideline.yml",
    )
    result = CliRunner().invoke(
        cli=main,
        args=[
            "inspect",
            "--root",
            str(tree),
            "--source-directory",
            "projects",
            "--guides",
            "guides",
        ],
    )
    assert result.exit_code == 1
    assert error in result.stderr


@pytest.mark.parametrize(argnames="delete_templates", argvalues=[False, True])
def test_orphans_ignores_managed_and_unrelated_records(
    *,
    tree: Path,
    client: MagicMock,
    capsys: pytest.CaptureFixture[str],
    delete_templates: bool,
) -> None:
    client.questions.iter_all.return_value = [
        Question(id="13", name="Example", type="fullstack", status="active"),
        Question(id="14", name="Example", type="fullstack", status="active"),
        Question(id="15", name="Other", type="fullstack", status="active"),
    ]
    client.interview_templates.iter_all.return_value = [
        InterviewTemplate(id="42", name="Example template"),
        InterviewTemplate(id="43", name="Example template"),
    ]
    report_orphans(
        client=client,
        root=tree,
        source=tree / "projects",
        delete_templates=delete_templates,
    )
    client.questions.iter_all.assert_called_once_with(status="active")
    output = capsys.readouterr().out
    assert "Orphan question 14: Example" in output
    assert "Orphan question 13:" not in output
    assert "Orphan question 15:" not in output
    if delete_templates:
        client.interview_templates.delete.assert_called_once_with(
            template_id="43"
        )
    else:
        assert "Orphan interview template 43:" in output
        client.interview_templates.delete.assert_not_called()


def test_inspect_unprovisioned_linked_question(*, tmp_path: Path) -> None:
    project = tmp_path / "hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "name": "Project",
            "recommended_duration": 30,
            "problem_statement": "Build it.",
        },
        stream=project,
    )
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "questions": [
                {"language": "python", "project": "hackerrank-question.yml"},
            ],
        },
        stream=tmp_path / "guide-interviewer-guideline.yml",
    )
    index = inspect_manifests(root=tmp_path, source=tmp_path, guides=tmp_path)
    [question] = index.guidelines["guide-interviewer-guideline.yml"].questions
    assert question.name == "Project"
    assert question.question_id is None
