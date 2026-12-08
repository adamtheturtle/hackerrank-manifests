"""Exercise the shared publication phases with a synthetic repository."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hackerrank.client import HackerRank
from hackerrank.types import Question, QuestionChanges, QuestionType

from hackerrank_manifests.manifests import (
    PreparedQuestion,
    PreparedStarter,
    QuestionManifest,
    SharedTeam,
)
from hackerrank_manifests.publishing import Archive, publish_question
from hackerrank_manifests.sync import (
    Publication,
    QuestionVariant,
    Shard,
    TemplatePublication,
    TemplateQuestions,
    VariantContent,
    VariantPublisher,
    VariantSeed,
    stage_replacement_starter,
    sync_question,
    sync_variant,
)


def test_publish_shards_before_templates(*, tmp_path: Path) -> None:
    """Assign projects and variants to one shard and retain template order."""
    first = tmp_path / "first.yml"
    second = tmp_path / "second.yml"
    upload_project = MagicMock()
    upload_variant = MagicMock(return_value="3")
    variant = QuestionVariant(
        source=tmp_path / "guide.yml",
        variant="example",
        name="Example",
        question_id="3",
        publish=upload_variant,
    )
    publisher = VariantPublisher()
    group = TemplateQuestions.from_variants(
        project_paths=[first, second],
        missing_projects=[],
        entries=[2, variant, 1],
        publisher=publisher,
    )

    def questions() -> TemplateQuestions:
        return group

    publication = Publication(
        question_ids={first: "1", second: "2"},
        upload_question=upload_project,
        templates=[
            TemplatePublication(
                path=tmp_path / f"template-{template_id}.yml",
                name=f"Template {template_id}",
                template_id=template_id,
                questions=questions,
            )
            for template_id in ("8", "9")
        ],
    )
    client = MagicMock(spec=HackerRank(api_key="synthetic"))

    publication.publish(client=client, shard=Shard(index=1, count=2))

    upload_project.assert_called_once_with(
        client=client, path=first, create_missing=False
    )
    upload_variant.assert_called_once_with(client, "3")
    client.interview_templates.update.assert_not_called()
    client.questions.get.assert_not_called()

    publication.publish(client=client, shard=Shard(index=0, count=2))
    publication.publish(client=client, templates_only=True)

    assert [call.kwargs["path"] for call in upload_project.call_args_list] == [
        first,
        second,
    ]
    upload_variant.assert_called_once_with(client, "3")
    assert [
        call.kwargs
        for call in client.interview_templates.reconcile_question_order.call_args_list
    ] == [
        {"template_id": "8", "question_ids": [2, 3, 1]},
        {"template_id": "9", "question_ids": [2, 3, 1]},
    ]


def test_unrecorded_question_requires_serial_publication(
    *,
    tmp_path: Path,
) -> None:
    """Reject shards before issuing writes for unrecorded questions."""
    upload_project = MagicMock()
    publisher = Publication(
        question_ids={tmp_path / "question.yml": None},
        upload_question=upload_project,
        templates=[],
    )
    client = MagicMock(spec=HackerRank(api_key="synthetic"))

    assert not publisher.can_shard
    with pytest.raises(ValueError, match="requires recorded IDs"):
        publisher.publish(client=client, shard=Shard(index=0, count=2))

    upload_project.assert_not_called()


@pytest.mark.parametrize(argnames="status", argvalues=["archived", None])
def test_unusable_question_cannot_receive_an_archive(
    *, tmp_path: Path, status: str | None
) -> None:
    """Protect the question before replacing its project."""
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.get.return_value = Question(
        id="15",
        name="Example",
        type="fullstack",
        status=status,
    )
    question = PreparedQuestion(
        path=tmp_path / "question.yml",
        declaration=QuestionManifest(
            version=1,
            question_type=QuestionType.FULLSTACK,
            question_id="15",
            name="Example",
            recommended_duration=20,
        ),
        changes=QuestionChanges(name="Example"),
        archive=Archive(filename="example.zip", content=b"starter"),
    )
    with pytest.raises(ValueError, match="only active questions"):
        sync_question(client=client, question=question, create_missing=False)
    client.questions.upload_project_zip.assert_not_called()
    client.questions.update_metadata.assert_not_called()


def test_replacement_starter_retains_question_content() -> None:
    """Stage an archive and prepare only its settings and required defaults."""
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    current = Question(
        id="15",
        type="fullstack",
        name="Example",
        problem_statement="Keep this",
        internal_notes="Keep these",
        recommended_duration=25,
    )
    archive = Archive(filename="example.zip", content=b"starter")
    result = stage_replacement_starter(
        client=client,
        question_id=current.id,
        current=current,
        default_duration=60,
        starter=PreparedStarter(
            archive=archive, changes=QuestionChanges(default_files=["app.py"])
        ),
    )
    client.questions.upload_project_zip.assert_called_once_with(
        question_id="15",
        filename="example.zip",
        file=b"starter",
    )
    assert result == QuestionChanges(
        scoring_command="true",
        scoring_files=[],
        readonly_paths=[],
        default_files=["app.py"],
    )


def test_new_variant_initializes_its_archive_before_polling() -> None:
    """Make a project readable before retrieving its current metadata."""
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    current = Question(
        id="15", type="fullstack", name="Example", status="active"
    )
    client.questions.create.return_value = current
    client.questions.wait_until_readable.return_value = current

    def prepare(question: Question | None, /) -> VariantContent:
        assert question is None
        return VariantContent(
            question_type=QuestionType.FULLSTACK,
            seed=lambda: VariantSeed(
                changes=QuestionChanges(
                    name="Example",
                    problem_statement="Build it.",
                    recommended_duration=30,
                ),
                archive=Archive(filename="example.zip", content=b"starter"),
            ),
            changes=lambda _, /: QuestionChanges(
                internal_notes="<p>Guide</p>"
            ),
        )

    assert sync_variant(client, None, prepare=prepare) == "15"
    assert [call[0] for call in client.mock_calls] == [
        "questions.create",
        "questions.upload_project_zip",
        "questions.wait_until_readable",
        "questions.update_metadata",
    ]


def test_template_requires_active_questions_and_deduplicates_before_sharing(
    *,
    tmp_path: Path,
) -> None:
    """Validate references and reconcile a single membership per question."""
    template = TemplatePublication(
        path=tmp_path / "template.yml",
        name="Example",
        template_id="8",
        questions=lambda: TemplateQuestions(known_ids=[93, 93]),
        teams=[SharedTeam(name="Interviewers", role="viewer")],
    )
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.get.return_value = Question(
        id="93", type="code", name="Example", status="archived"
    )
    with pytest.raises(ValueError, match="only active questions"):
        template.publish(client=client, create_missing=False)
    client.interview_templates.update.assert_not_called()

    client.questions.get.return_value = Question(
        id="93", type="code", name="Example", status="active"
    )
    client.teams.iter_all.return_value = []
    with pytest.raises(
        ValueError, match="No HackerRank team named Interviewers"
    ):
        template.publish(client=client, create_missing=False)
    client.interview_templates.reconcile_question_order.assert_called_once_with(
        template_id="8", question_ids=[93]
    )
    client.interview_templates.explicit_sharing_roles.update_access.assert_not_called()


def test_named_variant_reuses_an_active_question(*, tmp_path: Path) -> None:
    """A preview resolves through the active inventory and skips duplicate updates."""
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    client.questions.iter_all.return_value = [
        Question(id="9", type="code", name="Preview", status="active"),
    ]
    send = MagicMock(return_value="9")
    variant = QuestionVariant(
        source=tmp_path / "guide.yml",
        variant="example",
        name="Preview",
        question_id=None,
        publish=send,
    )
    publisher = VariantPublisher()
    assert publisher.publish(
        client=client,
        entries=[variant, variant],
        create_missing=False,
        shard=None,
    ) == [9, 9]
    client.questions.iter_all.assert_called_once_with(status="active")
    send.assert_called_once_with(client, "9")


def test_metadata_only_publish_uses_sdk_preconditions() -> None:
    with HackerRank(api_key="synthetic") as sdk:
        client = MagicMock(spec=sdk)
    changes = QuestionChanges(name="Updated")
    publish_question(
        client=client,
        question_id="15",
        changes=changes,
        archive=None,
        expected_type=QuestionType.WHITEBOARD,
    )
    client.questions.get.assert_not_called()
    client.questions.update_metadata.assert_called_once_with(
        question_id="15",
        changes=changes,
        expected_status="active",
        expected_type="whiteboard",
    )
