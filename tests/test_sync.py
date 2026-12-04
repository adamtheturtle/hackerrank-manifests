"""Exercise the shared publication phases with a synthetic repository."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hackerrank.client import HackerRank

from hackerrank_manifests.sync import (
    Publication,
    QuestionVariant,
    Shard,
    TemplatePublication,
    TemplateQuestions,
    VariantPublisher,
)


def test_publish_shards_before_templates(tmp_path: Path) -> None:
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

    publication.publish(client, shard=Shard(index=1, count=2))

    upload_project.assert_called_once_with(
        client=client, path=first, create_missing=False
    )
    upload_variant.assert_called_once_with(client, "3")
    client.interview_templates.update.assert_not_called()
    client.questions.get.assert_not_called()

    publication.publish(client, shard=Shard(index=0, count=2))
    publication.publish(client, templates_only=True)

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
        publisher.publish(client, shard=Shard(index=0, count=2))

    upload_project.assert_not_called()
