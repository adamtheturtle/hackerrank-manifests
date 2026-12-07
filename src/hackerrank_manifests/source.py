"""Load source trees with generated interviewer notes."""

from __future__ import annotations

import tomllib
from functools import partial
from pathlib import Path

from hackerrank.types import Question, QuestionChanges, QuestionType
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from hackerrank_manifests.artifacts import GuidelineArtifacts
from hackerrank_manifests.guidelines import (
    Guideline,
    ProjectView,
    View,
    guideline_changes,
    render_system_prompt,
    resolve_view,
)
from hackerrank_manifests.ids import record_remote_id
from hackerrank_manifests.manifests import (
    Declaration,
    ExistingQuestion,
    Nonempty,
    PreparedQuestion,
    QuestionManifest,
    TemplateManifest,
    inside,
    prepare_question,
    prepare_starter,
    read_declaration,
)
from hackerrank_manifests.sync import (
    Publication,
    QuestionVariant,
    TemplatePublication,
    TemplateQuestions,
    VariantContent,
    VariantPublisher,
    VariantSeed,
    sync_variant,
)


class SourceConfig(BaseModel):
    """Paths and publishing options for a source tree."""

    model_config = ConfigDict(extra="forbid")
    source_directory: str
    guideline_directory: str
    guideline_source_directory: str | None = None
    guideline_index: str | None = None
    language_workspaces: str
    adopt_questions_by_name: bool = True
    verify_project_type: bool = True
    project_upload_timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "project_upload_timeout_seconds", "project_upload_timeout"
        ),
    )


class Workspace(BaseModel):
    """A language identifier and reusable starter."""

    model_config = ConfigDict(extra="forbid")
    starter: Nonempty
    code_language: Nonempty


class Workspaces(Declaration):
    """Named workspaces used by generated variants."""

    languages: dict[str, Workspace]


def load_config(path: Path) -> SourceConfig:
    """Read the source publishing settings."""
    with path.open("rb") as stream:
        return SourceConfig.model_validate(tomllib.load(stream))


