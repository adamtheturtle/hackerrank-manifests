"""Publish prepared content through the HackerRank SDK."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from hackerrank.client import HackerRank
from hackerrank.exceptions import NotFoundError
from hackerrank.types import JSONValue, Question, QuestionChanges, QuestionType

from hackerrank_manifests.manifests import Archive as Archive


@contextmanager
def publication_step(*, context: str) -> Generator[None]:
    """Annotate a failure while preserving the original exception type."""
    try:
        yield
    except Exception as error:
        error.add_note(context)
        raise


class NamedRecord(Protocol):
    """A record that has a name and a stable account identifier."""

    @property
    def name(self) -> str: ...

    @property
    def id(self) -> str: ...


def unique_id(*, records: Iterable[NamedRecord], name: str) -> str | None:
    """Return the sole exact match or raise on an ambiguous name."""
    matches = [record.id for record in records if record.name == name]
    if len(matches) > 1:
        raise ValueError(f"Multiple HackerRank records named {name!r}")
    return next(iter(matches), None)


def _missing_question(*, question_id: str) -> ValueError:
    return ValueError(
        f"HackerRank question {question_id} returned 404. "
        "Check the question list with status=archived before treating "
        "the ID as missing or diagnosing a permission problem."
    )


def require_active_question(
    *,
    client: HackerRank,
    question_id: str,
    newly_created: bool = False,
    expected_type: QuestionType | None = None,
) -> Question:
    """Read an active question, waiting for a newly created ID to appear."""
    try:
        if newly_created:
            result = client.questions.wait_until_readable(
                question_id=question_id, retry_delays=(1, 1, 2, 4, 8)
            )
        else:
            result = client.questions.get(question_id=question_id)
    except NotFoundError as error:
        raise _missing_question(question_id=question_id) from error
    if result.status != "active":
        raise ValueError(
            f"HackerRank question {question_id} has status {result.status!r}; "
            "only active questions can be synced"
        )
    if expected_type is not None and result.type != expected_type.value:
        raise ValueError(
            f"Question {question_id} has type {result.type!r}, expected {expected_type.value!r}"
        )
    return result


def upload_archive(
    *, client: HackerRank, archive: Archive, question_id: str
) -> None:
    """Replace a question's project archive with prepared bytes."""
    client.questions.upload_project_zip(
        question_id=question_id,
        file=archive.content,
        filename=archive.filename,
    )


def create_question(
    *,
    client: HackerRank,
    question_type: QuestionType,
    changes: QuestionChanges,
    environment_name: str | None = None,
) -> str:
    """Create a question from prepared fields."""
    if (
        changes.name is None
        or changes.problem_statement is None
        or changes.recommended_duration is None
    ):
        raise ValueError(
            "Creating a question requires name, problem statement and duration"
        )
    account_environment_id = (
        changes.environment_id
        if environment_name is None
        else client.environments.get_by_name(name=environment_name).id
    )
    testcases: list[Mapping[str, JSONValue]] | None = (
        None if changes.testcases is None else list(changes.testcases)
    )
    return client.questions.create(
        name=changes.name,
        type=question_type.value,
        problem_statement=changes.problem_statement,
        recommended_duration=changes.recommended_duration,
        internal_notes=changes.internal_notes,
        languages=changes.languages,
        tags=changes.tags,
        options=changes.options,
        answer=changes.answer,
        score=changes.score,
        environment_id=account_environment_id,
        role_type=changes.role_type,
        scoring_command=changes.scoring_command,
        scoring_files=changes.scoring_files,
        readonly_paths=changes.readonly_paths,
        default_files=changes.default_files,
        configuration=changes.configuration,
        testcases=testcases,
        custom_system_prompt=changes.custom_system_prompt,
    ).id


def publish_question(
    *,
    client: HackerRank,
    question_id: str,
    changes: QuestionChanges,
    archive: Archive | None,
    newly_created: bool = False,
    expected_type: QuestionType | None = None,
) -> None:
    """Verify the target, replace its starter archive, then update metadata."""
    if archive is not None or newly_created:
        with publication_step(
            context=f"Failed to verify visibility of question {question_id}"
        ):
            require_active_question(
                client=client,
                question_id=question_id,
                newly_created=newly_created,
                expected_type=expected_type,
            )
    if archive is not None:
        with publication_step(
            context=f"Failed to upload project archive for question {question_id}"
        ):
            upload_archive(
                client=client, archive=archive, question_id=question_id
            )
    context = f"Failed to update metadata for question {question_id}"
    if archive is not None:
        context += " after the project archive upload succeeded"
    with publication_step(context=context):
        try:
            client.questions.update_metadata(
                question_id=question_id,
                changes=changes,
                expected_status="active",
                expected_type=None
                if expected_type is None
                else expected_type.value,
            )
        except NotFoundError as error:
            raise _missing_question(question_id=question_id) from error


@dataclass(frozen=True, kw_only=True)
class Template:
    """Prepared template metadata and ordered question IDs."""

    name: str
    question_ids: Sequence[int]
    role_id: str | None = None
    scorecard_id: int | None = None


def publish_template(
    *,
    client: HackerRank,
    template_id: str | None,
    template: Template,
    record_id: Callable[[str], None],
) -> str:
    """Create or update a template while preserving the declared order."""
    question_ids = list(dict.fromkeys(template.question_ids))
    if template_id is None:
        created = client.interview_templates.create(
            name=template.name,
            role_id=template.role_id,
            question_ids=question_ids,
        )
        template_id = created.id
        record_id(template_id)
        if template.scorecard_id is not None:
            client.interview_templates.update(
                template_id=template_id, scorecard_id=template.scorecard_id
            )
    else:
        client.interview_templates.update(
            template_id=template_id,
            name=template.name,
            role_id=template.role_id,
            scorecard_id=template.scorecard_id,
        )
    client.interview_templates.reconcile_question_order(
        template_id=template_id, question_ids=question_ids
    )
    return template_id


class TeamGrant(Protocol):
    """A team name and its assigned role on a template."""

    @property
    def name(self) -> str: ...

    @property
    def role(self) -> str: ...


def share_template(
    *, client: HackerRank, template_id: str, teams: Sequence[TeamGrant]
) -> None:
    """Upsert roles for the declared teams while preserving other grants."""
    if not teams:
        return
    names = {grant.name for grant in teams}
    matches: dict[str, list[str]] = {name: [] for name in names}
    for team in client.teams.iter_all():
        if team.name in matches:
            matches[team.name].append(team.id)
    for name in sorted(names):
        if not matches[name]:
            raise ValueError(f"No HackerRank team named {name}")
        if len(matches[name]) != 1:
            raise ValueError(
                f"Expected one HackerRank team named {name!r}, found {len(matches[name])}"
            )
    client.interview_templates.explicit_sharing_roles.update_access(
        template_id=template_id,
        explicit_roles=[
            {
                "rollable_type": "team",
                "rollable_id": int(matches[grant.name][0]),
                "role_name": grant.role,
            }
            for grant in teams
        ],
    )
