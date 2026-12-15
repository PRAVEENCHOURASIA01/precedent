from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from precedent.domain.errors import ValidationError
from precedent.domain.models import DocumentKind
from precedent.loaders import load_directory, load_file, render_incident


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_markdown_with_front_matter(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "runbooks/db.md",
        "---\ntitle: DB runbook\nservices: [Ledger-DB, ledger-db, api]\nseverity: SEV2\n"
        "occurred_at: 2024-07-03T09:10:00Z\nattributes:\n  owner: data\n---\n\n# Heading\n\nBody.",
    )
    document = load_file(path, tmp_path)
    assert document.source_uri == "file://runbooks/db.md"
    assert document.kind is DocumentKind.RUNBOOK
    assert document.title == "DB runbook"
    assert document.services == ("ledger-db", "api")
    assert document.severity == "SEV2"
    assert document.occurred_at == datetime(2024, 7, 3, 9, 10, tzinfo=UTC)
    assert document.attributes == {"owner": "data"}
    assert document.content.startswith("# Heading")


def test_title_falls_back_to_heading_then_filename(tmp_path: Path) -> None:
    assert load_file(write(tmp_path, "a.md", "# From heading\n\ntext"), tmp_path).title == (
        "From heading"
    )
    plain = load_file(write(tmp_path, "notes/disk-full.txt", "no heading"), tmp_path)
    assert plain.title == "Disk Full"
    assert plain.kind is DocumentKind.DOC


def test_front_matter_overrides_directory_kind(tmp_path: Path) -> None:
    path = write(tmp_path, "runbooks/x.md", "---\nkind: postmortem\nsource_uri: wiki://42\n---\nx")
    document = load_file(path, tmp_path)
    assert document.kind is DocumentKind.POSTMORTEM
    assert document.source_uri == "wiki://42"


def test_logs(tmp_path: Path) -> None:
    document = load_file(write(tmp_path, "var/app.log", "ERROR boom"), tmp_path)
    assert document.kind is DocumentKind.LOG


def test_incident_json(tmp_path: Path) -> None:
    record = {
        "id": "INC-7",
        "title": "Disk full",
        "severity": "SEV3",
        "services": ["Search"],
        "started_at": "2025-01-01T10:00:00",
        "summary": "Disk filled up.",
        "error_samples": ["ERROR no space left on device"],
        "timeline": [{"at": "10:00", "event": "alert"}],
        "root_cause": "Logs were not rotated.",
        "resolution": "Rotated logs.",
        "follow_ups": ["Enable logrotate"],
    }
    document = load_file(write(tmp_path, "incidents/INC-7.json", json.dumps(record)), tmp_path)
    assert document.kind is DocumentKind.INCIDENT
    assert document.title == "INC-7: Disk full"
    assert document.attributes == {"incident_id": "INC-7"}
    assert document.occurred_at == datetime(2025, 1, 1, 10, tzinfo=UTC)
    for fragment in ("## Error samples", "## Timeline", "## Root cause", "## Follow-ups"):
        assert fragment in document.content


def test_render_minimal_incident() -> None:
    assert render_incident({}) == ("Untitled incident", "# Untitled incident\n")


@pytest.mark.parametrize(
    ("relative", "text", "message"),
    [
        ("a.md", "---\n: [unclosed\n---\nbody", "a.md"),
        ("b.md", "---\n- a list\n---\nbody", "front matter must be a mapping"),
        ("c.json", "[1, 2]", "expected a JSON object"),
        ("d.json", "{not json", "d.json"),
        ("e.md", "---\nkind: spreadsheet\n---\nbody", "spreadsheet"),
    ],
)
def test_invalid_files(tmp_path: Path, relative: str, text: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        load_file(write(tmp_path, relative, text), tmp_path)


def test_load_directory_skips_unsupported_and_hidden_files(tmp_path: Path) -> None:
    write(tmp_path, "runbooks/a.md", "# A")
    write(tmp_path, "runbooks/.draft.md", "# hidden")
    write(tmp_path, "image.png", "binary")
    loaded = load_directory(tmp_path)
    assert [item.document.source_uri for item in loaded] == ["file://runbooks/a.md"]
    single = load_directory(tmp_path / "runbooks" / "a.md")
    assert single[0].document.source_uri == "file://a.md"


def test_example_corpus_loads() -> None:
    loaded = load_directory(Path("examples/corpus"))
    kinds = {item.document.kind for item in loaded}
    assert kinds == set(DocumentKind)
    assert len(loaded) == 16
