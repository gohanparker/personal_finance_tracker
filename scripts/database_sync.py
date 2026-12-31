from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from scripts.database_lock import database_lock_path, exclusive_file_lock
from scripts.local_ingestion import (
    DATABASE_SYNC_BASE_FILE_NAME,
    DATABASE_SYNC_STATE_FILE_NAME,
    LocalSettings,
)


class DatabaseSyncError(RuntimeError):
    """Raised when the local and remote database copies cannot be synced safely."""


class DatabaseSyncConflict(DatabaseSyncError):
    """Raised when both database copies changed since their common version."""


@dataclass(frozen=True)
class DatabaseSyncResult:
    action: str
    message: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _wal_path(path: Path) -> Path:
    return path.with_name(path.name + ".wal")


def _prepare_database(path: Path) -> None:
    """Checkpoint committed WAL contents and confirm the file is readable."""
    wal_path = _wal_path(path)
    if wal_path.exists():
        try:
            connection = duckdb.connect(str(path))
            try:
                connection.execute("CHECKPOINT")
            finally:
                connection.close()
        except duckdb.Error as exc:
            raise DatabaseSyncError(
                f"Could not checkpoint the database WAL beside {path}."
            ) from exc
        if wal_path.exists():
            raise DatabaseSyncError(
                f"Could not checkpoint the database WAL beside {path}."
            )

    try:
        connection = duckdb.connect(str(path), read_only=True)
        connection.close()
    except duckdb.Error as exc:
        raise DatabaseSyncError(f"Could not validate database file {path}.") from exc


