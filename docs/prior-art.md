# Why a receiving desk, not a new bag format?

Small custodians may receive one directory on a disk today and a corrected delivery later. The useful question is not “are there duplicates?” but “which expected paths reached the receiver intact, and can somebody else reproduce our decision without our database?” This is the design hypothesis; we have not conducted interviews or measured adoption.

| Source | What it already does | When to use it instead |
|---|---|---|
| [Digital Preservation Coalition: Fixity and checksums](https://www.dpconline.org/handbook/technical-solutions-and-tools/fixity-and-checksums) | Identifies checks on receipt, storage and retrieval as preservation uses of checksums. | Start here to design an institutional preservation policy; software alone cannot establish provenance. |
| [BagIt v1.0, RFC 8493](https://datatracker.ietf.org/doc/html/rfc8493) | Defines a bag layout, payload and tag manifests, completeness and validation. An informational RFC, not a claim this tool conforms to it. | Choose BagIt for interchange requiring a standard bag layout. |
| [Library of Congress bagit-python](https://github.com/LibraryOfCongress/bagit-python) | A mature implementation for creating and validating bags; includes full checksum validation. | Use this or another tested implementation when validating actual bags. |
| [rclone check](https://rclone.org/commands/rclone_check/) | Compares source and destination without changing either; supports difference reports and one-way comparison. | Use it when you need remote backends or a direct storage-to-storage check. |

Our narrower choice: preserve the two existing directory layouts. Save a resumable local hash job, transfer only a portable sender observation, and retain separate receipts for rejected and corrected deliveries. A single Python file lets the receiving custodian replay the decision from disk without installing the application. A receipt identifies content, not a legal custodian.

The application neither creates nor validates BagIt, does not implement OAIS or PREMIS, and does not introduce an archival standard. Indexing an existing bag here only treats its ordinary files as bytes. No implementation or media from the cited projects is bundled.

