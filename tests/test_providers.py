"""Providers against fake CLIs: success, failures, timeouts, selection and SSH payloads."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

import usage
from tests import fake_cli
from tests.fake_cli import EXPECTED, LEAKS


def alive(pid):
    if usage.WINDOWS:
        return False  # os.kill would terminate it on Windows; covered by POSIX runs.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # A zombie is dead for our purpose.
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return True


class Providers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="usagebar 제공자 ")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.data = self.tmp / "data"
        self.bin = self.tmp / "fake bin"
        self.fakes = fake_cli.make_all(self.bin)
        system = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")] if usage.WINDOWS else ["/usr/bin", "/bin"]
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home),
               "PATH": os.pathsep.join([str(self.bin), *system])}
        for patcher in (patch.dict(os.environ, env),
                        patch.object(usage, "DATA", self.data),
                        patch.object(usage, "HOME", self.home),
                        patch.object(usage, "CLAUDE_DIR", self.home / ".claude"),
                        patch.object(usage, "CLAUDE_STATE", (self.home / ".claude.json",)),
                        patch.object(usage, "default_locations", lambda service: [])):
            patcher.start()
            self.addCleanup(patcher.stop)

    def settings(self, services=usage.SERVICES, **extra):
        return dict(usage.default_settings(), services=list(services), **extra)

    def behave(self, **modes):
        fake_cli.set_behavior(self.bin, modes)

    def test_all_services(self):
        line, finished = usage.collect(self.settings())
        self.assertTrue(finished)
        self.assertEqual(line, " ".join(EXPECTED.values()))
        for service in usage.SERVICES:
            state = usage.last_status(service)
            self.assertIsNone(state["error"], service)
            self.assertEqual(state["source"], "PATH")
        # Fresh caches: a second tick starts no process.
        usage.collect(self.settings())
        for service in usage.SERVICES:
            self.assertEqual(len(fake_cli.calls(self.bin, service)), 1, service)

    def test_only_selected_services_run(self):
        line, _ = usage.collect(self.settings(["codex"]))
        self.assertEqual(line, EXPECTED["codex"])
        self.assertEqual(fake_cli.calls(self.bin, "claude"), [])
        self.assertEqual(fake_cli.calls(self.bin, "agy"), [])

    def test_failures_are_classified(self):
        cases = {"auth": "auth", "format": "format", "failed": "crash", "missing": None}
        for kind, mode in cases.items():
            with self.subTest(kind=kind):
                shutil.rmtree(self.data, ignore_errors=True)
                if mode is None:
                    for path in self.bin.glob("*"):
                        if path.stem in usage.SERVICES:
                            path.unlink()
                else:
                    self.behave(codex=mode, claude=mode, agy=mode)
                line, _ = usage.collect(self.settings())
                self.assertEqual(line, "CX! CL! AG! AC!")
                for service in usage.SERVICES:
                    self.assertEqual(usage.last_status(service)["error"], kind, service)

    def test_timeout_does_not_block_other_services(self):
        self.behave(codex="hang", agy="hang")
        with patch.object(usage, "PROVIDER_TIMEOUT", 1), patch.object(usage, "KILL_GRACE", 1), \
                patch.object(usage, "COLLECT_DEADLINE", 4):
            start = time.monotonic()
            line, finished = usage.collect(self.settings())
            elapsed = time.monotonic() - start
        self.assertTrue(finished)
        self.assertLess(elapsed, 4)
        self.assertEqual(line, f"CX! {EXPECTED['claude']} AG! AC!")
        self.assertEqual(usage.last_status("codex")["error"], "timeout")
        self.assertEqual(usage.last_status("agy")["error"], "timeout")
        for service in ("codex", "agy"):
            pid_file = self.bin / f"grandchild-{service}.pid"
            if pid_file.exists():
                pid = int(pid_file.read_text())
                deadline = time.monotonic() + 5
                while alive(pid) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(alive(pid), f"{service} grandchild survived")

    def test_stale_value_survives_failure(self):
        usage.collect(self.settings())
        for name in ("codex.json", "agy.json", "claude.json"):
            path = self.data / name
            if path.exists():
                os.utime(path, (1, 1))
        state = self.home / ".claude.json"
        doc = json.loads(state.read_text())
        doc["cachedUsageUtilization"]["fetchedAtMs"] = 1000
        state.write_text(json.dumps(doc))
        (self.data / "claude-refresh").unlink()
        self.behave(codex="crash", claude="crash", agy="crash")
        line, _ = usage.collect(self.settings())
        self.assertEqual(line, "CX75/40%* CL90/70%* F50%* AG50/80% AC100%*")
        for service in usage.SERVICES:
            self.assertEqual(usage.last_status(service)["error"], "failed")

    def test_corrupt_caches_are_replaced(self):
        self.data.mkdir()
        for name in ("codex.json", "agy.json", "claude.json", "status-codex.json"):
            (self.data / name).write_text("\x00garbage")
        (self.home / ".claude.json").write_text("{not json")
        line, _ = usage.collect(self.settings())
        self.assertEqual(line, " ".join(EXPECTED.values()))

    def test_sync_payload_is_the_line_only(self):
        (self.data).mkdir()
        (self.data / "hosts.json").write_text('["dev-box", "lab.example"]')
        settings = self.settings(ssh=fake_cli.ssh_command(self.bin))
        line, _ = usage.collect(settings)
        usage.sync(line, settings)
        calls = [json.loads(x) for x in (self.bin / "ssh-calls.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(c["argv"][-2] for c in calls), ["dev-box", "lab.example"])
        for call in calls:
            self.assertEqual(call["stdin"], line + "\n")
            self.assertEqual(call["argv"][-1], usage.PUBLISH)
            blob = json.dumps(call)
            for leak in LEAKS + (str(self.home), str(self.data)):
                self.assertNotIn(leak, blob)
        for leak in LEAKS:
            self.assertNotIn(leak, line)

    def test_sync_retries_after_failure(self):
        self.data.mkdir()
        (self.data / "hosts.json").write_text('["dev-box"]')
        settings = self.settings(["codex"], ssh=fake_cli.ssh_command(self.bin))
        self.behave(ssh="fail")
        usage.sync("CX75/40%", settings)
        self.assertFalse((self.data / "sent-dev-box.txt").exists())
        self.behave(ssh="ok")
        usage.sync("CX75/40%", settings)
        usage.sync("CX75/40%", settings)  # Unchanged and fresh: not sent again.
        self.assertEqual(len((self.bin / "ssh-calls.jsonl").read_text().splitlines()), 2)
        self.assertEqual((self.data / "sent-dev-box.txt").read_text(), "CX75/40%")

    def test_sync_without_hosts_is_local_only(self):
        settings = self.settings(["codex"], ssh=fake_cli.ssh_command(self.bin))
        line, _ = usage.collect(settings)
        usage.sync(line, settings)
        self.assertFalse((self.bin / "ssh-calls.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
