"""Unit tests for the runtime: formatting, caches, settings, discovery and SSH."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import usage
import manage


class Isolated(unittest.TestCase):
    """Run with a private data folder and Claude folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="usagebar test ")).resolve()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        self.data.mkdir()
        for name, value in (("DATA", self.data), ("CLAUDE_DIR", self.tmp / ".claude"),
                            ("CLAUDE_STATE", (self.tmp / ".claude.json",))):
            patcher = patch.object(usage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.until = int(time.time()) + 86400


class Formatting(Isolated):
    def test_compact_pair(self):
        self.assertEqual(usage.compact_pair("--", "77%"), "77%")
        self.assertEqual(usage.compact_pair("0%", "77%"), "0/77%")
        self.assertEqual(usage.compact_pair("0%", "--"), "0%/--")
        self.assertEqual(usage.compact_pair("--", "--"), "--")

    def test_week_only(self):
        d = {"primary": {"windowDurationMins": 10080, "usedPercent": 22, "resetsAt": self.until},
             "secondary": None}
        self.assertEqual(usage.normalize(d), {"10080": [22, self.until]})
        self.assertEqual(usage.normalize({"primary": "weird"}), {})

    def test_remaining(self):
        self.assertEqual([usage.remaining(n) for n in (0, 22, 80, 95, 100)], [100, 78, 20, 5, 0])

    def test_invalid(self):
        for value in [-1, 101, True, float("nan"), None, "27"]:
            self.assertIsNone(usage.window(value, self.until))
        self.assertIsNone(usage.window(50, time.time() - 1))
        self.assertEqual(usage.claude_limits({}), {})

    def test_zero_unavailable_and_stale(self):
        path = self.data / "codex.json"
        self.assertEqual(usage.codex_item(), "CX--")
        path.write_text(json.dumps({"10080": [100, self.until], "300": [100, self.until]}))
        self.assertEqual(usage.codex_item(), "CX0/0%")  # A real zero stays visible.
        path.write_text(json.dumps({"10080": [22, self.until], "300": [100, 1]}))
        self.assertEqual(usage.codex_item(), "CX78%")  # An expired 5h window disappears.
        os.utime(path, (1, 1))
        self.assertEqual(usage.codex_item(), "CX78%*")
        path.write_text("not json")
        self.assertEqual(usage.codex_item(), "CX--")

    def test_failure_marker(self):
        self.assertEqual(usage.render("codex"), "CX--")
        usage.record("codex", None, "missing")
        self.assertEqual(usage.render("codex"), "CX!")
        self.assertEqual(usage.render("agy"), "AG-- AC--")
        usage.record("agy", None, "timeout")
        self.assertEqual(usage.render("agy"), "AG! AC!")
        (self.data / "codex.json").write_text(json.dumps({"10080": [22, self.until]}))
        os.utime(self.data / "codex.json", (1, 1))
        self.assertEqual(usage.render("codex"), "CX78%*")  # A stale value beats the marker.
        usage.record("codex", None)
        self.assertFalse(usage.failing("codex"))

    def test_claude_cache_merge(self):
        path = self.data / "claude.json"
        self.assertEqual(usage.claude_item(), "CL--")
        path.write_text(json.dumps({"10080": [68, self.until], "300": [35, self.until]}))
        self.assertEqual(usage.claude_item(), "CL65/32%")

    def test_fable(self):
        reset = usage.datetime.fromtimestamp(self.until).isoformat()
        limits = {"five_hour": {"utilization": 12, "resets_at": reset},
                  "seven_day": {"utilization": 69, "resets_at": reset},
                  "limits": [{"kind": "weekly_scoped", "percent": 67, "resets_at": reset,
                              "scope": {"model": {"display_name": "Fable"}}}]}
        record = {"fetchedAtMs": time.time() * 1000, "utilization": limits}
        (self.tmp / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": record}))
        self.assertEqual(usage.claude_item(), "CL88/31% F33%")
        record["accountUuid"] = "someone-else"
        (self.tmp / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": record}))
        self.assertEqual(usage.claude_item(), "CL--")
        (self.tmp / ".claude.json").write_text("{broken")
        self.assertEqual(usage.claude_item(), "CL--")

    def test_agy(self):
        buckets = [{"id": "gemini-weekly", "remaining_fraction": 0.99904},
                   {"id": "gemini-5h", "remaining_fraction": 0},
                   {"id": "3p-5h", "remaining_fraction": 1},
                   {"id": "3p-weekly", "remaining_fraction": 0.45, "reset_time": "2020-01-01T00:00:00Z"}]
        limits = usage.agy_limits({"command": {"data": {"groups": [{"buckets": buckets}]}}})
        self.assertEqual(usage.agy_summary(limits), "AG0/99.9% AC100%/--")
        (self.data / "agy.json").write_text(json.dumps(limits))
        self.assertEqual(usage.agy_item(), "AG0/99.9% AC100%/--")
        os.utime(self.data / "agy.json", (1, 1))
        self.assertEqual(usage.agy_item(), "AG0/99.9% AC100%/--*")
        self.assertEqual(usage.agy_summary({"gemini-5h": "bad"}), "AG-- AC--")

    def test_refresh_uses_cache(self):
        found = usage.Found(sys.executable, "PATH")
        with patch.object(usage, "codex") as read:
            read.return_value = {"10080": [22, self.until]}
            self.assertTrue(usage.refresh_codex(found))
            self.assertFalse(usage.refresh_codex(found))
            read.assert_called_once()
            os.utime(self.data / "codex.json", (1, 1))
            usage.refresh_codex(found)
            self.assertEqual(read.call_count, 2)
            (self.data / "codex.json").write_text("invalid")
            usage.refresh_codex(found)
            self.assertEqual(read.call_count, 3)
            os.utime(self.data / "codex.json", (1, 1))
            read.side_effect = usage.ProviderError("timeout")
            usage.refresh("codex", dict(usage.default_settings(), paths={"codex": sys.executable}))
            self.assertEqual(usage.last_status("codex")["error"], "timeout")
            self.assertEqual(usage.render("codex"), "CX78%*")

    def test_time_budget(self):
        # Herdr kills the command at timeout_seconds; keep 3 s for interpreter start-up.
        self.assertLessEqual(usage.COLLECT_DEADLINE + usage.SSH_TIMEOUT + 3, usage.HERDR_TIMEOUT)
        self.assertIn(f"timeout_seconds = {usage.HERDR_TIMEOUT}", manage.entry_table(False))


class Settings(Isolated):
    def write(self, value):
        (self.data / "config.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def test_defaults_and_validation(self):
        self.assertEqual(usage.load_settings(), (usage.default_settings(), None))
        self.write({"services": ["agy", "codex"], "paths": {"codex": "/x/codex"}})
        settings, problem = usage.load_settings()
        self.assertIsNone(problem)
        self.assertEqual(settings["services"], ["codex", "agy"])
        for bad in ("{", "[]", {"services": []}, {"services": ["gemini"]},
                    {"services": ["codex", "codex"]}, {"paths": {"codex": 1}},
                    {"detected": {"other": "/x"}}, {"ssh": ""}):
            self.write(bad)
            settings, problem = usage.load_settings()
            self.assertTrue(problem, bad)
            self.assertEqual(settings["services"], list(usage.SERVICES))


class Discovery(Isolated):
    def exe(self, folder, name):
        path = self.tmp / folder / (name + (".exe" if usage.WINDOWS else ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        path.chmod(0o755)
        return path

    def test_search_order(self):
        custom = self.exe("custom", "codex")
        on_path = self.exe("on path", "codex")
        default = self.exe("default", "codex")
        pinned = self.exe("pinned", "codex")
        settings = dict(usage.default_settings(), paths={"codex": str(custom)},
                        detected={"codex": str(pinned)})
        with patch.dict(os.environ, {"PATH": str(on_path.parent)}), \
                patch.object(usage, "default_locations", lambda s: [default]):
            self.assertEqual(usage.find("codex", settings).source, "custom")
            settings["paths"] = {"codex": str(self.tmp / "gone")}
            self.assertEqual(usage.find("codex", settings).source, "PATH")
            on_path.unlink()
            self.assertEqual(usage.find("codex", settings).path, usage.stable(default))
            default.unlink()
            self.assertEqual(usage.find("codex", settings).source, "install")
            pinned.unlink()
            self.assertIsNone(usage.find("codex", settings))

    @unittest.skipIf(usage.WINDOWS, "symlinks need privileges on Windows")
    def test_stable_path_keeps_runtime_folder(self):
        real = self.tmp / "node-versions/v1/bin"
        real.mkdir(parents=True)
        (real / "node").write_text("")
        script = self.tmp / "node-versions/v1/lib/codex.js"
        script.parent.mkdir(parents=True)
        script.write_text("")
        (real / "codex").symlink_to(script)
        shell = self.tmp / "multishell-123"
        shell.symlink_to(real)
        found = usage.stable(shell / "codex")
        self.assertEqual(found, real.resolve() / "codex")  # Next to node, not the .js file.


class Remote(Isolated):
    def test_remote_hosts(self):
        path = self.data / "hosts.json"
        self.assertEqual(usage.remote_hosts(), ())
        path.write_text('["dev-box", "dev-box", "lab.example"]')
        self.assertEqual(usage.remote_hosts(), ("dev-box", "lab.example"))
        for invalid in ('["-V"]', '["../host"]', '["two words"]', '{}', '[1]', 'bad'):
            path.write_text(invalid)
            self.assertRaises(ValueError, usage.remote_hosts)

    def test_publish(self):
        with patch.object(subprocess, "run") as run:
            usage.publish("dev-box", "CX77%")
            usage.publish("dev-box", "CX77%")
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["input"], b"CX77%\n")
            self.assertEqual(run.call_args.args[0][-2:], ["dev-box", usage.PUBLISH])
            run.side_effect = subprocess.TimeoutExpired("ssh", 5)
            usage.publish("dev-box", "CX76%")
            self.assertEqual((self.data / "sent-dev-box.txt").read_text(), "CX77%")
            run.side_effect = None
            usage.publish("dev-box", "CX76%")
            self.assertEqual((self.data / "sent-dev-box.txt").read_text(), "CX76%")
            os.utime(self.data / "sent-dev-box.txt", (1, 1))
            usage.publish("dev-box", "CX76%")
            self.assertEqual(run.call_count, 4)


class ClaudeStatusLine(Isolated):
    def test_config_and_status(self):
        config = self.tmp / ".claude/settings.json"
        config.parent.mkdir()
        config.write_text('{"theme":"dark"}')
        usage.configure(True)
        usage.configure(True)
        cmd = json.loads(config.read_text())["statusLine"]["command"]
        d = {"rate_limits": {"five_hour": {"used_percentage": 0, "resets_at": self.until},
                             "seven_day": {"used_percentage": 81, "resets_at": self.until}},
             "session_id": "ignore-me"}
        temp = str(self.tmp)
        result = subprocess.run(shlex.split(cmd), env=dict(os.environ, LOCALAPPDATA=temp, XDG_DATA_HOME=temp),
                                input=json.dumps(d), text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), "5h 100% left  7d 19% left")
        self.assertEqual(json.loads((self.tmp / "UsageBar/claude.json").read_text()),
                         {"300": [0, self.until], "10080": [81, self.until]})
        usage.configure(False)
        self.assertEqual(json.loads(config.read_text()), {"theme": "dark"})
        config.write_text('{"statusLine":{"command":"other"}}')
        self.assertRaises(ValueError, usage.configure, True)

    def test_legacy_hook_is_migrated(self):
        config = self.tmp / ".claude/settings.json"
        config.parent.mkdir()
        old = {"type": "command", "command": "/usr/bin/python3 -I /old/checkout/usage.py status"}
        config.write_text(json.dumps({"statusLine": old}))
        script = self.data / "app/usage.py"
        _, _, after = usage.statusline_edit(True, script, migrate_only=True)
        self.assertIn(script.as_posix(), json.loads(after)["statusLine"]["command"])
        config.write_text('{"statusLine":{"type":"command","command":"my-own-line"}}')
        self.assertIsNone(usage.statusline_edit(True, script, migrate_only=True)[2])


if __name__ == "__main__":
    unittest.main()
