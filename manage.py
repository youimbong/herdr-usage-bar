"""Install or remove the Herdr tab entry without replacing other settings."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import time
import tomllib

import usage


def entry(sync):
    python = Path(sys.executable).resolve()
    script = Path(__file__).resolve().with_name("usage.py")
    if usage.WINDOWS:
        if any(c in str(p) for p in (python, script) for c in "%!"):
            raise ValueError("Choose paths without % or ! for Windows cmd.exe")
        args = f'"{python}" -I "{script}" herdr' + (" --sync" if sync else "")
        # Herdr passes a command string to cmd.exe /d /c on Windows.
        command = json.dumps(f'"{args}"', ensure_ascii=False)
    else:
        args = [str(python), "-I", str(script), "herdr"]
        if sync:
            args.append("--sync")
        command = json.dumps(shlex.join(args), ensure_ascii=False)
    return (f'tab_bar_right = [{{ type = "command", command = {command}, '
            'interval_seconds = 30, timeout_seconds = 29 }]')


def edit(text, install, sync=False):
    config = tomllib.loads(text)
    ui = config.get("ui", {})
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    ours = (entry(False), entry(True))
    matches = [i for i, line in enumerate(lines) if line.strip() in ours]
    if matches:
        if len(matches) != 1 or ui.get("tab_bar_right") != tomllib.loads(
                lines[matches[0]])["tab_bar_right"]:
            raise ValueError("Review the existing tab_bar_right manually")
        lines[matches[0]] = entry(sync) + newline if install else ""
    elif not install:
        return text
    elif "tab_bar_right" in ui:
        raise ValueError("Existing tab_bar_right preserved. Merge the command manually.")
    else:
        header = next((i for i, line in enumerate(lines)
                       if re.fullmatch(r"\[ui\]\s*(?:#.*)?", line.strip())), None)
        if header is None:
            if "ui" in config:
                raise ValueError("Expected a separate [ui] section")
            if text and not text.endswith("\n"):
                lines.append(newline)
            lines.append("[ui]" + newline)
            header = len(lines) - 1
        if not lines[header].endswith("\n"):
            lines[header] += newline
        lines.insert(header + 1, entry(sync) + newline)
    result = "".join(lines)
    after = tomllib.loads(result)
    expected = tomllib.loads(entry(sync))["tab_bar_right"] if install else None
    if after["ui"].pop("tab_bar_right", None) != expected:
        raise ValueError("Unexpected tab entry")
    config.setdefault("ui", {}).pop("tab_bar_right", None)
    if after != config:
        raise ValueError("Unrelated config changes detected")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "show"))
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args()
    if args.action == "show":
        print(entry(args.sync))
        return
    if args.action == "install" and args.sync and not usage.remote_hosts():
        parser.error(f"Configure SSH aliases in {usage.DATA / 'hosts.json'} first")
    base = Path(os.environ["APPDATA"]) if usage.WINDOWS else Path.home() / ".config"
    path = Path(os.environ.get("HERDR_CONFIG_PATH") or base / "herdr/config.toml")
    if path.is_symlink():
        parser.error("Set HERDR_CONFIG_PATH to the target file")
    original = path.read_bytes() if path.exists() else b""
    text = original.decode("utf-8-sig")
    updated = edit(text, args.action == "install", args.sync)
    if text == updated:
        print("No changes.")
        return
    if path.exists():
        if path.read_bytes() != original:
            parser.error("Config changed during setup. Retry.")
        backup = path.with_name(f"{path.name}.usagebar-{time.time_ns()}.bak")
        shutil.copy2(path, backup)
        print("Backup", backup)
    usage.atomic_write(path, updated)
    print("Run herdr config check and herdr server reload-config.")


if __name__ == "__main__":
    main()
