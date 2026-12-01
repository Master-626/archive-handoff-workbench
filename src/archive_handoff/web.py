"""Offline, loopback-only handoff desk. Payload directories are never written to."""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import threading
import time
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timezone

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import engine, formats


_ASSETS = Path(__file__).with_name("assets")
_FILES = {"manifest": "manifest.json", "receipt": "receipt.json"}
_RUN_ID = re.compile(r"^[0-9]{20}-[a-f0-9]{12}$")


def _guard(path):
    """Reject symlinks and Windows reparse points along an existing path."""
    path = Path(os.path.abspath(path))
    for part in [*reversed(path.parents), path]:
        try:
            st = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
            raise ValueError("Linked or redirected paths are not supported: " + str(part))
    # Collapse volume aliases/8.3 short names only after rejecting redirected components.
    return path.resolve(strict=False)


def _overlaps(a, b):
    return a == b or a in b.parents or b in a.parents


def _iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _save_new(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=True, separators=(",", ":"))


class Desk:
    """Small, append-only evidence notebook over the durable scanner."""

    def __init__(self, source, receiver, workspace):
        self.source, self.receiver, workspace = map(_guard, (source, receiver, workspace))
        if not self.source.is_dir() or not self.receiver.is_dir():
            raise ValueError("Sender and receiver must be existing directories.")
        if any(_overlaps(a, b) for a, b in ((self.source, self.receiver),
                                            (workspace, self.source), (workspace, self.receiver))):
            raise ValueError("Use three separate directories, none nested inside another.")
        self.folder = _guard(workspace / "handoff-desk-v1")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._pause = threading.Event()
        self.worker = None
        self.active = None
        self.error = ""
        self.runs = {}
        self.cache = {}
        for path in sorted(self.folder.iterdir()):
            if not _RUN_ID.fullmatch(path.name):
                continue
            _guard(path)
            meta = _guard(path / "run.json")
            if not meta.exists():
                continue
            obj = json.loads(meta.read_text(encoding="utf-8"))
            if obj["source"] == str(self.source):
                for name in ("scan.sqlite", "scan.sqlite-wal", "scan.sqlite-shm", "scan.sqlite-journal",
                             "manifest.json", "receipt.json"):
                    _guard(path / name)
                self.runs[path.name] = obj

    def _latest_sender(self):
        return next((i for i in sorted(self.runs, reverse=True)
                     if self.runs[i]["kind"] == "sender"), None)

    def _latest_receiver(self, sender):
        return next((i for i in sorted(self.runs, reverse=True)
                     if self.runs[i]["kind"] == "receiver" and self.runs[i]["sender"] == sender
                     and self.runs[i]["root"] == str(self.receiver)), None)

    def _status(self, run):
        if not run:
            return {"state": "idle", "completed": 0, "total": 0, "bytes_done": 0, "issues": 0}
        base = self.folder / run
        if (base / "manifest.json").exists() and (self.runs[run]["kind"] == "sender"
                                                   or (base / "receipt.json").exists()):
            doc = self._document(run, "manifest")
            size = doc["total_bytes"]
            return {"state": "complete", "completed": doc["total"], "total": doc["total"],
                    "bytes_done": size, "bytes_total": size, "issues": 0}
        if not (base / "scan.sqlite").exists():
            return {"state": "preparing", "total": 0, "completed": 0, "bytes_done": 0, "issues": 0}
        try:
            info = engine.task_status(base / "scan.sqlite")
        except (OSError, ValueError, RuntimeError) as exc:
            if self.active == run:
                return {"state": "preparing", "total": 0, "completed": 0, "bytes_done": 0, "issues": 0}
            return {"state": "unavailable", "total": 0, "completed": 0, "bytes_done": 0, "issues": 1,
                    "issue_list": [{"path": "scan.sqlite", "code": "unavailable", "message": str(exc)}]}
        keep = {k: info.get(k) for k in ("state", "total", "completed", "bytes_total", "bytes_done", "issues")}
        if info["state"] == "blocked":
            issues = engine.task_issues(base / "scan.sqlite")
            keep["issue_list"] = [{"path": r["path"], "code": r["code"], "message": r["message"]}
                                  for r in issues[:20]]
        return keep

    def _document(self, run, kind):
        key = (run, kind)
        if key not in self.cache:
            path = _guard(self.folder / run / _FILES[kind])
            if kind == "manifest":
                doc = formats.read_manifest(path)
                self.cache[key] = {"digest": doc["digest"], "total": len(doc["entries"]),
                                   "total_bytes": sum(e["size"] for e in doc["entries"])}
            else:
                doc = formats.read_receipt(path)
                self.cache[key] = {k: doc[k] for k in ("digest", "verdict", "policy", "counts",
                                                       "sender_digest", "receiver_digest")}
                self.cache[key]["differences"] = doc["differences"][:120]
        return self.cache[key]

    def _published(self, run, kind):
        return bool(run and (self.folder / run / _FILES[kind]).is_file())

    def snapshot(self):
        with self._lock:
            sender = self._latest_sender()
            receiver = self._latest_receiver(sender)
            def side(run, root):
                out = {**self._status(run), "name": root.name or str(root.anchor), "id": run,
                       "manifest": self._published(run, "manifest"), "digest": None,
                       "policy": self.runs[run]["policy"] if run else None}
                if out["manifest"]:
                    out["digest"] = self._document(run, "manifest")["digest"]
                return out
            history = []
            for rid in sorted(self.runs, reverse=True):
                meta = self.runs[rid]
                if meta["kind"] != "receiver" or not self._published(rid, "receipt"):
                    continue
                receipt = self._document(rid, "receipt")
                history.append({"id": rid, "at": meta["created"], "name": Path(meta["root"]).name,
                                "verdict": receipt["verdict"], "counts": receipt["counts"],
                                "sender_id": meta["sender"]})
                if len(history) == 24:
                    break
            report = self._document(receiver, "receipt") if self._published(receiver, "receipt") else None
            return {"sender": side(sender, self.source), "receiver": side(receiver, self.receiver),
                    "active": self.active, "pause_requested": bool(self.active and self._pause.is_set()),
                    "error": self.error, "receipt": report, "history": history}

    def _make_run(self, kind, sender, policy):
        rid = f"{time.time_ns():020d}-{secrets.token_hex(6)}"
        directory = _guard(self.folder / rid)
        directory.mkdir()
        meta = {"kind": kind, "source": str(self.source), "root": str(
            self.source if kind == "sender" else self.receiver), "created": _iso(),
                "sender": sender, "policy": policy}
        _save_new(directory / "run.json", meta)
        self.runs[rid] = meta
        return rid

    def action(self, action, policy="exact"):
        if policy not in ("exact", "allow-extra"):
            raise ValueError("Unknown comparison policy.")
        with self._lock:
            if action == "pause":
                if not self.active:
                    raise ValueError("No scan is running.")
                self._pause.set()
                return
            if action not in ("sender", "receiver"):
                raise ValueError("Unknown action.")
            if self.active:
                raise ValueError("A scan is already running.")
            sender = self._latest_sender()
            if action == "receiver" and not self._published(sender, "manifest"):
                raise ValueError("Index the sender before verifying the receiver.")
            rid = sender if action == "sender" else self._latest_receiver(sender)
            done = self._published(rid, "manifest" if action == "sender" else "receipt")
            # A blocked scan is historical evidence. A fresh attempt never alters it.
            if not rid or done or self._status(rid)["state"] in ("blocked", "unavailable"):
                rid = self._make_run(action, sender, policy)
            elif action == "receiver" and self.runs[rid]["policy"] != policy:
                raise ValueError("Resume this receiver scan using its original comparison policy: "
                                 + self.runs[rid]["policy"])
            self.active = rid
            self.error = ""
            self._pause.clear()
            self.worker = threading.Thread(target=self._work, args=(rid,), daemon=True)
            self.worker.start()

    def _work(self, rid):
        try:
            base = self.folder / rid
            meta = self.runs[rid]
            db = _guard(base / "scan.sqlite")
            if not db.exists():
                engine.start_task(meta["root"], db)
            state = engine.run_task(db, should_pause=self._pause.is_set)
            if state["state"] == "complete":
                if not self._published(rid, "manifest"):
                    doc = formats.build_manifest(engine.task_entries(db))
                    self._publish(base, "manifest", doc)
                if meta["kind"] == "receiver" and not self._published(rid, "receipt"):
                    sender = formats.read_manifest(self.folder / meta["sender"] / "manifest.json")
                    doc = formats.read_manifest(base / "manifest.json")
                    report = formats.compare_manifests(sender, doc, policy=meta["policy"])
                    self._publish(base, "receipt", report)
        except Exception as exc:
            with self._lock:
                self.error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                self.active = None

    @staticmethod
    def _publish(base, kind, doc):
        # A killed writer leaves only a staging file; incomplete JSON is never offered.
        path = base / _FILES[kind]
        staging = base / ("staging-" + secrets.token_hex(12))
        writer = formats.write_manifest if kind == "manifest" else formats.write_receipt
        writer(staging, doc)
        if path.exists():
            raise ValueError("An evidence document already exists.")
        # One writer per private desk; both names live on the same filesystem.
        staging.rename(path)

    def download(self, run, kind):
        with self._lock:
            if kind not in _FILES or run not in self.runs or not self._published(run, kind):
                raise FileNotFoundError
            return _guard(self.folder / run / _FILES[kind])

    def close(self):
        self._pause.set()
        if self.worker:
            self.worker.join()


