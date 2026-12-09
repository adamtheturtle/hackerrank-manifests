"""Keep the manifest publisher's command help stable."""

import pytest
from click.testing import CliRunner
from pytest_regressions.file_regression import FileRegressionFixture

from hackerrank_manifests.cli import main


@pytest.mark.parametrize(
    argnames="arguments",
    argvalues=[
        pytest.param([], id="root"),
        *(pytest.param([name], id=name) for name in sorted(main.commands)),
    ],
)
def test_help(
    *, arguments: list[str], file_regression: FileRegressionFixture
) -> None:
    """Compare each command's help with its checked-in snapshot."""
    result = CliRunner().invoke(
        cli=main,
        args=[*arguments, "--help"],
        prog_name="hackerrank-manifests",
        catch_exceptions=False,
        terminal_width=80,
    )
    assert result.exit_code == 0, result.output
    file_regression.check(contents=result.output)
