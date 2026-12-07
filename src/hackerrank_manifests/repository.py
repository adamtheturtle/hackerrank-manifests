"""Prepare and publish manifests from a repository directory."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hackerrank.client import HackerRank

from hackerrank_manifests.ids import record_remote_id as record_remote_id
from hackerrank_manifests.manifests import (
    ExistingQuestion,
    PreparedQuestion,
    TemplateManifest,
    inside,
    prepare_question,
    read_declaration,
)
from hackerrank_manifests.publishing import (
    publication_step,
    require_active_question,
)
from hackerrank_manifests.sync import (
    TemplatePublication,
    TemplateQuestions,
    sync_question,
)


@dataclass(frozen=True, kw_only=True)
class PreparedTemplate:
    """A template and its resolved references, in declaration order."""

    path: Path
    declaration: TemplateManifest
    references: tuple[Path | ExistingQuestion, ...]


@dataclass(frozen=True, kw_only=True)
class Repository:
    """Validated local input for an entire publication."""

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
                target = inside(root=root, reference=entry)
                if target not in questions:
                    raise ValueError(
                        f"{path}: no question manifest at {entry!r}"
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

    def publish(
        self,
        *,
        client: HackerRank,
        create_missing: bool = False,
        adopt_by_name: bool = True,
        log: Callable[[str], None] = print,
    ) -> None:
        """Publish questions first and templates only after they succeed."""
        ids = {
            item.path: item.declaration.question_id for item in self.questions
        }
        for template in self.templates:
            if template.declaration.template_id is None and not create_missing:
                continue
            for reference in template.references:
                if isinstance(reference, ExistingQuestion):
                    require_active_question(
                        client=client, question_id=reference.question_id
                    )
                elif ids[reference] is None and not create_missing:
                    raise ValueError(
                        f"{reference}: template requires a question ID"
                    )
        for item in self.questions:
            ids[item.path] = sync_question(
                client=client,
                question=item,
                create_missing=create_missing,
                adopt_by_name=adopt_by_name,
                log=log,
            )
        for item in self.templates:
            declaration = item.declaration
            if declaration.template_id is None and not create_missing:
                log(f"Skipped {item.path}: missing template_id")
                continue
            ordered_ids: list[int] = []
            for reference in item.references:
                question_id = (
                    reference.question_id
                    if isinstance(reference, ExistingQuestion)
                    else ids[reference]
                )
                if question_id is None:
                    raise ValueError(
                        f"{reference}: template requires a question ID"
                    )
                ordered_ids.append(int(question_id))

            TemplatePublication(
                path=item.path,
                name=declaration.name,
                template_id=declaration.template_id,
                role_id=declaration.role_id,
                scorecard_id=declaration.scorecard_id,
                teams=declaration.shared_teams,
                adopt_by_name=adopt_by_name,
                questions=lambda ids=ordered_ids, /: TemplateQuestions(
                    known_ids=ids
                ),
            ).publish(
                client=client,
                create_missing=create_missing,
                templates_only=True,
                log=log,
            )
