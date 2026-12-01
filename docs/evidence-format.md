# Evidence format • version 1

This describes **this project’s JSON documents**, not an archival standard.
The task database is private working state, never required by the receiver.
Exchange the sender manifest, optionally the receiver manifest, and the receipt.
The receipt discloses the names, sizes and content hashes of differing files.
Treat these as sensitive if filenames or file identities are confidential.

## One digest, two uses

1. Drop the top-level `digest` field from the document.
2. Encode the remaining object as UTF-8 JSON: sort object keys by Unicode code
   point at every level, no optional whitespace, no ASCII-escaping of non-ASCII
   characters, and **no trailing newline**. Evidence uses strings, arrays,
   objects, nonnegative integers, and (only for absent sides) null. All object
   keys are fixed ASCII strings. Use Python's
   `json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")`
   as the encoding reference.
3. SHA-256 those bytes and encode as 64 lowercase hexadecimal digits.
4. Writers add the digest back and serialize the object with the same rules,
   followed by LF. Readers accept JSON whitespace, but reject duplicate keys,
   unknown fields/versions and inconsistent records. Changing indentation does
   not change the meaning or the content digest.

**Golden vector.** Digest input for the empty sender is
`{"algorithm":"sha256","entries":[],"format":"ahw.manifest.v1"}`, no LF.
Its digest is `0c5b0f3f93d02bd8184f518dd66aa77febcab0a61624a4b74dcedfed0fab240f`.
This is **not** the SHA-256 of the serialized download.

Both evidence types are self-checking, **not signed**. Someone able to replace
the evidence can recompute its digest. Obtain a trusted sender digest through a
different channel (for example, the accession log) and provide it as `--pin`.
Pass `--receipt-pin` for a separately retained receipt digest. No signing key,
identity, time authority or chronology is inferred from these fields.

## Sender and receiver manifests

| Field | Constraint |
| --- | --- |
| `format` | Literal `ahw.manifest.v1` |
| `algorithm` | Literal `sha256` |
| `entries` | Array sorted by exact `path` in Unicode code point order. Each object has exactly `path`, `size` (byte count, integer), and `sha256` (lowercase digest of raw file bytes). |
| `digest` | Content digest defined above |

Paths are relative logical names, with slash separators, not URLs. Components
must be NFC. Empty components, `.`/`..`, terminal dots/spaces, ASCII
`<>:"\\|?*`, control characters, lone UTF-16 surrogates, and Windows device
names (including `CON`, `NUL`, `COM1`, `LPT1` and their reserved variants)
are rejected. A file cannot be a parent directory. Spellings are preserved,
but two siblings whose Unicode casefolds coincide after NFC are a conflict,
even when the conflict is an **implicit directory**. Two separate observations
that differ only by case do **not** match: the old spelling is missing and the
new one extra. Unicode normalization/casefold follows the host Python Unicode
database. The profile is intentionally conservative; it cannot guarantee that
an arbitrary OS will accept a particular path length, encoding or name.

Only ordinary file payloads enter the portable manifest. Empty directories do
not affect its digest; archives where an empty directory is significant need
another representation. Timestamps, permissions, links, xattrs, alternate data
streams and volume labels are not payloads. A rejected path, symlink, reparse
point, special node, or unreadable file is a scan error, **not** a missing
file. Hard-linked *regular source files* are logical entries at each name;
their shared physical identity is not attested.

## Comparison receipt

| Field | Meaning |
| --- | --- |
| `format` | Literal `ahw.receipt.v1` |
| `sender_digest`, `receiver_digest` | Bind the *complete* manifests in that direction |
| `policy` | `exact` rejects all differences. `allow-extra` permits only files unique to receiver; they are still listed. |
| `counts` | Exactly four integer counts: `matched`, `missing`, `changed`, `extra` |
| `differences` | Sorted by exact path. Each record has `path`, `status`, `expected`, `actual`. Sides are null if absent or an object with `size` and `sha256`. Matching files are counted but omitted here. |
| `verdict` | `accepted` or `rejected` according to the policy |
| `digest` | Content digest defined above |

Equality requires both byte count and digest. No heuristic rename matching,
repair, deletion, deduplication or precedence decision occurs. There is no
“partial accepted” state. Logical inconsistencies are invalid even if a receipt
has a correct self-digest. A self-consistent receipt is *not sufficient*:
recompute it against sender and receiver to verify what was observed.

## Reproduce the decision without installing the package

From a copy of the standalone script, with the evidence **outside** the
receiver directory:

```console
python verify_handoff.py sender.manifest.json received --pin TRUSTED_SENDER_DIGEST --receipt handoff.receipt.json --policy exact --details
```

Use the real 64-hex digest instead of the label. No task ledger, package
import, third-party dependency or network is used. The script refuses linked
or special entries, streams regular files in 1 MiB blocks, then walks the
inventory again to compare path identities, sizes and change metadata. It
compares the entire recomputed receipt, not just the verdict. Specify the
agreed `--policy` explicitly to prevent an untrusted receipt choosing a weaker
policy. Without that flag the policy comes from the receipt, or defaults to
`exact` if no receipt was supplied. Output is JSON; errors go to stderr.

| Exit | Interpretation |
| --- | --- |
| 0 | Complete comparison; policy accepted. If a receipt was supplied it was exactly reproduced. |
| 1 | Complete comparison; policy rejected. A supplied rejected receipt was exactly reproduced. |
| 2 | No valid result: unreadable/unstable tree, unsupported evidence, pin mismatch, receipt not reproduced, policy conflict, or usage error. |

Keep media quiescent or use a read-only snapshot of the tree. No userspace walk
can establish one atomic instant for an arbitrarily changing filesystem:
on Windows the walker also relies on a cooperating host between path checks.
SHA-256 is read afresh by the standalone verifier; it does not trust cached
hashes. Streaming bounds payload memory, not evidence memory: metadata and
comparison results scale with the number and lengths of paths. The reference
walker uses recursive descent; extremely deep trees may return an error.
