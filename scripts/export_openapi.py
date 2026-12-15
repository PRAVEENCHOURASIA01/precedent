"""Write the API's OpenAPI schema to docs/openapi.json (or check that it is current).

    uv run python scripts/export_openapi.py           # regenerate
    uv run python scripts/export_openapi.py --check   # exit 1 if the file is stale

The schema is generated from the FastAPI app without starting it, so no database is needed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from precedent.api.app import create_app
from precedent.config import Settings

OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def render() -> str:
    settings = Settings(_env_file=None, env="development", tracing_enabled=False)
    schema: dict[str, Any] = create_app(settings).openapi()
    return json.dumps(schema, indent=2, sort_keys=False, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if docs/openapi.json is stale")
    args = parser.parse_args()

    current = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != current:
            print(f"{OUTPUT.name} is out of date; run: uv run python scripts/export_openapi.py")
            return 1
        return 0
    OUTPUT.write_text(current, encoding="utf-8")
    print(f"Wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
