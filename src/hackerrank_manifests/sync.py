"""Publish prepared questions and templates in dependency order."""

from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Protocol

from hackerrank.client import HackerRank
from hackerrank.types import Question, QuestionChanges, QuestionType

from hackerrank_manifests.ids import record_remote_id
from hackerrank_manifests.manifests import PreparedQuestion, PreparedStarter
from hackerrank_manifests.publishing import (
    Template,
    create_question,
    publish_question,
    publish_template,
    require_active_question,
    share_template,
    unique_id,
)


@dataclass(frozen=True, kw_only=True)
class Shard:
    """A stable subset of question IDs."""

    index: int
    count: int

    def __post_init__(self) -> None:
        if not 0 <= self.index < self.count:
            raise ValueError("A shard requires 0 <= INDEX < COUNT")

    def contains(self, question_id: str) -> bool:
        """Assign each numeric ID to exactly one shard."""
        return int(question_id) % self.count == self.index


def sync_question(
    *,
    client: HackerRank,
    question: PreparedQuestion,
    create_missing: bool,
    adopt_by_name: bool = True,
    verify_type: bool = True,
    log: Callable[[str], None] = print,
) -> str | None:
    """Publish a question, recording its assigned ID before uploading assets."""
    declaration = question.declaration
    question_id = declaration.question_id
    created = False
    if question_id is None:
        if not create_missing:
            log(f"Skipped {question.path}: missing question_id")
            return None
        if adopt_by_name:
            question_id = unique_id(
                client.questions.iter_all(status="active"),
                name=declaration.name,
            )
        if question_id is None:
            question_id = create_question(
                client,
                changes=question.changes,
                question_type=declaration.question_type,
                environment_name=declaration.environment_name,
            )
            created = True
        else:
            require_active_question(
                client,
                question_id=question_id,
                expected_type=declaration.question_type,
            )
        record_remote_id(question.path, field="question_id", value=question_id)
    if (
        declaration.question_type is QuestionType.DESIGN
        and question.archive is None
    ):
        if not created:
            client.questions.update_metadata(
                question_id=question_id,
                changes=question.changes,
                skip_unchanged=True,
                expected_type=declaration.question_type.value,
                expected_status="active",
            )
    else:
        publish_question(
            client,
            question_id=question_id,
            changes=question.changes,
            archive=question.archive,
            newly_created=created,
            expected_type=declaration.question_type if verify_type else None,
        )
    log(f"Published question {question_id}: {declaration.name}")
    return question_id


def stage_replacement_starter(
    *,
    client: HackerRank,
    question_id: str,
    current: Question,
    starter: PreparedStarter,
    default_duration: int,
) -> QuestionChanges:
    """Upload a starter and return its settings while retaining question content."""
    if starter.archive is None:
        raise ValueError("A replacement starter requires an archive")
    starter.archive.upload(client, question_id=question_id)
    return replace(
        starter.changes,
        problem_statement="" if current.problem_statement is None else None,
        recommended_duration=default_duration
        if current.recommended_duration in (None, 0)
        else None,
        scoring_command=starter.changes.scoring_command or "true",
        scoring_files=starter.changes.scoring_files or [],
        readonly_paths=[],
    )


class TemplateUpdates(Protocol):
    """Apply custom question updates for a template."""

    def __call__(
        self,
        *,
        client: HackerRank,
        create_missing: bool,
        shard: Shard | None,
    ) -> Sequence[int]: ...


class QuestionUpload(Protocol):
    """Publish a question from one local path."""

    def __call__(
        self, *, client: HackerRank, path: Path, create_missing: bool
    ) -> None: ...


@dataclass(frozen=True, kw_only=True)
class TemplateQuestions:
    """Ordered references and optional updates to apply before publication.

    Project paths identify questions that must participate in the question
    phase. Known IDs can be checked before processing custom references.
    """

    project_paths: Sequence[Path] = ()
    known_ids: Sequence[int] = ()
    unresolved: bool = False
    missing_projects: Sequence[Path] = ()
    update: TemplateUpdates | None = None

    @classmethod
    def from_variants(
        cls,
        *,
        project_paths: Sequence[Path],
        missing_projects: Sequence[Path],
        entries: Sequence[int | QuestionVariant],
        publisher: VariantPublisher,
    ) -> TemplateQuestions:
        """Resolve the recorded IDs and bind publication of generated variants."""
        values = [
            entry if isinstance(entry, int) else entry.question_id
            for entry in entries
        ]
        return cls(
            project_paths=project_paths,
            missing_projects=missing_projects,
            known_ids=list(
                dict.fromkeys(
                    int(value) for value in values if value is not None
                )
            ),
            unresolved=bool(missing_projects) or None in values,
            update=partial(publisher.publish, entries=entries),
        )

    def publish(
        self, client: HackerRank, *, create_missing: bool, shard: Shard | None
    ) -> Sequence[int]:
        """Apply any custom question updates and return the ordered IDs."""
        if self.update is not None:
            return self.update(
                client=client, create_missing=create_missing, shard=shard
            )
        return self.known_ids


