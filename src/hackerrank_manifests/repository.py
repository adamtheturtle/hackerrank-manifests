"""Prepare and publish manifests from a repository directory."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from hackerrank.client import HackerRank
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.events import DocumentStartEvent
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from hackerrank_manifests.manifests import (
    ExistingQuestion,
    PreparedQuestion,
    TemplateManifest,
    inside,
    prepare_question,
    read_declaration,
)
from hackerrank_manifests.publishing import (
    Template,
    create_question,
    publish_question,
    publish_template,
    require_active_question,
    share_template,
    unique_id,
)


def record_remote_id(path: Path, *, field: str, value: str) -> None:
    """Write an ID atomically, retaining comments and the document header."""
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    contents = path.read_text(encoding="utf-8")
    yaml.explicit_start = any(
        isinstance(event, DocumentStartEvent) and event.explicit
        for event in yaml.parse(contents)
    )
    data: object = yaml.load(contents)
    if not isinstance(data, CommentedMap):
        raise ValueError(f"{path}: expected a YAML mapping")
    if data.get(field) not in (None, value):
        raise ValueError(
            f"{path}: {field} changed before write-back to {value!r}"
        )
    quoted = SingleQuotedScalarString(value)
    if field in data:
        data[field] = quoted
    else:
        keys = list(data)
        position = keys.index("version") + 1 if "version" in keys else 0
        data.insert(position, field, quoted)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            yaml.dump(data, stream)
            stream.close()
            temporary.chmod(path.stat().st_mode & 0o777)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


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
    def load(cls, root: Path) -> Repository:
        """Discover manifests and validate referenced questions and assets."""
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Expected a repository directory: {root}")
        questions: dict[Path, PreparedQuestion] = {}
        for path in sorted(root.rglob("hackerrank-question.yml")):
            resolved = inside(root, path.relative_to(root).as_posix())
            questions[resolved] = prepare_question(resolved, root=root)
        templates: list[PreparedTemplate] = []
        for candidate in sorted(
            root.rglob("hackerrank-interview-template*.yml")
        ):
            path = inside(root, candidate.relative_to(root).as_posix())
            item = read_declaration(path, TemplateManifest)
            references: list[Path | ExistingQuestion] = []
            for entry in item.questions:
                if isinstance(entry, ExistingQuestion):
                    references.append(entry)
                    continue
                target = inside(root, entry)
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
        client: HackerRank,
        *,
        create_missing: bool = False,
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
                        client, question_id=reference.question_id
                    )
                elif ids[reference] is None and not create_missing:
                    raise ValueError(
                        f"{reference}: template requires a question ID"
                    )
        for item in self.questions:
            declaration = item.declaration
            question_id = ids[item.path]
            created = False
            if question_id is None:
                if not create_missing:
                    log(f"Skipped {item.path}: missing question_id")
                    continue
                existing = client.questions.iter_all(status="active")
                question_id = unique_id(existing, name=declaration.name)
                if question_id is None:
                    question_id = create_question(
                        client,
                        changes=item.changes,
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
                record_remote_id(
                    item.path, field="question_id", value=question_id
                )
                ids[item.path] = question_id
            publish_question(
                client,
                question_id=question_id,
                changes=item.changes,
                archive=item.archive,
                newly_created=created,
                expected_type=declaration.question_type,
            )
            log(f"Published question {question_id}: {declaration.name}")
        for item in self.templates:
            declaration = item.declaration
            template_id = declaration.template_id
            if template_id is None:
                if not create_missing:
                    log(f"Skipped {item.path}: missing template_id")
                    continue
                template_id = unique_id(
                    client.interview_templates.iter_all(),
                    name=declaration.name,
                )
                if template_id is not None:
                    record_remote_id(
                        item.path, field="template_id", value=template_id
                    )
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

            def write_id(value: str, *, path: Path = item.path) -> None:
                record_remote_id(path, field="template_id", value=value)

            template_id = publish_template(
                client,
                template_id=template_id,
                record_id=write_id,
                template=Template(
                    name=declaration.name,
                    question_ids=ordered_ids,
                    role_id=declaration.role_id,
                    scorecard_id=declaration.scorecard_id,
                ),
            )
            share_template(
                client,
                template_id=template_id,
                teams=[
                    (team.name, team.role) for team in declaration.shared_teams
                ],
            )
            log(f"Published template {template_id}: {declaration.name}")
