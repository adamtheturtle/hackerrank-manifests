"""Command-line entry point for validating and publishing a repository."""

import os
from argparse import ArgumentParser
from collections.abc import Sequence
from pathlib import Path

from hackerrank.client import HackerRank
from hackerrank.exceptions import HackerRankError

from hackerrank_manifests.repository import Repository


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
    sync.add_argument(
        "--create-missing",
        action="store_true",
        help="Create missing records and write IDs to YAML",
    )
    arguments = parser.parse_args(argv)
    try:
        repository = Repository.load(arguments.root)
        if arguments.command == "validate":
            print(
                f"Validated {len(repository.questions)} questions and {len(repository.templates)} templates."
            )
            return
        token = os.environ.get("HACKERRANK_API_TOKEN", "").strip()
        if not token:
            parser.error("Set HACKERRANK_API_TOKEN to publish.")
        with HackerRank(api_key=token, retries=3) as client:
            repository.publish(client, create_missing=arguments.create_missing)
    except HackerRankError as error:
        parser.exit(
            1, f"HackerRank request failed (HTTP {error.status_code}).\n"
        )
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
