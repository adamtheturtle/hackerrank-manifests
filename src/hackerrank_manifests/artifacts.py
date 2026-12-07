"""Locate and validate generated interviewer guideline HTML."""

from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from pydantic import TypeAdapter

from hackerrank_manifests.manifests import inside


class _Export(TypedDict):
    output_path: str


@dataclass(frozen=True, kw_only=True)
class GuidelineArtifacts:
    """Generated notes and an optional Sphinx export inventory."""

    output: Path
    mappings: Path | None = None
    index: Path | None = None

    def path(self, *, mapping: Path, language: str) -> Path:
        """Resolve the fragment for one language, preserving mapping subfolders."""
        document = (
            mapping.name
            if self.mappings is None
            else mapping.relative_to(self.mappings).as_posix()
        ).removesuffix("-interviewer-guideline.yml")
        return inside(
            root=inside(root=self.output, reference=document),
            reference=f"{language}.html",
        )

    def check(self, *, paths: set[Path]) -> None:
        """Require every fragment and, when supplied, its inventory entry."""
        if not paths:
            return
        if self.index is not None:
            exports = TypeAdapter(type=list[_Export]).validate_json(
                self.index.read_bytes()
            )
            declared = {entry["output_path"] for entry in exports}
            for path in sorted(paths):
                name = (
                    Path(self.output.name) / path.relative_to(self.output)
                ).as_posix()
                if name not in declared:
                    raise ValueError(
                        f"{self.index}: missing guideline export {name}"
                    )
        for path in sorted(paths):
            path.read_text(encoding="utf-8")
