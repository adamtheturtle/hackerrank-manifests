"""Command-line entry point for validating and publishing a repository."""

import json
import os
import subprocess
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import override

import click
from hackerrank.client import HackerRank
from hackerrank.exceptions import HackerRankError
from hackerrank.transports import HTTPX2Transport
from ruamel.yaml.error import YAMLError

from hackerrank_manifests.inspection import inspect_manifests, inspect_prompt
from hackerrank_manifests.manifests import inside, load_starter
from hackerrank_manifests.orphans import report_orphans
from hackerrank_manifests.project_validation import validate_project
from hackerrank_manifests.repository import Repository
from hackerrank_manifests.source import Source, load_config
from hackerrank_manifests.sync import Shard


def _api_token() -> str:
    token = os.environ.get(key="HACKERRANK_API_TOKEN", default="").strip()
    if not token:
        raise click.UsageError(
            message="Set HACKERRANK_API_TOKEN to access the account."
        )
    return token


def _command_error(*, error: Exception, message: str) -> click.ClickException:
    notes = error.__notes__ if hasattr(error, "__notes__") else ()
    return click.ClickException(message="\n".join((message, *notes)))


class _ManifestGroup(click.Group):
    """Report manifest and publication errors consistently across commands."""

    @override
    def invoke(self, ctx: click.Context) -> object:
        """Run the selected command and report operational failures."""
        try:
            return super().invoke(ctx)
        except subprocess.CalledProcessError as error:
            raise _command_error(
                error=error,
                message=f"HackerRank menu command failed with status {error.returncode}.",
            ) from error
        except HackerRankError as error:
            raise _command_error(
                error=error,
                message=f"HackerRank request failed (HTTP {error.status_code}).",
            ) from error
        except (OSError, ValueError, KeyError, YAMLError) as error:
            raise _command_error(error=error, message=str(error)) from error


@click.group(
    cls=_ManifestGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
)
def main() -> None:
    """Validate and publish a repository."""


@main.command()
@click.argument("root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option(
    "--config",
    type=click.Path(path_type=Path),
    help="Settings for a generated source tree",
)
def validate(*, root: Path, config: Path | None) -> None:
    """Validate YAML and local files."""
    if config is None:
        repository = Repository.load(root=root)
        click.echo(
            message=f"Validated {len(repository.questions)} questions and {len(repository.templates)} templates."
        )
    else:
        Source(root=root, config=load_config(path=config)).validate()
        click.echo(
            message="Validated HackerRank question declarations and template references"
        )


@main.command()
@click.argument("root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option(
    "--config",
    type=click.Path(path_type=Path),
    required=True,
    help="Settings and explicit targets for publication",
)
@click.option(
    "--create-missing",
    is_flag=True,
    help="Create missing records and write IDs to YAML",
)
@click.option(
    "--adopt-by-name/--no-adopt-by-name",
    default=None,
    help="Allow or disable adopting existing records by exact name",
)
@click.option("--check-sharding", is_flag=True)
@click.option(
    "--plan", is_flag=True, help="Write local publication readiness as JSON"
)
@click.option("--question-shard", nargs=2, metavar="INDEX COUNT", type=int)
@click.option("--templates-only", is_flag=True)
def sync(
    *,
    root: Path,
    config: Path,
    create_missing: bool,
    adopt_by_name: bool | None,
    check_sharding: bool,
    plan: bool,
    question_shard: tuple[int, int] | None,
    templates_only: bool,
) -> None:
    """Publish declared content."""
    if (
        sum((check_sharding, plan, question_shard is not None, templates_only))
        > 1
    ):
        raise click.UsageError(
            message="--check-sharding, --plan, --question-shard, and --templates-only are mutually exclusive."
        )
    settings = load_config(path=config)
    publication = Source(
        root=root, config=settings, adopt_by_name=adopt_by_name
    ).publication()
    shard = (
        Shard(index=question_shard[0], count=question_shard[1])
        if question_shard is not None
        else None
    )
    if plan:
        readiness = publication.plan()
        click.echo(
            message=json.dumps(
                obj={
                    "can_shard": readiness.can_shard,
                    **asdict(obj=readiness),
                },
                default=str,
            )
        )
        return
    if check_sharding:
        click.echo(message=str(publication.can_shard).lower())
        return
    if (shard is not None or templates_only) and not publication.can_shard:
        raise click.UsageError(
            message="Sharded publishing requires recorded IDs and resolved references"
        )
    token = _api_token()
    with ExitStack() as stack:
        transport = None
        if settings.project_upload_timeout_seconds is not None:
            transport = stack.enter_context(
                cm=HTTPX2Transport(
                    project_upload_timeout=settings.project_upload_timeout_seconds
                )
            )
        client = stack.enter_context(
            cm=HackerRank(api_key=token, retries=3, transport=transport)
        )
        publication.publish(
            client=client,
            create_missing=create_missing,
            shard=shard,
            templates_only=templates_only,
        )


