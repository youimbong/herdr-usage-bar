"""End to end: a clean home with spaces and Korean in its paths, real shells, fake CLIs.

Covers install from a checkout that is then deleted, the command Herdr runs,
service selection, doctor, uninstall, SSH delivery to a receiver and the
receiver's stale marker. Set USAGEBAR_SLOW_TESTS=1 to also run the real
29-second time budget with hanging CLIs.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest

import usage
from tests import fake_cli
from tests.fake_cli import EXPECTED, LEAKS

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"


class Machine(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="usagebar e2e ")).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.home = self.base / "사용자 홈"
        self.home.mkdir()
        self.bin = self.base / "fake bin"
        self.fakes = fake_cli.make_all(self.bin)
        self.config = self.base / "herdr 설정" / "config.toml"
        self.checkout = self.base / "체크아웃 copy"
        self.checkout.mkdir()
        for name in ("usage.py", "manage.py"):
            shutil.copy2(ROOT / name, self.checkout / name)
        if WINDOWS:
            root = os.environ.get("SystemRoot", r"C:\Windows")
            system = [str(Path(root) / "System32"), root]
        else:
            system = ["/usr/bin", "/bin"]
        env = {k: v for k, v in os.environ.items()
               if k not in ("XDG_DATA_HOME", "CLAUDE_CONFIG_DIR", "HERDR_CONFIG_PATH")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                   LOCALAPPDATA=str(self.home / "AppData" / "Local"),
                   APPDATA=str(self.home / "AppData" / "Roaming"),
                   HERDR_CONFIG_PATH=str(self.config),
                   PATH=os.pathsep.join([str(self.bin), *system]))
        self.env = env
        self.data = (self.home / "AppData/Local/UsageBar" if WINDOWS
                     else self.home / ".local/share/UsageBar")

    def manage(self, *args, script=None, check=True):
        proc = subprocess.run([sys.executable, str(script or self.checkout / "manage.py"), *args],
                              env=self.env, cwd=self.base, capture_output=True, text=True,
                              encoding="utf-8", stdin=subprocess.DEVNULL)
        if check and proc.returncode:
            self.fail(f"manage {args} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
        return proc

    def entry_command(self):
        items = tomllib.loads(self.config.read_text(encoding="utf-8"))["ui"]["tab_bar_right"]
        [ours] = [item for item in items if "usage.py" in item.get("command", "")]
        return ours["command"]

    def herdr_run(self, timeout=60):
        """Run the entry the way Herdr does: /bin/sh -c, or cmd.exe /d /c on Windows."""
        command = self.entry_command()
        if WINDOWS:
            args = f'{os.environ.get("ComSpec", "cmd.exe")} /d /c {command}'
        else:
            args = ["/bin/sh", "-c", command]
        start = time.monotonic()
        proc = subprocess.run(args, env=self.env, cwd=self.base, capture_output=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        self.elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.decode("utf-8").strip()


class EndToEnd(Machine):
    def test_install_move_select_doctor_uninstall(self):
        original = '[ui]\ntab_bar_right = [\n  { type = "datetime" },\n]\n'
        self.config.parent.mkdir()
        self.config.write_text(original, encoding="utf-8")
        preview = self.manage("install", "--dry-run").stdout
        self.assertIn("Selected: codex, claude, agy", preview)
        self.assertEqual(self.config.read_text(encoding="utf-8"), original)
        self.manage("install", "--yes")
        shutil.rmtree(self.checkout)  # The entry must not depend on the checkout.

        line = self.herdr_run()
        self.assertEqual(line, " ".join(EXPECTED.values()))
        for leak in LEAKS:
            self.assertNotIn(leak, line)

        installed = self.data / "app" / "manage.py"
        for name in ("calls-claude.log", "calls-agy.log"):
            (self.bin / name).unlink()
        out = self.manage("install", "--services", "codex", "--yes", script=installed).stdout
        self.assertIn("Selected: codex (explicit", out)
        self.assertEqual(self.herdr_run(), EXPECTED["codex"])
        self.assertEqual(fake_cli.calls(self.bin, "claude"), [])
        self.assertEqual(fake_cli.calls(self.bin, "agy"), [])

        doctor = self.manage("doctor", script=installed, check=False)
        self.assertEqual(doctor.returncode, 0, doctor.stdout)
        self.assertIn("No problems found.", doctor.stdout)
        redacted = self.manage("doctor", "--redact", script=installed, check=False).stdout
        self.assertNotIn(str(self.home), redacted)

        self.manage("uninstall", "--yes", script=installed)
        self.assertEqual(self.config.read_text(encoding="utf-8"), original)
        self.assertFalse((self.data / "app").exists())

    def test_missing_cli_is_explained(self):
        self.manage("install", "--services", "codex,agy", "--yes")
        (self.bin / ("agy.cmd" if WINDOWS else "agy")).unlink()
        self.assertEqual(self.herdr_run(), f"{EXPECTED['codex']} AG! AC!")
        doctor = self.manage("doctor", check=False)
        self.assertEqual(doctor.returncode, 1)
        self.assertIn("agy is not installed or not found", doctor.stdout)

    @unittest.skipIf(WINDOWS, "the receiver needs a POSIX shell")
    def test_ssh_delivery_to_receiver(self):
        remote = self.base / "원격 홈"
        target = remote / ".config" / "herdr"
        target.mkdir(parents=True)
        shutil.copy2(ROOT / "usage-bar.sh", target / "usage-bar.sh")
        fake_cli.set_behavior(self.bin, {"remote_home": str(remote)})
        self.manage("install", "--yes")
        settings = json.loads((self.data / "config.json").read_text())
        settings["ssh"] = fake_cli.ssh_command(self.bin)
        (self.data / "config.json").write_text(json.dumps(settings))
        (self.data / "hosts.json").write_text('["dev-box"]')
        self.manage("install", "--sync", "--yes")
        self.assertTrue(self.entry_command().endswith("herdr --sync"))
        line = self.herdr_run()
        delivered = (target / "usage-bar.txt").read_text(encoding="utf-8")
        self.assertEqual(delivered, line + "\n")
        [call] = [json.loads(x) for x in (self.bin / "ssh-calls.jsonl").read_text().splitlines()]
        self.assertEqual(call["stdin"], line + "\n")
        for leak in LEAKS + (str(self.home),):
            self.assertNotIn(leak, json.dumps(call))
        receiver = ["sh", str(target / "usage-bar.sh")]
        env = dict(self.env, HOME=str(remote))
        self.assertEqual(subprocess.run(receiver, env=env, capture_output=True, text=True).stdout.strip(), line)
        old = time.time() - 11 * 60
        os.utime(target / "usage-bar.txt", (old, old))
        self.assertEqual(subprocess.run(receiver, env=env, capture_output=True, text=True).stdout.strip(),
                         line + " *")


@unittest.skipIf(WINDOWS, "the receiver needs a POSIX shell")
class Receiver(unittest.TestCase):
    def test_receiver_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = dict(os.environ, HOME=tmp)
            script = ROOT / "usage-bar.sh"

            def show():
                return subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True).stdout.strip()

            self.assertEqual(show(), "UsageBar --")
            herdr = home / ".config/herdr"
            herdr.mkdir(parents=True)
            publish = subprocess.run(["sh", "-c", usage.PUBLISH], input=b"CX1%\n", env=env)
            self.assertNotEqual(publish.returncode, 0)  # No receiver installed: nothing written.
            self.assertFalse((herdr / "usage-bar.txt").exists())
            shutil.copy2(script, herdr / "usage-bar.sh")
            subprocess.run(["sh", "-c", usage.PUBLISH], input=b"CX1%\n", env=env, check=True)
            self.assertEqual(show(), "CX1%")
            old = time.time() - 650
            os.utime(herdr / "usage-bar.txt", (old, old))
            self.assertEqual(show(), "CX1%")
            old = time.time() - 661
            os.utime(herdr / "usage-bar.txt", (old, old))
            self.assertEqual(show(), "CX1% *")
            self.assertEqual(oct((herdr / "usage-bar.txt").stat().st_mode & 0o777), "0o600")


@unittest.skipUnless(os.environ.get("USAGEBAR_SLOW_TESTS"), "set USAGEBAR_SLOW_TESTS=1")
class TimeBudget(Machine):
    def test_hanging_clis_finish_inside_herdr_timeout(self):
        self.manage("install", "--yes")
        settings = json.loads((self.data / "config.json").read_text())
        settings["ssh"] = fake_cli.ssh_command(self.bin)
        (self.data / "config.json").write_text(json.dumps(settings))
        (self.data / "hosts.json").write_text('["dev-box"]')
        self.manage("install", "--sync", "--yes")
        fake_cli.set_behavior(self.bin, {"codex": "hang", "agy": "hang"})
        line = self.herdr_run(timeout=usage.HERDR_TIMEOUT + 10)
        self.assertLess(self.elapsed, usage.HERDR_TIMEOUT)
        self.assertEqual(line, f"CX! {EXPECTED['claude']} AG! AC!")


if __name__ == "__main__":
    unittest.main()
