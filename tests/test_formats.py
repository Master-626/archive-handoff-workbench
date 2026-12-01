import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from archive_handoff import formats as f


def entry(path, data=b"abc"):
    return {"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def reseal(doc):
    body = {k: v for k, v in doc.items() if k != "digest"}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return dict(body, digest=hashlib.sha256(raw.encode()).hexdigest())


class FormatTests(unittest.TestCase):
    def test_golden_empty_vector(self):
        m = f.build_manifest([])
        self.assertEqual("0c5b0f3f93d02bd8184f518dd66aa77febcab0a61624a4b74dcedfed0fab240f",
                         m["digest"])

    def test_order_unicode_and_separate_pin(self):
        rows = [entry("馆/摘要"), entry("A")]
        m = f.build_manifest(rows)
        self.assertEqual(m, f.build_manifest(reversed(rows)))
        raw = f.document_bytes(m)
        self.assertIn("馆".encode(), raw)
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(f.load_manifest(raw, m["digest"].upper()), m)
        other = json.dumps(m, indent=2).encode()
        self.assertEqual(f.load_manifest(other, m["digest"]), m)
        with self.assertRaisesRegex(f.FormatError, "pin"):
            f.load_manifest(raw, hashlib.sha256(raw).hexdigest())

    def test_paths_reject_nonportable_names(self):
        for name in ["", ".", "..", "a\\b", "/file", "D:a", "d//f", "a/../b",
                     "a/./b", "file.", "file ", "COM¹.txt", "xn/Aux .x",
                     "CONOUT$", "x|y", "a\0b", "e\u0301", "\udcff", "a/"]:
            with self.subTest(name=repr(name)), self.assertRaises(f.FormatError):
                f.build_manifest([entry(name)])
        self.assertEqual(4, len(f.build_manifest([entry(x) for x in
                                                  (".dot", ".a.b", "comms.txt", "é")])["entries"]))

    def test_path_aliases_including_implicit_dirs(self):
        for names in [["a", "a"], ["A/f", "a/g"], ["a", "a/b"],
                      ["a/b", "a"], ["Straße", "STRASSE"], ["d/x", "d/X"]]:
            with self.subTest(names=names), self.assertRaises(f.FormatError):
                f.build_manifest(entry(x) for x in names)

    def test_reject_duplicate_json_keys_and_invalid_utf8(self):
        raw = f.document_bytes(f.build_manifest([]))
        with self.assertRaisesRegex(f.FormatError, "duplicate"):
            f.load_manifest(raw.replace(b'"entries":[]', b'"entries":[],"entries":[]'))
        for raw in (b'{"x":"\xff"}', b'{}{}', b'{"x":NaN}'):
            with self.assertRaises(f.FormatError):
                f.load_manifest(raw)

    def test_reject_entry_schema_and_tampering(self):
        ok = entry("x")
        for bad in [{**ok, "size": True}, {**ok, "size": -1}, {**ok, "size": 1.0},
                    {**ok, "note": 1}, {**ok, "sha256": "A"*64}, {"path": "x"}]:
            with self.assertRaises(f.FormatError):
                f.build_manifest([bad])
        m = f.build_manifest([entry("a"), entry("b")])
        m["entries"].reverse()
        with self.assertRaisesRegex(f.FormatError, "sorted"):
            f.validate_manifest(reseal(m))
        m["entries"].reverse()
        m["entries"][0]["size"] += 1
        with self.assertRaisesRegex(f.FormatError, "digest"):
            f.validate_manifest(m)

    def test_copy_and_no_overwrite(self):
        rows = [entry("original")]
        m = f.build_manifest(rows)
        rows[0]["path"] = "elsewhere"
        self.assertEqual(m["entries"][0]["path"], "original")
        r = f.compare_manifests(m, m)
        with tempfile.TemporaryDirectory() as d:
            for doc, write, read in [(m, f.write_manifest, f.read_manifest),
                                     (r, f.write_receipt, f.read_receipt)]:
                p = Path(d, doc["format"])
                write(p, doc)
                with self.assertRaises(FileExistsError):
                    write(p, doc)
                self.assertEqual(read(p, doc["digest"]), doc)

    def test_differences_and_policy(self):
        left = f.build_manifest([entry("lost"), entry("change"), entry("same")])
        right = f.build_manifest([entry("new"), entry("change", b"z"), entry("same")])
        r = f.compare_manifests(left, right, "allow-extra")
        self.assertEqual(r["verdict"], "rejected")
        self.assertEqual(r["counts"], dict.fromkeys(("matched", "changed", "extra", "missing"), 1))
        self.assertEqual([(d["path"], d["status"]) for d in r["differences"]],
                         [("change", "changed"), ("lost", "missing"), ("new", "extra")])
        self.assertIsNone(f.verify_receipt(r, left, right))
        empty = f.build_manifest([])
        for policy, verdict in [("allow-extra", "accepted"), ("exact", "rejected")]:
            r = f.compare_manifests(empty, right, policy)
            self.assertEqual((r["policy"], r["verdict"]), (policy, verdict))
            self.assertEqual(r["counts"]["extra"], 3)
        with self.assertRaises(f.FormatError):
            f.compare_manifests(empty, right, "best-effort")

    def test_self_consistency_not_sufficient_for_receiver(self):
        a, b = [f.build_manifest([entry(p)]) for p in ("a", "A")]
        r = f.compare_manifests(a, b)
        self.assertIsNone(f.verify_receipt(r, a, b))
        for modify in (lambda d: d.update(verdict="accepted"),
                       lambda d: d["differences"].reverse(),
                       lambda d: d["counts"].update(missing=4),
                       lambda d: d.update(receiver_digest=d["sender_digest"]),
                       lambda d: d["differences"][0].update(status="changed")):
            fake = copy.deepcopy(r)
            modify(fake)
            with self.assertRaises(f.FormatError):
                f.validate_receipt(reseal(fake))
        fake = copy.deepcopy(r)
        fake["counts"]["matched"] += 2
        fake = reseal(fake)
        f.validate_receipt(fake)
        with self.assertRaisesRegex(f.FormatError, "recomputed"):
            f.verify_receipt(fake, a, b)


class IndependentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.receiver = self.root / "receiver"
        self.receiver.mkdir()
        self.script = self.root / "verifier.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "tools" / "verify_handoff.py",
                        self.script)
        self.mp = self.root / "sender.json"
        self.rp = self.root / "receipt.json"

    def run_tool(self, *args):
        # -I also ignores PYTHONPATH: the isolated script must not import the package.
        return subprocess.run([sys.executable, "-I", str(self.script), str(self.mp),
                               str(self.receiver), *map(str, args)], cwd=self.root,
                              text=True, capture_output=True, timeout=30)

    def test_standalone_bad_then_restored(self):
        large = (bytes(range(256)) * 4100) + b"edge"
        (self.receiver / "馆").mkdir()
        rows = [entry("馆/same", large), entry("absent"), entry("changed")]
        (self.receiver / "馆" / "same").write_bytes(large)
        (self.receiver / "changed").write_bytes(b"edited")
        (self.receiver / "extra").write_bytes(b"x")
        m = f.build_manifest(rows)
        b = f.build_manifest([rows[0], entry("extra", b"x"), entry("changed", b"edited")])
        f.write_manifest(self.mp, m)
        r = f.compare_manifests(m, b)
        f.write_receipt(self.rp, r)
        check = self.run_tool("--receipt", self.rp, "--pin", m["digest"], "--details",
                              "--receipt-pin", r["digest"])
        self.assertEqual(check.returncode, 1, check.stderr)
        output = json.loads(check.stdout)
        self.assertEqual(output["differences"], r["differences"])
        self.assertEqual(output["digest"], r["digest"])
        self.assertTrue(output["receipt_reproduced"])
        (self.receiver / "changed").write_bytes(b"abc")
        (self.receiver / "absent").write_bytes(b"abc")
        (self.receiver / "extra").unlink()
        self.assertEqual(self.run_tool("--receipt", self.rp).returncode, 2)
        ok = self.run_tool("--pin", m["digest"])
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["receiver_digest"], m["digest"])

    def test_standalone_policy_and_invalid_evidence(self):
        m = f.build_manifest([])
        f.write_manifest(self.mp, m)
        (self.receiver / "other").write_bytes(b"abc")
        b = f.build_manifest([entry("other")])
        r = f.compare_manifests(m, b, "allow-extra")
        f.write_receipt(self.rp, r)
        for args, code in [((), 1), (("--receipt", self.rp), 0),
                           (("--receipt", self.rp, "--policy", "exact"), 2),
                           (("--pin", "0" * 64), 2), (("--receipt-pin", "a"*64), 2)]:
            out = self.run_tool(*args)
            self.assertEqual(out.returncode, code, out.stderr)
        fake = copy.deepcopy(r)
        fake["counts"]["matched"] = False  # JSON false must not compare equal to integer 0
        self.rp.write_text(json.dumps(fake))
        self.assertEqual(self.run_tool("--receipt", self.rp).returncode, 2)
        fake = dict(m, entries=[entry("../escape")])
        self.mp.write_bytes(f.document_bytes(reseal(fake)))
        self.assertEqual(self.run_tool().returncode, 2)

    def test_standalone_symlink_not_followed(self):
        f.write_manifest(self.mp, f.build_manifest([]))
        try:
            (self.receiver / "alias").symlink_to(self.mp)
        except (NotImplementedError, OSError) as exc:
            self.skipTest("symlink not permitted: " + str(exc))
        out = self.run_tool()
        self.assertEqual(out.returncode, 2, out.stderr)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO requires POSIX")
    def test_standalone_fifo_not_opened(self):
        f.write_manifest(self.mp, f.build_manifest([]))
        os.mkfifo(self.receiver / "special")
        self.assertEqual(self.run_tool().returncode, 2)


if __name__ == "__main__":
    unittest.main()
