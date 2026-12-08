"""Command-line entry point for validating and publishing a repository."""

import json
import os
import subprocess
import sys
from argparse import ArgumentParser, BooleanOptionalAction
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from hackerrank.client import HackerRank
from hackerrank.exceptions import HackerRankError
from hackerrank.transports import HTTPX2Transport

from hackerrank_manifests.guidelines import publish_guidelines
from hackerrank_manifests.inspection import inspect_manifests, inspect_prompt
from hackerrank_manifests.manifests import inside, load_starter
from hackerrank_manifests.orphans import report_orphans
from hackerrank_manifests.project_validation import validate_project
from hackerrank_manifests.repository import Repository
from hackerrank_manifests.source import Source, load_config
from hackerrank_manifests.sync import Shard


def _api_token(*, parser: ArgumentParser) -> str:
    token = os.environ.get(key="HACKERRANK_API_TOKEN", default="").strip()
    if not token:
        parser.error(message="Set HACKERRANK_API_TOKEN to access the account.")
    return token


def _exit_with_error(
    *, parser: ArgumentParser, error: Exception, message: str
) -> NoReturn:
    notes = error.__notes__ if hasattr(error, "__notes__") else ()
    parser.exit(status=1, message="\n".join((message, *notes)) + "\n")


def main(*, argv: Sequence[str] | None = None) -> None:
    """Run an offline validation or publish to the account in the environment."""
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        name="validate", help="Validate YAML and local files"
    )
    sync = commands.add_parser(name="sync", help="Publish declared content")
    for command in (validate, sync):
        command.add_argument("root", nargs="?", type=Path, default=Path.cwd())
        command.add_argument(
            "--config", type=Path, help="Settings for a generated source tree"
        )
    sync.add_argument(
        "--create-missing",
        action="store_true",
        help="Create missing records and write IDs to YAML",
    )
    sync.add_argument(
        "--adopt-by-name",
        action=BooleanOptionalAction,
        help="Allow or disable adopting existing records by exact name",
    )
    modes = sync.add_mutually_exclusive_group()
    modes.add_argument("--check-sharding", action="store_true")
    modes.add_argument(
        "--plan",
        action="store_true",
        help="Write local publication readiness as JSON",
    )
    modes.add_argument(
        "--question-shard", nargs=2, metavar=("INDEX", "COUNT"), type=int
    )
    modes.add_argument("--templates-only", action="store_true")
    archive = commands.add_parser(
        name="archive",
        help="Write one configured starter ZIP to standard output",
    )
    archive.add_argument("manifest", type=Path)
    project = commands.add_parser(
        name="validate-project",
        help="Run the menu commands from a starter archive",
    )
    project.add_argument("manifest", type=Path)
    for command in (archive, project):
        command.add_argument("--root", type=Path, default=Path.cwd())
    project.add_argument(
        "--ready-command",
        help="Shell command whose success confirms the Run command is ready",
    )
    inspect = commands.add_parser(
        name="inspect", help="Write resolved manifest metadata as JSON"
    )
    orphans = commands.add_parser(
        name="orphans",
        help="Report account records replaced in local manifests",
    )
    guidelines = commands.add_parser(
        name="publish-guidelines",
        help="Update existing questions from generated guidelines",
    )
    prompt = commands.add_parser(
        name="prompt", help="Write a manifest's resolved prompts as JSON"
    )
    for command in (inspect, orphans, guidelines, prompt):
        command.add_argument("--root", type=Path, default=Path.cwd())
    for command in (inspect, orphans):
        command.add_argument("--source-directory", default=".")
    inspect.add_argument("--guides")
    orphans.add_argument("--delete-templates", action="store_true")
    guidelines.add_argument("--guides", required=True)
    guidelines.add_argument("--output", required=True, type=Path)
    guidelines.add_argument(
        "--index", type=Path, help="Sphinx export inventory"
    )
    prompt.add_argument("manifest")
    prompt.add_argument("--language")
    arguments = parser.parse_args(args=argv)
    try:
        if arguments.command == "inspect":
            root = arguments.root.resolve(strict=True)
            index = inspect_manifests(
                root=root,
                source=inside(root=root, reference=arguments.source_directory),
                guides=inside(root=root, reference=arguments.guides)
                if arguments.guides
                else None,
            )
            print(index.model_dump_json())
            return
        if arguments.command == "prompt":
            print(
                inspect_prompt(
                    root=arguments.root.resolve(strict=True),
                    manifest=arguments.manifest,
                    language=arguments.language,
                ).model_dump_json()
            )
            return
        if arguments.command == "orphans":
            root = arguments.root.resolve(strict=True)
            with HackerRank(
                api_key=_api_token(parser=parser), retries=3
            ) as client:
                report_orphans(
                    client=client,
                    root=root,
                    source=inside(
                        root=root, reference=arguments.source_directory
                    ),
                    delete_templates=arguments.delete_templates,
                )
            return
        if arguments.command == "publish-guidelines":
            root = arguments.root.resolve(strict=True)
            with (
                HTTPX2Transport() as transport,
                HackerRank(
                    api_key=_api_token(parser=parser),
                    transport=transport,
                    retries=2,
                ) as client,
            ):
                publish_guidelines(
                    client=client,
                    root=root,
                    mappings=inside(root=root, reference=arguments.guides),
                    output=arguments.output.resolve(),
                    index=arguments.index,
                )
            return
        if arguments.command == "archive":
            path = arguments.manifest
            project = load_starter(manifest=path, root=arguments.root)
            if project.archive is None:
                raise ValueError(f"{path}: no starter archive is declared")
            sys.stdout.buffer.write(project.archive.content)
            return
        if arguments.command == "validate-project":
            validate_project(
                path=arguments.manifest,
                ready_command=arguments.ready_command,
                root=arguments.root,
            )
            return

        config = (
            load_config(path=arguments.config)
            if arguments.config is not None
            else None
        )
        if arguments.command == "validate":
            if config is None:
                repository = Repository.load(root=arguments.root)
                print(
                    f"Validated {len(repository.questions)} questions and {len(repository.templates)} templates."
                )
            else:
                Source(root=arguments.root, config=config).validate()
                print(
                    "Validated HackerRank question declarations and template references"
                )
            return
        publication = (
            Source(
                root=arguments.root,
                config=config,
                adopt_by_name=arguments.adopt_by_name,
            ).publication()
            if config is not None
            else None
        )
        shard = (
            Shard(
                index=arguments.question_shard[0],
                count=arguments.question_shard[1],
            )
            if arguments.question_shard is not None
            else None
        )
        if (
            arguments.check_sharding
            or arguments.plan
            or arguments.templates_only
            or shard is not None
        ) and publication is None:
            parser.error(
                message="Publication planning and sharding require --config"
            )
        if arguments.plan and publication is not None:
            plan = publication.plan()
            print(
                json.dumps(
                    obj={"can_shard": plan.can_shard, **asdict(obj=plan)},
                    default=str,
                )
            )
            return
        if arguments.check_sharding and publication is not None:
            print(str(publication.can_shard).lower())
            return
        if (
            (shard is not None or arguments.templates_only)
            and publication is not None
            and not publication.can_shard
        ):
            parser.error(
                message="Sharded publishing requires recorded IDs and resolved references"
            )
        token = _api_token(parser=parser)
        with ExitStack() as stack:
            transport = None
            if (
                config is not None
                and config.project_upload_timeout_seconds is not None
            ):
                transport = stack.enter_context(
                    cm=HTTPX2Transport(
                        project_upload_timeout=config.project_upload_timeout_seconds
                    )
                )
            client = stack.enter_context(
                cm=HackerRank(api_key=token, retries=3, transport=transport)
            )
            if publication is None:
                Repository.load(root=arguments.root).publish(
                    client=client,
                    create_missing=arguments.create_missing,
                    adopt_by_name=arguments.adopt_by_name is not False,
                )
            else:
                publication.publish(
                    client=client,
                    create_missing=arguments.create_missing,
                    shard=shard,
                    templates_only=arguments.templates_only,
                )
    except subprocess.CalledProcessError as error:
        _exit_with_error(
            parser=parser,
            error=error,
            message=f"HackerRank menu command failed with status {error.returncode}.",
        )
    except HackerRankError as error:
        _exit_with_error(
            parser=parser,
            error=error,
            message=f"HackerRank request failed (HTTP {error.status_code}).",
        )
    except (OSError, ValueError, KeyError) as error:
        _exit_with_error(parser=parser, error=error, message=str(error))


if __name__ == "__main__":
    main()
