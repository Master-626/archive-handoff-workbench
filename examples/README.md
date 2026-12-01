# Saltline accession SL-017

Run `ahw demo Saltline` in an empty working location. Three new directories simulate a sender, an incomplete/changed delivery and a corrected delivery. The WAV contains a synthetic calibration tone, not a person's voice. The sender includes a non-ASCII filename and a zero-length file. Re-running the generator at an existing destination is refused.

The files in [evidence](evidence/) are the actual output of the two-round exercise in the README, not handcrafted verdicts. Use the source checkout and the fixture to replay the public example without installing the workbench on the receiving machine:

```sh
python tools/verify_handoff.py examples/evidence/sender.json Saltline/receiver-drift --receipt examples/evidence/round-1.receipt.json --policy exact --details
python tools/verify_handoff.py examples/evidence/sender.json Saltline/receiver-restored --receipt examples/evidence/round-2.receipt.json --policy exact --details
```

Expect exit codes **1 and 0**. For identity checking supply the sender pin obtained separately. Argument order matters: the manifest is the expectation, the directory is the new observation. The corrected directory stands in for a separately redelivered disk, not a repair operation performed by the software.

