"""Read-only streaming inventory with a local, crash-recoverable task ledger.

The unit of durable progress is one complete file, not a partial hash. The
archive and ledger must be on distinct directory trees. A live, cooperating
source is assumed: metadata checks are not a filesystem snapshot.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import stat
import unicodedata
import uuid
from pathlib import Path

from .formats import FormatError, validate_path


BLOCK = 1024 * 1024
_POSIX_FD = os.name == "posix" and os.open in os.supports_dir_fd and os.scandir in os.supports_fd


class EngineError(ValueError):
    """Actionable precondition or ledger error (not a mismatch verdict)."""


def _absolute(path):
    p = Path(path).expanduser()
    if ".." in p.parts:
        raise EngineError("Parent traversal ('..') is not allowed; supply a direct path")
    return Path(os.path.abspath(p))


def _link(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 0x400)


def _plain_dir(p):
    for step in [*reversed(p.parents), p]:
        s = step.lstat()
        if _link(s) or not stat.S_ISDIR(s.st_mode):
            raise EngineError(f"Not a direct, ordinary directory: {step}")


def _distinct(root, db):
    # realpath also resolves Windows short path names on existing parents.
    a, b = root.resolve(), (db.parent.resolve() / db.name).resolve(strict=False)
    if b == a or a in b.parents:
        raise EngineError("Task database and its sidecars must be outside the source tree")
    # samefile catches additional aliases, e.g. a bind-mounted source as a parent.
    root_stat = root.stat()
    for parent in db.parents:
        if os.path.samestat(root_stat, parent.stat()):
            raise EngineError("Task database parent aliases the source tree")


def _private_file(p, *, optional=False):
    try:
        s = p.lstat()
    except FileNotFoundError:
        if optional:
            return
        raise
    if _link(s) or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise EngineError(f"Refusing linked or non-regular ledger file: {p}")


def _sidecars(db, *, fresh=False):
    for suffix in ("-journal", "-wal", "-shm", ".lock"):
        p = Path(str(db) + suffix)
        _private_file(p, optional=True)
        if fresh and p.exists():
            raise EngineError(f"Ledger sidecar already exists: {p}")


@contextlib.contextmanager
def _runner(db):
    # Separate byte-range lock permits simultaneous read-only status queries.
    # Never unlink the lock file: waiters on an unlinked inode can split a lock.
    p = Path(str(db) + ".lock")
    _private_file(p, optional=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise EngineError("Another worker has this task open") from exc
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise EngineError("Another worker has this task open") from exc
        yield
    finally:
        os.close(fd)


def _sig(s, directory=False):
    values = (s.st_dev, s.st_ino) if directory else (
        s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns,
        # Windows Python versions disagree on ctime between lstat and fstat.
        s.st_ctime_ns if os.name != "nt" else 0
    )
    # Inodes can be unsigned 128-bit numbers on Windows.
    return json.dumps(values, separators=(",", ":"))


def _safe_text(value):
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8")


def _issue(cx, path, code, message):
    cx.execute("INSERT OR IGNORE INTO issues VALUES (?, ?, ?)",
               (_safe_text(path), code, _safe_text(message)))


@contextlib.contextmanager
def _directory(root, parts):
    """POSIX: resolve each component with O_NOFOLLOW relative to an open fd."""
    if _POSIX_FD:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(root, flags)
        try:
            for part in parts:
                nxt = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = nxt
            yield fd, os.fstat(fd)
        finally:
            os.close(fd)
    else:
        p = root.joinpath(*parts)
        _plain_dir(p)
        yield p, p.lstat()
        _plain_dir(p)


def _lstat_at(parent, name):
    if isinstance(parent, int):
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    return (parent / name).lstat()


def _walk(root, trouble):
    """Yield files and directories; ambiguity, links and I/O are never skipped silently."""
    stack = [("", None)]
    directories = {}
    while stack:
        rel, expected = stack.pop()
        try:
            with _directory(root, rel.split("/") if rel else ()) as (parent, ds):
                dsig = _sig(ds, directory=True)
                if expected is not None and dsig != expected:
                    trouble(rel, "directory_changed", "Directory was replaced during inventory")
                    continue
                if ds.st_ino and dsig in directories:
                    trouble(rel, "directory_alias", f"Directory is also reachable as {directories[dsig]!r}")
                    continue
                directories[dsig] = rel
                yield rel, "dir", 0, dsig
                folded = {}
                with os.scandir(parent) as it:
                    for entry in it:
                        name = entry.name
                        path = f"{rel}/{name}" if rel else name
                        try:
                            validate_path(path)
                            key = unicodedata.normalize("NFC", name.casefold())
                            if key in folded and folded[key] != name:
                                trouble(path, "name_collision",
                                        f"Same portable name as {folded[key]!r} in this directory")
                            folded[key] = name
                            s = _lstat_at(parent, name)
                            if _link(s):
                                trouble(path, "link", "Symbolic links and reparse points are not followed")
                            elif stat.S_ISDIR(s.st_mode):
                                stack.append((path, _sig(s, directory=True)))
                            elif stat.S_ISREG(s.st_mode):
                                yield path, "file", s.st_size, _sig(s)
                            else:
                                trouble(path, "special", "Not an ordinary file or directory")
                        except FormatError as exc:
                            trouble(path, "nonportable_name", str(exc))
                        except OSError as exc:
                            trouble(path, "stat_error", str(exc))
        except (OSError, EngineError) as exc:
            trouble(rel, "directory_error", str(exc))


def _digest(root, path, signature):
    # No content is retained, no payload is opened for writing, no symlink is intentional.
    parts = path.split("/")
    with _directory(root, parts[:-1]) as (parent, _):
        def check(s):
            if _link(s) or not stat.S_ISREG(s.st_mode) or _sig(s) != signature:
                raise EngineError("File identity, size or timestamps changed since inventory")

        check(_lstat_at(parent, parts[-1]))
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
        if isinstance(parent, int):
            fd = os.open(parts[-1], flags, dir_fd=parent)
        else:
            fd = os.open(parent / parts[-1], flags)
        with os.fdopen(fd, "rb", buffering=0) as f:
            before = os.fstat(fd)
            check(before)
            h = hashlib.sha256()
            length = 0
            while chunk := f.read(BLOCK):
                h.update(chunk)
                length += len(chunk)
            after = os.fstat(fd)
            check(after)
            if before.st_ctime_ns != after.st_ctime_ns:
                raise EngineError("Open file changed during hashing")
            if length != before.st_size:
                raise EngineError("Read length differs from inventoried size")
        check(_lstat_at(parent, parts[-1]))
        return h.hexdigest()


_DDL = """
CREATE TABLE task (id TEXT NOT NULL, root TEXT NOT NULL, state TEXT NOT NULL);
CREATE TABLE nodes (
    path TEXT PRIMARY KEY, kind TEXT NOT NULL, size INTEGER NOT NULL,
    sig TEXT NOT NULL, sha256 TEXT
) WITHOUT ROWID;
CREATE INDEX pending ON nodes(path) WHERE kind='file' AND sha256 IS NULL;
CREATE TABLE issues (path TEXT, code TEXT, message TEXT,
                     PRIMARY KEY(path, code, message)) WITHOUT ROWID;
