"""Verify parsing constraints for offline publication commands."""

from pathlib import Path

import pytest
from click.testing import CliRunner

from hackerrank_manifests.cli import main


@pytest.mark.parametrize(
    argnames=("options", "error"),
    argvalues=[
        (["--check-sharding", "--plan"], "are mutually exclusive"),
        (["--question-shard", "0", "2"], "require --config"),
        (["--templates-only"], "require --config"),
        (["--adopt-by-name"], "Set HACKERRANK_API_TOKEN"),
        (["--no-adopt-by-name"], "Set HACKERRANK_API_TOKEN"),
    ],
)
def test_sync_usage_errors(
    *, tmp_path: Path, options: list[str], error: str
) -> None:
    result = CliRunner().invoke(
        cli=main,
        args=["sync", str(tmp_path), *options],
        env={"HACKERRANK_API_TOKEN": None},
    )
    assert result.exit_code == 2, result.output
    assert error in result.stderr
