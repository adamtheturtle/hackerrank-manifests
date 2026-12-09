"""Validate manifests from a repository directory."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hackerrank_manifests.manifests import (
    ExistingQuestion,
    GuidelineReference,
    PreparedQuestion,
    TemplateManifest,
    inside,
    prepare_question,
    read_declaration,
)
from hackerrank_manifests.publishing import publication_step


@dataclass(frozen=True, kw_only=True)
class PreparedTemplate:
    """A template and its resolved references, in declaration order."""

    path: Path
    declaration: TemplateManifest
    references: tuple[Path | ExistingQuestion, ...]


@dataclass(frozen=True, kw_only=True)
class Repository:
    """Validated local manifests."""

    questions: tuple[PreparedQuestion, ...]
    templates: tuple[PreparedTemplate, ...]

    @classmethod
    def load(cls, *, root: Path) -> Repository:
        """Discover manifests and validate referenced questions and assets."""
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Expected a repository directory: {root}")
        questions: dict[Path, PreparedQuestion] = {}
        for path in sorted(root.rglob(pattern="hackerrank-question.yml")):
            resolved = inside(
                root=root, reference=path.relative_to(root).as_posix()
            )
            with publication_step(
                context=f"Failed to prepare question from {resolved}"
            ):
                questions[resolved] = prepare_question(
                    path=resolved, root=root
                )
        templates: list[PreparedTemplate] = []
        for candidate in sorted(
            root.rglob(pattern="hackerrank-interview-template*.yml")
        ):
            path = inside(
                root=root, reference=candidate.relative_to(root).as_posix()
            )
            item = read_declaration(path=path, model=TemplateManifest)
            references: list[Path | ExistingQuestion] = []
            for entry in item.questions:
                if isinstance(entry, ExistingQuestion):
                    references.append(entry)
                    continue
                if isinstance(entry, GuidelineReference):
                    raise ValueError(
                        f"{path}: guideline references require configured publishing"
                    )
                target = inside(root=root, reference=entry.project)
                if target not in questions:
                    raise ValueError(
                        f"{path}: no question manifest at {entry.project!r}"
                    )
                references.append(target)
            templates.append(
                PreparedTemplate(
                    path=path, declaration=item, references=tuple(references)
                )
            )
        if not questions and not templates:
            raise ValueError(f"No HackerRank manifests found in {root}")
        return cls(
            questions=tuple(questions.values()), templates=tuple(templates)
        )
