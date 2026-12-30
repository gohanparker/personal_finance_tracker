from __future__ import annotations

import errno
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import duckdb

DEFAULT_DATABASE_LOCK_TIMEOUT = 15.0
_POLL_INTERVAL_SECONDS = 0.025
_CONNECT_RETRY_INTERVAL_SECONDS = 0.05


class DatabaseBusyError(RuntimeError):
    """Raised when the local DuckDB file stays locked for too long."""


def database_lock_path(database_path: Path | str) -> Path:
    path = Path(database_path)
    return path.with_name(f".{path.name}.lock")


def is_duckdb_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, duckdb.Error):
        return False
    message = str(exc).lower()
    return (
        "could not set lock on file" in message
        or "conflicting lock" in message
        or "database is locked" in message
    )


def _busy_wait_error(exc: OSError) -> bool:
    return isinstance(exc, BlockingIOError) or exc.errno in {
        errno.EACCES,
        errno.EAGAIN,
        errno.EDEADLK,
        errno.EWOULDBLOCK,
    }


if os.name == "nt":
    import msvcrt

    def _try_lock(fd: int, *, shared: bool) -> None:
        del shared  # Windows locks are exclusive, which also serialises readers.
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int, *, shared: bool) -> None:
        operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, operation | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _acquire_lock(lock_path: Path, *, shared: bool, timeout: float) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while True:
            try:
                _try_lock(fd, shared=shared)
                return fd
            except OSError as exc:
                if not _busy_wait_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DatabaseBusyError(
                        "The finance database is busy in another process."
                    ) from None
                time.sleep(min(_POLL_INTERVAL_SECONDS, remaining))
    except BaseException:
        os.close(fd)
        raise


def _release_lock(fd: int) -> None:
    try:
        try:
            _unlock(fd)
        except OSError:
            pass
    finally:
        os.close(fd)


def _connect_with_retry(
    database_path: Path, *, read_only: bool, deadline: float
) -> duckdb.DuckDBPyConnection:
    last_error: BaseException | None = None
    while True:
        try:
            return duckdb.connect(str(database_path), read_only=read_only)
        except duckdb.Error as exc:
            if not is_duckdb_lock_error(exc):
                raise
            last_error = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DatabaseBusyError(
                    "The finance database is busy in another process."
                ) from last_error
            time.sleep(min(_CONNECT_RETRY_INTERVAL_SECONDS, remaining))


@contextmanager
def exclusive_file_lock(
    lock_path: Path | str,
    *,
    timeout: float = DEFAULT_DATABASE_LOCK_TIMEOUT,
) -> Iterator[None]:
    """Coordinate a non-database section across local tracker processes."""
    lock_fd = _acquire_lock(Path(lock_path), shared=False, timeout=timeout)
    try:
        yield
    finally:
        _release_lock(lock_fd)


@contextmanager
def open_database(
    database_path: Path | str,
    *,
    read_only: bool = False,
    timeout: float = DEFAULT_DATABASE_LOCK_TIMEOUT,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open DuckDB while coordinating with other local tracker processes.

    Writers take an exclusive cross-process lock; readers share one. This keeps
    the dashboard and phone API from colliding with the watcher's short
    read-write connections. DuckDB's own lock is also retried so a writer from
    an older process (which does not use the advisory lock) still clears.
    """
    path = Path(database_path)
    deadline = time.monotonic() + max(0.0, timeout)
    lock_fd = _acquire_lock(
        database_lock_path(path), shared=read_only, timeout=timeout
    )
    connection: duckdb.DuckDBPyConnection | None = None
    try:
        connection = _connect_with_retry(path, read_only=read_only, deadline=deadline)
        try:
            yield connection
        finally:
            connection.close()
    finally:
        _release_lock(lock_fd)
