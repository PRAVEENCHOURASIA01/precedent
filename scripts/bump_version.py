"""Keep the project's version consistent and cut CHANGELOG sections for releases.

The version lives in four files that must agree: pyproject.toml (the Python package),
Cargo.toml (the Rust workspace) and the two lockfiles that record it.

    python scripts/bump_version.py 0.2.0          # set the version, date the Unreleased section
    python scripts/bump_version.py --check 0.2.0  # exit 1 unless every file says 0.2.0
    python scripts/bump_version.py --notes 0.2.0  # print the CHANGELOG section for 0.2.0

Standard library only, so it runs on a bare CI runner.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")

# (file, pattern whose group 2 is the version)
LOCATIONS: list[tuple[str, re.Pattern[str]]] = [
    ("pyproject.toml", re.compile(r'(\[project\]\nname = "precedent"\nversion = ")([^"]+)(")')),
    ("Cargo.toml", re.compile(r'(\[workspace\.package\]\nversion = ")([^"]+)(")')),
    ("Cargo.lock", re.compile(r'(name = "precedent-core"\nversion = ")([^"]+)(")')),
    ("Cargo.lock", re.compile(r'(name = "precedent-py"\nversion = ")([^"]+)(")')),
    ("uv.lock", re.compile(r'(name = "precedent"\nversion = ")([^"]+)("\nsource = \{ editable)')),
]


def current_versions() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, pattern in LOCATIONS:
        match = pattern.search((ROOT / name).read_text(encoding="utf-8"))
        if match is None:
            raise SystemExit(f"{name}: version not found (pattern {pattern.pattern!r})")
        found.append((name, match.group(2)))
    return found


def set_version(version: str) -> None:
    for name, pattern in LOCATIONS:
        path = ROOT / name
        text, count = pattern.subn(rf"\g<1>{version}\g<3>", path.read_text(encoding="utf-8"))
        if count != 1:
            raise SystemExit(f"{name}: expected one version entry, found {count}")
        path.write_text(text, encoding="utf-8")

    changelog = ROOT / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    if f"## [{version}]" in text:
        return
    today = dt.datetime.now(dt.UTC).date().isoformat()
    heading = "## [Unreleased]\n"
    if heading not in text:
        raise SystemExit("CHANGELOG.md: no '## [Unreleased]' section to release")
    changelog.write_text(
        text.replace(heading, f"{heading}\n## [{version}] - {today}\n", 1), encoding="utf-8"
    )


def release_notes(version: str) -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: |\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise SystemExit(f"CHANGELOG.md: no section for {version}")
    return match.group(1).strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="semantic version, without a leading 'v'")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify instead of writing")
    mode.add_argument("--notes", action="store_true", help="print the release notes")
    args = parser.parse_args()

    if not SEMVER.match(args.version):
        parser.error(f"not a semantic version: {args.version}")
    if args.notes:
        sys.stdout.write(release_notes(args.version))
        return 0
    if args.check:
        mismatched = [(name, found) for name, found in current_versions() if found != args.version]
        for name, found in mismatched:
            print(f"{name}: version is {found}, expected {args.version}")
        return 1 if mismatched else 0
    set_version(args.version)
    print(f"Version set to {args.version}. Review CHANGELOG.md, then commit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