class Source:
    """Prepare a source tree for the shared publishing phases."""

    def __init__(
        self,
        *,
        root: Path,
        config: SourceConfig,
        adopt_by_name: bool | None = None,
    ) -> None:
        self.root = root.resolve(strict=True)
        self.config = config
        self.source = inside(self.root, config.source_directory)
        self.guidelines = GuidelineArtifacts(
            output=inside(self.root, config.guideline_directory),
            mappings=inside(self.root, config.guideline_source_directory)
            if config.guideline_source_directory is not None
            else None,
            index=inside(self.root, config.guideline_index)
            if config.guideline_index is not None
            else None,
        )
        self.workspace_path = inside(self.root, config.language_workspaces)
        self.adopt_questions_by_name = (
            config.adopt_questions_by_name
            if adopt_by_name is None
            else adopt_by_name
        )
        self.adopt_by_name = adopt_by_name is not False
        self.variants = VariantPublisher(adopt_by_name=self.adopt_by_name)

    def validate(self) -> None:
        """Check source assets and references without a build or account."""
        if not self.source.is_dir():
            raise ValueError(f"Expected a source directory: {self.source}")
        errors: list[str] = []
        checked_questions: dict[Path, bool] = {}
        for path in sorted(self.source.rglob("hackerrank-question.yml")):
            try:
                resolved = inside(
                    self.source, path.relative_to(self.source).as_posix()
                )
                checked_questions[resolved] = (
                    self._question(resolved).archive is not None
                )
            except (OSError, ValueError) as error:
                errors.append(f"{path}: {error}")
        for path in sorted(
            self.source.rglob("hackerrank-interview-template*.yml")
        ):
            try:
                template = inside(
                    self.source, path.relative_to(self.source).as_posix()
                )
                self._references(
                    read_declaration(template, TemplateManifest),
                    checked_questions=checked_questions,
                )
            except (OSError, ValueError) as error:
                errors.append(f"{path}: {error}")
        if errors:
            raise ValueError("\n".join(errors))

    def _question(self, path: Path) -> PreparedQuestion:
        item = read_declaration(path, QuestionManifest)
        prompt = (
            None
            if item.question_type is QuestionType.DESIGN
            else render_system_prompt(self.root, item.system_prompt_files)
        )
        return prepare_question(
            path,
            root=self.root,
            declaration=item,
            custom_system_prompt=prompt,
            file_root=self.source,
        )

    def publication(self) -> Publication:  # noqa: NTR001
        """Discover all source manifests without reading generated HTML."""
        return Publication.discover(
            root=self.source,
            read_question_id=lambda path: (
                read_declaration(path, QuestionManifest).question_id
            ),
            prepare_question=self._question,
            load_template=self._template,
            adopt_by_name=self.adopt_questions_by_name,
            preflight=self._preflight_guidelines,
            verify_type=self.config.verify_project_type,
        )

    def _preflight_guidelines(self) -> None:
        paths: set[Path] = set()
        references: set[Path] = set()
        for template in self.source.rglob(
            "hackerrank-interview-template*.yml"
        ):
            item = read_declaration(template, TemplateManifest)
            references.update(
                inside(self.root, ref)
                for ref in item.questions
                if isinstance(ref, str)
                and ref.endswith("-interviewer-guideline.yml")
            )
        for path in sorted(references):
            guide = read_declaration(path, Guideline)
            paths.update(
                self.guidelines.path(path, language=view.language)
                for view in [*guide.questions, *guide.previews]
            )
        self.guidelines.check(paths)

    def _template(self, path: Path) -> TemplatePublication:  # noqa: NTR001
        manifest = read_declaration(path, TemplateManifest)
        return TemplatePublication(
            path=path,
            name=manifest.name,
            template_id=manifest.template_id,
            role_id=manifest.role_id,
            scorecard_id=manifest.scorecard_id,
            teams=[(team.name, team.role) for team in manifest.shared_teams],
            questions=partial(self._references, manifest),
            adopt_by_name=self.adopt_by_name,
        )

    def _references(
        self,
        manifest: TemplateManifest,
        *,
        checked_questions: dict[Path, bool] | None = None,
    ) -> TemplateQuestions:
        projects: list[Path] = []
        missing: list[Path] = []
        entries: list[int | QuestionVariant] = []
        seen: set[Path] = set()
        for reference in manifest.questions:
            if isinstance(reference, ExistingQuestion):
                entries.append(int(reference.question_id))
                continue
            path = inside(self.root, reference)
            if path in seen:
                continue
            seen.add(path)
            if path.name.endswith("-interviewer-guideline.yml"):
                guide = read_declaration(path, Guideline)
                for view in [*guide.questions, *guide.previews]:
                    if checked_questions is not None:
                        self._validate_view(
                            view, guide.question_type, checked_questions
                        )
                    entries.append(
                        self._variant(path, guide.question_type, view)
                    )
            else:
                if (
                    checked_questions is not None
                    and path not in checked_questions
                ):
                    checked_questions[path] = (
                        self._question(path).archive is not None
                    )
                projects.append(path)
                question = read_declaration(path, QuestionManifest)
                if question.question_id is None:
                    missing.append(path)
                else:
                    entries.append(int(question.question_id))
        return TemplateQuestions.from_variants(
            project_paths=projects,
            missing_projects=missing,
            entries=entries,
            publisher=self.variants,
        )

    def _workspace(self, view: View) -> Workspace:
        key = view.workspace or view.language
        workspaces = read_declaration(self.workspace_path, Workspaces)
        try:
            return workspaces.languages[key]
        except KeyError as error:
            raise ValueError(f"Unknown language workspace: {key}") from error

    def _validate_view(
        self,
        view: View | ProjectView,
        question_type: QuestionType,
        checked_questions: dict[Path, bool],
    ) -> None:
        if isinstance(view, ProjectView):
            path = inside(self.root, view.project)
        else:
            render_system_prompt(self.root, view.system_prompt_files)
            if question_type is QuestionType.WHITEBOARD:
                return
            path = inside(self.root, self._workspace(view).starter)
        if path not in checked_questions:
            checked_questions[path] = self._question(path).archive is not None
        if isinstance(view, View) and not checked_questions[path]:
            raise ValueError(f"{path}: workspace starter has no archive")

    def _variant(
        self, path: Path, declared_type: QuestionType, view: View | ProjectView
    ) -> QuestionVariant:
        view = resolve_view(self.root, view)
        linked = view.project is not None
        record_id = (
            partial(
                record_remote_id,
                path,
                field="question_id",
                language=view.language,
            )
            if view.question_id is None and not linked
            else None
        )
        return QuestionVariant(
            source=path,
            variant=view.language,
            name=view.name,
            question_id=view.question_id,
            record_id=record_id,
            publish=partial(
                sync_variant,
                record_id=record_id,
                prepare=partial(
                    self._content, path, declared_type, view, linked
                ),
            ),
        )

    def _content(
        self,
        path: Path,
        declared_type: QuestionType,
        view: View,
        linked: bool,
        current: Question | None,
    ) -> VariantContent:
        notes = self.guidelines.path(path, language=view.language).read_text(
            encoding="utf-8"
        )
        question_type = self._variant_type(declared_type, current, linked)
        workspace = None
        if not linked and question_type is not QuestionType.WHITEBOARD:
            workspace = self._workspace(view)
        starter_path = (
            inside(self.root, workspace.starter)
            if workspace is not None
            and question_type is QuestionType.FULLSTACK
            else None
        )
        starter = (
            read_declaration(starter_path, QuestionManifest)
            if starter_path is not None
            else None
        )

        def seed() -> VariantSeed:
            if starter_path is None or starter is None:
                return VariantSeed(
                    changes=QuestionChanges(
                        name=view.name,
                        problem_statement=view.problem_statement,
                        recommended_duration=60,
                        score=100.0,
                        languages=[workspace.code_language]
                        if workspace is not None
                        else None,
                    )
                )
            project = starter.model_copy(
                update={
                    "name": view.name,
                    "problem_statement": view.problem_statement
                    or starter.problem_statement,
                    "system_prompt_files": view.system_prompt_files or None,
                }
            )
            prepared = prepare_question(
                starter_path,
                root=self.root,
                declaration=project,
                custom_system_prompt=render_system_prompt(
                    self.root, view.system_prompt_files
                ),
            )
            return VariantSeed(
                changes=prepared.changes,
                archive=prepared.archive,
                environment_name=project.environment_name,
            )

        def changes(question: Question) -> QuestionChanges:
            return guideline_changes(
                question,
                view=view,
                notes=notes,
                prompt=render_system_prompt(
                    self.root, view.system_prompt_files
                )
                if question.supports_custom_system_prompt
                else None,
            )

        return VariantContent(
            question_type=question_type,
            changes=changes,
            seed=seed,
            replacement=partial(
                prepare_starter, starter_path.parent, declaration=starter
            )
            if starter_path is not None and starter is not None
            else None,
            default_duration=starter.recommended_duration
            if starter is not None
            else 60,
        )

    @staticmethod
    def _variant_type(
        declared: QuestionType, current: Question | None, linked: bool
    ) -> QuestionType:
        if current is None:
            return declared
        if linked:
            return QuestionType(current.type)
        if (
            declared is QuestionType.CODE
            and current.type == QuestionType.FULLSTACK.value
        ):
            return QuestionType.FULLSTACK
        return declared
