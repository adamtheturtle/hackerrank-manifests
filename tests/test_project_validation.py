"""Verify that the command validates the actual starter layout."""

import os
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from hackerrank_manifests.cli import main

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Uses POSIX Bash")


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


def test_validate_project_runs_in_uploaded_archive(
    *, manifest: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(
        argv=[
            "validate-project",
            str(manifest),
            "--ready-command",
            "test -f ready",
        ]
    )
    assert "HackerRank Run is ready" in capsys.readouterr().out
    assert not (manifest.parent / "installed").exists()


def test_validate_project_reports_menu_failure(
    *, manifest: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    yaml = YAML()
    data = yaml.load(stream=manifest)
    data["configuration"]["menu"]["test"] = "exit 23"
    yaml.dump(data=data, stream=manifest)
    with pytest.raises(SystemExit) as error:
        main(argv=["validate-project", str(manifest)])
    assert error.value.code == 1
    assert "menu command failed with status 23" in capsys.readouterr().err
