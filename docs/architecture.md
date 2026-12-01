# Architecture and operating limits

```text
sender directory   -> read-only walker -> sender ledger -> sender manifest + pin
                                                                 |
receiver directory -> read-only walker -> receiver ledger -> compare -> receipt
                                                                 |
separate machine:  trusted pin + sender manifest + receiver disk + receipt
                         -> standalone rehash -> replay verdict
```

**Acquisition.** Inventory records relative names and stat identities, not file contents. The scanner opens ordinary files for reading, hashes 1 MiB blocks, and commits each completed file to SQLite. A dedicated OS lock prevents two workers from advancing the same ledger. Acquisition and final inventory each walk the tree. A changed identity/size/time, a new or missing path, unreadable entry, link/reparse point or special file blocks export. On POSIX supporting descriptor-relative operations, directory components are opened without following links. Mount on read-only media if access-time updates matter.

**Resume.** A clean pause occurs between files. An interrupted file restarts at byte zero. A stale running state is recoverable after the writer exits. An interruption *during initial inventory* may leave a partial ledger: preserve it for diagnosis and create a new ledger path. A blocked or completed ledger is historical; repair outside the tool and start a new scan rather than “refreshing” it. The final metadata pass is not a filesystem snapshot: suspend writers or use a read-only snapshot. A hostile or racing local administrator, disguised mount aliases and falsified filesystem metadata are outside the trust model.

**Acceptance.** Both scans must be complete. Under exact policy, any difference rejects. Allow-extra accepts enumerated additions only, never changed or missing files. Empty directories are visited but not transferred as evidence; ACLs, owners, xattrs, alternate streams, links, sparse layout, and timestamps are not receipt subjects. Hard links among ordinary payload files are checked at each path, not preserved as relationships. Archive contents are opaque. Retain rejected receipts: compare rounds only against the same sender digest and policy. There is no silent merge, auto-repair, copy or delete.

**Trust and privacy.** SQLite and desk metadata are trusted local state, not exchange formats. Store them in a private directory disjoint from the media; never import a stranger's ledger. Manifests and receipts expose relative filenames, lengths, and hashes. Share only with intended recipients. There is no encryption, timestamp authority, digital signature, authentication of a custodian, analytics or network service. A digest inside its own document detects inconsistency, not forgery; obtain the sender digest separately. Keep a trusted copy of the verifier. Serve the desk only on the same machine.

**Resource model.** File bytes are streamed, but inventory state grows with path count. Export, comparison, standalone verification and JSON decoding require memory proportional to the number/length of entries and discrepancies. No performance promise for millions of paths. The UI shows a bounded preview; download the full receipt for all rows. No background monitoring, network transports or remote fetching.

