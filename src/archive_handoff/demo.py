"""Synthetic Saltline field-recording accession. No real donor data or media."""
import io
import json
import wave
from pathlib import Path


def _tone():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        # One second of a quiet, deterministic square-wave calibration tone.
        wav.writeframes(bytes(144 if i % 64 < 32 else 112 for i in range(8000)))
    return buf.getvalue()


def create_demo(destination):
    """Create three new fixture trees; never open a pre-existing file for writing."""
    base = Path(destination)
    base.mkdir(exist_ok=False)
    rows = {
        "accession.json": json.dumps({"collection": "Saltline", "accession": "SL-017",
                                      "type": "synthetic training accession"},
                                     sort_keys=True).encode() + b"\n",
        "audio/slate.wav": _tone(),
        "catalog/reels.tsv": b"reel\tlocation\tstatus\n017\tEstuary station\tcatalogued\n",
        "docs/field-notes.txt": b"Station 17: one calibration tone. No personal recordings.\n",
        "docs/transcript.txt": b"[00:00] Calibration tone begins.\n[00:01] End.\n",
        "maps/station.svg": b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><path d="M0 70Q35 5 60 60T100 15" fill="none" stroke="navy"/></svg>\n',
        "metadata/潮汐.txt": "Synthetic estuary index / 潮汐观测。\n".encode(),
        "notes/blank-slip.txt": b"",
    }
    for label in ("sender", "receiver-drift", "receiver-restored"):
        content = dict(rows)
        if label == "receiver-drift":
            del content["docs/transcript.txt"]
            content["catalog/reels.tsv"] = content["catalog/reels.tsv"].replace(b"017", b"071")
            content["incoming/transfer-note.txt"] = b"Unlisted staging note.\n"
        for name, data in content.items():
            path = base / label / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
    (base / "evidence").mkdir()
    return {"fixture": "Saltline SL-017", "sender": "sender", "first_delivery": "receiver-drift",
            "second_delivery": "receiver-restored", "workspace": "evidence"}

