"""Exercise the installed command boundary and a receiver that never imports the app."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import archive_handoff

HERE = Path(__file__).resolve().parents[1]
VERIFY = HERE / "tools" / "verify_handoff.py"


class HandoffScenarios(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        self.cli("demo", "kit")

    def run_cmd(self, command, code):
        env = os.environ.copy()
        source = str(Path(archive_handoff.__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (source, env.get("PYTHONPATH", "")) if part
        )
        p = subprocess.run(command, cwd=self.home, env=env, text=True, capture_output=True)
        self.assertEqual(p.returncode, code, (command, p.stdout, p.stderr))
        return p

    def cli(self, *args, code=0):
        p = self.run_cmd([sys.executable, "-m", "archive_handoff", *args], code)
        return json.loads(p.stdout) if p.stdout else None

    def observations(self):
        self.assertEqual(self.cli("scan","kit/sender","s.db","--max-files","2")["completed"], 2)
        self.assertEqual(self.cli("status","s.db")["state"], "paused")
        self.cli("export","s.db","too-early.json",code=2)
        self.assertFalse((self.home/"too-early.json").exists())
        self.assertEqual(self.cli("resume","s.db")["state"], "complete")
        self.cli("export","s.db","kit/sender/oops.json",code=2)
        pin = self.cli("export","s.db","s.json")["digest"]
        for root, key in [("receiver-drift","r1"),("receiver-restored","r2")]:
            self.cli("scan", "kit/"+root, key+".db")
            self.cli("export", key+".db", key+".json")
        return pin

    def test_two_rounds_replay_and_tamper(self):
        def inventory():
            return {p.relative_to(self.home/"kit"): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (self.home/"kit").rglob("*") if p.is_file()}
        original = inventory()
        pin = self.observations()
        self.cli("compare","s.json","r1.json","bad-pin.json","--pin","0"*64,code=2)
        drift = self.cli("compare","s.json","r1.json","first.json","--pin",pin,code=1)
        self.assertEqual(drift["counts"],dict(matched=6,missing=1,changed=1,extra=1))
        self.cli("audit","s.json","r1.json","first.json",code=1)
        self.cli("audit","s.json","r2.json","first.json",code=2)
        ok = self.cli("compare","s.json","r2.json","second.json","--pin",pin)
        self.assertEqual(ok["counts"]["matched"], 8)
        self.cli("audit","s.json","r2.json","second.json","--pin",pin,
                 "--receipt-pin",ok["digest"],"--policy","exact")
        self.cli("audit","s.json","r2.json","second.json","--policy","allow-extra",code=2)
        self.cli("audit","s.json","r2.json","second.json","--receipt-pin","0"*64,code=2)
        review = self.cli("rounds","first.json","second.json")
        self.assertEqual(review["counts"], {"cleared":3,"introduced":0,"persistent":0})
        for phase, receipt, code in [("receiver-drift","first.json",1),("receiver-restored","second.json",0)]:
            self.run_cmd([sys.executable,"-I",str(VERIFY),"s.json","kit/"+phase,"--pin",pin,
                          "--receipt",receipt], code)
        self.cli("export","s.db","s.json",code=2)
        self.cli("demo","kit",code=2)
        self.assertEqual(original, inventory())

    def test_policy_does_not_ignore_changes(self):
        pin = self.observations()
        self.cli("compare","s.json","r1.json","extra.json","--policy","allow-extra","--pin",pin,code=1)
        self.cli("compare","s.json","r2.json","second.json")
        self.cli("rounds","extra.json","second.json",code=2)

    def test_negative_limit_cannot_create_ledger(self):
        self.cli("scan","kit/sender","bad.db","--max-files","-1",code=2)
        self.assertFalse((self.home/"bad.db").exists())

