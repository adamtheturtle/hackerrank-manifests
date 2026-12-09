"""Publish prepared questions and templates in dependency order."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Protocol

import click
from hackerrank.client import HackerRank
from hackerrank.types import Question, QuestionChanges, QuestionType

from hackerrank_manifests.ids import record_remote_id
from hackerrank_manifests.manifests import PreparedQuestion, PreparedStarter
from hackerrank_manifests.publishing import (
    Archive,
    TeamGrant,
    Template,
    create_question,
    publication_step,
    publish_question,
    publish_template,
    require_active_question,
    share_template,
    unique_id,
    upload_archive,
)


@dataclass(frozen=True, kw_only=True)
class Shard:
    """A stable subset of question IDs."""

    index: int
    count: int

    def __post_init__(self) -> None:
        if not 0 <= self.index < self.count:
            raise ValueError("A shard requires 0 <= INDEX < COUNT")

    def contains(self, *, question_id: str) -> bool:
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
            with publication_step(
                context=f"Failed to look up an existing question for {question.path}"
            ):
                question_id = unique_id(
                    records=client.questions.iter_all(status="active"),
                    name=declaration.name,
                )
        if question_id is None:
            with publication_step(
                context=f"Failed to create a question for {question.path}"
            ):
                question_id = create_question(
                    client=client,
                    changes=question.changes,
                    question_type=declaration.question_type,
                    environment_name=declaration.environment_name,
                )
            created = True
        else:
            with publication_step(
                context=f"Failed to verify question {question_id} for {question.path}"
            ):
                require_active_question(
                    client=client,
                    question_id=question_id,
                    expected_type=declaration.question_type,
                )
        with publication_step(
            context=f"Failed to record question ID {question_id} in {question.path}"
        ):
            record_remote_id(
                path=question.path, field="question_id", value=question_id
            )
    if (
        declaration.question_type is QuestionType.DESIGN
        and question.archive is None
    ):
        if not created:
            with publication_step(
                context=f"Failed to update metadata for question {question_id} ({question.path})"
            ):
                client.questions.update_metadata(
                    question_id=question_id,
                    changes=question.changes,
                    skip_unchanged=True,
                    expected_type=declaration.question_type.value,
                    expected_status="active",
                )
    else:
        with publication_step(context=f"Question manifest: {question.path}"):
            publish_question(
                client=client,
                question_id=question_id,
                changes=question.changes,
                archive=question.archive,
                newly_created=created,
                expected_type=declaration.question_type
                if verify_type
                else None,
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
    upload_archive(
        client=client, archive=starter.archive, question_id=question_id
    )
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


@dataclass(frozen=True, kw_only=True)
class VariantSeed:
    """Initial fields and optional starter for a newly created variant."""

    changes: QuestionChanges
    archive: Archive | None = None
    environment_name: str | None = None


@dataclass(frozen=True, kw_only=True)
class VariantContent:
    """Content supplied by a generator for a question variant."""

    question_type: QuestionType
    changes: Callable[[Question], QuestionChanges]
    seed: Callable[[], VariantSeed]
    replacement: Callable[[], PreparedStarter] | None = None
    default_duration: int = 60


class RecordVariantID(Protocol):
    """Persist a newly assigned question ID in its declaration."""

    def __call__(self, *, value: str) -> None: ...


def sync_variant(
    client: HackerRank,
    question_id: str | None,
    /,
    *,
    prepare: Callable[[Question | None], VariantContent],
    record_id: RecordVariantID | None = None,
) -> str:
    """Provision or update a generated variant against an active question."""
    current = (
        require_active_question(client=client, question_id=question_id)
        if question_id is not None
        else None
    )
    content = prepare(current)
    if question_id is None:
        seed = content.seed()
        question_id = create_question(
            client=client,
            question_type=content.question_type,
            changes=seed.changes,
            environment_name=seed.environment_name,
        )
        if record_id is not None:
            record_id(value=question_id)
        if seed.archive is not None:
            upload_archive(
                client=client, archive=seed.archive, question_id=question_id
            )
        current = require_active_question(
            client=client, question_id=question_id, newly_created=True
        )
    assert current is not None
    if current.type != content.question_type.value:
        raise ValueError(
            f"{current.name} has type {current.type!r}, expected {content.question_type.value!r}"
        )
    changes = content.changes(current)
    if content.replacement is not None:
        starter = stage_replacement_starter(
            client=client,
            question_id=question_id,
            current=current,
            starter=content.replacement(),
            default_duration=content.default_duration,
        )
        changes = replace(
            starter,
            name=changes.name,
            internal_notes=changes.internal_notes,
            problem_statement=changes.problem_statement,
            custom_system_prompt=changes.custom_system_prompt,
        )
    client.questions.update_metadata(question_id=question_id, changes=changes)
    return question_id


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
class UnresolvedVariant:
    """A guideline variant whose remote question ID is missing."""

    manifest: Path
    language: str
    name: str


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
    unresolved_variants: Sequence[UnresolvedVariant] = ()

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
            unresolved_variants=[
                UnresolvedVariant(
                    manifest=entry.source,
                    language=entry.variant,
                    name=entry.name,
                )
                for entry in entries
                if isinstance(entry, QuestionVariant)
                and entry.question_id is None
            ],
        )

    def publish(
        self, *, client: HackerRank, create_missing: bool, shard: Shard | None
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
    teams: Sequence[TeamGrant] = ()
    adopt_by_name: bool = True

    def publish(
        self,
        *,
        client: HackerRank,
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
            if self.adopt_by_name:
                template_id = unique_id(
                    records=client.interview_templates.iter_all(),
                    name=self.name,
                )
                if template_id is not None:
                    record_remote_id(
                        path=self.path, field="template_id", value=template_id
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
                require_active_question(
                    client=client, question_id=str(question_id)
                )
            ordered_ids = questions.publish(
                client=client, create_missing=create_missing, shard=None
            )
        template_id = publish_template(
            client=client,
            template_id=template_id,
            template=Template(
                name=self.name,
                question_ids=ordered_ids,
                role_id=self.role_id,
                scorecard_id=self.scorecard_id,
            ),
            record_id=lambda value, /: record_remote_id(
                path=self.path, field="template_id", value=value
            ),
        )
        log(f"Published template {template_id}: {self.name}")
        share_template(
            client=client, template_id=template_id, teams=self.teams
        )


@dataclass(frozen=True, kw_only=True)
class PublicationPlan:
    """Local records and references that need attention before sharding."""

    missing_question_ids: list[Path]
    missing_template_ids: list[Path]
    unresolved_templates: list[Path]
    unresolved_variants: list[UnresolvedVariant]
    external_projects: list[Path]

    @property
    def can_shard(self) -> bool:
        """Whether all targets and question jobs are known."""
        return not (
            self.missing_question_ids
            or self.missing_template_ids
            or self.unresolved_templates
            or self.unresolved_variants
            or self.external_projects
        )


@dataclass(frozen=True, kw_only=True)
class Publication:
    """A repository's question phase and template phase."""

    question_ids: dict[Path, str | None]
    upload_question: QuestionUpload
    templates: Sequence[TemplatePublication]
    preflight: Callable[[], None] | None = None

    @classmethod
    def discover(
        cls,
        *,
        root: Path,
        read_question_id: Callable[[Path], str | None],
        prepare_question: Callable[[Path], PreparedQuestion],
        load_template: Callable[[Path], TemplatePublication],
        preflight: Callable[[], None] | None = None,
        adopt_by_name: bool = True,
        verify_type: bool = True,
    ) -> Publication:
        """Discover local declarations and defer preparing assets until publication."""

        def upload(
            *, client: HackerRank, path: Path, create_missing: bool
        ) -> None:
            if create_missing or question_ids[path] is not None:
                with publication_step(
                    context=f"Failed to prepare question from {path}"
                ):
                    question = prepare_question(path)
                sync_question(
                    client=client,
                    question=question,
                    create_missing=create_missing,
                    adopt_by_name=adopt_by_name,
                    verify_type=verify_type,
                )
            else:
                print(f"Skipped {path}: missing question_id")

        question_ids = {
            path.resolve(): read_question_id(path)
            for path in sorted(root.rglob(pattern="hackerrank-question.yml"))
        }
        return cls(
            question_ids=question_ids,
            upload_question=upload,
            preflight=preflight,
            templates=[
                load_template(path)
                for path in sorted(
                    root.rglob(pattern="hackerrank-interview-template*.yml")
                )
            ],
        )

    def plan(self) -> PublicationPlan:
        """Describe outstanding IDs and references without contacting HackerRank."""
        unresolved_templates: list[Path] = []
        external_projects: set[Path] = set()
        unresolved_variants: dict[UnresolvedVariant, None] = {}
        for template in self.templates:
            questions = template.questions()
            if questions.unresolved:
                unresolved_templates.append(template.path)
            unresolved_variants.update(
                dict.fromkeys(questions.unresolved_variants)
            )
            external_projects.update(
                path
                for path in questions.project_paths
                if path not in self.question_ids
            )
        return PublicationPlan(
            missing_question_ids=[
                path
                for path, question_id in self.question_ids.items()
                if question_id is None
            ],
            missing_template_ids=[
                template.path
                for template in self.templates
                if template.template_id is None
            ],
            unresolved_templates=unresolved_templates,
            unresolved_variants=list(unresolved_variants),
            external_projects=sorted(external_projects),
        )

    @property
    def can_shard(self) -> bool:
        """Require recorded IDs and a complete question phase before sharding."""
        if None in self.question_ids.values():
            return False
        if any(template.template_id is None for template in self.templates):
            return False
        return self.plan().can_shard

    def publish(
        self,
        *,
        client: HackerRank,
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
            if self.preflight is not None:
                self.preflight()
            for path, question_id in self.question_ids.items():
                if shard is None or (
                    question_id is not None
                    and shard.contains(question_id=question_id)
                ):
                    self.upload_question(
                        client=client, path=path, create_missing=create_missing
                    )
        for template in self.templates:
            if shard is None:
                template.publish(
                    client=client,
                    create_missing=create_missing,
                    templates_only=templates_only,
                )
            else:
                template.questions().publish(
                    client=client, create_missing=False, shard=shard
                )


def run_publication_cli(
    *,
    load: Callable[[], Publication],
    client_factory: Callable[[], AbstractContextManager[HackerRank]],
) -> None:
    """Expose serial publishing and shard orchestration to repository adapters."""

    @click.command(context_settings={"help_option_names": ["-h", "--help"]})
    @click.option("--create-missing", is_flag=True)
    @click.option("--check-sharding", is_flag=True)
    @click.option("--question-shard", nargs=2, metavar="INDEX COUNT", type=int)
    @click.option("--templates-only", is_flag=True)
    def publish(
        *,
        create_missing: bool,
        check_sharding: bool,
        question_shard: tuple[int, int] | None,
        templates_only: bool,
    ) -> None:
        """Publish questions and templates."""
        if (
            sum((check_sharding, question_shard is not None, templates_only))
            > 1
        ):
            raise click.UsageError(
                message="--check-sharding, --question-shard, and --templates-only are mutually exclusive."
            )
        shard = None
        if question_shard is not None:
            index, count = question_shard
            try:
                shard = Shard(index=index, count=count)
            except ValueError as error:
                raise click.UsageError(message=str(error)) from error
        publication = load()
        if check_sharding:
            click.echo(message=str(publication.can_shard).lower())
            return
        if (shard is not None or templates_only) and not publication.can_shard:
            raise click.UsageError(
                message="Sharded publishing requires recorded IDs and resolved references"
            )
        with client_factory() as client:
            publication.publish(
                client=client,
                create_missing=create_missing,
                shard=shard,
                templates_only=templates_only,
            )

    publish()


@dataclass(frozen=True, kw_only=True)
class QuestionVariant:
    """An existing or provisionable question with custom preparation."""

    source: Path
    variant: str
    name: str
    question_id: str | None
    publish: Callable[[HackerRank, str | None], str]
    record_id: RecordVariantID | None = None


@dataclass(frozen=True, kw_only=True)
class VariantPublisher:
    """Apply custom updates once per source and question in a publication."""

    published: dict[str, tuple[Path, str]] = field(default_factory=dict)
    adopt_by_name: bool = True

    def publish(
        self,
        *,
        client: HackerRank,
        entries: Sequence[int | QuestionVariant],
        create_missing: bool,
        shard: Shard | None,
    ) -> list[int]:
        """Resolve named questions, process the shard, and preserve order."""
        needs_lookup = self.adopt_by_name and any(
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
                question_id is None
                or not shard.contains(question_id=question_id)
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
                elif (
                    create_missing
                    and entry.question_id is None
                    and entry.record_id is not None
                ):
                    entry.record_id(value=resolved)
                self.published[resolved] = origin
                question_id = resolved
            ids.append(int(question_id))
        return ids
