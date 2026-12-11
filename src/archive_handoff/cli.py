"""Command boundary: machine-readable results on stdout, faults on stderr."""
import argparse
import json
import sys
from pathlib import Path

from . import __version__, engine, formats
from .demo import create_demo


def parser():
    p = argparse.ArgumentParser(prog="ahw", description="Read-only, offline archive handoff acceptance.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    def cmd(name, description, *fields):
        c = sub.add_parser(name, help=description, description=description)
        for field in fields:
            c.add_argument(field, type=Path)
        return c
    c = cmd("scan", "Start a NEW ledger, inventory files and stream their bytes.", "root", "ledger")
    c.add_argument("--max-files", type=int, help="Pause after N complete files (0 = inventory only).")
    c = cmd("resume", "Continue the original task after a pause or process loss.", "ledger")
    c.add_argument("--max-files", type=int)
    cmd("status", "Inspect durable progress and any blocking paths.", "ledger")
    cmd("summary", "Summarize a sealed manifest without reading the archive.", "manifest")
    cmd("export", "Seal the completed snapshot into a NEW portable manifest.", "ledger", "output")
    c = cmd("compare", "Compare two sealed manifests and issue a NEW receipt.", "sender", "receiver", "output")
    c.add_argument("--pin", help="Trusted digest of the sender manifest, supplied separately.")
    c.add_argument("--policy", choices=formats.POLICIES, default="exact")
    c = cmd("audit", "Recompute the complete receipt against both saved manifests.",
            "sender", "receiver", "receipt")
    c.add_argument("--pin", help="Trusted sender manifest digest.")
    c.add_argument("--receipt-pin", help="Trusted digest of this specific receipt.")
    c.add_argument("--policy", choices=formats.POLICIES, help="Require this receipt policy.")
    cmd("rounds", "Review cleared, introduced and persistent discrepancies across two receipts.",
        "previous", "current")
    cmd("demo", "Create three synthetic example trees in a NEW directory.", "destination")
    c = cmd("desk", "Open the offline two-ended workbench on loopback.", "source", "receiver", "workspace")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument("--open", action="store_true", help="Open the URL in the default browser.")
    return p


def _safe_export(out, root):
    # The ledger retains the root, so disallow output there even for a new file.
    out, root = out.resolve(strict=False), Path(root).resolve()
    if out == root or root in out.parents:
        raise ValueError("Write evidence outside the archive tree")


def execute(a):
    if a.cmd == "demo":
        return create_demo(a.destination), 0
    if a.cmd == "desk":
        from .web import serve
        serve(a.source, a.receiver, a.workspace, port=a.port, open_browser=a.open)
        return None, 0
    if a.cmd in ("scan", "resume", "status"):
        if a.cmd in ("scan", "resume") and a.max_files is not None and a.max_files < 0:
            raise ValueError("--max-files must be nonnegative")
        if a.cmd == "scan":
            engine.start_task(a.root, a.ledger)
        state = engine.task_status(a.ledger) if a.cmd == "status" else engine.run_task(a.ledger, max_files=a.max_files)
        if state["issues"]:
            state["details"] = engine.task_issues(a.ledger)
        return state, 2 if state["state"] == "blocked" else 0
    if a.cmd == "summary":
        return formats.manifest_summary(formats.read_manifest(a.manifest)), 0
    if a.cmd == "export":
        _safe_export(a.output, engine.task_status(a.ledger)["root"])
        doc = formats.build_manifest(engine.task_entries(a.ledger))
        formats.write_manifest(a.output, doc)
        return {"digest": doc["digest"], "files": len(doc["entries"]), "output": str(a.output)}, 0
    if a.cmd == "rounds":
        before, after = formats.read_receipt(a.previous), formats.read_receipt(a.current)
        if (before["sender_digest"], before["policy"]) != (after["sender_digest"], after["policy"]):
            raise ValueError("Round review requires the same sender digest and acceptance policy")
        old, new = ({r["path"]: r for r in doc["differences"]} for doc in (before, after))
        changes = []
        counts = dict.fromkeys(("cleared", "introduced", "persistent"), 0)
        for path in sorted(old.keys() | new.keys()):
            state = "cleared" if path not in new else "introduced" if path not in old else "persistent"
            counts[state] += 1
            changes.append({"path": path, "transition": state, "before": old.get(path),
                            "after": new.get(path)})
        return {"previous_digest": before["digest"], "current_digest": after["digest"],
                "sender_digest": after["sender_digest"], "policy": after["policy"],
                "current_verdict": after["verdict"], "counts": counts, "paths": changes}, 0
    sender, receiver = formats.read_manifest(a.sender, pin=a.pin), formats.read_manifest(a.receiver)
    if a.cmd == "compare":
        receipt = formats.compare_manifests(sender, receiver, a.policy)
        formats.write_receipt(a.output, receipt)
    else:
        receipt = formats.read_receipt(a.receipt, pin=a.receipt_pin)
        if a.policy is not None and receipt["policy"] != a.policy:
            raise ValueError("Receipt acceptance policy differs from required policy")
        formats.verify_receipt(receipt, sender, receiver)
    return receipt, int(receipt["verdict"] != "accepted")


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        result, code = execute(a)
        if result is not None:
            print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True))
        return code
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        print(f"ahw: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Resume an initialized ledger; restart an unfinished inventory with a new ledger.",
              file=sys.stderr)
        return 130

