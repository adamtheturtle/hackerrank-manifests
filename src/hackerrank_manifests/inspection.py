"""Expose the local manifest metadata needed by rendering tools."""

from pathlib import Path

from hackerrank.types import QuestionType
from pydantic import BaseModel

from hackerrank_manifests.guidelines import (
    ResolvedGuideline,
    render_system_prompt,
    resolve_guideline,
)
from hackerrank_manifests.manifests import (
    QuestionManifest,
    TemplateManifest,
    inside,
    read_declaration,
)


class QuestionIdentity(BaseModel):
    """The declaration's identity and prompt references."""

    name: str
    question_id: str | None
    question_type: QuestionType
    system_prompt_files: list[str]


class ManifestIndex(BaseModel):
    """Manifest metadata keyed by repository-relative paths."""

    questions: dict[str, QuestionIdentity]
    templates: dict[str, TemplateManifest]
    guidelines: dict[str, ResolvedGuideline]


def inspect_manifests(
    *, root: Path, source: Path, guides: Path | None
) -> ManifestIndex:
    """Load question, template, and guideline metadata without preparing uploads."""
    questions: dict[str, QuestionIdentity] = {}
    templates: dict[str, TemplateManifest] = {}
    guidelines: dict[str, ResolvedGuideline] = {}
    for candidate in sorted(source.rglob("hackerrank-question.yml")):
        reference = candidate.relative_to(root).as_posix()
        item = read_declaration(inside(root, reference), QuestionManifest)
        questions[reference] = QuestionIdentity(
            name=item.name,
            question_id=item.question_id,
            question_type=item.question_type,
            system_prompt_files=item.system_prompt_files or [],
        )
    for candidate in sorted(
        source.rglob("hackerrank-interview-template*.yml")
    ):
        reference = candidate.relative_to(root).as_posix()
        templates[reference] = read_declaration(
            inside(root, reference), TemplateManifest
        )
    if guides is not None:
        for candidate in sorted(guides.rglob("*-interviewer-guideline.yml")):
            reference = candidate.relative_to(root).as_posix()
            guidelines[reference] = resolve_guideline(
                root, inside(root, reference)
            )
    return ManifestIndex(
        questions=questions, templates=templates, guidelines=guidelines
    )


class PromptSelection(BaseModel):
    """The prompt, first fragment, and optional starter for a local runner."""

    prompt: str | None
    baseline: str | None
    project: str | None


def inspect_prompt(
    *, root: Path, manifest: str, language: str | None
) -> PromptSelection:
    """Select the declared prompt for a project or a named guideline view."""
    path = inside(root, manifest)
    if path.name == "hackerrank-question.yml":
        if language is not None:
            raise ValueError(
                "--language is only used with guideline manifests"
            )
        question = read_declaration(path, QuestionManifest)
        project = path.relative_to(root).as_posix()
        files = question.system_prompt_files or []
    elif path.name.endswith("-interviewer-guideline.yml"):
        guide = resolve_guideline(root, path)
        views = {
            view.language: view for view in [*guide.questions, *guide.previews]
        }
        if language is None or language not in views:
            raise ValueError(
                f"Choose a --language from this manifest: {', '.join(views)}"
            )
        view = views[language]
        project = view.project
        files = view.system_prompt_files
    else:
        raise ValueError(
            "Use a hackerrank-question.yml or a *-interviewer-guideline.yml manifest"
        )
    return PromptSelection(
        prompt=render_system_prompt(root, files),
        baseline=render_system_prompt(root, files[:1]),
        project=project,
    )
