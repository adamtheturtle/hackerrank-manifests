"""Persist remote identifiers in manifest YAML."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.events import DocumentStartEvent
from ruamel.yaml.scalarstring import SingleQuotedScalarString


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