class _Handler(BaseHTTPRequestHandler):
    server_version = "HandoffDesk"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _reply(self, status, data=b"", mime="text/plain; charset=utf-8", name=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; "
                         "script-src 'self'; img-src 'self'; connect-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if name:
            self.send_header("Content-Disposition", 'attachment; filename="' + name + '"')
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, obj):
        self._reply(status, json.dumps(obj, ensure_ascii=True).encode("ascii"), "application/json")

    def _trusted(self, mutate=False):
        host = f"127.0.0.1:{self.server.server_port}"
        origins = self.headers.get_all("Origin") or []
        if self.headers.get_all("Host") != [host] or self.client_address[0] != "127.0.0.1":
            return False
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        if origins and origins != ["http://" + host]:
            return False
        if mutate:
            return (origins == ["http://" + host]
                    and secrets.compare_digest(self.headers.get("X-Desk-Token", ""),
                                               self.server.token))
        return True

    def do_GET(self):
        if not self._trusted():
            return self._reply(403, b"Loopback origin required.")
        route = urlsplit(self.path).path
        if route == "/":
            page = (_ASSETS / "desk.html").read_bytes().replace(b"{{TOKEN}}", self.server.token.encode())
            return self._reply(200, page, "text/html; charset=utf-8")
        if route in ("/desk.css", "/desk.js", "/mark.svg"):
            mime = {"/desk.css": "text/css", "/desk.js": "text/javascript", "/mark.svg": "image/svg+xml"}
            return self._reply(200, (_ASSETS / route[1:]).read_bytes(), mime[route])
        if route == "/api/state":
            try:
                return self._json(200, self.server.desk.snapshot())
            except (OSError, ValueError, RuntimeError) as exc:
                return self._json(409, {"error": str(exc)})
        parts = route.split("/")
        if len(parts) == 4 and parts[1] == "download" and _RUN_ID.fullmatch(parts[2]):
            try:
                path = self.server.desk.download(parts[2], parts[3])
                # Do not buffer a potentially large manifest in the HTTP process.
                with path.open("rb") as stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
                    self.send_header("Content-Disposition", f'attachment; filename="{parts[2]}.{path.name}"')
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                    self.end_headers()
                    while block := stream.read(128 * 1024):
                        self.wfile.write(block)
                return
            except FileNotFoundError:
                pass
        self._reply(404, b"Not found.")

    def do_POST(self):
        if not self._trusted(mutate=True):
            return self._reply(403, b"Same-origin action token required.")
        if self.path != "/api/action":
            return self._reply(404, b"Not found.")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 256 or self.headers.get_content_type() != "application/json":
                return self._reply(400, b"Expected a small JSON action.")
            data = json.loads(self.rfile.read(n))
            if not isinstance(data, dict) or set(data) - {"action", "policy"}:
                raise ValueError("Only action and policy are accepted.")
            self.server.desk.action(data.get("action"), data.get("policy", "exact"))
            self._json(202, {"started": True})
        except (ValueError, TypeError, OSError) as exc:
            self._json(409, {"error": str(exc)})


@contextmanager
def _workspace_lock(folder):
    """One notebook writer; OS releases the advisory lock after an abrupt exit."""
    path = _guard(folder / ".writer.lock")
    with path.open("a+b") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("Workspace lock must be a private regular file.")
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("This workspace already has an open handoff desk.") from exc
        yield


def create_server(desk, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.desk = desk
    server.token = secrets.token_hex(24)
    return server


def serve(source, receiver, workspace, *, host="127.0.0.1", port=8765, open_browser=False):
    """Run until interrupted. Only the literal IPv4 loopback address is accepted."""
    if host != "127.0.0.1":
        raise ValueError("The desk only binds to 127.0.0.1.")
    desk = Desk(source, receiver, workspace)
    with _workspace_lock(desk.folder), create_server(desk, port) as server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print("Handoff desk: " + address, flush=True)
        if open_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            desk.close()


