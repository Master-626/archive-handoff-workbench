#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Master-626
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Read-only, standalone receiver for the Workbench v1 evidence format (MIT).

Copy this file to another machine; no package installation, network or task DB
is needed. Exit 0: accepted, 1: valid but rejected, 2: evidence/scan error.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path


def check(ok, message):
    if not ok:
        raise ValueError(message)


def octets(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False).encode("utf-8")


def sealed(body):
    return dict(body, digest=hashlib.sha256(octets(body)).hexdigest())


def read_json(path):
    def decode(pairs):
        out = dict(pairs)
        check(len(out) == len(pairs), "duplicate key in evidence")
        return out
    return json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=decode)


def safe_component(name):
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    check(name and name not in (".", "..") and not name.endswith((".", " "))
          and unicodedata.normalize("NFC", name) == name
          and not any(c in '<>:"/\\|?*' or unicodedata.category(c) in ("Cc", "Cs") for c in name)
          and not re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])",
                               stem), "non-portable component: " + repr(name))


def check_pin(doc, pin):
    if pin is not None:
        check(re.fullmatch(r"[A-Fa-f0-9]{64}", pin) and doc["digest"] == pin.lower(),
              "out-of-band digest pin mismatch")


def read_sender(path, pin):
    m = read_json(path)
    check(type(m) is dict and set(m) == {"format", "algorithm", "entries", "digest"}
          and m["format"] == "ahw.manifest.v1" and m["algorithm"] == "sha256"
          and type(m["entries"]) is list, "invalid sender manifest header")
    previous = ""
    spellings = {}
    for r in m["entries"]:
        check(type(r) is dict and set(r) == {"path", "size", "sha256"}
              and type(r["path"]) is str and type(r["size"]) is int and r["size"] >= 0
              and type(r["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", r["sha256"]),
              "bad sender entry")
        path = r["path"]
        check(previous < path, "manifest paths out of order or not unique")
        previous = path
        parts = path.split("/")
        prefix = ""
        for i, part in enumerate(parts):
            safe_component(part)
            prefix += "/" + part
            key = unicodedata.normalize("NFC", prefix.casefold())
            entry = (prefix, i == len(parts) - 1)
            check(spellings.setdefault(key, entry) == entry, "ambiguous path: " + repr(path))
    check(m == sealed({k: v for k, v in m.items() if k != "digest"}), "sender digest mismatch")
    check_pin(m, pin)
    return m


def signature(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def no_link(s):
    check(not stat.S_ISLNK(s.st_mode) and not (getattr(s, "st_file_attributes", 0) & 0x400),
          "symbolic link or reparse point encountered")


USE_FD = (os.name == "posix" and os.open in os.supports_dir_fd
          and os.listdir in os.supports_fd)


def plain_parents(path):
    for p in (*reversed(path.parents), path):
        s = p.lstat()
        no_link(s)
        check(stat.S_ISDIR(s.st_mode), "not a directory: " + repr(str(p)))


def observe(root):
    """Hash in blocks; then re-inventory to catch intervening metadata changes."""
    check(".." not in root.parts, "use a direct receiver root path without '..'")
    root = root.absolute()
    plain_parents(root)
    rows = []
    before = {}

    @contextmanager
    def directory(name, full, parent_fd):
        if USE_FD:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            try:
                yield fd
            finally:
                os.close(fd)
        else:
            plain_parents(full)
            yield None
            plain_parents(full)

    def traverse(name, full, logical, parent_fd, seen, do_hash):
        start = os.stat(name, dir_fd=parent_fd, follow_symlinks=False) if USE_FD else full.lstat()
        no_link(start)
        seen[logical] = signature(start)
        if stat.S_ISREG(start.st_mode):
            if do_hash:
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                fd = os.open(name, flags | getattr(os, "O_NONBLOCK", 0), dir_fd=parent_fd) if (
                    USE_FD) else os.open(full, flags)
                with os.fdopen(fd, "rb") as stream:
                    handle = os.fstat(fd)
                    # Windows path-stat and handle-stat can report different ctime
                    # semantics and synthesized execute bits. Compare portable
                    # identity fields across APIs; compare full stats within each.
                    def identity(s):
                        return (s.st_dev, s.st_ino, stat.S_IFMT(s.st_mode), s.st_size, s.st_mtime_ns)
                    check(identity(handle) == identity(start), "file changed before hashing")
                    h = hashlib.sha256()
                    n = 0
                    for data in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(data)
                        n += len(data)
                    check(n == start.st_size and signature(os.fstat(fd)) == signature(handle),
                          "file changed during hashing: " + repr(logical))
                rows.append({"path": logical, "size": n, "sha256": h.hexdigest()})
        else:
            check(stat.S_ISDIR(start.st_mode), "not a regular file or directory: " + repr(logical))
            with directory(name, full, parent_fd) as fd:
                if fd is not None:
                    check(signature(os.fstat(fd)) == seen[logical], "directory changed before access")
                names = os.listdir(full if fd is None else fd)
                aliases = set()
                for child in names:
                    safe_component(child)
                    folded = unicodedata.normalize("NFC", child.casefold())
                    check(folded not in aliases, "receiver name collision under " + repr(logical))
                    aliases.add(folded)
                    suffix = logical + "/" + child if logical else child
                    traverse(child, full / child, suffix, fd, seen, do_hash)
        end = os.stat(name, dir_fd=parent_fd, follow_symlinks=False) if USE_FD else full.lstat()
        check(signature(end) == seen[logical], "tree changed during scan: " + repr(logical))

    traverse(str(root), root, "", None, before, True)
    after = {}
    traverse(str(root), root, "", None, after, False)
    check(before == after, "tree changed between hashing and final inventory")
    return sealed({"format": "ahw.manifest.v1", "algorithm": "sha256",
                   "entries": sorted(rows, key=lambda r: r["path"])})


def compare(a, b, policy):
    counts = {"changed": 0, "extra": 0, "matched": 0, "missing": 0}
    left, right = ({e["path"]: {"size": e["size"], "sha256": e["sha256"]}
                    for e in m["entries"]} for m in (a, b))
    differences = []
    for p in sorted(set(left).union(right)):
        x, y = left.get(p), right.get(p)
        if x == y:
            counts["matched"] += 1
            continue
        kind = "extra" if x is None else "missing" if y is None else "changed"
        counts[kind] += 1
        differences.append({"path": p, "status": kind, "expected": x, "actual": y})
    reject = counts["changed"] or counts["missing"] or (policy == "exact" and counts["extra"])
    return sealed({"format": "ahw.receipt.v1", "sender_digest": a["digest"],
                   "receiver_digest": b["digest"], "policy": policy, "counts": counts,
                   "verdict": "rejected" if reject else "accepted", "differences": differences})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("receiver_root", type=Path)
    parser.add_argument("--pin", help="trusted sender manifest content digest, not the file SHA")
    parser.add_argument("--receipt", type=Path, help="compare supplied receipt with full recomputation")
    parser.add_argument("--receipt-pin", help="trusted receipt content digest (requires --receipt)")
    parser.add_argument("--policy", choices=("exact", "allow-extra"),
                        help="require this policy; default is receipt policy, or exact without receipt")
    parser.add_argument("--details", action="store_true", help="include all differences in stdout JSON")
    args = parser.parse_args(argv)
    try:
        check(not args.receipt_pin or args.receipt, "--receipt-pin requires --receipt")
        a = read_sender(args.manifest, args.pin)
        policy = args.policy or "exact"
        supplied = None
        if args.receipt:
            supplied = read_json(args.receipt)
            check(type(supplied) is dict and supplied.get("policy") in ("exact", "allow-extra"),
                  "invalid receipt policy")
            policy = args.policy or supplied["policy"]
            check(policy == supplied["policy"], "receipt policy not the required policy")
        expected = compare(a, observe(args.receiver_root), policy)
        if args.receipt:
            check(octets(expected) == octets(supplied), "receipt is not reproduced by receiver data")
            check_pin(expected, args.receipt_pin)
        summary = {k: v for k, v in expected.items() if k != "differences"}
        if args.details:
            summary["differences"] = expected["differences"]
        summary.update(sender_pinned=args.pin is not None, receipt_reproduced=bool(args.receipt))
        print(json.dumps(summary, sort_keys=True, ensure_ascii=True))
        return 0 if expected["verdict"] == "accepted" else 1
    except (ValueError, OSError, RecursionError) as exc:
        print("Verification error: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
