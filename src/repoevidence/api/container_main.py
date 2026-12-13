"""Container entry point: validate runtime config before listening."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

from repoevidence.bootstrap import RuntimePaths, load_settings


def main() -> None:
    try:
        load_settings()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    paths = RuntimePaths.from_environment()
    for directory in (
        paths.snapshots_root,
        paths.results_root,
        paths.index_cache_root,
        paths.model_cache_root,
        paths.database_path.parent if paths.database_path else Path("/data/db"),
        Path("/data/logs"),
    ):
        directory.mkdir(parents=True, exist_ok=True)

    handler = RotatingFileHandler(
        "/data/logs/backend.log", maxBytes=10_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    for name in ("uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).addHandler(handler)

    uvicorn.run("repoevidence.api.app:app", host="0.0.0.0", port=8000, workers=1)


if __name__ == "__main__":
    main()
