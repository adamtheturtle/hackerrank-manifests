"""Find replaced account records using the names and IDs in local manifests."""

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from hackerrank.client import HackerRank

from hackerrank_manifests.inspection import inspect_manifests


class Record(Protocol):
    """The identity needed to match a record with its declaration."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...


def _replacements[T: Record](
    *, records: Iterable[T], declared: Iterable[tuple[str, str | None]]
) -> list[T]:
    managed: dict[str, set[str]] = {}
    for name, identifier in declared:
        if identifier is not None:
            managed.setdefault(name, set()).add(identifier)
    return [
        record
        for record in records
        if record.name in managed and record.id not in managed[record.name]
    ]


def report_orphans(
    *, client: HackerRank, root: Path, source: Path, delete_templates: bool
) -> None:
    """Report same-name replacements and optionally delete their templates."""
    index = inspect_manifests(root=root, source=source, guides=None)
    questions = _replacements(
        records=client.questions.iter_all(status="active"),
        declared=(
            (item.name, item.question_id) for item in index.questions.values()
        ),
    )
    templates = _replacements(
        records=client.interview_templates.iter_all(),
        declared=(
            (item.name, item.template_id) for item in index.templates.values()
        ),
    )
    for question in questions:
        print(
            f"Orphan question {question.id}: {question.name} (remove it in the HackerRank web interface)"
        )
    for template in templates:
        if delete_templates:
            client.interview_templates.delete(template_id=template.id)
            print(
                f"Deleted orphan interview template {template.id}: {template.name}"
            )
        else:
            print(
                f"Orphan interview template {template.id}: {template.name} (--delete-templates deletes it)"
            )
    if not questions and not templates:
        print("No orphan HackerRank questions or interview templates")
