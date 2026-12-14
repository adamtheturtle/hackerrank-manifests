"""Expose the local manifest metadata needed by rendering tools."""

from pathlib import Path

from hackerrank.question_validation import DEFAULT_SYSTEM_PROMPT_MAX_CHARS
from hackerrank.types import QuestionType
from pydantic import BaseModel

from hackerrank_manifests.guidelines import (
    ResolvedGuideline,
    ResolvedView,
    render_system_prompt,
    resolve_guideline,
)
from hackerrank_manifests.manifests import (
    ExistingQuestion,
    GuidelineReference,
    ProjectReference,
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

    def template_questions(
        self, *, template: str
    ) -> list[QuestionIdentity | ResolvedView | ExistingQuestion]:
        """Resolve ordered references, including external IDs and guide variants."""
        entries: list[QuestionIdentity | ResolvedView | ExistingQuestion] = []
        seen_projects: set[str] = set()
        seen_variants: set[tuple[str, str]] = set()
        for reference in self.templates[template].questions:
            if isinstance(reference, ExistingQuestion):
                entries.append(reference)
            elif isinstance(reference, GuidelineReference):
                guide = self.guidelines[reference.guideline]
                for view in reference.select(
                    variants={
                        view.language: view
                        for view in [*guide.questions, *guide.previews]
                    }
                ):
                    key = (reference.guideline, view.language)
                    if key not in seen_variants:
                        seen_variants.add(key)
                        entries.append(view)
            elif reference.project not in seen_projects:
                seen_projects.add(reference.project)
                entries.append(self.questions[reference.project])
        return entries


def inspect_manifests(
    *, root: Path, source: Path, guides: Path | None
) -> ManifestIndex:
    """Load question, template, and guideline metadata without preparing uploads."""
    questions: dict[str, QuestionIdentity] = {}
    templates: dict[str, TemplateManifest] = {}
    guidelines: dict[str, ResolvedGuideline] = {}
    question_references = {
        candidate.relative_to(root).as_posix()
        for candidate in source.rglob(pattern="hackerrank-question.yml")
    }
    if guides is not None:
        question_references.update(
            candidate.relative_to(root).as_posix()
            for candidate in guides.rglob(pattern="hackerrank-question.yml")
        )
    for candidate in sorted(
        source.rglob(pattern="hackerrank-interview-template*.yml")
    ):
        reference = candidate.relative_to(root).as_posix()
        template = read_declaration(
            path=inside(root=root, reference=reference), model=TemplateManifest
        )
        templates[reference] = template
        question_references.update(
            entry.project
            for entry in template.questions
            if isinstance(entry, ProjectReference)
        )
    for reference in sorted(question_references):
        item = read_declaration(
            path=inside(root=root, reference=reference), model=QuestionManifest
        )
        questions[reference] = QuestionIdentity(
            name=item.name,
            question_id=item.question_id,
            question_type=item.question_type,
            system_prompt_files=item.system_prompt_files or [],
        )
    if guides is not None:
        for candidate in sorted(
            guides.rglob(pattern="*-interviewer-guideline.yml")
        ):
            reference = candidate.relative_to(root).as_posix()
            guidelines[reference] = resolve_guideline(
                root=root, path=inside(root=root, reference=reference)
            )
    return ManifestIndex(
        questions=questions, templates=templates, guidelines=guidelines
    )


class PromptSelection(BaseModel):
    """The configured prompt, comparison baseline, and optional starter."""

    prompt: str | None
    baseline: str | None
    project: str | None


def inspect_prompt(
    *,
    root: Path,
    manifest: str,
    language: str | None,
    exclude_from_baseline: str | None = None,
    system_prompt_max_chars: int = DEFAULT_SYSTEM_PROMPT_MAX_CHARS,
) -> PromptSelection:
    """Select the declared prompt for a project or a named guideline view.

    The baseline uses the first declared file by default. To compare with
    all configured guidance apart from one draft, pass that file's
    repository-relative path as ``exclude_from_baseline``.
    """
    path = inside(root=root, reference=manifest)
    if path.name == "hackerrank-question.yml":
        if language is not None:
            raise ValueError(
                "--language is only used with guideline manifests"
            )
        question = read_declaration(path=path, model=QuestionManifest)
        project = path.relative_to(root).as_posix()
        files = question.system_prompt_files or []
    elif path.name.endswith("-interviewer-guideline.yml"):
        guide = resolve_guideline(root=root, path=path)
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
    baseline_files = files[:1]
    if exclude_from_baseline is not None:
        if (
            exclude_from_baseline in baseline_files
            or exclude_from_baseline not in files
        ):
            raise ValueError(
                "The baseline exclusion must name a configured prompt file after the first one"
            )
        baseline_files = [
            file for file in files if file != exclude_from_baseline
        ]
    return PromptSelection(
        prompt=render_system_prompt(
            root=root,
            files=files,
            system_prompt_max_chars=system_prompt_max_chars,
        ),
        baseline=render_system_prompt(
            root=root,
            files=baseline_files,
            system_prompt_max_chars=system_prompt_max_chars,
        ),
        project=project,
    )
