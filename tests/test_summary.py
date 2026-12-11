import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from archive_handoff import cli, formats


class ManifestSummaryTests(unittest.TestCase):
    def test_counts_bytes_and_casefolded_extensions(self):
        manifest = formats.build_manifest([
            {"path": "audio/TAKE.WAV", "size": 12, "sha256": "a" * 64},
            {"path": "notes", "size": 3, "sha256": "b" * 64},
            {"path": "empty.txt", "size": 0, "sha256": "c" * 64},
        ])

        self.assertEqual(formats.manifest_summary(manifest), {
            "digest": manifest["digest"],
            "files": 3,
            "total_bytes": 15,
            "extensions": {".txt": 1, ".wav": 1, "[no extension]": 1},
        })

    def test_rejects_invalid_evidence(self):
        manifest = formats.build_manifest([])
        manifest["entries"].append({"path": "../escape", "size": 0, "sha256": "a" * 64})

        with self.assertRaises(formats.FormatError):
            formats.manifest_summary(manifest)

    def test_cli_reads_only_manifest(self):
        manifest = formats.build_manifest([
            {"path": "clip.wav", "size": 7, "sha256": "d" * 64},
        ])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.json"
            formats.write_manifest(path, manifest)
            with io.StringIO() as output:
                with contextlib.redirect_stdout(output):
                    result = cli.main(["summary", str(path)])
                payload = json.loads(output.getvalue())

        self.assertEqual(result, 0)
        self.assertEqual(payload["files"], 1)
        self.assertEqual(payload["total_bytes"], 7)
        self.assertEqual(payload["extensions"], {".wav": 1})


if __name__ == "__main__":
    unittest.main()
