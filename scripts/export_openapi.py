"""Export the FastAPI contract used to generate the React client types."""

from __future__ import annotations

import json
from pathlib import Path

from repoevidence.api.app import create_app


def main() -> None:
    target = Path("docs/openapi.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(create_app().openapi(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(target)


if __name__ == "__main__":
    main()
