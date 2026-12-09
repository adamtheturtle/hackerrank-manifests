"""Resolve guideline declarations and publish their generated notes."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from hackerrank.client import HackerRank
from hackerrank.question_validation import validate_custom_system_prompt
from hackerrank.types import Question, QuestionChanges, QuestionType
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hackerrank_manifests.artifacts import GuidelineArtifacts
from hackerrank_manifests.manifests import (
    Declaration,
    QuestionManifest,
    RemoteID,
    inside,
    read_declaration,
    render_problem_statement,
)
from hackerrank_manifests.publishing import require_active_question


class View(BaseModel):
    """A rendered question variant with an optional existing ID."""

    model_config = ConfigDict(extra="forbid")
    language: str
    name: str
    question_id: RemoteID | None = None
    problem_statement: str | None = None
    workspace: str | None = None
    system_prompt_files: list[str] = Field(default_factory=list)


class ProjectView(BaseModel):
    """Interviewer notes for an independently declared project."""

    model_config = ConfigDict(extra="forbid")
    language: str
    project: str


class Guideline(Declaration):
    """A collection of interviewer-note variants."""

    question_type: QuestionType
    questions: list[View | ProjectView] = Field(default_factory=list)
    previews: list[View] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_languages(self) -> "Guideline":
        languages = [
            view.language for view in [*self.questions, *self.previews]
        ]
        if not languages:
            raise ValueError(
                "Interviewer guideline requires questions or previews"
            )
        if len(set(languages)) != len(languages):
            raise ValueError("Duplicate interviewer guideline language")
        return self


class ResolvedView(View):
    """A view with the fields inherited from its linked project."""

    project: str | None = None


class ResolvedGuideline(BaseModel):
    """Question targets and preview metadata used by renderers."""

    question_type: QuestionType
    questions: list[ResolvedView]
    previews: list[ResolvedView]


def resolve_view(*, root: Path, view: View | ProjectView) -> ResolvedView:
    """Use the declared view or inherit fields from its question manifest."""
    if isinstance(view, View):
        return ResolvedView.model_validate(obj=view.model_dump())
    path = inside(root=root, reference=view.project)
    question = read_declaration(path=path, model=QuestionManifest)
    if question.problem_statement is None:
        raise ValueError(f"{path}: a linked project requires a statement")
    return ResolvedView(
        language=view.language,
        project=view.project,
        name=question.name,
        question_id=question.question_id,
        problem_statement=render_problem_statement(
            statement=question.problem_statement,
            format=question.problem_statement_format,
        ),
        system_prompt_files=question.system_prompt_files or [],
    )


def resolve_guideline(*, root: Path, path: Path) -> ResolvedGuideline:
    """Resolve the variants in one guideline mapping."""
    declaration = read_declaration(path=path, model=Guideline)
    return ResolvedGuideline(
        question_type=declaration.question_type,
        questions=[
            resolve_view(root=root, view=view)
            for view in declaration.questions
        ],
        previews=[
            resolve_view(root=root, view=view) for view in declaration.previews
        ],
    )


def validate_guideline_question_ids[Reference: str | Path](
    *, guidelines: Mapping[Reference, ResolvedGuideline]
) -> None:
    """Reject duplicate targets across the supplied guideline mappings.

    Preview variants and questions awaiting an ID do not claim a target.
    """
    seen: set[str] = set()
    for reference, guide in guidelines.items():
        for view in guide.questions:
            question_id = view.question_id
            if question_id is None:
                continue
            if question_id in seen:
                raise ValueError(
                    f"{reference}: duplicate question {question_id}"
                )
            seen.add(question_id)


def render_system_prompt(
    *, root: Path, files: Sequence[str] | None
) -> str | None:
    """Compose the declared Markdown fragments in order."""
    if not files:
        return None
    paths = [inside(root=root, reference=reference) for reference in files]
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate system prompt file")
    if any(path.suffix != ".md" for path in paths):
        raise ValueError("system_prompt_files must be Markdown files")
    contents = [path.read_bytes().decode(encoding="utf-8") for path in paths]
    if any(not fragment.strip() for fragment in contents):
        raise ValueError("System prompt files must contain text")
    prompt, *following = contents
    for part in following:
        if not prompt.endswith(("\n\n", "\n\r\n")):
            prompt += "\n" if prompt.endswith("\n") else "\n\n"
        prompt += part
    validate_custom_system_prompt(
        question_type=None, custom_system_prompt=prompt
    )
    return prompt


def guideline_changes(
    *, question: Question, view: View, notes: str, prompt: str | None
) -> QuestionChanges:
    """Prepare metadata shared by guideline and repository publication."""
    if question.recommended_duration is None or (
        view.problem_statement is None and question.problem_statement is None
    ):
        raise ValueError(
            f"Question {question.id} lacks fields required to update its name and notes"
        )
    return QuestionChanges(
        name=view.name,
        problem_statement=view.problem_statement,
        internal_notes=notes,
        custom_system_prompt=prompt
        if question.supports_custom_system_prompt
        else None,
    )


@dataclass(frozen=True, kw_only=True)
class _PreparedGuideline:
    view: ResolvedView
    notes: str
    prompt: str | None


def publish_guidelines(
    *,
    client: HackerRank,
    root: Path,
    mappings: Path,
    output: Path,
    index: Path | None = None,
) -> None:
    """Update existing questions from rendered notes and declared metadata."""
    targets: dict[str, _PreparedGuideline] = {}
    artifacts = GuidelineArtifacts(
        output=output, mappings=mappings, index=index
    )
    paths: set[Path] = set()
    guides: dict[Path, ResolvedGuideline] = {}
    for candidate in sorted(
        mappings.rglob(pattern="*-interviewer-guideline.yml")
    ):
        path = inside(
            root=root, reference=candidate.relative_to(root).as_posix()
        )
        guides[candidate] = resolve_guideline(root=root, path=path)
    validate_guideline_question_ids(guidelines=guides)
    for candidate, guide in guides.items():
        path = candidate.resolve()
        for view in guide.questions:
            if view.question_id is None:
                raise ValueError(f"{path}: {view.name} requires a question_id")
            fragment = artifacts.path(mapping=path, language=view.language)
            paths.add(fragment)
            notes = fragment.read_text(encoding="utf-8")
            targets[view.question_id] = _PreparedGuideline(
                view=view,
                notes=notes,
                prompt=render_system_prompt(
                    root=root, files=view.system_prompt_files
                ),
            )
    artifacts.check(paths=paths)
    for question_id, target in targets.items():
        question = require_active_question(
            client=client, question_id=question_id
        )
        client.questions.update_metadata(
            question_id=question_id,
            changes=guideline_changes(
                question=question,
                view=target.view,
                notes=target.notes,
                prompt=target.prompt,
            ),
        )
        print(
            f"Uploaded interviewer guidelines for {question_id}: {target.view.name}"
        )
