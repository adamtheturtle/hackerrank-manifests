"""Verify parsing constraints for offline publication commands."""

from pathlib import Path

import pytest
from click.testing import CliRunner

from hackerrank_manifests.cli import main


@pytest.mark.parametrize(
    argnames=("options", "error"),
    argvalues=[
        (["--check-sharding", "--plan"], "are mutually exclusive"),
        ([], "Missing option '--config'"),
        (["--adopt-by-name"], "Set HACKERRANK_API_TOKEN"),
        (["--no-adopt-by-name"], "Set HACKERRANK_API_TOKEN"),
    ],
)
def test_sync_usage_errors(
    *, tmp_path: Path, options: list[str], error: str
) -> None:
    settings = tmp_path / "settings.toml"
    settings.write_text(
        data='source_directory = "questions"\nguideline_directory = "notes"\nlanguage_workspaces = "workspaces.yml"\npublication = {}\n',
        encoding="utf-8",
    )
    args = ["sync", str(tmp_path)]
    if options:
        args.extend(["--config", str(settings), *options])
    result = CliRunner().invoke(
        cli=main,
        args=args,
        env={"HACKERRANK_API_TOKEN": None},
    )
    assert result.exit_code == 2, result.output
    assert error in result.stderr
