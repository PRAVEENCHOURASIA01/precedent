"""Load documents from a directory tree.

Supported files:

* ``*.md`` - Markdown with optional YAML front matter (``kind``, ``title``, ``services``,
  ``tags``, ``severity``, ``occurred_at``, ``source_uri`` and free-form ``attributes``).
* ``*.json`` - incident records (see ``examples/corpus/incidents``), rendered to Markdown.
* ``*.log`` / ``*.txt`` - log excerpts and plain text.

When front matter does not say otherwise, the kind is inferred from the parent directory
(``runbooks/``, ``postmortems/``, ``incidents/``, ``logs/``) and the title from the first heading.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import yaml

from precedent.domain.errors import ValidationError
from precedent.domain.models import DocumentInput, DocumentKind

if TYPE_CHECKING:
    from pathlib import Path

_DIRECTORY_KINDS = {
    "runbooks": DocumentKind.RUNBOOK,
    "postmortems": DocumentKind.POSTMORTEM,
    "incidents": DocumentKind.INCIDENT,
    "logs": DocumentKind.LOG,
}
SUPPORTED_SUFFIXES = frozenset({".md", ".markdown", ".json", ".log", ".txt"})


@dataclass(frozen=True, slots=True)
class LoadedDocument:
    path: Path
    document: DocumentInput


def _parse_datetime(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _labels(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else list(value)  # type: ignore[call-overload]
    return tuple(dict.fromkeys(str(item).strip().lower() for item in items if str(item).strip()))


def _split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    meta = yaml.safe_load(text[4:end]) or {}
    if not isinstance(meta, dict):
        raise ValidationError("front matter must be a mapping")
    body = text[end + 4 :].lstrip("\n")
    return meta, body


def _first_heading(body: str) -> str | None:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip() or None
    return None


def render_incident(record: dict[str, Any]) -> tuple[str, str]:
    """Renders an incident JSON record to ``(title, markdown)``."""
    identifier = str(record.get("id", "")).strip()
    title = str(record.get("title", "")).strip() or identifier or "Untitled incident"
    heading = f"{identifier}: {title}" if identifier else title
    facts = [
        f"**{label}:** {record[key]}"
        for label, key in (
            ("Severity", "severity"),
            ("Started", "started_at"),
            ("Resolved", "resolved_at"),
            ("Detected by", "detected_by"),
        )
        if record.get(key)
    ]
    if record.get("services"):
        facts.append(f"**Services:** {', '.join(record['services'])}")

    parts = [f"# {heading}", " · ".join(facts)] if facts else [f"# {heading}"]
    if record.get("summary"):
        parts += ["## Summary", str(record["summary"])]
    if record.get("error_samples"):
        samples = "\n".join(str(s) for s in record["error_samples"])
        parts += ["## Error samples", f"```text\n{samples}\n```"]
    if record.get("timeline"):
        lines = [
            f"- **{e.get('at', '')}** {e.get('event', '')}".rstrip() for e in record["timeline"]
        ]
        parts += ["## Timeline", "\n".join(lines)]
    for label, key in (("Root cause", "root_cause"), ("Resolution", "resolution")):
        if record.get(key):
            parts += [f"## {label}", str(record[key])]
    if record.get("follow_ups"):
        parts += ["## Follow-ups", "\n".join(f"- {item}" for item in record["follow_ups"])]
    return heading, "\n\n".join(parts) + "\n"


def load_file(path: Path, root: Path) -> DocumentInput:
    """Loads one file. Raises ``ValidationError`` naming the file if it cannot be parsed."""
    relative = path.relative_to(root).as_posix()
    try:
        return _load_file(path, root, relative)
    except ValidationError as exc:
        raise ValidationError(f"{relative}: {exc.message}") from exc
    except (yaml.YAMLError, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise ValidationError(f"{relative}: {exc}") from exc


def _load_file(path: Path, root: Path, relative: str) -> DocumentInput:
    inferred = next(
        (
            kind
            for part in reversed(path.relative_to(root).parts[:-1])
            if (kind := _DIRECTORY_KINDS.get(part))
        ),
        None,
    )
    text = path.read_text(encoding="utf-8")

    if path.suffix == ".json":
        record = json.loads(text)
        if not isinstance(record, dict):
            raise ValidationError("expected a JSON object")
        title, content = render_incident(record)
        return DocumentInput(
            source_uri=str(record.get("source_uri") or f"file://{relative}"),
            kind=DocumentKind(record.get("kind", inferred or DocumentKind.INCIDENT)),
            title=title,
            content=content,
            services=_labels(record.get("services")),
            tags=_labels(record.get("tags")),
            severity=record.get("severity"),
            occurred_at=_parse_datetime(record.get("started_at")),
            attributes={"incident_id": str(record["id"])} if record.get("id") else {},
        )

    meta, body = _split_front_matter(text) if path.suffix in {".md", ".markdown"} else ({}, text)
    default_kind = DocumentKind.LOG if path.suffix == ".log" else DocumentKind.DOC
    attributes = meta.get("attributes") or {}
    return DocumentInput(
        source_uri=str(meta.get("source_uri") or f"file://{relative}"),
        kind=DocumentKind(meta.get("kind", inferred or default_kind)),
        title=str(meta.get("title") or _first_heading(body) or path.stem.replace("-", " ").title()),
        content=body,
        services=_labels(meta.get("services")),
        tags=_labels(meta.get("tags")),
        severity=str(meta["severity"]) if meta.get("severity") else None,
        occurred_at=_parse_datetime(meta.get("occurred_at")),
        attributes={str(k): str(v) for k, v in attributes.items()},
    )


def load_directory(root: Path) -> list[LoadedDocument]:
    """Loads every supported file under ``root`` (or ``root`` itself if it is a file)."""
    if root.is_file():
        return [LoadedDocument(root, load_file(root, root.parent))]
    paths = sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix in SUPPORTED_SUFFIXES and not p.name.startswith(".")
    )
    return [LoadedDocument(p, load_file(p, root)) for p in paths]
