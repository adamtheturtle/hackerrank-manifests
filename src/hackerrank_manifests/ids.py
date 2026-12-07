"""Persist remote identifiers in manifest YAML."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.events import DocumentStartEvent
from ruamel.yaml.scalarstring import SingleQuotedScalarString


def record_remote_id(
    *, path: Path, field: str, value: str, language: str | None = None
) -> None:
    """Write an ID atomically, retaining comments and the document header."""
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    contents = path.read_text(encoding="utf-8")
    yaml.explicit_start = any(
        isinstance(event, DocumentStartEvent) and event.explicit
        for event in yaml.parse(stream=contents)
    )
    data: object = yaml.load(stream=contents)
    if not isinstance(data, CommentedMap):
        raise ValueError(f"{path}: expected a YAML mapping")
    target = data
    if language is not None:
        matches = [
            item
            for group in ("questions", "previews")
            for item in data.get(key=group, default=[])
            if isinstance(item, CommentedMap)
            and item.get(key="language") == language
        ]
        if len(matches) != 1:
            raise ValueError(
                f"{path}: expected one guideline for {language!r}"
            )
        target = matches[0]
    if target.get(key=field) not in (None, value):
        raise ValueError(
            f"{path}: {field} changed before write-back to {value!r}"
        )
    quoted = SingleQuotedScalarString(value=value)
    if field in target:
        target[field] = quoted
    else:
        keys = list(target)
        position = keys.index("version") + 1 if "version" in keys else 0
        target.insert(pos=position, key=field, value=quoted)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            yaml.dump(data=data, stream=stream)
            stream.close()
            temporary.chmod(mode=path.stat().st_mode & 0o777)
            temporary.replace(target=path)
        finally:
            temporary.unlink(missing_ok=True)