PRAGMA user_version=1;
PRAGMA application_id=1095255874;
"""


@contextlib.contextmanager
def _connect(db, mode="ro", *, immutable=False):
    uri = db.as_uri() + "?mode=" + mode + ("&immutable=1" if immutable else "")
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as cx:
            cx.row_factory = sqlite3.Row
            cx.execute("PRAGMA trusted_schema=OFF")
            # Private scratch structures should not appear among the payload.
            cx.execute("PRAGMA temp_store=MEMORY")
            yield cx
    except sqlite3.Error as exc:
        raise EngineError(f"Task ledger error: {exc}") from exc


def _header(cx):
    if (cx.execute("PRAGMA application_id").fetchone()[0] != 1095255874
            or cx.execute("PRAGMA user_version").fetchone()[0] != 1):
        raise EngineError("Not a supported Archive Handoff Workbench task ledger")
    row = cx.execute("SELECT id, root, state FROM task").fetchone()
    if not row:
        raise EngineError("Unfinished task initialization; use a new ledger path")
    return row


def _existing(db):
    db = _absolute(db)
    try:
        _plain_dir(db.parent)
        _private_file(db)
        _sidecars(db)
    except OSError as exc:
        raise EngineError(f"Cannot open ledger: {exc}") from exc
    return db


def _status(cx):
    row = _header(cx)
    a = cx.execute(
        "SELECT count(*), count(sha256), coalesce(sum(size),0),"
        " coalesce(sum(CASE WHEN sha256 IS NOT NULL THEN size ELSE 0 END),0)"
        " FROM nodes WHERE kind='file'").fetchone()
    return dict(task_id=row["id"], root=row["root"], state=row["state"],
                total=a[0], completed=a[1], bytes_total=a[2], bytes_done=a[3],
                issues=cx.execute("SELECT count(*) FROM issues").fetchone()[0])


def start_task(root, db):
    """Inventory the tree and create a NEW SQLite file. Never overwrites a ledger."""
    root, db = _absolute(root), _absolute(db)
    try:
        _plain_dir(root)
        _plain_dir(db.parent)
        _distinct(root, db)
        _sidecars(db, fresh=True)
        fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with _runner(db), _connect(db, "rw") as cx:
            cx.execute("PRAGMA journal_mode=DELETE")
            cx.execute("PRAGMA synchronous=FULL")
            cx.executescript(_DDL)
            with cx:
                cx.execute("INSERT INTO task VALUES (?,?,?)", (str(uuid.uuid4()), str(root), "ready"))
                for path, kind, size, sig in _walk(root, lambda *a: _issue(cx, *a)):
                    cx.execute("INSERT INTO nodes VALUES (?,?,?,?,NULL)", (path, kind, size, sig))
                if cx.execute("SELECT 1 FROM issues LIMIT 1").fetchone():
                    cx.execute("UPDATE task SET state='blocked'")
            return _status(cx)
    except OSError as exc:
        raise EngineError(f"Cannot create task: {exc}") from exc


def _finish(cx, root):
    # Re-walk the WHOLE tree, not just the final batch. Catch added/removed
    # files and modified previously-checkpointed files before certifying it.
    cx.execute("CREATE TEMP TABLE seen(path TEXT PRIMARY KEY) WITHOUT ROWID")
    with cx:
        for path, kind, _, sig in _walk(root, lambda *a: _issue(cx, *a)):
            cx.execute("INSERT INTO seen VALUES (?)", (path,))
            old = cx.execute("SELECT kind,sig FROM nodes WHERE path=?", (path,)).fetchone()
            if old is None:
                _issue(cx, path, "added", "Entry appeared after inventory")
            elif tuple(old) != (kind, sig):
                _issue(cx, path, "changed", "Entry identity or file metadata no longer matches inventory")
        for row in cx.execute("SELECT path FROM nodes EXCEPT SELECT path FROM seen"):
            _issue(cx, row[0], "missing", "Inventoried entry no longer exists at that path")
        blocked = cx.execute("SELECT 1 FROM issues LIMIT 1").fetchone() is not None
        cx.execute("UPDATE task SET state=?", ("blocked" if blocked else "complete",))


def run_task(db, *, max_files=None, should_pause=None):
    """Hash pending files. A callback returning true pauses between files.

    A completed or blocked ledger is immutable through this API; use a fresh
    ledger to observe a repaired source. A worker can resume a stale 'running'
    state after process loss (the OS then releases its runner lock).
    """
    if max_files is not None and (type(max_files) is not int or max_files < 0):
        raise EngineError("max_files must be a nonnegative integer")
    db = _existing(db)
    # Read fixed metadata before doing anything writable, even if a user moved
    # the database inside its own root. Immutable mode never performs recovery.
    with _connect(db, immutable=True) as read:
        header = _header(read)
        root = _absolute(header["root"])
    try:
        _plain_dir(root)
        _distinct(root, db)
        with _runner(db), _connect(db, "rw") as cx:
            header = _header(cx)
            if header["state"] in ("blocked", "complete"):
                return _status(cx)
            cx.execute("PRAGMA synchronous=FULL")
            with cx:
                cx.execute("UPDATE task SET state='running'")
            count = 0
            try:
                while True:
                    row = cx.execute(
                        "SELECT path,sig FROM nodes WHERE kind='file' AND sha256 IS NULL"
                        " ORDER BY path LIMIT 1").fetchone()
                    if row is None:
                        _finish(cx, root)
                        break
                    if (max_files is not None and count >= max_files) or (should_pause and should_pause()):
                        with cx:
                            cx.execute("UPDATE task SET state='paused'")
                        break
                    try:
                        validate_path(row["path"])
                        digest = _digest(root, row["path"], row["sig"])
                    except (OSError, EngineError, FormatError) as exc:
                        with cx:
                            _issue(cx, row["path"], "read_failed", str(exc))
                            cx.execute("UPDATE task SET state='blocked'")
                        break
                    # This commit is the checkpoint. The current file is
                    # re-read from byte zero if a process dies before commit.
                    with cx:
                        cx.execute("UPDATE nodes SET sha256=? WHERE path=?", (digest, row["path"]))
                    count += 1
            except KeyboardInterrupt:
                with cx:
                    cx.execute("UPDATE task SET state='paused'")
                raise
            return _status(cx)
    except OSError as exc:
        raise EngineError(f"Cannot resume task: {exc}") from exc


def task_status(db):
    with _connect(_existing(db)) as cx:
        return _status(cx)


def task_issues(db):
    with _connect(_existing(db)) as cx:
        _header(cx)
        return [dict(r) for r in cx.execute("SELECT path,code,message FROM issues ORDER BY path,code,message")]


def task_entries(db):
    with _connect(_existing(db)) as cx:
        if _header(cx)["state"] != "complete":
            raise EngineError("Only a complete, issue-free task can export entries")
        return [dict(r) for r in cx.execute(
            "SELECT path,size,sha256 FROM nodes WHERE kind='file' ORDER BY path")]
