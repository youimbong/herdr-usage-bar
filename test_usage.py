import json
import os
import shlex
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import usage
import manage


class Tests(unittest.TestCase):
    def test_install_round_trip(self):
        original = 'onboarding = false\r\n[ui] # example\r\nhost_cursor = "native"\r\n'
        installed = manage.edit(original, True)
        self.assertEqual(manage.edit(installed, True), installed)
        synced = manage.edit(installed, True, True)
        self.assertIn("--sync", synced)
        self.assertEqual(manage.edit(synced, False), original)
        custom = "[ui]\ntab_bar_right = []\n"
        self.assertRaises(ValueError, manage.edit, custom, True)
        self.assertEqual(manage.edit(custom, False), custom)
        self.assertIn("[ui]", manage.edit("", True))

    def test_remote_hosts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(usage, "DATA", Path(tmp)):
            path = Path(tmp) / "hosts.json"
            self.assertEqual(usage.remote_hosts(), ())
            path.write_text('["dev-box", "dev-box", "lab.example"]')
            self.assertEqual(usage.remote_hosts(), ("dev-box", "lab.example"))
            for invalid in ('["-V"]', '["../host"]', '["two words"]', '{}', '[1]', 'bad'):
                path.write_text(invalid)
                self.assertRaises(ValueError, usage.remote_hosts)

    def test_publish(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(usage, "DATA", Path(tmp)), patch.object(subprocess, "run") as run:
            usage.publish("dev-box", "CX77%")
            usage.publish("dev-box", "CX77%")
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["input"], b"CX77%\n")
            run.side_effect = subprocess.TimeoutExpired("ssh", 5)
            usage.publish("dev-box", "CX76%")
            self.assertEqual((Path(tmp)/"sent-dev-box.txt").read_text(), "CX77%")
            run.side_effect = None
            usage.publish("dev-box", "CX76%")
            self.assertEqual((Path(tmp)/"sent-dev-box.txt").read_text(), "CX76%")
            os.utime(Path(tmp)/"sent-dev-box.txt", (1, 1))
            usage.publish("dev-box", "CX76%")
            self.assertEqual(run.call_count, 4)

    def setUp(self):
        self.until = int(time.time())+86400

    def test_agy(self):
        buckets = [{"id": "gemini-weekly", "remaining_fraction": 0.99904},
                   {"id": "gemini-5h", "remaining_fraction": 0},
                   {"id": "3p-5h", "remaining_fraction": 1},
                   {"id": "3p-weekly", "remaining_fraction": 0.45,
                    "reset_time": "2020-01-01T00:00:00Z"}]
        payload = {"command": {"data": {"groups": [{"buckets": buckets}]}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(usage, "AGY_CACHE", Path(tmp)/"agy.json"), patch.object(subprocess, "run") as run:
            run.return_value.stdout = json.dumps(payload)
            text = "AG0/99.9% AC100%/--"
            self.assertEqual(usage.agy_item(), text)
            self.assertEqual(usage.agy_item(), text)
            run.assert_called_once()
            os.utime(usage.AGY_CACHE, (1, 1))
            run.side_effect = OSError()
            self.assertEqual(usage.agy_item(), text + "*")

    def test_compact_pair(self):
        self.assertEqual(usage.compact_pair("--", "77%"), "77%")
        self.assertEqual(usage.compact_pair("0%", "77%"), "0/77%")
        self.assertEqual(usage.compact_pair("0%", "--"), "0%/--")

    def test_week_only(self):
        d = {"primary": {"windowDurationMins": 10080, "usedPercent": 22,
                         "resetsAt": self.until}, "secondary": None}
        self.assertEqual(usage.normalize(d), {"10080": [22, self.until]})

    def test_remaining(self):
        self.assertEqual([usage.remaining(n) for n in (0, 22, 80, 95, 100)], [100, 78, 20, 5, 0])

    def test_herdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "limits.json"
            self.assertEqual(usage.herdr_item("Claude", path), "CL--")
            path.write_text(json.dumps({"10080": [68, self.until], "300": [35, self.until]}))
            self.assertEqual(usage.herdr_item("Claude", path), "CL65/32%")
            path.write_text(json.dumps({"10080": [22, self.until], "300": [100, 1]}))
            with patch.object(usage, "CODEX_CACHE", path):
                self.assertEqual(usage.herdr_item("Codex", path), "CX78%")
                os.utime(path, (1, 1))
                self.assertEqual(usage.herdr_item("Codex", path), "CX78%*")

    def test_fable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "claude.json"
            reset = usage.datetime.fromtimestamp(self.until).isoformat()
            limits = {"five_hour": {"utilization": 12, "resets_at": reset},
                      "seven_day": {"utilization": 69, "resets_at": reset},
                      "limits": [{"kind": "weekly_scoped", "percent": 67, "resets_at": reset,
                                  "scope": {"model": {"display_name": "Fable"}}}]}
            record = {"fetchedAtMs": time.time()*1000, "utilization": limits}
            (Path(tmp)/".claude.json").write_text(json.dumps({"cachedUsageUtilization": record}))
            with patch.object(usage, "CONFIG", Path(tmp)/".claude/settings.json"), patch.object(usage, "CACHE", path):
                self.assertEqual(usage.herdr_item("Claude", path), "CL88/31% F33%")

    def test_invalid(self):
        for value in [-1, 101, True, float("nan"), None, "27"]:
            self.assertIsNone(usage.window(value, self.until))
        self.assertIsNone(usage.window(50, time.time()-1))
        self.assertEqual(usage.claude_limits({}), {})

    def test_config_and_status(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)/"settings.json"
            config.write_text('{"theme":"dark"}')
            with patch.object(usage, "CONFIG", config):
                usage.configure(True)
                usage.configure(True)
                cmd = json.loads(config.read_text())["statusLine"]["command"]
                d = {"rate_limits": {"five_hour": {"used_percentage": 0, "resets_at": self.until},
                                     "seven_day": {"used_percentage": 81, "resets_at": self.until}},
                     "session_id": "ignore-me"}
                result = subprocess.run(shlex.split(cmd), env=dict(os.environ, LOCALAPPDATA=temp, XDG_DATA_HOME=temp),
                                        input=json.dumps(d), text=True, capture_output=True, check=True)
                self.assertEqual(result.stdout.strip(), "5h 100% left  7d 19% left")
                self.assertEqual(json.loads((Path(temp)/"UsageBar/claude.json").read_text()),
                                 {"300": [0, self.until], "10080": [81, self.until]})
                usage.configure(False)
                self.assertEqual(json.loads(config.read_text()), {"theme":"dark"})
                config.write_text('{"statusLine":{"command":"other"}}')
                self.assertRaises(ValueError, usage.configure, True)

    def test_herdr_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "codex.json"
            with patch.object(usage, "CODEX_CACHE", path), patch.object(usage, "codex") as read:
                read.return_value = {"10080": [22, self.until]}
                usage.refresh_codex()
                usage.refresh_codex()
                read.assert_called_once()
                os.utime(path, (1, 1))
                usage.refresh_codex()
                self.assertEqual(read.call_count, 2)
                path.write_text("invalid")
                usage.refresh_codex()
                self.assertEqual(read.call_count, 3)
                os.utime(path, (1, 1))
                read.side_effect = RuntimeError("offline")
                with self.assertRaises(RuntimeError):
                    usage.refresh_codex()
                self.assertEqual(usage.herdr_item("Codex", path), "CX78%*")


if __name__ == "__main__":
    unittest.main()
