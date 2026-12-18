"""Verify that the command validates the actual starter layout."""

import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner
from ruamel.yaml import YAML

from hackerrank_manifests.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which(cmd="bash") is None, reason="Requires Bash"
)


@pytest.fixture
def manifest(*, tmp_path: Path) -> Path:
    (tmp_path / "source.txt").write_text(
        data="candidate starter", encoding="utf-8"
    )
    (tmp_path / "excluded.txt").touch()
    path = tmp_path / "hackerrank-question.yml"
    YAML().dump(
        data={
            "version": 1,
            "question_type": "fullstack",
            "name": "Example",
            "recommended_duration": 30,
            "archive_files": ["source.txt"],
            "configuration": {
                "has_webserver": True,
                "menu": {
                    "install": "test -f hackerrank.yml && touch installed",
                    "test": " && ".join(
                        [
                            "cd ..",
                            "test -f challenge/installed",
                            "test -f challenge/source.txt",
                            "test ! -f challenge/excluded.txt",
                        ]
                    ),
                    "run": "touch ready && exec sleep 60",
                },
            },
        },
        stream=path,
    )
    return path


def test_validate_project_runs_in_uploaded_archive(*, manifest: Path) -> None:
    result = CliRunner().invoke(
        cli=main, args=["validate-project", str(manifest)]
    )
    assert result.exit_code == 0, result.output
    assert "Running HackerRank Install command" in result.stdout
    assert "Running HackerRank Test command" in result.stdout
    assert not (manifest.parent / "installed").exists()


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX process groups")
def test_validate_project_checks_run_readiness(*, manifest: Path) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=[
            "validate-project",
            str(manifest),
            "--ready-command",
            "test -f ready",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "HackerRank Run is ready" in result.stdout
    assert not (manifest.parent / "installed").exists()


def test_validate_project_reports_menu_failure(*, manifest: Path) -> None:
    yaml = YAML()
    data = yaml.load(stream=manifest)
    data["configuration"]["menu"]["test"] = "exit 23"
    yaml.dump(data=data, stream=manifest)
    result = CliRunner().invoke(
        cli=main, args=["validate-project", str(manifest)]
    )
    assert result.exit_code == 1
    assert "menu command failed with status 23" in result.stderr
