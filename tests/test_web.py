"""Exercise the actual local HTTP service and durable handoff desk."""
import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from archive_handoff import engine, formats, web


class WebDeskTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.base = Path(self.t.name).resolve()
        self.sender, self.receiver, self.store = [self.base / p for p in ("sender", "receiver", "store")]
        self.sender.mkdir()
        self.receiver.mkdir()
        for k, v in {"a.txt": "same", "b.txt": "miss", "c.txt": "before"}.items():
            (self.sender / k).write_text(v, encoding="utf-8")
        for k, v in {"a.txt": "same", "c.txt": "after", "d.txt": "extra"}.items():
            (self.receiver / k).write_text(v, encoding="utf-8")
        self.desk = web.Desk(self.sender, self.receiver, self.store)
        self.addCleanup(self.desk.close)

    def scan(self, d, side, policy="exact"):
        d.action(side, policy)
        d.worker.join(10)
        self.assertFalse(d.worker.is_alive())
        snapshot = d.snapshot()
        self.assertFalse(snapshot["error"])
        return snapshot

    def test_actual_drift_recovery_receipts_and_immutable_evidence(self):
        with self.assertRaises(ValueError):
            self.desk.action("receiver")
        sender = self.scan(self.desk, "sender")["sender"]
        self.assertEqual(sender["total"], 3)
        self.assertEqual(sender["digest"], formats.read_manifest(
            self.desk.download(sender["id"], "manifest"))["digest"])
        old = self.scan(self.desk, "receiver")
        self.assertEqual(old["receipt"]["counts"], {"changed": 1, "matched": 1, "extra": 1, "missing": 1})
        self.assertEqual(old["receipt"]["verdict"], "rejected")
        receipt = self.desk.download(old["receiver"]["id"], "receipt")
        fingerprint = hashlib.sha256(receipt.read_bytes()).hexdigest()

        # Simulate an operator providing an independently restored receiver.
        recovered = self.base / "restored"
        recovered.mkdir()
        for f in self.sender.iterdir():
            (recovered / f.name).write_bytes(f.read_bytes())
        desk2 = web.Desk(self.sender, recovered, self.store)
        self.addCleanup(desk2.close)
        good = self.scan(desk2, "receiver")
        self.assertEqual(good["receipt"]["verdict"], "accepted")
        self.assertEqual(good["sender"]["id"], sender["id"])
        self.assertEqual([i["verdict"] for i in good["history"]], ["accepted", "rejected"])
        self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), fingerprint)
        self.assertEqual(len(list(self.receiver.iterdir())), 3)

    def test_pause_and_restart_reuse_task(self):
        started, go = threading.Event(), threading.Event()
        original = engine.run_task

        def wait_then_run(*args, **kw):
            started.set()
            if not go.wait(5):
                raise AssertionError("No pause request received")
            return original(*args, **kw)

        with patch.object(engine, "run_task", wait_then_run):
            self.desk.action("sender")
            self.assertTrue(started.wait(4))
            self.desk.action("pause")
            go.set()
            self.desk.worker.join(10)
        before = self.desk.snapshot()["sender"]
        self.assertEqual(before["state"], "paused")
        desk2 = web.Desk(self.sender, self.receiver, self.store)
        self.addCleanup(desk2.close)
        after = self.scan(desk2, "sender")["sender"]
        self.assertEqual((after["state"], after["id"]), ("complete", before["id"]))

    def test_refuse_nested_roots_before_state_creation(self):
        with self.assertRaises(ValueError):
            web.Desk(self.sender, self.receiver, self.sender / "bad-state")
        self.assertFalse((self.sender / "bad-state").exists())
        with self.assertRaises(ValueError):
            web.Desk(self.sender, self.sender, self.store)
        with self.assertRaises(ValueError):
            web.serve(self.sender, self.receiver, self.store, host="0.0.0.0")

    def test_workspace_writer_exclusion(self):
        with web._workspace_lock(self.desk.folder):
            with self.assertRaises(ValueError):
                with web._workspace_lock(self.desk.folder):
                    pass

    def test_incomplete_database_can_be_preserved_and_retried(self):
        # Model an abrupt process stop between exclusive creation and SQLite schema setup.
        rid = self.desk._make_run("sender", None, "exact")
        db = self.desk.folder / rid / "scan.sqlite"
        db.write_bytes(b"")
        self.assertEqual(self.desk.snapshot()["sender"]["state"], "unavailable")
        state = self.scan(self.desk, "sender")
        self.assertNotEqual(state["sender"]["id"], rid)
        self.assertEqual(db.read_bytes(), b"")

    def test_killed_evidence_export_resumes_without_using_partial_json(self):
        # Disk model of a killed writer before rename: committed DB, partial staging file.
        rid = self.desk._make_run("sender", None, "exact")
        d = self.desk.folder / rid
        db = d / "scan.sqlite"
        engine.start_task(self.sender, db)
        engine.run_task(db)
        fragment = d / "staging-incomplete"
        fragment.write_bytes(b"{")
        desk2 = web.Desk(self.sender, self.receiver, self.store)
        self.addCleanup(desk2.close)
        self.assertFalse(desk2.snapshot()["sender"]["manifest"])
        after = self.scan(desk2, "sender")["sender"]
        self.assertEqual(after["id"], rid)
        self.assertTrue(after["manifest"])
        self.assertEqual(fragment.read_bytes(), b"{")
        self.assertEqual(len(formats.read_manifest(desk2.download(rid, "manifest"))["entries"]), 3)

    def test_refuse_hardlinked_lock_without_modifying_payload(self):
        payload = self.sender / "empty-record.txt"
        payload.touch()
        try:
            os.link(payload, self.desk.folder / ".writer.lock")
        except OSError as exc:
            self.skipTest("Hard links unavailable: " + str(exc))
        with self.assertRaises(ValueError):
            with web._workspace_lock(self.desk.folder):
                pass
        self.assertEqual(payload.read_bytes(), b"")

    def test_http_boundaries_and_real_download(self):
        srv = web.create_server(self.desk)
        server_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(server_thread.join, 4)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        origin = "http://127.0.0.1:" + str(srv.server_port)
        def hit(method, route, data=None, headers=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                c.request(method, route, data, headers or {})
                r = c.getresponse()
                return r.status, dict(r.getheaders()), r.read()
            finally:
                c.close()
        status, headers, html = hit("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        token = re.search(br'name="desk-token" content="([0-9a-f]+)"', html).group(1).decode()
        for resource in ("desk.js", "desk.css", "mark.svg"):
            self.assertEqual(hit("GET", "/" + resource)[0], 200)
        for bad in ({"Host": "untrusted.invalid"}, {"Origin": "https://untrusted.invalid"},
                    {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(hit("GET", "/api/state", headers=bad)[0], 403)
        h = {"Origin": origin, "X-Desk-Token": token, "Content-Type": "application/json"}
        for bad in ({}, {**h, "X-Desk-Token": ""}, {**h, "Origin": "http://127.0.0.1:2"}):
            self.assertEqual(hit("POST", "/api/action", '{"action":"sender"}', bad)[0], 403)
        self.assertEqual(hit("POST", "/api/action", '{"action":"sender","path":"outside"}', h)[0], 409)
        self.assertEqual(hit("POST", "/api/action", '{"action":"sender"}', h)[0], 202)
        self.desk.worker.join(10)
        snap = json.loads(hit("GET", "/api/state")[2])
        rid = snap["sender"]["id"]
        code, headers, data = hit("GET", "/download/" + rid + "/manifest")
        self.assertEqual(code, 200)
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(formats.load_manifest(data)["digest"], snap["sender"]["digest"])
        self.assertNotIn(str(self.base).encode(), data)
        self.assertEqual(hit("GET", "/download/" + rid + "/scan.sqlite")[0], 404)
        self.assertEqual(hit("GET", "/../web.py")[0], 404)


if __name__ == "__main__":
    unittest.main()

