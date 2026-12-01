"""Integration tests against real temporary trees, SQLite files and worker processes."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from archive_handoff import engine as e


class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "records"
        self.root.mkdir()
        self.db = self.base / "sender.sqlite"

    def put(self, path="record.txt", data=b"original evidence"):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def start(self):
        return e.start_task(self.root, self.db)

    def assertBlocked(self, code):
        self.assertEqual(e.task_status(self.db)["state"], "blocked")
        self.assertIn(code, [i["code"] for i in e.task_issues(self.db)])
        with self.assertRaises(e.EngineError):
            e.task_entries(self.db)

    def test_known_answer_and_no_payload_writes(self):
        p = self.put("series/印刷.txt", b"abc")
        self.put("empty", b"")
        (self.root / "empty-directory").mkdir()
        names = sorted(self.root.rglob("*"))
        stamp = p.stat().st_mtime_ns
        self.assertEqual(self.start()["state"], "ready")
        self.assertEqual(e.run_task(self.db)["bytes_done"], 3)
        self.assertEqual(e.task_status(self.db)["completed"], 2)
        self.assertEqual(e.task_issues(self.db), [])
        self.assertEqual(e.task_entries(self.db), [
            {"path": "empty", "size": 0, "sha256": hashlib.sha256(b"").hexdigest()},
            {"path": "series/印刷.txt", "size": 3,
             "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}])
        self.assertEqual(sorted(self.root.rglob("*")), names)
        self.assertEqual(p.read_bytes(), b"abc")
        self.assertEqual(p.stat().st_mtime_ns, stamp)

    def test_empty_root_is_valid(self):
        self.start()
        self.assertEqual(e.run_task(self.db)["state"], "complete")
        self.assertEqual(e.task_entries(self.db), [])

    def test_complete_is_historical_not_live(self):
        p = self.put()
        self.start()
        e.run_task(self.db)
        before = e.task_entries(self.db)
        p.write_bytes(b"new state on disk")
        self.assertEqual(e.run_task(self.db)["state"], "complete")
        self.assertEqual(e.task_entries(self.db), before)

    def test_budget_pause_and_resume_not_rehashing(self):
        for name in ("b", "c", "a"):
            self.put(name)
        self.start()
        paused = e.run_task(self.db, max_files=0)
        self.assertEqual((paused["state"], paused["completed"]), ("paused", 0))
        with self.assertRaises(e.EngineError):
            e.task_entries(self.db)
        self.assertEqual(e.run_task(self.db, max_files=1)["completed"], 1)
        with mock.patch.object(e, "_digest", wraps=e._digest) as reader:
            self.assertEqual(e.run_task(self.db)["state"], "complete")
        self.assertEqual([c.args[1] for c in reader.call_args_list], ["b", "c"])

    def test_abrupt_worker_exit_leaves_file_checkpoint(self):
        self.put("a")
        self.put("b")
        self.start()
        script = """
import os, sys
from archive_handoff import engine as e
original = e._digest
def crash(root, path, signature):
    if path == 'b':
        os._exit(72)
    return original(root, path, signature)
