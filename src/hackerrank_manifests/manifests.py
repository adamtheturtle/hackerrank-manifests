"""Load version 1 question and interview template declarations."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

from hackerrank.project_configuration import (
    ProjectConfiguration,
    configure_project_archive,
)
from hackerrank.projects import build_project_archive
from hackerrank.question_validation import (
    DEFAULT_SYSTEM_PROMPT_MAX_CHARS,
    validate_custom_system_prompt,
)
from hackerrank.types import JSONValue, QuestionChanges, QuestionType
from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

type RemoteID = Annotated[str, Field(strict=True, pattern=r"^[0-9]+$")]
type Nonempty = Annotated[str, Field(min_length=1)]


class Declaration(BaseModel):
    """Common versioned manifest fields."""

    model_config = ConfigDict(extra="forbid")
    version: Literal[1]


class Scoring(BaseModel):
    """Project grading command and report files."""

    model_config = ConfigDict(extra="forbid")
    command: Nonempty
    files: list[Nonempty] = Field(default_factory=list)


class Configuration(BaseModel):
    """Project menu and optional native configuration switch."""

    model_config = ConfigDict(extra="forbid")
    menu: dict[Nonempty, Nonempty]
    has_webserver: bool | None = None


class GuidelineNotes(BaseModel):
    """A language variant of a generated interviewer guideline."""

    model_config = ConfigDict(extra="forbid")
    mapping: Nonempty
    language: Nonempty


class QuestionManifest(Declaration):
    """Metadata for one question and its optional starter archive."""

    question_id: RemoteID | None = None
    question_type: QuestionType
    name: Nonempty
    problem_statement: str | None = None
    problem_statement_file: Nonempty | None = None
    problem_statement_format: Literal["plain", "markdown"] = "plain"
    recommended_duration: Annotated[int, Field(gt=0)]
    internal_notes: str | None = None
    internal_notes_file: Nonempty | None = None
    internal_notes_from: GuidelineNotes | None = None
    languages: list[Nonempty] | None = None
    environment_name: Nonempty | None = None
    tags: list[Nonempty] | None = None
    score: float | None = None
    role_type: Nonempty | None = None
    default_files: list[Nonempty] | None = None
    scoring: Scoring | None = None
    configuration: Configuration | None = None
    archive_files: list[Nonempty] | None = None
    archive_files_from: Nonempty | None = None
    system_prompt_files: list[Nonempty] | None = None


class SharedTeam(BaseModel):
    """Grant an account team a role on a template."""

    model_config = ConfigDict(extra="forbid")
    name: Nonempty
    role: Literal["editor", "viewer"]


class ExistingQuestion(BaseModel):
    """Reference an existing question without managing its metadata."""

    model_config = ConfigDict(extra="forbid")
    question_id: RemoteID


class ProjectReference(BaseModel):
    """Include one question from its manifest."""

    model_config = ConfigDict(extra="forbid")
    project: Nonempty


class GuidelineReference(BaseModel):
    """Include all guideline variants or only the declared languages."""

    model_config = ConfigDict(extra="forbid")
    guideline: Nonempty
    languages: Literal["all"] | Annotated[list[Nonempty], Field(min_length=1)]

    def select[Variant](
        self, *, variants: dict[str, Variant]
    ) -> list[Variant]:
        """Select variants in template order."""
        if self.languages == "all":
            return list(variants.values())
        try:
            return [variants[language] for language in self.languages]
        except KeyError as error:
            raise ValueError(
                f"{self.guideline}: unknown guideline language {error.args[0]!r}"
            ) from error


class TemplateManifest(Declaration):
    """Metadata and ordered question references for one interview template."""

    template_id: RemoteID | None = None
    name: Nonempty
    role_id: Nonempty | None = None
    scorecard_id: int | None = None
    questions: Annotated[
        list[ExistingQuestion | ProjectReference | GuidelineReference],
        Field(min_length=1),
    ]
    shared_teams: list[SharedTeam] = Field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class Archive:
    """The filename and bytes of a prepared ZIP archive."""

    filename: str
    content: bytes


@dataclass(frozen=True, kw_only=True)
class PreparedQuestion:
    """All local content needed to publish a question."""

    path: Path
    declaration: QuestionManifest
    changes: QuestionChanges
    archive: Archive | None


def read_declaration[T: Declaration](*, path: Path, model: type[T]) -> T:
    """Load a single YAML document with duplicate-key checks."""
    try:
        raw: object = YAML(typ="safe").load(
            stream=path.read_text(encoding="utf-8")
        )
        return model.model_validate(obj=raw)
    except (ValueError, YAMLError) as error:
        raise ValueError(f"{path}: {error}") from error


def inside(*, root: Path, reference: str) -> Path:
    """Resolve a path relative to the repository, confining symlink targets."""
    relative = Path(reference)
    path = (root / relative).resolve()
    if relative.anchor or not path.is_relative_to(root.resolve()):
        raise ValueError(f"Expected a repository-relative path: {reference!r}")
    return path


def project_archive(
    *,
    directory: Path,
    files: Sequence[str],
    menu: dict[str, str] | None,
    has_webserver: bool | None,
    scoring_command: str | None,
    scoring_files: Sequence[str] | None,
    default_files: Sequence[str] | None,
) -> Archive:
    """Build the archive used by both validation and publication."""
    content = build_project_archive(
        directory=directory, files=map(Path, files)
    )
    if has_webserver is not None:
        native = ProjectConfiguration(
            version=1.0,
            configuration={
                "has_webserver": has_webserver,
                "readonly_paths": [],
                "scoring": {
                    "command": "true"
                    if scoring_command is None
                    else scoring_command,
                    "files": []
                    if scoring_files is None
                    else list(scoring_files),
                },
                "ide_config": {
                    "default_open_files": []
                    if default_files is None
                    else list(default_files),
                    "project_menu": {} if menu is None else menu,
                },
            },
        )
        content = configure_project_archive(
            archive=content, configuration=native.to_yaml()
        )
    return Archive(filename=directory.name + ".zip", content=content)


@dataclass(frozen=True, kw_only=True)
class PreparedStarter:
    """The project archive and its corresponding question settings."""

    archive: Archive | None
    changes: QuestionChanges


def prepare_starter(
    *, directory: Path, declaration: QuestionManifest, root: Path | None = None
) -> PreparedStarter:
    """Prepare archive bytes and project settings from one declaration."""
    item = declaration
    menu = item.configuration.menu if item.configuration is not None else None
    has_webserver = (
        item.configuration.has_webserver
        if item.configuration is not None
        else None
    )
    scoring_command = (
        item.scoring.command if item.scoring is not None else None
    )
    scoring_files = item.scoring.files if item.scoring is not None else None
    configuration: dict[str, JSONValue] | None = (
        None if menu is None else {"menu": menu}
    )
    files = item.archive_files
    archive_directory = directory
    if item.archive_files_from is not None:
        if files is not None:
            raise ValueError("Choose archive_files or archive_files_from")
        if root is None:
            raise ValueError("archive_files_from requires a repository root")
        source = inside(root=root, reference=item.archive_files_from)
        source_question = read_declaration(path=source, model=QuestionManifest)
        files = source_question.archive_files
        if files is None or source_question.archive_files_from is not None:
            raise ValueError(f"{source}: declare archive_files directly")
        archive_directory = source.parent
    archive = None
    if files is not None:
        archive = project_archive(
            directory=archive_directory,
            files=files,
            menu=menu,
            has_webserver=has_webserver,
            scoring_command=scoring_command,
            scoring_files=scoring_files,
            default_files=item.default_files,
        )
        if item.archive_files_from is not None:
            archive = replace(archive, filename=directory.name + ".zip")
    return PreparedStarter(
        archive=archive,
        changes=QuestionChanges(
            configuration=configuration,
            default_files=item.default_files,
            scoring_command=scoring_command,
            scoring_files=scoring_files,
        ),
    )


def load_starter(
    *, manifest: Path, root: Path | None = None
) -> PreparedStarter:
    """Load a question manifest and prepare its archive and project settings."""
    declaration = read_declaration(path=manifest, model=QuestionManifest)
    return prepare_starter(
        directory=manifest.parent, declaration=declaration, root=root
    )


def render_problem_statement(
    *, statement: str, format: Literal["plain", "markdown"] = "plain"
) -> str:
    """Render a problem statement in its declared format."""
    if format == "markdown":
        return (
            MarkdownIt(config="commonmark", options_update={"html": False})
            .render(src=statement)
            .strip()
        )
    return statement


def _source_asset(*, directory: Path, reference: str, root: Path) -> Path:
    relative = Path(reference)
    path = (directory / relative).resolve()
    if relative.anchor or not path.is_relative_to(root.resolve()):
        raise ValueError(
            f"Expected a relative file inside {root}: {reference!r}"
        )
    return path


def prepare_question(
    *,
    path: Path,
    root: Path,
    declaration: QuestionManifest | None = None,
    custom_system_prompt: str | None = None,
    file_root: Path | None = None,
    system_prompt_max_chars: int = DEFAULT_SYSTEM_PROMPT_MAX_CHARS,
) -> PreparedQuestion:
    """Resolve local content and prepare metadata without contacting HackerRank."""
    item = (
        declaration
        if declaration is not None
        else read_declaration(path=path, model=QuestionManifest)
    )
    statement = item.problem_statement
    if item.problem_statement_file is not None:
        if statement is not None:
            raise ValueError(
                f"{path}: choose problem_statement or problem_statement_file"
            )
        statement = (
            _source_asset(
                directory=path.parent,
                reference=item.problem_statement_file,
                root=file_root or path.parent,
            )
            .read_bytes()
            .decode(encoding="utf-8")
        )
        if not statement.strip():
            raise ValueError(f"{path}: problem_statement_file is empty")
    elif statement is None:
        raise ValueError(
            f"{path}: set problem_statement or problem_statement_file"
        )
    statement = render_problem_statement(
        statement=statement, format=item.problem_statement_format
    )
    if item.internal_notes_from is not None:
        raise ValueError(
            f"{path}: internal_notes_from requires configured publishing"
        )
    notes = item.internal_notes
    if item.internal_notes_file is not None:
        if notes is not None:
            raise ValueError(
                f"{path}: choose internal_notes or internal_notes_file"
            )
        notes_root = (
            path.parent
            if item.question_type is QuestionType.DESIGN
            and item.problem_statement_file is not None
            else root
        )
        notes = (
            _source_asset(
                directory=notes_root,
                reference=item.internal_notes_file,
                root=(file_root or notes_root)
                if notes_root == path.parent
                else notes_root,
            )
            .read_bytes()
            .decode(encoding="utf-8")
        )
    prompt = custom_system_prompt
    if prompt is None and item.system_prompt_files is not None:
        parts = [
            inside(root=root, reference=entry)
            .read_bytes()
            .decode(encoding="utf-8")
            for entry in item.system_prompt_files
        ]
        prompt = "\n\n".join(parts)
        validate_custom_system_prompt(
            question_type=item.question_type,
            custom_system_prompt=prompt,
            system_prompt_max_chars=system_prompt_max_chars,
        )

    starter = prepare_starter(
        directory=path.parent, declaration=item, root=root
    )
    return PreparedQuestion(
        path=path,
        declaration=item,
        archive=starter.archive,
        changes=replace(
            starter.changes,
            name=item.name,
            internal_notes=notes,
            problem_statement=statement,
            recommended_duration=item.recommended_duration,
            languages=item.languages,
            tags=item.tags,
            score=item.score,
            role_type=item.role_type,
            custom_system_prompt=prompt,
        ),
    )