def _atomic_copy(source: Path, target: Path) -> None:
    if not target.parent.is_dir():
        raise DatabaseSyncError(
            f"Database destination folder is unavailable: {target.parent}"
        )
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.",
            suffix=".sync-tmp",
            dir=target.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            with source.open("rb") as source_file:
                shutil.copyfileobj(source_file, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, target)
        temporary_path = None
        try:
            directory_fd = os.open(target.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(directory_fd)
        except OSError:
            pass
        finally:
            os.close(directory_fd)
    except OSError as exc:
        raise DatabaseSyncError(
            f"Could not copy database from {source} to {target}."
        ) from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _read_base_hash(settings: LocalSettings, remote: Path) -> str | None:
    state_path = settings.data_dir / DATABASE_SYNC_STATE_FILE_NAME
    if not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatabaseSyncError(
            f"Database sync state is not valid: {state_path}"
        ) from exc
    if not isinstance(state, dict):
        raise DatabaseSyncError(f"Database sync state is not valid: {state_path}")
    if state.get("remote_path") != str(remote):
        return None
    base_hash = state.get("base_sha256")
    if base_hash is None:
        return None
    if not isinstance(base_hash, str) or len(base_hash) != 64:
        raise DatabaseSyncError(f"Database sync state is not valid: {state_path}")
    return base_hash


def _write_base_hash(settings: LocalSettings, remote: Path, digest: str) -> None:
    state_path = settings.data_dir / DATABASE_SYNC_STATE_FILE_NAME
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "remote_path": str(remote),
        "base_sha256": digest,
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{state_path.name}.",
            suffix=".tmp",
            dir=state_path.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(payload, temporary, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, state_path)
        temporary_path = None
    except OSError as exc:
        raise DatabaseSyncError(
            f"Could not update database sync state: {state_path}"
        ) from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _base_snapshot_path(settings: LocalSettings) -> Path:
    return settings.data_dir / DATABASE_SYNC_BASE_FILE_NAME


def _record_synced_state(settings: LocalSettings, remote: Path, source: Path) -> str:
    digest = _sha256(source)
    _atomic_copy(source, _base_snapshot_path(settings))
    _write_base_hash(settings, remote, digest)
    return digest


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_info(connection: duckdb.DuckDBPyConnection, table: str) -> list[tuple]:
    escaped = table.replace("'", "''")
    return connection.execute(f"PRAGMA table_info('{escaped}')").fetchall()


def _table_names(connection: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'main' AND table_type = 'BASE TABLE'
            """
        ).fetchall()
    }


def _rows_by_key(
    connection: duckdb.DuckDBPyConnection,
    table: str,
    info: list[tuple],
    key_columns: list[str],
) -> dict[tuple, tuple]:
    columns = [str(column[1]) for column in info]
    selection = ", ".join(_quoted(column) for column in columns)
    rows = connection.execute(f"SELECT {selection} FROM {_quoted(table)}").fetchall()
    indices = [columns.index(name) for name in key_columns]
    return {tuple(row[index] for index in indices): tuple(row) for row in rows}


def _merge_row(
    base_row: tuple | None,
    local_row: tuple | None,
    remote_row: tuple | None,
) -> tuple | None | str:
    if local_row == remote_row:
        return local_row
    if local_row == base_row:
        return remote_row
    if remote_row == base_row:
        return local_row
    if base_row is None:
        if local_row is None:
            return remote_row
        if remote_row is None:
            return local_row
        merged: list[object] = []
        for local_value, remote_value in zip(local_row, remote_row):
            if local_value == remote_value:
                merged.append(local_value)
            elif local_value is None:
                merged.append(remote_value)
            elif remote_value is None:
                merged.append(local_value)
            else:
                return "both computers added different values for the same row"
        return tuple(merged)
    if local_row is None or remote_row is None:
        return "one computer deleted a row that the other computer changed"

    merged_values: list[object] = []
    for base_value, local_value, remote_value in zip(base_row, local_row, remote_row):
        if local_value == remote_value:
            merged_values.append(local_value)
        elif local_value == base_value:
            merged_values.append(remote_value)
        elif remote_value == base_value:
            merged_values.append(local_value)
        else:
            return "both computers changed the same field differently"
    return tuple(merged_values)


def _merge_database_files(base: Path, local: Path, remote: Path, merged: Path) -> int:
    """Create a row-wise three-way merge, returning the number of conflicts."""
    try:
        base_connection = duckdb.connect(str(base), read_only=True)
        local_connection = duckdb.connect(str(local), read_only=True)
        remote_connection = duckdb.connect(str(remote), read_only=True)
    except duckdb.Error as exc:
        raise DatabaseSyncError("Could not open all three database versions for merging.") from exc

    conflicts: list[str] = []
    merged_tables: dict[str, tuple[list[tuple], list[tuple]]] = {}
    try:
        base_tables = _table_names(base_connection)
        local_tables = _table_names(local_connection)
        remote_tables = _table_names(remote_connection)
        if local_tables != remote_tables:
            raise DatabaseSyncConflict(
                "The local and remote database schemas differ. Both copies were preserved."
            )
        if not base_tables.issubset(local_tables):
            raise DatabaseSyncConflict(
                "A database table was removed after the last sync. Both copies were preserved."
            )

        for table in sorted(local_tables):
            local_info = _table_info(local_connection, table)
            remote_info = _table_info(remote_connection, table)
            base_info = _table_info(base_connection, table) if table in base_tables else local_info
            signature = lambda info: [(row[1], row[2], bool(row[3]), bool(row[5])) for row in info]
            if signature(local_info) != signature(remote_info) or signature(base_info) != signature(local_info):
                raise DatabaseSyncConflict(
                    f"Database schema changed differently in table {table!r}. "
                    "Both copies were preserved."
                )
            columns = [str(row[1]) for row in local_info]
            key_columns = [str(row[1]) for row in local_info if bool(row[5])]
            if not key_columns:
                base_rows = base_connection.execute(
                    f"SELECT * FROM {_quoted(table)}"
                ).fetchall() if table in base_tables else []
                local_rows = local_connection.execute(f"SELECT * FROM {_quoted(table)}").fetchall()
                remote_rows = remote_connection.execute(f"SELECT * FROM {_quoted(table)}").fetchall()
                if local_rows == base_rows:
                    merged_tables[table] = (local_info, list(remote_rows))
                elif remote_rows == base_rows:
                    merged_tables[table] = (local_info, list(local_rows))
                elif local_rows == remote_rows:
                    merged_tables[table] = (local_info, list(local_rows))
                else:
                    conflicts.append(f"{table} (table has no primary key)")
                continue

            base_map = _rows_by_key(base_connection, table, base_info, key_columns) if table in base_tables else {}
            local_map = _rows_by_key(local_connection, table, local_info, key_columns)
            remote_map = _rows_by_key(remote_connection, table, remote_info, key_columns)
            output: list[tuple] = []
            for key in sorted(set(base_map) | set(local_map) | set(remote_map), key=repr):
                result = _merge_row(base_map.get(key), local_map.get(key), remote_map.get(key))
                if isinstance(result, str):
                    conflicts.append(f"{table} key {key!r}: {result}")
                elif result is not None:
                    output.append(result)
            merged_tables[table] = (local_info, output)
    finally:
        base_connection.close()
        local_connection.close()
        remote_connection.close()

    if conflicts:
        details = "; ".join(conflicts[:8])
        more = f"; and {len(conflicts) - 8} more" if len(conflicts) > 8 else ""
        raise DatabaseSyncConflict(
            "Database changes need review because the same data changed differently: "
            f"{details}{more}. Both copies were preserved."
        )

    _atomic_copy(local, merged)
    try:
        connection = duckdb.connect(str(merged))
        try:
            for table, (info, rows) in merged_tables.items():
                columns = [str(row[1]) for row in info]
                quoted_columns = ", ".join(_quoted(column) for column in columns)
                connection.execute(f"DELETE FROM {_quoted(table)}")
                if rows:
                    placeholders = ", ".join("?" for _ in columns)
                    connection.executemany(
                        f"INSERT INTO {_quoted(table)} ({quoted_columns}) VALUES ({placeholders})",
                        rows,
                    )
            connection.execute("CHECKPOINT")
        finally:
            connection.close()
    except duckdb.Error as exc:
        raise DatabaseSyncConflict(
            "Merged rows violate a database constraint. Both copies were preserved."
        ) from exc
    return sum(len(rows) for _, rows in merged_tables.values())


def sync_database_copies(settings: LocalSettings) -> DatabaseSyncResult:
    """Fast-forward whichever database copy is unchanged from its last sync.

    The local state file is the per-computer merge base. If both copies differ
    from that base and from one another, neither side is overwritten.
    """
    local = settings.database_path.resolve()
    remote = settings.remote_database_path
    if remote is None:
        return DatabaseSyncResult("disabled", "No remote database is configured.")
    remote = remote.resolve()
    if local == remote:
        raise DatabaseSyncError("Local and remote database paths must be different.")
    if not remote.parent.is_dir():
        return DatabaseSyncResult(
            "remote_unavailable",
            f"Remote database folder is unavailable: {remote.parent}",
        )
    if not local.parent.is_dir():
        local.parent.mkdir(parents=True, exist_ok=True)

    with exclusive_file_lock(database_lock_path(local)):
        with exclusive_file_lock(database_lock_path(remote)):
            for path in (local, remote):
                if path.exists() and not path.is_file():
                    raise DatabaseSyncError(f"Database path is not a file: {path}")
                if not path.exists() and _wal_path(path).exists():
                    raise DatabaseSyncConflict(
                        "Database file is missing but its WAL remains beside it: "
                        f"{path}"
                    )
            local_exists = local.is_file()
            remote_exists = remote.is_file()
            if local_exists:
                _prepare_database(local)
            if remote_exists:
                _prepare_database(remote)

            local_hash = _sha256(local) if local_exists else None
            remote_hash = _sha256(remote) if remote_exists else None
            base_hash = _read_base_hash(settings, remote)

            if local_hash is None and remote_hash is None:
                if base_hash is not None:
                    raise DatabaseSyncConflict(
                        "Both database copies are missing after a previous sync. "
                        f"The last recorded sync state is preserved at "
                        f"{settings.data_dir / DATABASE_SYNC_STATE_FILE_NAME}."
                    )
                return DatabaseSyncResult("empty", "Neither database copy exists yet.")

            if local_hash is None:
                if base_hash is not None:
                    raise DatabaseSyncConflict(
                        "The local database is missing after a previous sync. "
                        f"The remote copy was preserved at {remote}."
                    )
                _atomic_copy(remote, local)
                _record_synced_state(settings, remote, local)
                return DatabaseSyncResult(
                    "remote_to_local", "Loaded the remote database into the local copy."
                )

            if remote_hash is None:
                if base_hash is not None:
                    raise DatabaseSyncConflict(
                        "The remote database is missing after a previous sync. "
                        f"The local copy was preserved at {local}."
                    )
                _atomic_copy(local, remote)
                _record_synced_state(settings, remote, remote)
                return DatabaseSyncResult(
                    "local_to_remote", "Uploaded the local database to the remote copy."
                )

            if local_hash == remote_hash:
                base_snapshot = _base_snapshot_path(settings)
                if base_hash != local_hash or not base_snapshot.is_file():
                    _record_synced_state(settings, remote, local)
                return DatabaseSyncResult("in_sync", "Local and remote databases match.")

            if base_hash is None:
                raise DatabaseSyncConflict(
                    "Both database copies exist but have no common recorded sync "
                    "version. "
                    f"Both copies were preserved: {local} and {remote}."
                )

            local_changed = local_hash != base_hash
            remote_changed = remote_hash != base_hash
            if local_changed and remote_changed:
                base_snapshot = _base_snapshot_path(settings)
                if not base_snapshot.is_file() or _sha256(base_snapshot) != base_hash:
                    raise DatabaseSyncConflict(
                        "Both database copies changed since their last sync, and the "
                        "saved merge base is unavailable or damaged. Both copies were "
                        f"preserved: {local} and {remote}."
                    )
                merged = local.with_name(f".{local.name}.{secrets.token_hex(6)}.merge")
                try:
                    _merge_database_files(base_snapshot, local, remote, merged)
                    _prepare_database(merged)
                    _atomic_copy(merged, local)
                    _atomic_copy(merged, remote)
                finally:
                    merged.unlink(missing_ok=True)
                    _wal_path(merged).unlink(missing_ok=True)
                _record_synced_state(settings, remote, local)
                return DatabaseSyncResult(
                    "merged",
                    "Merged independent database changes from both computers.",
                )
            if local_changed:
                _atomic_copy(local, remote)
                _record_synced_state(settings, remote, remote)
                return DatabaseSyncResult(
                    "local_to_remote",
                    "Uploaded the newer local database to the remote copy.",
                )
            if remote_changed:
                _atomic_copy(remote, local)
                _record_synced_state(settings, remote, local)
                return DatabaseSyncResult(
                    "remote_to_local",
                    "Downloaded the newer remote database to the local copy.",
                )

            return DatabaseSyncResult("in_sync", "Local and remote databases match.")
