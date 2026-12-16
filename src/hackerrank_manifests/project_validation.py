"""Exercise a starter archive using its HackerRank menu commands."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from hackerrank_manifests.manifests import (
    QuestionManifest,
    prepare_starter,
    read_declaration,
)

_READY_TIMEOUT_SECONDS = 60
_PROBE_TIMEOUT_SECONDS = 3


def _shell(*, command: str) -> list[str]:
    # Windows can launch the System32 WSL stub before Git Bash on PATH.
    bash = shutil.which(cmd="bash") or "bash"
    return [bash, "-o", "pipefail", "-c", command]


def _ready(*, command: str, directory: Path, timeout_seconds: float) -> bool:
    process = subprocess.Popen(
        args=_shell(command=command),
        cwd=directory,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        return process.wait(timeout=timeout_seconds) == 0
    except subprocess.TimeoutExpired:
        _stop(process=process)
        return False


def _stop(*, process: subprocess.Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


def _check_run(*, command: str, ready_command: str, directory: Path) -> None:
    if _ready(
        command=ready_command,
        directory=directory,
        timeout_seconds=_PROBE_TIMEOUT_SECONDS,
    ):
        raise ValueError("The readiness command succeeded before Run started")
    print(f"Running HackerRank Run command: {command}", flush=True)
    process = subprocess.Popen(
        args=_shell(command=command), cwd=directory, start_new_session=True
    )
    try:
        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        while (remaining_seconds := deadline - time.monotonic()) > 0:
            if process.poll() is not None:
                raise ValueError(
                    f"HackerRank Run exited with status {process.returncode} before readiness"
                )
            if _ready(
                command=ready_command,
                directory=directory,
                timeout_seconds=min(_PROBE_TIMEOUT_SECONDS, remaining_seconds),
            ):
                print("HackerRank Run is ready", flush=True)
                return
            time.sleep(0.5)
        raise TimeoutError(
            f"HackerRank Run did not become ready within {_READY_TIMEOUT_SECONDS} seconds"
        )
    finally:
        _stop(process=process)


def validate_project(
    *, path: Path, ready_command: str | None, root: Path | None = None
) -> None:
    """Run Install and Test, then probe Run when a command was provided."""
    if ready_command is not None and os.name != "posix":
        raise ValueError("Checking Run requires POSIX process groups")
    path = path.resolve()
    declaration = read_declaration(path=path, model=QuestionManifest)
    menu = declaration.configuration.menu if declaration.configuration else {}
    steps = (
        ("install", "test")
        if ready_command is None
        else ("install", "test", "run")
    )
    for step in steps:
        if step not in menu:
            raise ValueError(f"{path}: configuration.menu must define {step}")
    starter = prepare_starter(
        directory=path.parent, declaration=declaration, root=root
    )
    if starter.archive is None:
        raise ValueError(f"{path}: no starter archive is declared")

    with tempfile.TemporaryDirectory(
        prefix="hackerrank-project-", ignore_cleanup_errors=True
    ) as temporary_directory:
        directory = Path(temporary_directory) / "challenge"
        directory.mkdir()
        with ZipFile(
            file=BytesIO(initial_bytes=starter.archive.content)
        ) as archive:
            archive.extractall(path=directory)
        for step in ("install", "test"):
            command = menu[step]
            print(
                f"Running HackerRank {step.title()} command: {command}",
                flush=True,
            )
            subprocess.run(
                args=_shell(command=command), cwd=directory, check=True
            )
        if ready_command is not None:
            _check_run(
                command=menu["run"],
                ready_command=ready_command,
                directory=directory,
            )
