"""Load source trees with generated interviewer notes."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from hackerrank.client import HackerRank
from hackerrank.question_validation import DEFAULT_SYSTEM_PROMPT_MAX_CHARS
from hackerrank.types import Question, QuestionChanges, QuestionType
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from hackerrank_manifests.artifacts import GuidelineArtifacts
from hackerrank_manifests.guidelines import (
    Guideline,
    ProjectView,
    ResolvedGuideline,
    View,
    guideline_changes,
    publish_guidelines,
    render_system_prompt,
    resolve_view,
)
from hackerrank_manifests.ids import record_remote_id
from hackerrank_manifests.inspection import ManifestIndex, inspect_manifests
from hackerrank_manifests.manifests import (
    Declaration,
    ExistingQuestion,
    GuidelineNotes,
    GuidelineReference,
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
    PublicationPlan,
    QuestionVariant,
    TemplatePublication,
    TemplateQuestions,
    VariantContent,
    VariantPublisher,
    VariantSeed,
    sync_variant,
)


class PublicationTargets(BaseModel):
    """Explicit root manifests for configured publication."""

    model_config = ConfigDict(extra="forbid")
    templates: list[Nonempty] = Field(default_factory=list)
    standalone_questions: list[Nonempty] = Field(default_factory=list)
    require_guideline_coverage: bool = False


@dataclass(frozen=True, kw_only=True)
class _SelectedGuideline:
    path: Path
    question_type: QuestionType
    views: list[View | ProjectView]
    published_languages: set[str]


class SourceConfig(BaseModel):
    """Paths and publishing options for a source tree."""

    model_config = ConfigDict(extra="forbid")
    source_directory: str
    guideline_directory: str
    guideline_source_directory: str | None = None
    guideline_index: str | None = None
    language_workspaces: str
    publication: PublicationTargets
    adopt_questions_by_name: bool = True
    require_question_ids: bool = False
    require_fullstack_system_prompts: bool = False
    system_prompt_max_chars: int = Field(
        default=DEFAULT_SYSTEM_PROMPT_MAX_CHARS, gt=0, strict=True
    )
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


def load_config(*, path: Path) -> SourceConfig:
    """Read the source publishing settings."""
    with path.open(mode="rb") as stream:
        return SourceConfig.model_validate(obj=tomllib.load(stream))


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
        self.source = inside(root=self.root, reference=config.source_directory)
        self.guidelines = GuidelineArtifacts(
            output=inside(
                root=self.root, reference=config.guideline_directory
            ),
            mappings=inside(
                root=self.root, reference=config.guideline_source_directory
            )
            if config.guideline_source_directory is not None
            else None,
            index=inside(root=self.root, reference=config.guideline_index)
            if config.guideline_index is not None
            else None,
        )
        self.workspace_path = inside(
            root=self.root, reference=config.language_workspaces
        )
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
        if self.config.publication.require_guideline_coverage:
            self._require_guideline_coverage()
        errors: list[str] = []
        checked_questions: dict[Path, bool] = {}
        for path in sorted(
            self.source.rglob(pattern="hackerrank-question.yml")
        ):
            try:
                resolved = inside(
                    root=self.source,
                    reference=path.relative_to(self.source).as_posix(),
                )
                checked_questions[resolved] = (
                    self._question(resolved, validate_only=True).archive
                    is not None
                )
            except (OSError, ValueError) as error:
                errors.append(f"{path}: {error}")
        for path in sorted(
            self.source.rglob(pattern="hackerrank-interview-template*.yml")
        ):
            try:
                template = inside(
                    root=self.source,
                    reference=path.relative_to(self.source).as_posix(),
                )
                self._references(
                    manifest=read_declaration(
                        path=template, model=TemplateManifest
                    ),
                    checked_questions=checked_questions,
                )
            except (OSError, ValueError) as error:
                errors.append(f"{path}: {error}")
        if errors:
            raise ValueError("\n".join(errors))
        plan = self.publication().plan()
        if (
            self.config.require_question_ids
            or self.config.require_fullstack_system_prompts
        ):
            index = inspect_manifests(
                root=self.root,
                source=self.source,
                guides=self.guidelines.mappings,
            )
            if self.config.require_question_ids:
                self._require_question_ids(index=index, plan=plan)
            if self.config.require_fullstack_system_prompts:
                _require_fullstack_system_prompts(index=index)

    def _require_question_ids(
        self, *, index: ManifestIndex, plan: PublicationPlan
    ) -> None:
        projects = {
            path
            for path, question in index.questions.items()
            if question.question_id is None
        }
        projects.update(
            path.relative_to(self.root).as_posix()
            for path in plan.missing_question_ids
        )
        variants = {
            f"{path} ({view.language})"
            for path, mapping in index.guidelines.items()
            for view in [*mapping.questions, *mapping.previews]
            if view.question_id is None
        }
        variants.update(
            f"{view.manifest.relative_to(self.root).as_posix()} ({view.language})"
            for view in plan.unresolved_variants
        )
        if projects or variants:
            locations = "\n".join(sorted(projects | variants))
            raise ValueError(
                "Missing HackerRank question_id. Create the question in HackerRank "
                f"and record its ID:\n{locations}"
            )

    def _notes_fragment(self, *, reference: GuidelineNotes) -> Path:
        mapping = inside(root=self.root, reference=reference.mapping)
        if not mapping.name.endswith("-interviewer-guideline.yml"):
            raise ValueError(
                f"{mapping}: expected an interviewer guideline mapping"
            )
        guide = read_declaration(path=mapping, model=Guideline)
        if reference.language not in {
            view.language for view in [*guide.questions, *guide.previews]
        }:
            raise ValueError(
                f"{mapping}: unknown guideline language {reference.language!r}"
            )
        return self.guidelines.path(
            mapping=mapping, language=reference.language
        )

    def _question(
        self, path: Path, /, *, validate_only: bool
    ) -> PreparedQuestion:
        item = read_declaration(path=path, model=QuestionManifest)
        if item.internal_notes_from is not None:
            if (
                item.internal_notes is not None
                or item.internal_notes_file is not None
            ):
                raise ValueError(
                    f"{path}: choose internal_notes, internal_notes_file, or internal_notes_from"
                )
            fragment = self._notes_fragment(reference=item.internal_notes_from)
            item = item.model_copy(
                update={
                    "internal_notes_from": None,
                    "internal_notes": None
                    if validate_only
                    else fragment.read_text(encoding="utf-8"),
                }
            )
        prompt = (
            None
            if item.question_type is QuestionType.DESIGN
            else render_system_prompt(
                root=self.root,
                files=item.system_prompt_files,
                system_prompt_max_chars=self.config.system_prompt_max_chars,
            )
        )
        return prepare_question(
            path=path,
            root=self.root,
            declaration=item,
            custom_system_prompt=prompt,
            file_root=self.source,
            system_prompt_max_chars=self.config.system_prompt_max_chars,
        )

    def _template_paths(self) -> list[Path]:
        return list(
            dict.fromkeys(
                inside(root=self.root, reference=reference)
                for reference in self.config.publication.templates
            )
        )

    def publication(self) -> Publication:
        """Select publication targets without reading generated HTML."""
        template_paths = self._template_paths()
        projects = {
            inside(root=self.root, reference=reference)
            for reference in self.config.publication.standalone_questions
        }
        for path in template_paths:
            projects.update(self._template(path).questions().project_paths)
        question_paths = sorted(projects)
        return Publication.from_paths(
            question_paths=question_paths,
            template_paths=template_paths,
            read_question_id=lambda path, /: (
                read_declaration(path=path, model=QuestionManifest).question_id
            ),
            prepare_question=partial(self._question, validate_only=False),
            load_template=self._template,
            adopt_by_name=self.adopt_questions_by_name,
            preflight=partial(
                self._preflight_guidelines,
                template_paths=template_paths,
                question_paths=question_paths,
            ),
            verify_type=self.config.verify_project_type,
        )

    def publish_guidelines(self, *, client: HackerRank) -> None:
        """Update guidelines for recorded questions in the selected templates."""
        guides: dict[Path, ResolvedGuideline] = {}
        seen: set[tuple[Path, str]] = set()
        for template in self._template_paths():
            item = read_declaration(path=template, model=TemplateManifest)
            for reference in item.questions:
                if not isinstance(reference, GuidelineReference):
                    continue
                selected = self._selected_guideline(reference=reference)
                for view in selected.views:
                    key = (selected.path, view.language)
                    if (
                        view.language in selected.published_languages
                        and key not in seen
                    ):
                        seen.add(key)
                        guide = guides.setdefault(
                            selected.path,
                            ResolvedGuideline(
                                question_type=selected.question_type,
                                questions=[],
                                previews=[],
                            ),
                        )
                        guide.questions.append(
                            resolve_view(root=self.root, view=view)
                        )
        publish_guidelines(
            client=client,
            root=self.root,
            guides=dict(sorted(guides.items())),
            artifacts=self.guidelines,
            system_prompt_max_chars=self.config.system_prompt_max_chars,
        )

    def _selected_guideline(
        self, *, reference: GuidelineReference
    ) -> _SelectedGuideline:
        path = inside(root=self.root, reference=reference.guideline)
        guide = read_declaration(path=path, model=Guideline)
        return _SelectedGuideline(
            path=path,
            question_type=guide.question_type,
            published_languages={view.language for view in guide.questions},
            views=reference.select(
                variants={
                    view.language: view
                    for view in [*guide.questions, *guide.previews]
                }
            ),
        )

    def _preflight_guidelines(
        self, *, template_paths: list[Path], question_paths: list[Path]
    ) -> None:
        paths: set[Path] = set()
        for template in template_paths:
            item = read_declaration(path=template, model=TemplateManifest)
            for reference in item.questions:
                if isinstance(reference, GuidelineReference):
                    selected = self._selected_guideline(reference=reference)
                    paths.update(
                        self.guidelines.path(
                            mapping=selected.path, language=view.language
                        )
                        for view in selected.views
                    )
        for path in question_paths:
            item = read_declaration(
                path=inside(
                    root=self.root,
                    reference=path.relative_to(self.root).as_posix(),
                ),
                model=QuestionManifest,
            )
            if item.internal_notes_from is not None:
                paths.add(
                    self._notes_fragment(reference=item.internal_notes_from)
                )
        self.guidelines.check(paths=paths)

    def _require_guideline_coverage(self) -> None:
        mappings = self.guidelines.mappings
        if mappings is None or not mappings.is_dir():
            raise ValueError(
                "require_guideline_coverage needs an existing guideline_source_directory"
            )
        selected_languages: dict[Path, set[str]] = {}
        for path in self._template_paths():
            template = read_declaration(path=path, model=TemplateManifest)
            for reference in template.questions:
                if isinstance(reference, GuidelineReference):
                    selected = self._selected_guideline(reference=reference)
                    selected_languages.setdefault(selected.path, set()).update(
                        view.language for view in selected.views
                    )
        missing: list[str] = []
        for path in sorted(
            mappings.rglob(pattern="*-interviewer-guideline.yml")
        ):
            relative_path = path.relative_to(self.root).as_posix()
            mapping = inside(root=self.root, reference=relative_path)
            guide = read_declaration(path=mapping, model=Guideline)
            languages = selected_languages.get(mapping, set())
            missing.extend(
                f"{relative_path} ({language})"
                for language in sorted(
                    {view.language for view in guide.questions} - languages
                )
            )
        if missing:
            locations = "\n".join(missing)
            raise ValueError(
                f"Guideline variants missing from configured publication templates:\n{locations}"
            )

    def _template(self, path: Path, /) -> TemplatePublication:
        manifest = read_declaration(path=path, model=TemplateManifest)
        return TemplatePublication(
            path=path,
            name=manifest.name,
            template_id=manifest.template_id,
            role_id=manifest.role_id,
            scorecard_id=manifest.scorecard_id,
            teams=manifest.shared_teams,
            questions=partial(
                self._references, manifest=manifest, checked_questions=None
            ),
            adopt_by_name=self.adopt_by_name,
        )

    def _references(
        self,
        *,
        manifest: TemplateManifest,
        checked_questions: dict[Path, bool] | None,
    ) -> TemplateQuestions:
        projects: list[Path] = []
        missing: list[Path] = []
        entries: list[int | QuestionVariant] = []
        seen_projects: set[Path] = set()
        seen_variants: set[tuple[Path, str]] = set()
        for reference in manifest.questions:
            if isinstance(reference, ExistingQuestion):
                entries.append(int(reference.question_id))
            elif isinstance(reference, GuidelineReference):
                selected = self._selected_guideline(reference=reference)
                for view in selected.views:
                    key = (selected.path, view.language)
                    if key in seen_variants:
                        continue
                    seen_variants.add(key)
                    if checked_questions is not None:
                        self._validate_view(
                            view=view,
                            question_type=selected.question_type,
                            checked_questions=checked_questions,
                        )
                    if isinstance(view, ProjectView):
                        projects.append(
                            inside(root=self.root, reference=view.project)
                        )
                    entries.append(
                        self._variant(
                            path=selected.path,
                            declared_type=selected.question_type,
                            view=view,
                        )
                    )
            else:
                path = inside(root=self.root, reference=reference.project)
                if path in seen_projects:
                    continue
                seen_projects.add(path)
                if (
                    checked_questions is not None
                    and path not in checked_questions
                ):
                    checked_questions[path] = (
                        self._question(path, validate_only=True).archive
                        is not None
                    )
                projects.append(path)
                question = read_declaration(path=path, model=QuestionManifest)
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

    def _workspace(self, *, view: View) -> Workspace:
        key = view.workspace or view.language
        workspaces = read_declaration(
            path=self.workspace_path, model=Workspaces
        )
        try:
            return workspaces.languages[key]
        except KeyError as error:
            raise ValueError(f"Unknown language workspace: {key}") from error

    def _validate_view(
        self,
        *,
        view: View | ProjectView,
        question_type: QuestionType,
        checked_questions: dict[Path, bool],
    ) -> None:
        if isinstance(view, ProjectView):
            path = inside(root=self.root, reference=view.project)
        else:
            render_system_prompt(
                root=self.root,
                files=view.system_prompt_files,
                system_prompt_max_chars=self.config.system_prompt_max_chars,
            )
            if question_type is QuestionType.WHITEBOARD:
                return
            path = inside(
                root=self.root, reference=self._workspace(view=view).starter
            )
        if path not in checked_questions:
            checked_questions[path] = (
                self._question(path, validate_only=True).archive is not None
            )
        if isinstance(view, View) and not checked_questions[path]:
            raise ValueError(f"{path}: workspace starter has no archive")

    def _variant(
        self,
        *,
        path: Path,
        declared_type: QuestionType,
        view: View | ProjectView,
    ) -> QuestionVariant:
        view = resolve_view(root=self.root, view=view)
        linked = view.project is not None
        record_id = (
            partial(
                record_remote_id,
                path=path,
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
                prepare=lambda current, /: self._content(
                    path=path,
                    declared_type=declared_type,
                    view=view,
                    linked=linked,
                    current=current,
                ),
            ),
        )

    def _content(
        self,
        *,
        path: Path,
        declared_type: QuestionType,
        view: View,
        linked: bool,
        current: Question | None,
    ) -> VariantContent:
        notes = self.guidelines.path(
            mapping=path, language=view.language
        ).read_text(encoding="utf-8")
        question_type = self._variant_type(
            declared=declared_type, current=current, linked=linked
        )
        workspace = None
        if not linked and question_type is not QuestionType.WHITEBOARD:
            workspace = self._workspace(view=view)
        starter_path = (
            inside(root=self.root, reference=workspace.starter)
            if workspace is not None
            and question_type is QuestionType.FULLSTACK
            else None
        )
        starter = (
            read_declaration(path=starter_path, model=QuestionManifest)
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
                path=starter_path,
                root=self.root,
                declaration=project,
                custom_system_prompt=render_system_prompt(
                    root=self.root,
                    files=view.system_prompt_files,
                    system_prompt_max_chars=self.config.system_prompt_max_chars,
                ),
                system_prompt_max_chars=self.config.system_prompt_max_chars,
            )
            return VariantSeed(
                changes=prepared.changes,
                archive=prepared.archive,
                environment_name=project.environment_name,
            )

        def changes(question: Question, /) -> QuestionChanges:
            return guideline_changes(
                question=question,
                view=view,
                notes=notes,
                prompt=render_system_prompt(
                    root=self.root,
                    files=view.system_prompt_files,
                    system_prompt_max_chars=self.config.system_prompt_max_chars,
                )
                if question.supports_custom_system_prompt
                else None,
            )

        return VariantContent(
            question_type=question_type,
            changes=changes,
            seed=seed,
            replacement=partial(
                prepare_starter,
                directory=starter_path.parent,
                declaration=starter,
                root=self.root,
            )
            if starter_path is not None and starter is not None
            else None,
            default_duration=starter.recommended_duration
            if starter is not None
            else 60,
        )

    @staticmethod
    def _variant_type(
        *, declared: QuestionType, current: Question | None, linked: bool
    ) -> QuestionType:
        if current is None:
            return declared
        if linked:
            return QuestionType(value=current.type)
        if (
            declared is QuestionType.CODE
            and current.type == QuestionType.FULLSTACK.value
        ):
            return QuestionType.FULLSTACK
        return declared


def _require_fullstack_system_prompts(*, index: ManifestIndex) -> None:
    missing = [
        path
        for path, question in index.questions.items()
        if question.question_type is QuestionType.FULLSTACK
        and not question.system_prompt_files
    ]
    missing.extend(
        f"{path} ({view.language})"
        for path, mapping in index.guidelines.items()
        if mapping.question_type is QuestionType.FULLSTACK
        for view in [*mapping.questions, *mapping.previews]
        if not view.system_prompt_files
    )
    if missing:
        locations = "\n".join(sorted(missing))
        raise ValueError(
            f"Fullstack question declarations need system_prompt_files:\n{locations}"
        )
