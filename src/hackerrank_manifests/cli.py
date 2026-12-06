"""Command-line entry point for validating and publishing a repository."""

import os
import subprocess
import sys
from argparse import ArgumentParser
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

from hackerrank.client import HackerRank
from hackerrank.exceptions import HackerRankError
from hackerrank.transports import HTTPX2Transport

from hackerrank_manifests.manifests import (
    QuestionManifest,
    prepare_starter,
    read_declaration,
)
from hackerrank_manifests.project_validation import validate_project
from hackerrank_manifests.repository import Repository
from hackerrank_manifests.source import Source, load_config
from hackerrank_manifests.sync import Shard


def main(argv: Sequence[str] | None = None) -> None:
    """Run an offline validation or publish to the account in the environment."""
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        "validate", help="Validate YAML and local files"
    )
    sync = commands.add_parser("sync", help="Publish declared content")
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
    modes = sync.add_mutually_exclusive_group()
    modes.add_argument("--check-sharding", action="store_true")
    modes.add_argument(
        "--question-shard", nargs=2, metavar=("INDEX", "COUNT"), type=int
    )
    modes.add_argument("--templates-only", action="store_true")
    archive = commands.add_parser(
        "archive", help="Write one configured starter ZIP to standard output"
    )
    archive.add_argument("manifest", type=Path)
    project = commands.add_parser(
        "validate-project", help="Run the menu commands from a starter archive"
    )
    project.add_argument("manifest", type=Path)
    project.add_argument(
        "--ready-command",
        help="Shell command whose success confirms the Run command is ready",
    )
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "archive":
            path = arguments.manifest
            project = prepare_starter(
                path.parent,
                declaration=read_declaration(path, QuestionManifest),
            )
            if project.archive is None:
                raise ValueError(f"{path}: no starter archive is declared")
            sys.stdout.buffer.write(project.archive.content)
            return
        if arguments.command == "validate-project":
            validate_project(
                arguments.manifest, ready_command=arguments.ready_command
            )
            return

        config = (
            load_config(arguments.config)
            if arguments.config is not None
            else None
        )
        if arguments.command == "validate":
            if config is None:
                repository = Repository.load(arguments.root)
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
            Source(root=arguments.root, config=config).publication()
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
            or arguments.templates_only
            or shard is not None
        ) and publication is None:
            parser.error("Publishing by shard requires --config")
        if arguments.check_sharding and publication is not None:
            print(str(publication.can_shard).lower())
            return
        if (
            (shard is not None or arguments.templates_only)
            and publication is not None
            and not publication.can_shard
        ):
            parser.error(
                "Sharded publishing requires recorded IDs and resolved references"
            )
        token = os.environ.get("HACKERRANK_API_TOKEN", "").strip()
        if not token:
            parser.error("Set HACKERRANK_API_TOKEN to publish.")
        with ExitStack() as stack:
            transport = None
            if (
                config is not None
                and config.project_upload_timeout_seconds is not None
            ):
                transport = stack.enter_context(
                    HTTPX2Transport(
                        project_upload_timeout=config.project_upload_timeout_seconds
                    )
                )
            client = stack.enter_context(
                HackerRank(api_key=token, retries=3, transport=transport)
            )
            if publication is None:
                Repository.load(arguments.root).publish(
                    client, create_missing=arguments.create_missing
                )
            else:
                publication.publish(
                    client,
                    create_missing=arguments.create_missing,
                    shard=shard,
                    templates_only=arguments.templates_only,
                )
    except subprocess.CalledProcessError as error:
        parser.exit(
            1,
            f"HackerRank menu command failed with status {error.returncode}.\n",
        )
    except HackerRankError as error:
        parser.exit(
            1, f"HackerRank request failed (HTTP {error.status_code}).\n"
        )
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
