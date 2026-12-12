"""Installer tests: TOML edits, install lifecycle, migration, rollback, restore and doctor."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import manage
import usage
from tests import fake_cli

USER_ITEM = '{ type = "command", command = \'sh "$HOME/.config/herdr/usage-bar.sh"\', interval_seconds = 30, timeout_seconds = 3 }'
LEGACY = 'tab_bar_right = [{ type = "command", command = "/usr/bin/python3 -I /old/checkout/usage.py herdr", interval_seconds = 30, timeout_seconds = 29 }]'

CONFIGS = {
    "empty file": "",
    "no ui table": "onboarding = false\n",
    "ui without tab_bar_right": '[ui]\ntab_bar_position = "top"\n',
    "multi-line array with comments": (
        'onboarding = false\n\n[ui]\n# UsageBar from Windows\ntab_bar_position = "top"\n'
        f'tab_bar_right = [ # mine\n  {USER_ITEM},\n  # clock\n  {{ type = "datetime" }},\n]\n'),
    "one-line array": f'[ui]\ntab_bar_right = [{USER_ITEM}] # keep\nx = 1\n',
    "empty array": "[ui]\ntab_bar_right = []\n",
    "crlf and comment on header": 'onboarding = false\r\n[ui] # example\r\nhost_cursor = "native"\r\n',
    "utf-8 bom": '\ufeff[ui]\ntab_bar_position = "top"\n',
    "later tables": '[ui]\nfoo = 1\n\n[keys]\nprefix = "ctrl+b"\n',
    "no trailing newline": "[ui]",
    "tricky strings": ('[ui]\ntab_bar_right = [\n  { type = "text", text = "a ] b, # c" },\n'
                       "  { type = \"text\", text = '''x\n] y''' },\n]\n"),
}

MANUAL = {
    "array of tables": '[[ui.tab_bar_right]]\ntype = "text"\ntext = "x"\n',
    "dotted key": 'ui.tab_bar_right = [{ type = "text", text = "x" }]\n',
    "inline ui table": 'ui = { tab_bar_right = [] }\n',
    "quoted key": '[ui]\n"tab_bar_right" = []\n',
}


def items(text):
    return (tomllib.loads(text.removeprefix("\ufeff")).get("ui") or {}).get("tab_bar_right") or []


class Edit(unittest.TestCase):
    def test_round_trips_restore_bytes(self):
        for name, text in CONFIGS.items():
            text = text.removeprefix("\ufeff")  # The caller strips and restores a BOM.
            with self.subTest(name):
                installed, meta = manage.edit(text, True)
                user = [i for i in items(text) if not manage.is_ours(i)]
                self.assertEqual([i for i in items(installed) if not manage.is_ours(i)], user)
                self.assertEqual(sum(map(manage.is_ours, items(installed))), 1)
                self.assertEqual(manage.edit(installed, True, record=meta)[0], installed)
                synced, _ = manage.edit(installed, True, True, record=meta)
                self.assertIn("--sync", json.dumps(items(synced)))
                self.assertEqual(manage.edit(synced, False, record=meta)[0], text)

    def test_unsafe_forms_need_manual_merge(self):
        for name, text in MANUAL.items():
            with self.subTest(name):
                self.assertRaises(manage.ManualMerge, manage.edit, text, True)
        self.assertRaises(manage.ManualMerge, manage.edit, "[ui\n", True)
        self.assertRaises(manage.ManualMerge, manage.edit, "[ui]\ntab_bar_right = 3\n", True)

    def test_legacy_entry_migrates(self):
        text = f'[ui]\n{LEGACY}\nx = 1\n'
        installed, _ = manage.edit(text, True)
        [entry] = items(installed)
        self.assertNotIn("/old/checkout", entry["command"])
        self.assertIn("UsageBar", entry["command"])
        self.assertEqual(manage.edit(installed, False)[0], "[ui]\nx = 1\n")

    def test_duplicates_collapse_to_one(self):
        old = LEGACY.removeprefix("tab_bar_right = [").removesuffix("]")
        text = f"[ui]\ntab_bar_right = [\n  {old},\n  {USER_ITEM},\n  {old},\n]\n"
        installed, _ = manage.edit(text, True)
        self.assertEqual([manage.is_ours(i) for i in items(installed)], [True, False])
        removed, _ = manage.edit(text, False)
        self.assertEqual(removed, f"[ui]\ntab_bar_right = [\n  {USER_ITEM},\n]\n")

    def test_user_empty_array_is_kept(self):
        installed, meta = manage.edit("[ui]\ntab_bar_right = []\n", True)
        self.assertFalse(meta["created_key"])
        self.assertEqual(manage.edit(installed, False, record=meta)[0], "[ui]\ntab_bar_right = []\n")

    def test_parse_command(self):
        py, script, sync = manage.parse_command("/usr/bin/python3 -I '/a b/usage.py' herdr --sync")
        self.assertEqual((py, script, sync), (Path("/usr/bin/python3"), Path("/a b/usage.py"), True))
        windows = '""C:\\Py\\python.exe" -I "C:\\Users\\u\\AppData\\Local\\UsageBar\\app\\usage.py" herdr"'
        py, script, sync = manage.parse_command(windows)
        self.assertEqual(str(script).replace("/", "\\"), "C:\\Users\\u\\AppData\\Local\\UsageBar\\app\\usage.py")
        self.assertFalse(sync)
        self.assertIsNone(manage.parse_command("echo usage.py herdr-like"))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="usagebar 설치 ")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.data = self.tmp / "data"
        self.config = self.tmp / "custom herdr" / "config.toml"
        self.bin = self.tmp / "bin"
        fake_cli.make_all(self.bin)
        self.home.mkdir()
        for patcher in (
                patch.dict(os.environ, {"HERDR_CONFIG_PATH": str(self.config), "PATH": str(self.bin),
                                        "HOME": str(self.home), "USERPROFILE": str(self.home)}),
                patch.object(usage, "DATA", self.data), patch.object(usage, "HOME", self.home),
                patch.object(usage, "CLAUDE_DIR", self.home / ".claude"),
                patch.object(usage, "CLAUDE_STATE", (self.home / ".claude.json",)),
                patch.object(usage, "default_locations", lambda service: []),
                patch.object(manage, "herdr_check", lambda path: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_manage(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = manage.main(list(argv))
        return code, out.getvalue()

    def write(self, text):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(text.encode())

    def text(self):
        return self.config.read_bytes().decode()

    def test_scenarios(self):
        (self.data).mkdir()
        (self.data / "hosts.json").write_text('["dev-box"]')
        for name, original in CONFIGS.items():
            with self.subTest(name):
                for path in list(self.data.iterdir()):
                    if path.name != "hosts.json":
                        shutil.rmtree(path) if path.is_dir() else path.unlink()
                self.write(original)
                user = [i for i in items(original) if not manage.is_ours(i)]
                code, out = self.run_manage("install", "--yes")
                self.assertEqual(code, 0, out)
                self.assertEqual(sum(map(manage.is_ours, items(self.text()))), 1)
                self.assertEqual([i for i in items(self.text()) if not manage.is_ours(i)], user)
                after_install = self.text()
                code, out = self.run_manage("install", "--yes")
                self.assertIn("Everything is up to date", out)
                self.assertEqual(self.text(), after_install)
                code, out = self.run_manage("update", "--sync", "--yes")
                self.assertEqual(code, 0, out)
                self.assertIn("--sync", json.dumps(items(self.text())))
                self.assertEqual([i for i in items(self.text()) if not manage.is_ours(i)], user)
                code, out = self.run_manage("uninstall", "--yes")
                self.assertEqual(code, 0, out)
                self.assertEqual(self.text(), original)
                self.assertFalse((self.data / "app").exists())
                self.assertTrue((self.data / "hosts.json").exists())

    def test_preview_and_selection(self):
        self.write("")
        code, out = self.run_manage("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(out.count(str(self.bin)), len(usage.SERVICES))
        self.assertIn("Selected: codex, claude, agy (auto", out)
        self.assertIn("+tab_bar_right", out)
        self.assertEqual(self.text(), "")
        self.assertFalse(self.data.exists())
        code, out = self.run_manage("install", "--services", "codex", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads((self.data / "config.json").read_text())["services"], ["codex"])
        code, out = self.run_manage("update", "--yes")
        self.assertEqual(json.loads((self.data / "config.json").read_text())["services"], ["codex"])
        code, out = self.run_manage("install", "--services", "nope", "--yes")
        self.assertEqual(code, 1)

    def test_nothing_found(self):
        for path in self.bin.iterdir():
            path.unlink()
        self.write("")
        code, out = self.run_manage("install", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("No supported CLI was found", out)
        self.assertEqual(self.text(), "")

    def test_custom_path(self):
        self.write("")
        own = fake_cli.make(self.tmp / "elsewhere", "codex")
        code, out = self.run_manage("install", "--path", f"codex={own}", "--services", "codex", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads((self.data / "config.json").read_text())["paths"]["codex"], str(own))
        self.assertIn("[custom]", out)
        code, out = self.run_manage("install", "--path", "codex=/does/not/exist", "--yes")
        self.assertEqual(code, 1)

    def test_needs_confirmation(self):
        self.write("")
        with patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            code, out = self.run_manage("install")
        self.assertEqual(code, 1)
        self.assertIn("--yes", out)
        self.assertEqual(self.text(), "")
        with patch("sys.stdin") as stdin, patch("builtins.input", return_value="n"):
            stdin.isatty.return_value = True
            code, out = self.run_manage("install")
        self.assertEqual(code, 1)
        self.assertFalse(self.data.exists())

    def test_rejected_config_rolls_back(self):
        original = CONFIGS["multi-line array with comments"]
        self.write(original)
        checks = iter([(True, "config: ok"), (False, "config: issues found")])
        with patch.object(manage, "herdr_check", lambda path: next(checks)):
            code, out = self.run_manage("install", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Every file was restored", out)
        self.assertEqual(self.text(), original)
        self.assertFalse((self.data / "app" / "usage.py").exists())
        self.assertFalse((self.data / "config.json").exists())

    def test_restore(self):
        original = CONFIGS["one-line array"]
        self.write(original)
        self.run_manage("install", "--yes")
        self.assertNotEqual(self.text(), original)
        code, out = self.run_manage("restore", "--list")
        self.assertIn(".usagebar-", out)
        code, out = self.run_manage("restore", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.text(), original)
        self.assertEqual(len(manage.backups(self.config)), 2)  # The replaced file is kept too.

    def test_backup_order(self):
        names = ["config.toml.usagebar-1765500000000000000.bak", "config.toml.usagebar-20261212114600.bak",
                 "config.toml.usagebar-20261212114600-1.bak", "config.toml.usagebar-20261212120000.bak"]
        paths = [self.tmp / n for n in names]
        self.assertEqual(sorted(reversed(paths), key=manage.backup_stamp), paths)

    def test_manual_merge_still_installs_runtime(self):
        original = MANUAL["array of tables"]
        self.write(original)
        code, out = self.run_manage("install", "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("Merge this value into tab_bar_right", out)
        self.assertEqual(self.text(), original)
        self.assertTrue((self.data / "app" / "usage.py").exists())
        code, out = self.run_manage("uninstall", "--yes")
        self.assertEqual(self.text(), original)

    def test_legacy_install_migrates(self):
        original = f"[ui]\n{LEGACY}\n"
        self.write(original)
        claude = self.home / ".claude" / "settings.json"
        claude.parent.mkdir()
        claude.write_text(json.dumps({"statusLine": {"type": "command",
                                                     "command": "/usr/bin/python3 -I /old/checkout/usage.py status"}}))
        code, out = self.run_manage("install", "--yes")
        self.assertEqual(code, 0, out)
        [entry] = items(self.text())
        self.assertIn(str(self.data / "app" / "usage.py"), entry["command"])
        self.assertIn((self.data / "app" / "usage.py").as_posix(), claude.read_text())
        migrated = self.text()
        code, out = self.run_manage("install", "--yes")
        self.assertIn("Everything is up to date", out)
        (self.data / "hosts.json").write_text('["dev-box"]')
        code, out = self.run_manage("update", "--sync", "--yes")
        self.assertEqual(code, 0, out)
        [entry] = items(self.text())
        self.assertTrue(manage.parse_command(entry["command"])[2])
        self.assertNotEqual(self.text(), migrated)
        code, out = self.run_manage("uninstall", "--yes")
        self.assertEqual(self.text(), "[ui]\n")
        self.assertNotIn("statusLine", json.loads(claude.read_text()))

    @unittest.skipIf(usage.WINDOWS, "symlinks need privileges on Windows")
    def test_symlinked_config_is_refused(self):
        target = self.tmp / "dotfiles" / "config.toml"
        target.parent.mkdir()
        target.write_text("")
        self.config.parent.mkdir(parents=True)
        self.config.symlink_to(target)
        code, out = self.run_manage("install", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("HERDR_CONFIG_PATH", out)

    def test_purge(self):
        self.write("")
        self.run_manage("install", "--yes")
        (self.data / "hosts.json").write_text('["dev-box"]')
        code, out = self.run_manage("uninstall", "--purge", "--yes")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.data.exists())

    def test_purge_preserves_unrelated_files_and_commands(self):
        original = '[ui]\ntab_bar_right = [{type="command", command="echo usage.py herdr"}]\n'
        self.write(original)
        self.assertEqual(self.run_manage("install", "--yes")[0], 0)
        note = self.data / "app" / "notes.txt"
        note.write_text("mine")
        self.assertEqual(self.run_manage("uninstall", "--purge", "--yes")[0], 0)
        self.assertEqual(note.read_text(), "mine")
        self.assertEqual(self.text(), original)
        self.assertFalse(usage.is_our_statusline({"type": "command", "command": "echo usage.py status"}))

    def test_doctor(self):
        code, out = self.run_manage("doctor")
        self.assertEqual(code, 1)
        self.assertIn("Herdr config not found", out)
        self.write("")
        self.data.mkdir()
        (self.data / "hosts.json").write_text('["secret-lab-host"]')
        self.run_manage("install", "--yes", "--sync")
        usage.record("claude", None, "auth")
        code, out = self.run_manage("doctor")
        self.assertIn("claude reports that it is not signed in", out)
        self.assertIn("Action: Sign in to Claude Code", out)
        self.assertIn("secret-lab-host", out)
        code, out = self.run_manage("doctor", "--redact")
        self.assertNotIn("secret-lab-host", out)
        self.assertNotIn(str(self.home), out)
        self.assertIn("<ssh-host-1>", out)
        self.assertEqual(out.count("problem(s)"), 1)
        usage.record("claude", None)
        for path in self.bin.iterdir():
            if path.stem == "agy":
                path.unlink()
        code, out = self.run_manage("doctor")
        self.assertIn("agy is not installed or not found", out)
        self.assertIn("--path agy=PATH", out)

    def test_doctor_reports_legacy_entry_and_moved_checkout(self):
        self.write(f"[ui]\n{LEGACY}\n")
        code, out = self.run_manage("doctor")
        self.assertIn("The script in the Herdr entry no longer exists", out)


if __name__ == "__main__":
    unittest.main()