e._digest = crash
e.run_task(sys.argv[1])
"""
        env = dict(os.environ, PYTHONPATH=str(Path(e.__file__).resolve().parents[1]))
        result = subprocess.run([sys.executable, "-c", script, str(self.db)], env=env,
                                capture_output=True, check=False, timeout=30)
        self.assertEqual(result.returncode, 72, result.stderr)
        status = e.task_status(self.db)
        self.assertEqual((status["state"], status["completed"]), ("running", 1))
        self.assertEqual(e.run_task(self.db)["state"], "complete")

    def test_pause_callback_and_live_status_reader(self):
        self.put("a")
        self.put("b")
        self.start()
        def pause():
            return e.task_status(self.db)["completed"] >= 1
        self.assertEqual(e.run_task(self.db, should_pause=pause)["state"], "paused")
        self.assertEqual(e.task_status(self.db)["completed"], 1)

    def test_reject_concurrent_worker(self):
        self.put()
        self.start()
        with e._runner(self.db):
            with self.assertRaisesRegex(e.EngineError, "Another worker"):
                e.run_task(self.db)
        self.assertEqual(e.run_task(self.db)["state"], "complete")

    def test_file_modified_after_checkpoint(self):
        a = self.put("a")
        self.put("b")
        self.start()
        e.run_task(self.db, max_files=1)
        a.write_bytes(b"changed earlier checkpoint")
        e.run_task(self.db)
        self.assertBlocked("changed")

    def test_replaced_equal_size_changed_timestamp(self):
        a = self.put("a", b"123")
        self.start()
        a.write_bytes(b"456")
        s = a.stat()
        os.utime(a, ns=(s.st_atime_ns, s.st_mtime_ns + 3_000_000_000))
        e.run_task(self.db)
        self.assertBlocked("read_failed")

    def test_added_during_pause(self):
        self.put()
        self.start()
        self.put("unlisted")
        e.run_task(self.db)
        self.assertBlocked("added")

    def test_missing_after_checkpoint(self):
        a = self.put("a")
        self.put("b")
        self.start()
        e.run_task(self.db, max_files=1)
        a.unlink()
        e.run_task(self.db)
        self.assertBlocked("missing")

    def test_mutation_while_streaming(self):
        p = self.put(data=b"x" * (e.BLOCK + 17))
        self.start()
        original = hashlib.sha256
        changes = []
        class ChangingHash:
            def __init__(self):
                self.inner = original()
            def update(self, chunk):
                self.inner.update(chunk)
                self_test.assertLessEqual(len(chunk), e.BLOCK)
                if not changes:
                    with p.open("ab") as out:
                        out.write(b"change during read")
                    changes.append(True)
            def hexdigest(self):
                return self.inner.hexdigest()
        self_test = self
        with mock.patch.object(e.hashlib, "sha256", ChangingHash):
            e.run_task(self.db)
        self.assertEqual(changes, [True])
        self.assertBlocked("read_failed")

    def test_missing_pending_file_is_not_success(self):
        p = self.put()
        self.start()
        p.unlink()
        e.run_task(self.db)
        self.assertBlocked("read_failed")
        self.put()
        self.assertEqual(e.run_task(self.db)["state"], "blocked")
        fresh = self.base / "repaired.sqlite"
        e.start_task(self.root, fresh)
        self.assertEqual(e.run_task(fresh)["state"], "complete")

    def test_refuse_output_in_root_and_overwrite(self):
        origin = self.put()
        for name in ("new.sqlite", origin.name):
            with self.assertRaises(e.EngineError):
                e.start_task(self.root, self.root / name)
        self.assertEqual(list(self.root.iterdir()), [origin])
        self.assertEqual(origin.read_bytes(), b"original evidence")
        self.db.write_bytes(b"user-owned file")
        with self.assertRaises(e.EngineError):
            self.start()
        self.assertEqual(self.db.read_bytes(), b"user-owned file")

    def test_refuse_db_relocated_inside_source(self):
        self.put()
        self.start()
        dest = self.root / "relocated.sqlite"
        dest.write_bytes(self.db.read_bytes())
        before = dest.read_bytes()
        with self.assertRaises(e.EngineError):
            e.run_task(dest)
        self.assertEqual(dest.read_bytes(), before)
        self.assertFalse(Path(str(dest) + ".lock").exists())

    def test_refuse_hardlinked_ledger_and_sidecar(self):
        p = self.put()
        self.start()
        linked = self.root / "linked-db"
        try:
            os.link(self.db, linked)
        except OSError as exc:
            self.skipTest(f"filesystem does not permit hardlinks: {exc}")
        with self.assertRaises(e.EngineError):
            e.run_task(self.db)
        linked.unlink()
        lock = Path(str(self.db) + ".lock")
        lock.unlink()
        os.link(p, lock)
        with self.assertRaises(e.EngineError):
            e.run_task(self.db)
        self.assertEqual(p.read_bytes(), b"original evidence")

    def test_refuse_foreign_or_missing_db(self):
        with self.assertRaises(e.EngineError):
            e.task_status(self.db)
        self.assertFalse(self.db.exists())
        self.db.write_bytes(b"not sqlite")
        with self.assertRaises(e.EngineError):
            e.run_task(self.db)

    def test_budget_invalid(self):
        self.start()
        for budget in (True, -1, 0.2):
            with self.subTest(budget=budget), self.assertRaises(e.EngineError):
                e.run_task(self.db, max_files=budget)

    def test_conflicting_case_in_directory_names(self):
        a = self.root / "Box"
        a.mkdir()
        if (self.root / "BOX").exists():
            self.skipTest("filesystem is case insensitive")
        self.put("Box/a")
        self.put("BOX/b")
        self.start()
        self.assertBlocked("name_collision")

    def test_symlinks_are_blockers(self):
        target = self.base / "external"
        target.mkdir()
        (target / "private").write_bytes(b"do not read")
        try:
            (self.root / "alias").symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink privilege unavailable: {exc}")
        self.start()
        self.assertBlocked("link")
        self.assertEqual(e.task_status(self.db)["total"], 0)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX FIFO")
    def test_fifo_blocks_inventory_without_open(self):
        os.mkfifo(self.root / "pipe")
        self.start()
        self.assertBlocked("special")

    @unittest.skipIf(os.name == "nt", "Windows reserves this filename")
    def test_nonportable_name(self):
        self.put("AUX.txt")
        self.start()
        self.assertBlocked("nonportable_name")


if __name__ == "__main__":
    unittest.main()
