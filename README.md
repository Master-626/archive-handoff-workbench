[中文说明](README.zh-CN.md) · [Field guide & recorded demo](https://master-626.github.io/archive-handoff-workbench/) · [Download v1.0.0](https://github.com/Master-626/archive-handoff-workbench/releases/tag/v1.0.0)

![Archive Handoff Workbench: verify both ends of a transfer and keep the receipt. Real receiving desk shown.](docs/media/cover.png)

# Archive Handoff Workbench

A receiving desk for small archives, studios and anyone maintaining offline media. **What reached the second disk, what differs, and did the corrected delivery fix it?** Index the existing folders without repackaging them. Keep the rejected receipt alongside the accepted one. The receiver can replay either decision without the sender's database or an installed application.

## Try two deliveries

Requires Python 3.10+ with SQLite. Download the wheel from [Releases](https://github.com/Master-626/archive-handoff-workbench/releases/tag/v1.0.0); from its folder, run the following (prefer a virtual environment). No package index, service, or runtime dependencies are needed.

```sh
python -m pip install --no-index archive_handoff_workbench-1.0.0-py3-none-any.whl
ahw demo Saltline
ahw desk Saltline/sender Saltline/receiver-drift Saltline/evidence --open
```

1. **Index sender**, then **Verify receiver**. The synthetic estuary accession contains eight ordinary files, including a WAV calibration tone, a Unicode filename and an empty slip. The first delivery yields **6 matched, 1 missing, 1 changed at the same byte length, 1 extra**. Open a finding to inspect both fingerprints.
2. Stop the local server with Ctrl+C. Run `ahw desk Saltline/sender Saltline/receiver-restored Saltline/evidence --open` and **Verify receiver** again. All eight now match; both receipts remain in the evidence history. The fixture supplies a second prepared tree. The application did not repair anything.
3. Download the sender manifest and receipt. Record the sender **content digest** via a separate trusted channel. A digest accompanying a file is not a signature.

![Real rejected delivery: missing transcript, changed reel catalogue and extra staging note](docs/media/receiving-desk.png)

## The same handoff, without the desk

Use new filenames outside both payloads. The SQLite ledger stays on the originating machine. Run the two scan/export pairs on separate machines if needed, then bring only the sender manifest and trusted pin to the receiving end.

```sh
ahw scan Saltline/sender Saltline/evidence/sender.db --max-files 2
ahw status Saltline/evidence/sender.db
ahw resume Saltline/evidence/sender.db
ahw export Saltline/evidence/sender.db Saltline/evidence/sender.json

ahw scan Saltline/receiver-drift Saltline/evidence/r1.db
ahw export Saltline/evidence/r1.db Saltline/evidence/r1.json
ahw compare Saltline/evidence/sender.json Saltline/evidence/r1.json Saltline/evidence/r1.receipt.json
```

A completed mismatch writes the receipt and **exits 1**, intentionally. Scan/export the corrected delivery into different files. `ahw rounds FIRST_RECEIPT SECOND_RECEIPT` shows cleared, introduced and persistent paths for the same sender and policy. Audit both receipts before relying on a round summary.

**Independent replay on a disconnected receiver.** Get [the standalone verifier](tools/verify_handoff.py) from a trusted release. It needs only Python, a sender manifest and the receiver directory; a supplied receipt must be reproduced in full. This pin is for the **synthetic fixture only**:

```sh
python verify_handoff.py Saltline/evidence/sender.json Saltline/receiver-drift --receipt Saltline/evidence/r1.receipt.json --policy exact --pin a796d476c7c508af08ea0e99b8cb7849e86dc9580403548b5170e6a3fcf64b88
```

| Operation | Meaning |
|---|---|
| `scan` / `resume` | Stream SHA-256; commit each complete file. A paused batch is not a verdict. A file interrupted mid-read restarts at byte zero. |
| `compare --policy exact` | Any missing, changed or extra path rejects. |
| `compare --policy allow-extra` | Missing or changed still rejects; extras are listed even when permitted. |
| `audit` | Recompute a receipt from **both saved manifests**; unlike the standalone verifier, this does not reread the media. |
| `compare`, `audit`, standalone verifier | Exit **0** accepted, **1** rejected, **2** no valid decision (bad evidence, pin, policy or I/O). |
| `desk` | Loopback-only browser UI, no external assets. Desktop and mobile-width review, resumable scans, evidence downloads and historical receipts. |
| `summary MANIFEST` | Validate a sealed manifest and report its content digest, file count, total bytes and extension counts without opening the archive. |

## Know what is being accepted

This checks **ordinary file paths and bytes**, not authorship, chronology, ACLs, extended attributes, empty-directory fidelity or storage health. A blocked scan can never become a “clean” comparison by omitting an unreadable path. Links, special files, and non-portable or ambiguous names block sealing. Keep media quiescent or use a read-only filesystem snapshot. The workbench issues no copy/delete/repair operations on payloads; it is not a synchronizer, duplicate finder, backup or BagIt validator. Keep private ledgers outside the archive. Portable evidence can still disclose sensitive names.

[Architecture & limits](docs/architecture.md) · [Evidence format, pinning & golden vector](docs/evidence-format.md) · [Prior art and product boundary](docs/prior-art.md) · [Measured BagIt baseline](docs/bagit-check.md) · [Recorded failure and recovery evidence](examples/evidence/) · [Contributing](CONTRIBUTING.md)

## Build and test

```sh
python -m pip install build==1.2.2.post1 setuptools==75.8.0 wheel==0.45.1
python tools/build_wheel.py --out dist
python -m pip install --no-index --find-links dist archive-handoff-workbench
python -m unittest discover -s tests -v

# Optional developer checks (pytest and Ruff):
python -m pip install -e ".[dev]"
ruff check .
pytest -q
```

The build compares **two clean wheel builds byte-for-byte** with a fixed timestamp. CI exercises Windows, Linux and macOS, including fresh-process CLI replay and the isolated verifier. [Workflow runs](https://github.com/Master-626/archive-handoff-workbench/actions/workflows/ci.yml).

[MIT](LICENSE). Original implementation, synthetic collection and interface artwork; AI-assisted development. Product screenshots and the silent film capture the actual local application, not mockups. No donor files are distributed.

