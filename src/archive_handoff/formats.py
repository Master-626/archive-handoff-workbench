"""Portable, content-addressed evidence for Archive Handoff Workbench.

This is a project-specific format, not BagIt. A digest is not a signature.
See docs/evidence-format.md for the byte-level contract and limitations.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import unicodedata
from pathlib import Path


class FormatError(ValueError):
    """Invalid, inconsistent or non-portable evidence."""


MANIFEST = "ahw.manifest.v1"
RECEIPT = "ahw.receipt.v1"
POLICIES = ("exact", "allow-extra")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{n}" for prefix in ("COM", "LPT") for n in "123456789¹²³"
}


def validate_path(path: str) -> str:
    """Return an unchanged NFC logical file path, never an OS path."""
    if type(path) is not str or not path or unicodedata.normalize("NFC", path) != path:
        raise FormatError("path must be a nonempty NFC string")
    for part in path.split("/"):
        if (part in ("", ".", "..") or part.endswith((".", " "))
                or any(c in '<>:"\\|?*' or unicodedata.category(c) in {"Cc", "Cs"}
                       for c in part)
                or part.split(".", 1)[0].rstrip(" ").upper() in _RESERVED):
            raise FormatError(f"non-portable path component in {path!r}")
    return path


def validate_paths(paths) -> None:
    """Reject aliases in *any* component, or a file used as a directory."""
    prefixes = {}
    for path in paths:
        parts = validate_path(path).split("/")
        parent = ()
        for i, component in enumerate(parts):
            parent += (unicodedata.normalize("NFC", component.casefold()),)
            node = (component, i + 1 == len(parts))
            if parent in prefixes and (node != prefixes[parent] or node[1]):
                raise FormatError(f"path collision or duplicate at {path!r}")
            prefixes[parent] = node


def _canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def document_bytes(doc) -> bytes:
    """Encode a document deterministically (one trailing LF for text tools)."""
    return _canonical(doc) + b"\n"


def _digest(body) -> str:
    return hashlib.sha256(_canonical(body)).hexdigest()


def _seal(body):
    return {**body, "digest": _digest(body)}


def _sha(value):
    if type(value) is not str or not _SHA.fullmatch(value):
        raise FormatError("expected lowercase 64-character SHA-256")


def _keys(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys.split()):
        raise FormatError(f"expected exactly these fields: {keys}")


def _size(n):
    if type(n) is not int or n < 0:
        raise FormatError("size/count must be a nonnegative integer")


def _fingerprint(obj):
    _size(obj["size"])
    _sha(obj["sha256"])


def _check_digest(doc, pin):
    _sha(doc["digest"])
    if not hmac.compare_digest(doc["digest"], _digest({k: v for k, v in doc.items() if k != "digest"})):
        raise FormatError("document digest mismatch")
    if pin is not None:
        if type(pin) is not str or not re.fullmatch(r"[a-fA-F0-9]{64}", pin):
            raise FormatError("invalid out-of-band digest pin")
        if not hmac.compare_digest(pin.lower(), doc["digest"]):
            raise FormatError("out-of-band digest pin mismatch")


def _check_entries(entries):
    if type(entries) is not list:
        raise FormatError("entries must be an array")
    for row in entries:
        _keys(row, "path size sha256")
        _fingerprint(row)
    validate_paths(row["path"] for row in entries)


def build_manifest(entries):
    """Construct a manifest; metadata and machine-specific fields are excluded."""
    rows = list(entries)
    _check_entries(rows)
    return _seal({"format": MANIFEST, "algorithm": "sha256",
                  "entries": sorted((dict(r) for r in rows), key=lambda r: r["path"])})


def manifest_summary(manifest):
    """Return compact, deterministic inventory statistics for a validated manifest."""
    doc = validate_manifest(manifest)
    extensions = {}
    total_bytes = 0
    for row in doc["entries"]:
        total_bytes += row["size"]
        name = row["path"].rsplit("/", 1)[-1]
        suffix = Path(name).suffix.lower()
        label = suffix if suffix else "[no extension]"
        extensions[label] = extensions.get(label, 0) + 1
    return {
        "digest": doc["digest"],
        "files": len(doc["entries"]),
        "total_bytes": total_bytes,
        "extensions": dict(sorted(extensions.items())),
    }


def validate_manifest(doc, pin=None):
    _keys(doc, "format algorithm entries digest")
    if doc["format"] != MANIFEST or doc["algorithm"] != "sha256":
        raise FormatError("unsupported manifest format or algorithm")
    _check_entries(doc["entries"])
    paths = [r["path"] for r in doc["entries"]]
    if paths != sorted(paths):
        raise FormatError("entries are not sorted")
    _check_digest(doc, pin)
    return doc


def _parse(data):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise FormatError("duplicate JSON key")
            result[key] = value
        return result

    def bad_constant(_):
        raise FormatError("nonstandard JSON numeric constant")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=object_pairs,
                          parse_constant=bad_constant)
    except FormatError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise FormatError(f"invalid UTF-8 JSON: {exc}") from exc


def load_manifest(data: bytes, pin=None):
    return validate_manifest(_parse(data), pin)


def read_manifest(path, pin=None):
    return load_manifest(Path(path).read_bytes(), pin)


def _exclusive_write(path, doc):
    data = document_bytes(doc)
    with open(path, "xb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def write_manifest(path, manifest) -> None:
    _exclusive_write(path, validate_manifest(manifest))


def _result(counts, policy):
    if counts["changed"] or counts["missing"] or (policy == "exact" and counts["extra"]):
        return "rejected"
    return "accepted"


def compare_manifests(sender, receiver, policy="exact"):
    """Compare two *complete* observations; never infer absence from a failed scan."""
    if policy not in POLICIES:
        raise FormatError("unknown comparison policy")
    records = []
    counts = dict.fromkeys(("matched", "missing", "changed", "extra"), 0)
    a, b = ({r["path"]: {"size": r["size"], "sha256": r["sha256"]}
             for r in validate_manifest(m)["entries"]} for m in (sender, receiver))
    for path in sorted(a.keys() | b.keys()):
        expected, actual = a.get(path), b.get(path)
        status = ("extra" if expected is None else "missing" if actual is None else
                  "matched" if expected == actual else "changed")
        counts[status] += 1
        if status != "matched":
            records.append({"path": path, "status": status, "expected": expected,
                            "actual": actual})
    return _seal({"format": RECEIPT, "policy": policy, "verdict": _result(counts, policy),
                  "sender_digest": sender["digest"], "receiver_digest": receiver["digest"],
                  "counts": counts, "differences": records})


def validate_receipt(doc, pin=None):
    _keys(doc, "format policy verdict sender_digest receiver_digest counts differences digest")
    if doc["format"] != RECEIPT or doc["policy"] not in POLICIES:
        raise FormatError("unsupported receipt format or policy")
    for field in ("sender_digest", "receiver_digest"):
        _sha(doc[field])
    counts = doc["counts"]
    _keys(counts, "matched missing changed extra")
    for n in counts.values():
        _size(n)
    if doc["verdict"] != _result(counts, doc["policy"]):
        raise FormatError("receipt verdict disagrees with policy and counts")
    if type(doc["differences"]) is not list:
        raise FormatError("differences must be an array")
    observed = dict.fromkeys(("missing", "changed", "extra"), 0)
    prev = ""
    for row in doc["differences"]:
        _keys(row, "path status expected actual")
        path = validate_path(row["path"])
        if path <= prev:
            raise FormatError("differences not unique and sorted by path")
        prev = path
        old, new = row["expected"], row["actual"]
        for side in (old, new):
            if side is not None:
                _keys(side, "size sha256")
                _fingerprint(side)
        if old == new:
            raise FormatError("difference has no change")
        status = "extra" if old is None else "missing" if new is None else "changed"
        if row["status"] != status:
            raise FormatError("difference status disagrees with its evidence")
        observed[status] += 1
    if any(counts[k] != v for k, v in observed.items()):
        raise FormatError("difference counts inconsistent")
    # A case-only rename can legitimately collide across sides; never validate
    # the union. Within either side the named rows must fit one legal manifest.
    for side in ("expected", "actual"):
        validate_paths(r["path"] for r in doc["differences"] if r[side] is not None)
    if (doc["sender_digest"] == doc["receiver_digest"]) != (not doc["differences"]):
        raise FormatError("manifest digest equality contradicts the differences")
    _check_digest(doc, pin)
    return doc


def load_receipt(data: bytes, pin=None):
    return validate_receipt(_parse(data), pin)


def read_receipt(path, pin=None):
    return load_receipt(Path(path).read_bytes(), pin)


def write_receipt(path, receipt) -> None:
    _exclusive_write(path, validate_receipt(receipt))


def verify_receipt(receipt, sender, receiver) -> None:
    """Verify both evidence bindings, policy decision, counts and every difference."""
    validate_receipt(receipt)
    if receipt != compare_manifests(sender, receiver, receipt["policy"]):
        raise FormatError("receipt differs from recomputed comparison")