@dataclass(frozen=True, kw_only=True)
class TemplatePublication:
    """A template with lazily resolved questions and account settings."""

    path: Path
    name: str
    template_id: str | None
    questions: Callable[[], TemplateQuestions]
    role_id: str | None = None
    scorecard_id: int | None = None
    teams: Sequence[tuple[str, str]] = ()

    def publish(
        self,
        client: HackerRank,
        *,
        create_missing: bool,
        templates_only: bool = False,
        log: Callable[[str], None] = print,
    ) -> None:
        """Resolve the target, sync its questions, and share the template."""
        template_id = self.template_id
        if template_id is None:
            if not create_missing:
                log(f"Skipped {self.path}: missing template_id")
                return
            template_id = unique_id(
                client.interview_templates.iter_all(), name=self.name
            )
            if template_id is not None:
                record_remote_id(
                    self.path, field="template_id", value=template_id
                )
        questions = self.questions()
        if questions.missing_projects:
            raise ValueError(
                f"{questions.missing_projects[0]} must have a question_id before its template can be synced"
            )
        if templates_only:
            ordered_ids = questions.known_ids
        else:
            for question_id in questions.known_ids:
                require_active_question(client, question_id=str(question_id))
            ordered_ids = questions.publish(
                client, create_missing=create_missing, shard=None
            )
        template_id = publish_template(
            client,
            template_id=template_id,
            template=Template(
                name=self.name,
                question_ids=ordered_ids,
                role_id=self.role_id,
                scorecard_id=self.scorecard_id,
            ),
            record_id=lambda value: record_remote_id(
                self.path, field="template_id", value=value
            ),
        )
        log(f"Published template {template_id}: {self.name}")
        share_template(client, template_id=template_id, teams=self.teams)


@dataclass(frozen=True, kw_only=True)
class Publication:
    """A repository's question phase and template phase."""

    question_ids: dict[Path, str | None]
    upload_question: QuestionUpload
    templates: Sequence[TemplatePublication]

    @property
    def can_shard(self) -> bool:
        """Require recorded IDs and a complete question phase before sharding."""
        if None in self.question_ids.values():
            return False
        for template in self.templates:
            if template.template_id is None:
                return False
            questions = template.questions()
            if questions.unresolved or any(
                path not in self.question_ids
                for path in questions.project_paths
            ):
                return False
        return True

    def publish(
        self,
        client: HackerRank,
        *,
        create_missing: bool = False,
        shard: Shard | None = None,
        templates_only: bool = False,
    ) -> None:
        """Run serially, upload one question shard, or publish templates alone."""
        if (shard is not None or templates_only) and not self.can_shard:
            raise ValueError(
                "Sharded publishing requires recorded IDs and resolved references"
            )
        if not templates_only:
            for path, question_id in self.question_ids.items():
                if shard is None or (
                    question_id is not None and shard.contains(question_id)
                ):
                    self.upload_question(
                        client=client, path=path, create_missing=create_missing
                    )
        for template in self.templates:
            if shard is None:
                template.publish(
                    client,
                    create_missing=create_missing,
                    templates_only=templates_only,
                )
            else:
                template.questions().publish(
                    client, create_missing=False, shard=shard
                )


def run_publication_cli(
    *,
    load: Callable[[], Publication],
    client_factory: Callable[[], AbstractContextManager[HackerRank]],
) -> None:
    """Expose serial publishing and shard orchestration to repository adapters."""
    parser = ArgumentParser()
    parser.add_argument("--create-missing", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-sharding", action="store_true")
    modes.add_argument(
        "--question-shard", nargs=2, metavar=("INDEX", "COUNT"), type=int
    )
    modes.add_argument("--templates-only", action="store_true")
    args = parser.parse_args()
    shard = None
    if args.question_shard is not None:
        index, count = args.question_shard
        try:
            shard = Shard(index=index, count=count)
        except ValueError as error:
            parser.error(str(error))
    publication = load()
    if args.check_sharding:
        print(str(publication.can_shard).lower())
        return
    if (
        shard is not None or args.templates_only
    ) and not publication.can_shard:
        parser.error(
            "Sharded publishing requires recorded IDs and resolved references"
        )
    with client_factory() as client:
        publication.publish(
            client,
            create_missing=args.create_missing,
            shard=shard,
            templates_only=args.templates_only,
        )


@dataclass(frozen=True, kw_only=True)
class QuestionVariant:
    """An existing or provisionable question with custom preparation."""

    source: Path
    variant: str
    name: str
    question_id: str | None
    publish: Callable[[HackerRank, str | None], str]


@dataclass
class VariantPublisher:
    """Apply custom updates once per source and question in a publication."""

    published: dict[str, tuple[Path, str]] = field(default_factory=dict)

    def publish(
        self,
        *,
        client: HackerRank,
        entries: Sequence[int | QuestionVariant],
        create_missing: bool,
        shard: Shard | None,
    ) -> list[int]:
        """Resolve named questions, process the shard, and preserve order."""
        needs_lookup = any(
            isinstance(entry, QuestionVariant) and entry.question_id is None
            for entry in entries
        )
        names = (
            [
                (question.name, question.id)
                for question in client.questions.iter_all(status="active")
            ]
            if needs_lookup
            else []
        )
        ids: list[int] = []
        for entry in entries:
            if isinstance(entry, int):
                ids.append(entry)
                continue
            question_id = entry.question_id
            if question_id is None:
                matches = [
                    record_id
                    for name, record_id in names
                    if name == entry.name
                ]
                if len(matches) > 1:
                    raise ValueError(
                        f"Multiple HackerRank records named {entry.name!r}"
                    )
                question_id = next(iter(matches), None)
            if shard is not None and (
                question_id is None or not shard.contains(question_id)
            ):
                continue
            origin = (entry.source, entry.variant)
            if (
                question_id is None
                or self.published.get(question_id) != origin
            ):
                if question_id is None and not create_missing:
                    raise ValueError(f"{entry.name} requires --create-missing")
                resolved = entry.publish(client, question_id)
                if question_id is None:
                    names.append((entry.name, resolved))
                self.published[resolved] = origin
                question_id = resolved
            ids.append(int(question_id))
        return ids
