"""SQLite metadata for repository workspaces, investigation records, and runs."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class WorkspaceDatabase:
    """Use short-lived connections so worker threads never share SQLite state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._init_lock = threading.Lock()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()

    def initialize(self) -> None:
        with self._init_lock, self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                    repo_url TEXT NOT NULL,
                    repo_key TEXT NOT NULL,
                    origin TEXT NOT NULL DEFAULT 'user' CHECK(origin IN ('user','legacy')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_workspaces_active
                    ON workspaces(deleted_at, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_workspaces_legacy_repo
                    ON workspaces(origin, repo_key, created_at);
                CREATE TABLE IF NOT EXISTS workspace_investigations (
                    run_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 160),
                    request_json TEXT NOT NULL,
                    parameters_source TEXT NOT NULL DEFAULT 'exact',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_workspace_runs_active
                    ON workspace_investigations(workspace_id, deleted_at, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_workspace_runs_deleted
                    ON workspace_investigations(deleted_at, run_id);
                CREATE TABLE IF NOT EXISTS migration_warnings (
                    artifact_id TEXT PRIMARY KEY,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                INSERT OR IGNORE INTO schema_migrations(version, applied_at)
                    VALUES (1, CURRENT_TIMESTAMP);
                """
            )
            self._migrate_to_v2(conn)

    @staticmethod
    def _migrate_to_v2(conn: sqlite3.Connection) -> None:
        versions = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations")}
        if 2 in versions:
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(workspace_investigations)")
            }
            if "run_id" in columns and "investigation_id" not in columns:
                conn.execute(
                    "ALTER TABLE workspace_investigations RENAME COLUMN run_id TO investigation_id"
                )
                columns.remove("run_id")
                columns.add("investigation_id")
            if "name_is_custom" not in columns:
                conn.execute(
                    "ALTER TABLE workspace_investigations ADD COLUMN "
                    "name_is_custom INTEGER NOT NULL DEFAULT 1 CHECK(name_is_custom IN (0,1))"
                )
                # In v1, a rename changed updated_at; preserve those names as user-owned.
                conn.execute(
                    "UPDATE workspace_investigations SET name_is_custom="
                    "CASE WHEN created_at=updated_at THEN 0 ELSE 1 END"
                )
            if "current_report_run_id" not in columns:
                conn.execute(
                    "ALTER TABLE workspace_investigations ADD COLUMN current_report_run_id TEXT"
                )
            if "latest_attempt_run_id" not in columns:
                conn.execute(
                    "ALTER TABLE workspace_investigations ADD COLUMN latest_attempt_run_id TEXT"
                )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS investigation_runs (
                    run_id TEXT PRIMARY KEY,
                    investigation_id TEXT NOT NULL
                        REFERENCES workspace_investigations(investigation_id),
                    request_json TEXT NOT NULL,
                    parameters_source TEXT NOT NULL DEFAULT 'exact',
                    created_at TEXT NOT NULL
                )"""
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_investigation_runs_record "
                "ON investigation_runs(investigation_id, created_at DESC, run_id)"
            )
            conn.execute(
                """INSERT OR IGNORE INTO investigation_runs(
                    run_id,investigation_id,request_json,parameters_source,created_at)
                    SELECT investigation_id,investigation_id,request_json,
                           parameters_source,created_at
                    FROM workspace_investigations"""
            )
            conn.execute(
                """UPDATE workspace_investigations
                    SET latest_attempt_run_id=COALESCE(latest_attempt_run_id,investigation_id)"""
            )
            conn.execute(
                "INSERT INTO schema_migrations(version,applied_at) VALUES(2,?)",
                (utc_now(),),
            )
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()

    def create_workspace(
        self, name: str, repo_url: str, repo_key: str, *, origin: str = "user"
    ) -> dict[str, Any]:
        now = utc_now()
        row_id = str(uuid4())
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO workspaces(id,name,repo_url,repo_key,origin,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (row_id, name, repo_url, repo_key, origin, now, now),
            )
            row = conn.execute("SELECT * FROM workspaces WHERE id=?", (row_id,)).fetchone()
            return dict(row)

    def get_workspace(
        self, workspace_id: str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        clause = "" if include_deleted else " AND deleted_at IS NULL"
        with self.connection() as conn:
            row = conn.execute(
                "SELECT w.*, (SELECT count(*) FROM workspace_investigations r "
                "WHERE r.workspace_id=w.id AND r.deleted_at IS NULL) AS investigation_count "
                f"FROM workspaces w WHERE w.id=?{clause}",
                (workspace_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_workspaces(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT w.*, (SELECT count(*) FROM workspace_investigations r "
                "WHERE r.workspace_id=w.id AND r.deleted_at IS NULL) AS investigation_count "
                "FROM workspaces w WHERE w.deleted_at IS NULL "
                "ORDER BY w.updated_at DESC, w.name COLLATE NOCASE"
            ).fetchall()
            return [dict(row) for row in rows]

    def find_legacy_workspace(self, repo_key: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM workspaces WHERE origin='legacy' AND repo_key=? "
                "ORDER BY created_at LIMIT 1",
                (repo_key,),
            ).fetchone()
            return dict(row) if row else None

    def rename_workspace(self, workspace_id: str, name: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE workspaces SET name=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
                (name, utc_now(), workspace_id),
            )
            row = conn.execute(
                "SELECT w.*, (SELECT count(*) FROM workspace_investigations r "
                "WHERE r.workspace_id=w.id AND r.deleted_at IS NULL) AS investigation_count "
                "FROM workspaces w WHERE w.id=? AND w.deleted_at IS NULL",
                (workspace_id,),
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _request_json(request: dict[str, Any]) -> str:
        return json.dumps(request, ensure_ascii=False, separators=(",", ":"))

    def create_investigation_record(
        self,
        workspace_id: str,
        investigation_id: str,
        name: str,
        request: dict[str, Any],
        *,
        name_is_custom: bool = False,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        now = created_at or utc_now()
        with self.transaction() as conn:
            workspace = conn.execute(
                "SELECT id FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,)
            ).fetchone()
            if workspace is None:
                raise LookupError("Workspace not found")
            conn.execute(
                """INSERT INTO workspace_investigations(
                    investigation_id,workspace_id,name,name_is_custom,request_json,
                    parameters_source,created_at,updated_at)
                    VALUES(?,?,?,?,?,'exact',?,?)""",
                (
                    investigation_id,
                    workspace_id,
                    name,
                    int(name_is_custom),
                    self._request_json(request),
                    now,
                    now,
                ),
            )
            conn.execute("UPDATE workspaces SET updated_at=? WHERE id=?", (now, workspace_id))
        row = self.get_investigation(investigation_id)
        assert row is not None
        return row

    def reserve_attempt(
        self,
        investigation_id: str,
        run_id: str,
        request: dict[str, Any],
        *,
        parameters_source: str = "exact",
        created_at: str | None = None,
    ) -> tuple[str | None, str]:
        now = created_at or utc_now()
        encoded = self._request_json(request)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT request_json,latest_attempt_run_id FROM workspace_investigations r "
                "JOIN workspaces w ON w.id=r.workspace_id "
                "WHERE r.investigation_id=? AND r.deleted_at IS NULL AND w.deleted_at IS NULL",
                (investigation_id,),
            ).fetchone()
            if row is None:
                raise LookupError("Investigation not found")
            conn.execute(
                "INSERT INTO investigation_runs(run_id,investigation_id,request_json,"
                "parameters_source,created_at) VALUES(?,?,?,?,?)",
                (run_id, investigation_id, encoded, parameters_source, now),
            )
            conn.execute(
                "UPDATE workspace_investigations SET latest_attempt_run_id=?,request_json=?,"
                "parameters_source=?,updated_at=? WHERE investigation_id=?",
                (run_id, encoded, parameters_source, now, investigation_id),
            )
            return row["latest_attempt_run_id"], str(row["request_json"])

    def rollback_attempt(
        self,
        investigation_id: str,
        run_id: str,
        previous_run_id: str | None,
        previous_request_json: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM investigation_runs WHERE run_id=?", (run_id,))
            conn.execute(
                "UPDATE workspace_investigations SET latest_attempt_run_id=?,request_json=?,"
                "parameters_source=COALESCE((SELECT parameters_source FROM investigation_runs "
                "WHERE run_id=?),'legacy_defaults'),updated_at=? WHERE investigation_id=? "
                "AND latest_attempt_run_id=?",
                (
                    previous_run_id,
                    previous_request_json,
                    previous_run_id,
                    utc_now(),
                    investigation_id,
                    run_id,
                ),
            )

    def rollback_unsubmitted_investigation(self, identifier: str) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT investigation_id FROM workspace_investigations WHERE investigation_id=?",
                (identifier,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT investigation_id FROM investigation_runs WHERE run_id=?",
                    (identifier,),
                ).fetchone()
            if row is None:
                return
            investigation_id = row["investigation_id"]
            conn.execute(
                "DELETE FROM investigation_runs WHERE investigation_id=?", (investigation_id,)
            )
            conn.execute(
                "DELETE FROM workspace_investigations WHERE investigation_id=?",
                (investigation_id,),
            )

    def create_investigation(
        self,
        workspace_id: str,
        run_id: str,
        name: str,
        request: dict[str, Any],
        *,
        parameters_source: str = "exact",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Compatibility helper for importing a legacy Run as its own record."""
        self.create_investigation_record(workspace_id, run_id, name, request, created_at=created_at)
        self.reserve_attempt(
            run_id,
            run_id,
            request,
            parameters_source=parameters_source,
            created_at=created_at,
        )
        return self.get_investigation(run_id) or {}

    def register_legacy_attempt(
        self,
        investigation_id: str,
        run_id: str,
        request: dict[str, Any],
        *,
        parameters_source: str,
        created_at: str,
        report_available: bool,
        report_title: str | None = None,
    ) -> None:
        encoded = self._request_json(request)
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO investigation_runs(run_id,investigation_id,request_json,"
                "parameters_source,created_at) VALUES(?,?,?,?,?)",
                (run_id, investigation_id, encoded, parameters_source, created_at),
            )
            conn.execute(
                "UPDATE workspace_investigations SET latest_attempt_run_id="
                "COALESCE(latest_attempt_run_id,?),current_report_run_id="
                "CASE WHEN ? THEN COALESCE(current_report_run_id,?) ELSE current_report_run_id END,"
                "parameters_source=COALESCE((SELECT parameters_source FROM investigation_runs "
                "WHERE run_id=?),parameters_source) "
                "WHERE investigation_id=? AND deleted_at IS NULL "
                "AND workspace_id IN (SELECT id FROM workspaces WHERE deleted_at IS NULL)",
                (run_id, int(report_available), run_id, run_id, investigation_id),
            )
            if report_title:
                self._refresh_default_name_in_transaction(conn, investigation_id, report_title)

    def get_investigation(
        self, investigation_id: str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        clauses = "" if include_deleted else " AND r.deleted_at IS NULL AND w.deleted_at IS NULL"
        with self.connection() as conn:
            row = conn.execute(
                "SELECT r.*,w.name AS workspace_name,w.repo_url,"
                "w.deleted_at AS workspace_deleted_at "
                "FROM workspace_investigations r JOIN workspaces w ON w.id=r.workspace_id "
                f"WHERE r.investigation_id=?{clauses}",
                (investigation_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_investigation_by_run(
        self, run_id: str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        clauses = "" if include_deleted else " AND r.deleted_at IS NULL AND w.deleted_at IS NULL"
        with self.connection() as conn:
            row = conn.execute(
                "SELECT r.*,w.name AS workspace_name,w.repo_url,"
                "w.deleted_at AS workspace_deleted_at "
                "FROM investigation_runs a JOIN workspace_investigations r "
                "ON r.investigation_id=a.investigation_id JOIN workspaces w ON w.id=r.workspace_id "
                f"WHERE a.run_id=?{clauses}",
                (run_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM investigation_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_investigations(self, workspace_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT r.*,r.investigation_id AS id,"
                "r.latest_attempt_run_id AS run_id,a.request_json AS latest_request_json "
                "FROM workspace_investigations r JOIN workspaces w ON w.id=r.workspace_id "
                "LEFT JOIN investigation_runs a ON a.run_id=r.latest_attempt_run_id "
                "WHERE r.workspace_id=? AND r.deleted_at IS NULL AND w.deleted_at IS NULL "
                "ORDER BY r.created_at DESC,r.investigation_id DESC",
                (workspace_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def rename_investigation(self, identifier: str, name: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT investigation_id FROM workspace_investigations WHERE investigation_id=?",
                (identifier,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT investigation_id FROM investigation_runs WHERE run_id=?",
                    (identifier,),
                ).fetchone()
            if row is None:
                return None
            investigation_id = row["investigation_id"]
            conn.execute(
                "UPDATE workspace_investigations SET name=?,name_is_custom=1,updated_at=? "
                "WHERE investigation_id=? AND deleted_at IS NULL AND workspace_id IN "
                "(SELECT id FROM workspaces WHERE deleted_at IS NULL)",
                (name, utc_now(), investigation_id),
            )
        return self.get_investigation(investigation_id)

    def _refresh_default_name_in_transaction(
        self, conn: sqlite3.Connection, investigation_id: str, report_title: str
    ) -> None:
        title = report_title.strip()[:160]
        if not title:
            return
        conn.execute(
            "UPDATE workspace_investigations SET name=?,updated_at=? "
            "WHERE investigation_id=? AND name_is_custom=0 AND deleted_at IS NULL "
            "AND workspace_id IN (SELECT id FROM workspaces WHERE deleted_at IS NULL)",
            (title, utc_now(), investigation_id),
        )

    def complete_attempt(
        self, run_id: str, *, report_generated: bool, report_title: str | None = None
    ) -> bool:
        """Promote only the current successful attempt; never revive a deleted record."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT a.investigation_id,r.latest_attempt_run_id,r.current_report_run_id,"
                "(SELECT x.created_at FROM investigation_runs x "
                "WHERE x.run_id=r.current_report_run_id) AS current_report_created_at,"
                "a.created_at AS attempt_created_at "
                "FROM investigation_runs a "
                "JOIN workspace_investigations r ON r.investigation_id=a.investigation_id "
                "JOIN workspaces w ON w.id=r.workspace_id "
                "WHERE a.run_id=? AND r.deleted_at IS NULL AND w.deleted_at IS NULL",
                (run_id,),
            ).fetchone()
            if row is None:
                return False
            if report_generated and (
                row["current_report_created_at"] is None
                or row["attempt_created_at"] >= row["current_report_created_at"]
            ):
                conn.execute(
                    "UPDATE workspace_investigations SET current_report_run_id=? "
                    "WHERE investigation_id=? AND deleted_at IS NULL AND workspace_id IN "
                    "(SELECT id FROM workspaces WHERE deleted_at IS NULL)",
                    (run_id, row["investigation_id"]),
                )
                if report_title and row["latest_attempt_run_id"] == run_id:
                    self._refresh_default_name_in_transaction(
                        conn, row["investigation_id"], report_title
                    )
            return row["latest_attempt_run_id"] == run_id

    def _run_parameters_row(self, run_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT a.*,r.name,r.workspace_id FROM investigation_runs a "
                "JOIN workspace_investigations r ON r.investigation_id=a.investigation_id "
                "JOIN workspaces w ON w.id=r.workspace_id "
                "WHERE a.run_id=? AND r.deleted_at IS NULL AND w.deleted_at IS NULL",
                (run_id,),
            ).fetchone()
            return dict(row) if row else None

    def latest_parameters(self, investigation_id: str) -> dict[str, Any] | None:
        row = self.get_investigation(investigation_id)
        if row is None or not row["latest_attempt_run_id"]:
            return None
        return self._run_parameters_row(row["latest_attempt_run_id"])

    def runs_for_investigation(self, investigation_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM investigation_runs WHERE investigation_id=? "
                "ORDER BY created_at DESC,run_id DESC",
                (investigation_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def recover_missing_attempt(
        self, run_id: str, *, fallback_report_run_id: str | None = None
    ) -> None:
        with self.transaction() as conn:
            attempt = conn.execute(
                "SELECT investigation_id FROM investigation_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if attempt is None:
                return
            investigation_id = attempt["investigation_id"]
            record = conn.execute(
                "SELECT latest_attempt_run_id,current_report_run_id,request_json "
                "FROM workspace_investigations WHERE investigation_id=?",
                (investigation_id,),
            ).fetchone()
            conn.execute("DELETE FROM investigation_runs WHERE run_id=?", (run_id,))
            if record is None:
                return
            remaining = conn.execute(
                "SELECT run_id,request_json,parameters_source FROM investigation_runs "
                "WHERE investigation_id=? ORDER BY created_at DESC,run_id DESC LIMIT 1",
                (investigation_id,),
            ).fetchone()
            if remaining is None:
                now = utc_now()
                conn.execute(
                    "UPDATE workspace_investigations SET deleted_at=?,updated_at=? "
                    "WHERE investigation_id=? AND deleted_at IS NULL",
                    (now, now, investigation_id),
                )
                return
            latest_run_id = record["latest_attempt_run_id"]
            latest_request = record["request_json"]
            if latest_run_id == run_id:
                latest_run_id = remaining["run_id"] if remaining else None
                latest_request = remaining["request_json"] if remaining else latest_request
            current_report_run_id = record["current_report_run_id"]
            if current_report_run_id == run_id:
                current_report_run_id = fallback_report_run_id
            conn.execute(
                "UPDATE workspace_investigations SET latest_attempt_run_id=?,"
                "current_report_run_id=?,request_json=?,parameters_source=COALESCE("
                "(SELECT parameters_source FROM investigation_runs WHERE run_id=?),"
                "parameters_source),updated_at=? WHERE investigation_id=?",
                (
                    latest_run_id,
                    current_report_run_id,
                    latest_request,
                    latest_run_id,
                    utc_now(),
                    investigation_id,
                ),
            )

    def soft_delete_investigation(self, identifier: str) -> bool:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT investigation_id FROM workspace_investigations WHERE investigation_id=?",
                (identifier,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT investigation_id FROM investigation_runs WHERE run_id=?",
                    (identifier,),
                ).fetchone()
            if row is None:
                return False
            cursor = conn.execute(
                "UPDATE workspace_investigations SET deleted_at=?,updated_at=? "
                "WHERE investigation_id=? AND deleted_at IS NULL AND workspace_id IN "
                "(SELECT id FROM workspaces WHERE deleted_at IS NULL)",
                (utc_now(), utc_now(), row["investigation_id"]),
            )
            return cursor.rowcount > 0

    def soft_delete_workspace(self, workspace_id: str) -> bool:
        now = utc_now()
        with self.transaction() as conn:
            cursor = conn.execute(
                "UPDATE workspaces SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
                (now, now, workspace_id),
            )
            if not cursor.rowcount:
                return False
            conn.execute(
                "UPDATE workspace_investigations SET deleted_at=?,updated_at=? "
                "WHERE workspace_id=? AND deleted_at IS NULL",
                (now, now, workspace_id),
            )
            return True

    def active_run_ids(self) -> list[str]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT a.run_id FROM investigation_runs a JOIN workspace_investigations r "
                "ON r.investigation_id=a.investigation_id JOIN workspaces w ON w.id=r.workspace_id "
                "WHERE r.deleted_at IS NULL AND w.deleted_at IS NULL"
            ).fetchall()
            return [str(row[0]) for row in rows]

    def is_deleted_or_inactive(self, run_id: str) -> bool:
        row = self.get_investigation_by_run(run_id, include_deleted=True)
        return bool(row and (row["deleted_at"] or row["workspace_deleted_at"]))

    def add_migration_warning(self, artifact_id: str, message: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO migration_warnings(artifact_id,message,created_at) VALUES(?,?,?) "
                "ON CONFLICT(artifact_id) DO UPDATE SET message=excluded.message",
                (artifact_id, message[:500], utc_now()),
            )

    def migration_stats(self) -> dict[str, int]:
        with self.connection() as conn:
            workspaces = conn.execute(
                "SELECT count(*) FROM workspaces WHERE deleted_at IS NULL"
            ).fetchone()[0]
            records = conn.execute(
                "SELECT count(*) FROM workspace_investigations r JOIN workspaces w "
                "ON w.id=r.workspace_id WHERE r.deleted_at IS NULL AND w.deleted_at IS NULL"
            ).fetchone()[0]
            warnings = conn.execute("SELECT count(*) FROM migration_warnings").fetchone()[0]
            return {
                "workspaces": int(workspaces),
                "investigations": int(records),
                "warnings": int(warnings),
            }