@main.command()
@click.argument("manifest", type=click.Path(path_type=Path))
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
def archive(*, manifest: Path, root: Path) -> None:
    """Write one configured starter ZIP to standard output."""
    project = load_starter(manifest=manifest, root=root)
    if project.archive is None:
        raise ValueError(f"{manifest}: no starter archive is declared")
    click.echo(message=project.archive.content, nl=False)


@main.command(name="validate-project")
@click.argument("manifest", type=click.Path(path_type=Path))
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option(
    "--ready-command",
    help="Shell command whose success confirms the Run command is ready",
)
def validate_project_command(
    *, manifest: Path, root: Path, ready_command: str | None
) -> None:
    """Run the menu commands from a starter archive."""
    validate_project(path=manifest, ready_command=ready_command, root=root)


@main.command(name="inspect")
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option("--source-directory", default=".")
@click.option("--guides")
def inspect_command(
    *, root: Path, source_directory: str, guides: str | None
) -> None:
    """Write resolved manifest metadata as JSON."""
    root = root.resolve(strict=True)
    index = inspect_manifests(
        root=root,
        source=inside(root=root, reference=source_directory),
        guides=inside(root=root, reference=guides) if guides else None,
    )
    click.echo(message=index.model_dump_json())


@main.command()
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option("--source-directory", default=".")
@click.option("--delete-templates", is_flag=True)
def orphans(
    *, root: Path, source_directory: str, delete_templates: bool
) -> None:
    """Report account records replaced in local manifests."""
    root = root.resolve(strict=True)
    with HackerRank(api_key=_api_token(), retries=3) as client:
        report_orphans(
            client=client,
            root=root,
            source=inside(root=root, reference=source_directory),
            delete_templates=delete_templates,
        )


@main.command(name="publish-guidelines")
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option("--config", required=True, type=click.Path(path_type=Path))
def publish_guidelines_command(*, root: Path, config: Path) -> None:
    """Update existing questions in the selected templates from generated guidelines."""
    source = Source(root=root, config=load_config(path=config))
    with (
        HTTPX2Transport() as transport,
        HackerRank(
            api_key=_api_token(), transport=transport, retries=2
        ) as client,
    ):
        source.publish_guidelines(client=client)


@main.command()
@click.argument("manifest")
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option("--language")
def prompt(*, manifest: str, root: Path, language: str | None) -> None:
    """Write a manifest's resolved prompts as JSON."""
    selection = inspect_prompt(
        root=root.resolve(strict=True), manifest=manifest, language=language
    )
    click.echo(message=selection.model_dump_json())


@main.command(name="replay-prompt")
@click.argument("manifest", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--root", type=click.Path(path_type=Path), default=Path.cwd)
@click.option("--language", help="Language entry in a guideline manifest.")
@click.option("--baseline", is_flag=True, help="Run only the baseline.")
@click.option(
    "--exclude-prompt",
    help="Omit this repository-relative file from the baseline.",
)
@click.option(
    "--starter",
    type=click.Path(
        exists=True, file_okay=False, path_type=Path, resolve_path=True
    ),
    help="Use this starter directory in place of the manifest archive.",
)
@click.option(
    "--scenario",
    "scenarios",
    type=click.Path(
        exists=True, dir_okay=False, path_type=Path, resolve_path=True
    ),
    multiple=True,
    help="Replay this YAML scenario. Repeat to run several scenarios.",
)
@click.pass_context
def replay_prompt(
    ctx: click.Context,
    /,
    *,
    manifest: Path,
    root: Path,
    language: str | None,
    baseline: bool,
    exclude_prompt: str | None,
    starter: Path | None,
    scenarios: tuple[Path, ...],
) -> None:
    """Try a manifest's configured steering prompt with Codex."""
    if exclude_prompt is not None and not (baseline or scenarios):
        raise click.UsageError(
            message="--exclude-prompt requires --baseline or --scenario."
        )
    try:
        from steering_replay import PromptTarget, try_prompt
    except ModuleNotFoundError as error:
        if error.name != "steering_replay":
            raise
        raise click.ClickException(
            message="Install hackerrank-manifests[replay] to replay prompts."
        ) from error

    root = root.resolve(strict=True)
    selection = inspect_prompt(
        root=root,
        manifest=(root / manifest).resolve().relative_to(root).as_posix(),
        language=language,
        exclude_from_baseline=exclude_prompt,
    )
    starter_zip = None
    if starter is None and selection.project is not None:
        project = load_starter(manifest=root / selection.project, root=root)
        if project.archive is None:
            raise ValueError(
                f"{selection.project}: no starter archive is declared"
            )
        starter_zip = project.archive.content
    ctx.exit(
        code=try_prompt(
            target=PromptTarget(
                configured=selection.prompt,
                baseline=selection.baseline,
                starter_zip=starter_zip,
            ),
            baseline_only=baseline,
            starter=starter,
            scenario_paths=scenarios,
            speakers={
                "candidate": None,
                "interviewer": "The interviewer says",
            },
        )
    )


if __name__ == "__main__":
    main()
