"""Install, update, diagnose or remove UsageBar's entry in the Herdr tab bar.

  detect      list the CLIs UsageBar can find (read-only)
  install     preview, then install or update the entry and the runtime copy
  update      same as install, keeping the saved service selection
  uninstall   preview, then remove the entry and the runtime copy
  doctor      read-only diagnostics; --redact masks paths and host aliases
  show        print the entry for a manual merge
  restore     put back a Herdr config backup made by this tool
"""
import argparse
import copy
import difflib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

if sys.version_info < (3, 11):
    sys.exit("UsageBar needs Python 3.11 or newer.")

import tomllib  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage  # noqa: E402

RUNTIME_FILES = ("usage.py", "manage.py")
INTERVAL = 30
BOM = "﻿"


class ManualMerge(Exception):
    """The Herdr config cannot be edited safely; the entry has to be merged by hand."""


class SetupError(Exception):
    pass


# Paths ---------------------------------------------------------------------

def app_dir():
    return usage.DATA / "app"


def record_path():
    return usage.DATA / "install.json"


def herdr_config_path():
    custom = os.environ.get("HERDR_CONFIG_PATH")
    if custom:
        return Path(custom).expanduser()
    if usage.WINDOWS:
        base = Path(os.environ.get("APPDATA") or usage.HOME / "AppData/Roaming")
    else:
        base = usage.HOME / ".config"
    return base / "herdr" / "config.toml"


# The Herdr entry -----------------------------------------------------------

def command(sync, python=None, script=None):
    python = Path(python or usage.python_exe())
    script = Path(script or app_dir() / "usage.py")
    if usage.WINDOWS:
        if any(c in str(p) for p in (python, script) for c in "%!"):
            raise SetupError("Choose paths without % or ! for Windows cmd.exe")
        args = f'"{python}" -I "{script}" herdr' + (" --sync" if sync else "")
        return f'"{args}"'  # Herdr runs the string with cmd.exe /d /c.
    return shlex.join([str(python), "-I", str(script), "herdr", *(["--sync"] if sync else [])])


def entry_table(sync, **kwargs):
    return ('{ type = "command", command = ' + json.dumps(command(sync, **kwargs), ensure_ascii=False)
            + f", interval_seconds = {INTERVAL}, timeout_seconds = {usage.HERDR_TIMEOUT} }}")


def entry(sync, **kwargs):
    return f"tab_bar_right = [{entry_table(sync, **kwargs)}]"


def is_ours(item):
    return (isinstance(item, dict) and item.get("type") == "command"
            and isinstance(item.get("command"), str) and parse_command(item["command"]) is not None)


def parse_command(cmd):
    """Return (python, script, sync) from one of our entries, or None."""
    parts = usage.hook_args(cmd, "herdr")
    if parts:
        return Path(parts[0]), Path(parts[2]), len(parts) == 5
    return None


# TOML editing --------------------------------------------------------------

HEADER = re.compile(r"[ \t]*\[(\[?)[ \t]*([^\[\]#]+?)[ \t]*\]\]?[ \t]*(?:#[^\n]*)?\r?\n?")
KEY = re.compile(r"^[ \t]*tab_bar_right[ \t]*=[ \t]*\[", re.M)


def element(text):
    return tomllib.loads("x = " + text)["x"]


def ui_bounds(text):
    """Return [header_start, body_start, body_end] of the [ui] table, or None."""
    found, pos = None, 0
    for line in text.splitlines(keepends=True):
        match = HEADER.fullmatch(line)
        if match:
            if found and found[2] is None:
                found[2] = pos
            if not match[1] and match[2].strip("\"'") == "ui":
                if found:
                    raise ManualMerge("[ui] appears more than once")
                found = [pos, pos + len(line), None]
        pos += len(line)
    if found and found[2] is None:
        found[2] = len(text)
    return found


def skip_string(text, i):
    quote = text[i]
    if text.startswith(quote * 3, i):
        j = i + 3
        while j < len(text):
            if quote == '"' and text[j] == "\\":
                j += 2
                continue
            if text.startswith(quote * 3, j):
                end = j + 3
                while end < len(text) and end < j + 5 and text[end] == quote:
                    end += 1
                return end
            j += 1
        raise ManualMerge("unterminated string")
    j = i + 1
    while j < len(text) and text[j] != "\n":
        if quote == '"' and text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        j += 1
    raise ManualMerge("unterminated string")


def scan_array(text, start):
    """Return (close, spans) for the array opening at text[start]; spans cover top-level values."""
    depth, i, spans, elem, last = 0, start, [], None, start
    while i < len(text):
        c = text[i]
        if c == "#":
            newline = text.find("\n", i)
            i = len(text) if newline < 0 else newline
            continue
        if c in "\"'":
            if depth == 1 and elem is None:
                elem = i
            i = last = skip_string(text, i)
            continue
        if c in "[{":
            if depth == 1 and elem is None:
                elem = i
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                if elem is not None:
                    spans.append((elem, last))
                return i, spans
        elif c == "," and depth == 1:
            if elem is None:
                raise ManualMerge("empty array value")
            spans.append((elem, last))
            elem = None
            i += 1
            continue
        elif not c.isspace() and depth == 1 and elem is None:
            elem = i
        if not c.isspace():
            last = i + 1
        i += 1
    raise ManualMerge("unterminated array")


def locate(text):
    """Return (key_start, open, close, spans, ours) for tab_bar_right inside [ui]."""
    bounds = ui_bounds(text)
    match = bounds and KEY.search(text, bounds[1], bounds[2])
    if not match:
        raise ManualMerge("tab_bar_right is not a plain key under [ui]")
    opening = match.end() - 1
    close, spans = scan_array(text, opening)
    try:
        ours = [is_ours(element(text[s:e])) for s, e in spans]
    except tomllib.TOMLDecodeError:
        raise ManualMerge("tab_bar_right has values this tool cannot read") from None
    return match.start(), opening, close, spans, ours


def line_end(text, i):
    newline = text.find("\n", i)
    return len(text) if newline < 0 else newline + 1


def remove_value(text, opening, close, spans, i):
    start, end = spans[i]
    first = text.rfind("\n", 0, start) + 1
    stop = line_end(text, end)
    if (first > opening and not text[first:start].strip() and stop <= close
            and re.fullmatch(r"[ \t]*,?[ \t]*(?:#[^\n]*)?\r?\n?", text[end:stop])):
        return text[:first] + text[stop:]  # The value had its own line.
    if i + 1 < len(spans):
        return text[:start] + text[spans[i + 1][0]:]
    if i:
        return text[:spans[i - 1][1]] + text[end:]
    return text[:start] + text[close:]


def prepend_value(text, opening, close, spans, table, newline):
    first = spans[0][0] if spans else close
    if "\n" in text[opening:first]:
        at = line_end(text, opening)
        indent = "  "
        if spans:
            indent = re.match(r"[ \t]*", text[text.rfind("\n", 0, first) + 1:]).group()
        return text[:at] + indent + table + "," + newline + text[at:]
    return text[:opening + 1] + table + (", " if spans else "") + text[opening + 1:]


def add_key(text, line, newline, config):
    bounds = ui_bounds(text)
    created_ui = bounds is None
    if created_ui:
        if "ui" in config:
            raise ManualMerge("ui is defined without a separate [ui] table")
        if text and not text.endswith("\n"):
            text += newline
        text += "[ui]" + newline
        at = len(text)
    else:
        at = bounds[1]
        if not text[:at].endswith("\n"):
            text = text[:at] + newline + text[at:]
            at += len(newline)
    return text[:at] + line + newline + text[at:], created_ui


def edit(text, install, sync=False, record=None):
    """Return (text, meta) with our entry installed or removed.

    Raise ManualMerge when the result cannot be proven to change nothing but
    our own entry. meta has created_key/created_ui for a later uninstall.
    """
    record = record or {}
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ManualMerge(f"the Herdr config is not valid TOML ({e})") from None
    ui = before.get("ui", {})
    if not isinstance(ui, dict):
        raise ManualMerge("ui is not a table")
    current = ui.get("tab_bar_right")
    if current is not None and not isinstance(current, list):
        raise ManualMerge("tab_bar_right is not an array")
    newline = "\r\n" if "\r\n" in text else "\n"
    table = entry_table(sync)
    new = element(table)
    meta = {key: record.get(key) for key in ("created_key", "created_ui", "no_final_newline")}
    drop_ui = False
    result = text
    if install and current is None:
        result, created_ui = add_key(text, f"tab_bar_right = [{table}]", newline, before)
        meta = {"created_key": True, "created_ui": created_ui,
                "no_final_newline": bool(text) and not text.endswith("\n")}
        expected = [new]
    elif install:
        while True:
            _, opening, close, spans, ours = locate(result)
            if len(spans) != len(current) - (sum(map(is_ours, current)) - sum(ours)):
                raise ManualMerge("tab_bar_right could not be read reliably")
            found = [i for i, flag in enumerate(ours) if flag]
            if len(found) <= 1:
                break
            result = remove_value(result, opening, close, spans, found[-1])
        if found:
            start, end = spans[found[0]]
            result = result[:start] + table + result[end:]
            position = next(i for i, item in enumerate(current) if is_ours(item))
            expected = [item for item in current if not is_ours(item)]
            expected.insert(position, new)
        else:
            result = prepend_value(result, opening, close, spans, table, newline)
            expected = [new] + current
            meta = {"created_key": False, "created_ui": False}
    else:
        if not current or not any(map(is_ours, current)):
            return text, meta
        expected = [item for item in current if not is_ours(item)]
        while True:
            key_start, opening, close, spans, ours = locate(result)
            if True not in ours:
                break
            i = ours.index(True)
            created = meta.get("created_key")
            if created is None:  # Earlier versions only ever wrote a one-line key.
                created = "\n" not in result[key_start:close]
            stop = line_end(result, close)
            if (len(spans) == 1 and created
                    and re.fullmatch(r"\][ \t]*(?:#[^\n]*)?\r?\n?", result[close:stop])):
                result = result[:key_start] + result[stop:]
                expected = None
                break
            result = remove_value(result, opening, close, spans, i)
        if expected is None and meta.get("created_ui"):
            bounds = ui_bounds(result)
            if bounds and not result[bounds[1]:bounds[2]].strip():
                result = result[:bounds[0]] + result[bounds[2]:]
                drop_ui = True
        if expected is None and meta.get("no_final_newline"):
            result = result.removesuffix(newline)
    after_expected = copy.deepcopy(before)
    after_ui = after_expected.setdefault("ui", {})
    if expected is None:
        after_ui.pop("tab_bar_right", None)
        if drop_ui:
            del after_expected["ui"]
    else:
        after_ui["tab_bar_right"] = expected
    try:
        after = tomllib.loads(result)
    except tomllib.TOMLDecodeError:
        raise ManualMerge("the edited config would not parse") from None
    if after != after_expected:
        raise ManualMerge("the edit would change more than the UsageBar entry")
    return result, meta


def entry_state(text):
    """Describe our entries in a Herdr config without changing it."""
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return {"error": str(e), "entries": []}
    items = (config.get("ui") or {}).get("tab_bar_right")
    entries = [item for item in items if is_ours(item)] if isinstance(items, list) else []
    return {"error": None, "entries": entries, "has_array": isinstance(items, list)}


# Files ---------------------------------------------------------------------

def write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        shutil.copymode(path, tmp) if path.exists() else None
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Change:
    def __init__(self, path, after, action):
        self.path, self.after, self.action = Path(path), after, action
        self.before = self.path.read_bytes() if self.path.exists() else None

    @property
    def changed(self):
        return self.before != self.after


def apply(changes):
    """Write every change or restore every file that was already written."""
    done = []
    try:
        for change in changes:
            now = change.path.read_bytes() if change.path.exists() else None
            if now != change.before:
                raise SetupError(f"{change.path} changed during setup. Retry.")
            if change.after is None:
                change.path.unlink(missing_ok=True)
            else:
                write_bytes(change.path, change.after)
            done.append(change)
    except BaseException:
        rollback(done)
        raise


def rollback(done):
    for change in reversed(done):
        try:
            if change.before is None:
                change.path.unlink(missing_ok=True)
            else:
                write_bytes(change.path, change.before)
        except OSError as e:
            print(f"Could not restore {change.path}: {e}", file=sys.stderr)


def backup_stamp(path):
    match = re.search(r"\.usagebar-(\d+)(?:-(\d+))?\.bak$", path.name)
    if not match:
        return (0, 0)
    digits = match[1]
    if len(digits) == 14:
        stamp = time.mktime(time.strptime(digits, "%Y%m%d%H%M%S"))
    else:
        stamp = int(digits) / 1e9 if len(digits) > 12 else int(digits)
    return (stamp, int(match[2] or 0))


def backups(config):
    found = config.parent.glob(f"{config.name}.usagebar-*.bak") if config.parent.exists() else []
    return sorted(found, key=backup_stamp)


def make_backup(config):
    stamp = time.strftime("%Y%m%d%H%M%S")
    target = config.with_name(f"{config.name}.usagebar-{stamp}.bak")
    n = 1
    while target.exists():
        target = config.with_name(f"{config.name}.usagebar-{stamp}-{n}.bak")
        n += 1
    shutil.copy2(config, target)
    return target


def herdr_check(config):
    """Run `herdr config check` on a file. Returns (ok, output) or None without Herdr."""
    exe = shutil.which("herdr")
    if not exe:
        return None
    try:
        proc = subprocess.run([exe, "config", "check"], env=dict(os.environ, HERDR_CONFIG_PATH=str(config)),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=15,
                              creationflags=usage.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def read_config(path):
    if path.is_symlink():
        raise SetupError(f"{path} is a symlink. Set HERDR_CONFIG_PATH to {path.resolve()} and retry.")
    raw = path.read_bytes() if path.exists() else b""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SetupError(f"{path} is not UTF-8 text") from None
    bom = text.startswith(BOM)
    return raw, text.removeprefix(BOM), bom


def show_diff(name, before, after):
    lines = difflib.unified_diff((before or "").splitlines(keepends=True),
                                 (after or "").splitlines(keepends=True),
                                 f"{name} (current)", f"{name} (after)")
    out = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    print("    " + out.replace("\n", "\n    ").rstrip() if out else "    (no change)")


def confirm(args, question):
    if args.yes:
        return True
    if not sys.stdin.isatty():
        raise SetupError("Nothing changed. Review the preview, then rerun with --yes.")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


# Detection -----------------------------------------------------------------

def parse_paths(values):
    paths = {}
    for value in values or []:
        service, sep, raw = value.partition("=")
        if not sep or service not in usage.SERVICES:
            raise SetupError(f"--path expects SERVICE=PATH with SERVICE in {', '.join(usage.SERVICES)}")
        path = Path(raw).expanduser()
        if not usage.executable(path):
            raise SetupError(f"{path} is not an executable file")
        paths[service] = str(path.absolute())
    return paths


def detect_all(settings):
    probe = dict(settings, detected={})
    return {service: usage.find(service, probe) for service in usage.SERVICES}


def print_detection(found):
    print("CLIs found (custom path, then PATH, then default locations):")
    for service in usage.SERVICES:
        hit = found[service]
        where = f"{hit.path}  [{hit.source}]" if hit else "not found"
        print(f"  {service:<7}{where}")


def choose_services(arg, found, saved, has_saved):
    if arg in (None, "") and has_saved:
        return saved, "saved"
    if arg in (None, "", "auto"):
        return [s for s in usage.SERVICES if found[s]], "auto: every CLI found"
    if arg == "all":
        return list(usage.SERVICES), "all"
    chosen = [s.strip() for s in arg.split(",") if s.strip()]
    unknown = [s for s in chosen if s not in usage.SERVICES]
    if unknown or not chosen:
        raise SetupError(f"--services takes auto, all or a list of {', '.join(usage.SERVICES)}")
    return [s for s in usage.SERVICES if s in chosen], "explicit"


# Commands ------------------------------------------------------------------

def cmd_detect(args):
    settings, _ = usage.load_settings()
    if args.path:
        settings["paths"].update(parse_paths(args.path))
    found = detect_all(settings)
    print_detection(found)
    selected = [s for s in usage.SERVICES if found[s]]
    print("Auto selection:", ", ".join(selected) if selected else "none")
    return 0


def cmd_install(args, update=False):
    config_path = herdr_config_path()
    settings_path = usage.DATA / "config.json"
    saved, problem = usage.load_settings()
    has_saved = settings_path.exists() and not problem
    record = usage.read_json(record_path()) or {}
    raw, text, bom = read_config(config_path)
    state = entry_state(text)
    if update and not (has_saved or record or state["entries"]):
        raise SetupError("No UsageBar installation found. Run install first.")

    paths = dict(saved["paths"]) if has_saved else {}
    paths.update(parse_paths(args.path))
    found = detect_all(dict(saved, paths=paths))
    print(f"UsageBar {usage.VERSION} {'update' if update else 'install'} preview\n")
    print_detection(found)
    services, how = choose_services(None if update else args.services, found, saved["services"], has_saved)
    if not services:
        raise SetupError("No supported CLI was found. Install and sign in to codex, claude or agy, "
                         "or name one with --path SERVICE=PATH.")
    print(f"Selected: {', '.join(services)} ({how}; change with --services)")
    for service in services:
        if not found[service]:
            print(f"  warning: {service} is selected but was not found. It will show as ! until it is.")

    sync = args.sync
    if sync is None:
        sync = any(parse_command(e["command"]) and parse_command(e["command"])[2]
                   for e in state["entries"])
    if sync:
        try:
            hosts = usage.remote_hosts()
        except (OSError, ValueError) as e:
            raise SetupError(f"{usage.DATA / 'hosts.json'}: {e}") from None
        if not hosts:
            raise SetupError(f"Add SSH aliases to {usage.DATA / 'hosts.json'} before using --sync.")
    print(f"SSH sync: {'on' if sync else 'off'}")
    print(f"Python for the tab: {usage.python_exe()}")
    if sys.prefix != sys.base_prefix:
        print("  warning: this Python belongs to a virtual environment. The tab stops working if it is "
              "deleted; consider running install with a system Python.")

    settings = {"version": 1, "services": services, "paths": paths,
                "detected": {s: str(found[s].path) for s in services if found[s]}}
    if saved.get("ssh"):
        settings["ssh"] = saved["ssh"]

    changes = []
    source = Path(__file__).resolve().parent
    for name in RUNTIME_FILES:
        changes.append(Change(app_dir() / name, (source / name).read_bytes(), "copy"))
    changes.append(Change(settings_path, (json.dumps(settings, indent=2) + "\n").encode(), "write"))

    manual = None
    try:
        new_text, meta = edit(text, True, sync, record if state["entries"] else {})
    except ManualMerge as e:
        new_text, meta, manual = text, {}, str(e)
    config_change = Change(config_path, ((BOM if bom else "") + new_text).encode(), "edit")
    config_change.before = raw if config_path.exists() else None
    if new_text != text:
        changes.append(config_change)

    status_change = None
    try:
        status_path, status_before, status_after = usage.statusline_edit(
            True, app_dir() / "usage.py", migrate_only=True)
        if status_after is not None:
            status_change = Change(status_path, status_after.encode(), "edit")
            changes.append(status_change)
    except (OSError, ValueError):
        pass

    print("\nChanges:")
    for change in changes:
        if change is config_change or change is status_change:
            continue
        label = "new" if change.before is None else ("updated" if change.changed else "unchanged")
        print(f"  {change.action:<6}{change.path}  ({label})")
    print(f"  {'edit' if new_text != text else 'keep':<6}{config_path}")
    if manual:
        print(f"    Not edited: {manual}.")
        print("    Merge this value into tab_bar_right yourself after installing:")
        print(f"      {entry_table(sync)}")
    elif new_text != text:
        if config_path.exists():
            print("    A backup is made next to it before writing.")
        show_diff(config_path.name, text, new_text)
    else:
        print("    (entry already up to date)")
    if status_change:
        print(f"  edit  {status_change.path}  (move the Claude statusLine hook to the installed copy)")
        show_diff(status_change.path.name, status_change.before.decode("utf-8") if status_change.before else "",
                  status_change.after.decode("utf-8"))
    print()
    if args.dry_run:
        print("Dry run: nothing was written.")
        return 0
    if not any(change.changed for change in changes):
        print("Everything is up to date.")
        return 0
    if not confirm(args, "Apply these changes?"):
        print("Cancelled. Nothing was written.")
        return 1

    before_check = herdr_check(config_path) if config_path.exists() else None
    backup = make_backup(config_path) if config_change in changes and config_path.exists() else None
    if backup:
        print("Backup", backup)
    apply([c for c in changes if c.changed])
    if config_change in changes:
        after_check = herdr_check(config_path)
        if after_check and not after_check[0] and (before_check is None or before_check[0]):
            rollback([c for c in changes if c.changed])
            raise SetupError("herdr config check rejected the new config. Every file was restored.\n"
                             + after_check[1])
        new_record = dict(record if state["entries"] else {}, **meta)
    else:
        new_record = record if (state["entries"] and not manual) else {}
    new_record.update(version=usage.VERSION, installed_at=int(time.time()),
                      herdr_config=str(config_path), sync=bool(sync), manual=bool(manual))
    usage.atomic_write(record_path(), json.dumps(new_record, indent=2) + "\n")

    print("Installed." if not update else "Updated.")
    if manual:
        print("Add the value shown above to tab_bar_right, then run herdr config check.")
    print("Next: herdr server reload-config   (then check with: python3 "
          f"{app_dir() / 'manage.py'} doctor)")
    return 0


def cmd_uninstall(args):
    config_path = herdr_config_path()
    record = usage.read_json(record_path()) or {}
    raw, text, bom = read_config(config_path)
    changes, manual = [], None
    try:
        new_text, _ = edit(text, False, record=record)
    except ManualMerge as e:
        new_text, manual = text, str(e)
    config_change = None
    if new_text != text:
        config_change = Change(config_path, ((BOM if bom else "") + new_text).encode(), "edit")
        changes.append(config_change)
    try:
        status_path, status_before, status_after = usage.statusline_edit(False)
        if status_after is not None:
            changes.append(Change(status_path, status_after.encode(), "edit"))
    except (OSError, ValueError):
        pass
    removals = [p for p in (app_dir() / n for n in RUNTIME_FILES) if p.exists()] + \
        ([record_path()] if record_path().exists() else [])
    if args.purge and usage.DATA.exists():
        known = ["config.json", "hosts.json", "claude-refresh"]
        known.extend(f"{service}.json" for service in usage.SERVICES)
        known.extend(f"status-{service}.json" for service in usage.SERVICES)
        removals.extend(usage.DATA / name for name in known if (usage.DATA / name).is_file())
        removals.extend(path for path in usage.DATA.glob("sent-*.txt") if path.is_file())
    cache_dir = app_dir() / "__pycache__"
    if cache_dir.is_dir() and not cache_dir.is_symlink():
        for module in ("usage", "manage"):
            removals.extend(cache_dir.glob(f"{module}.*.pyc"))

    print(f"UsageBar {usage.VERSION} uninstall preview\n")
    if manual:
        print(f"  keep  {config_path}\n    Not edited: {manual}. Remove the UsageBar value by hand.")
    elif config_change:
        print(f"  edit  {config_path}  (a backup is made first)")
        show_diff(config_path.name, text, new_text)
    else:
        print(f"  keep  {config_path}  (no UsageBar entry)")
    for change in changes:
        if change is not config_change:
            print(f"  edit  {change.path}  (remove the Claude statusLine hook)")
    for path in removals:
        print(f"  delete {path}")
    if not args.purge:
        print(f"  keep  caches, config.json and hosts.json in {usage.DATA} (use --purge to delete)")
    print("  keep  Herdr config backups")
    print()
    if args.dry_run:
        print("Dry run: nothing was written.")
        return 0
    if not changes and not removals:
        print("Nothing to remove.")
        return 0
    if not confirm(args, "Remove UsageBar?"):
        print("Cancelled. Nothing was written.")
        return 1
    if config_change and config_path.exists():
        print("Backup", make_backup(config_path))
    apply(changes + [Change(path, None, "delete") for path in removals])
    for folder in [app_dir() / "__pycache__", app_dir()] + ([usage.DATA] if args.purge else []):
        if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
            folder.rmdir()
    print("Removed." + (" Run herdr server reload-config." if config_change else ""))
    if manual:
        return 1
    return 0


def cmd_show(args):
    print("# Under [ui] in", herdr_config_path())
    print(entry(args.sync))
    print("# or, inside an existing tab_bar_right array:")
    print(f"  {entry_table(args.sync)},")
    if not (app_dir() / "usage.py").exists():
        print(f"# The command runs {app_dir() / 'usage.py'}; run manage.py install to create it.")
    return 0


def cmd_restore(args):
    config_path = herdr_config_path()
    found = backups(config_path)
    if args.list or not found:
        if not found:
            print(f"No UsageBar backups next to {config_path}.")
            return 1
        for path in found:
            print(path)
        return 0
    target = Path(args.backup).expanduser() if args.backup else found[-1]
    if not target.is_file():
        raise SetupError(f"{target} does not exist")
    raw, text, bom = read_config(config_path)
    restored = target.read_bytes()
    print(f"Restore {config_path}\n   from {target}\n")
    show_diff(config_path.name, text, restored.decode("utf-8", "replace").removeprefix(BOM))
    print()
    if args.dry_run:
        print("Dry run: nothing was written.")
        return 0
    if raw == restored:
        print("Already identical.")
        return 0
    if not confirm(args, "Restore this backup?"):
        print("Cancelled.")
        return 1
    if config_path.exists():
        print("Backup of the current file", make_backup(config_path))
    change = Change(config_path, restored, "restore")
    change.before = raw if config_path.exists() else None
    apply([change])
    print("Restored. Run herdr server reload-config.")
    return 0


# Doctor --------------------------------------------------------------------

ACTIONS = {
    "missing": "Install {title} and sign in, or point to it: manage.py install --path {service}=PATH",
    "timeout": "Run `{exe}` in a terminal to check that it answers; the next refresh retries.",
    "auth": "Sign in to {title} in a terminal, then wait for the next refresh.",
    "failed": "Run `{exe}` in a terminal to see the error.",
    "format": "The CLI reply has changed. Update UsageBar or report it with manage.py doctor --redact.",
}
PROBES = {"codex": "codex login status", "claude": "claude -p /usage", "agy": "agy usage --json"}


def ago(stamp):
    if not stamp:
        return "never"
    seconds = max(0, time.time() - stamp)
    span = (f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.0f} min" if seconds < 5400
            else f"{seconds / 3600:.1f} h" if seconds < 172800 else f"{seconds / 86400:.0f} days")
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) + f" ({span} ago)"


def last_success(service):
    stamps = [usage.last_status(service).get("ok_at") or 0]
    cache = {"codex": "codex.json", "claude": "claude.json", "agy": "agy.json"}[service]
    try:
        stamps.append((usage.DATA / cache).stat().st_mtime)
    except OSError:
        pass
    if service == "claude":
        stamps.append(usage.claude_snapshot()[0])
    return max(stamps)


def redactor(hosts):
    import getpass
    import socket
    rules = []
    homes = {str(usage.HOME), usage.HOME.as_posix()}
    try:
        homes |= {str(usage.HOME.resolve()), usage.HOME.resolve().as_posix()}
    except OSError:
        pass
    for home in sorted(homes, key=len, reverse=True):
        rules.append((re.escape(home), "~"))
    try:
        user = getpass.getuser()
        if len(user) >= 2:
            rules.append((rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>"))
    except (OSError, KeyError, ImportError):
        pass
    try:
        machine = socket.gethostname().split(".")[0]
        if len(machine) >= 2:
            rules.append((rf"(?<![A-Za-z0-9]){re.escape(machine)}(?![A-Za-z0-9])", "<machine>"))
    except OSError:
        pass
    for n, host in enumerate(hosts, 1):
        rules.append((rf"(?<![A-Za-z0-9_.-]){re.escape(host)}(?![A-Za-z0-9_.-])", f"<ssh-host-{n}>"))
    flags = re.I if usage.WINDOWS else 0

    def apply_rules(text):
        for pattern, value in rules:
            text = re.sub(pattern, value, text, flags=flags)
        return text
    return apply_rules


def cmd_doctor(args):
    out, problems = [], []

    def say(text=""):
        out.append(text)

    def problem(text, action):
        problems.append((text, action))

    say(f"UsageBar doctor {usage.VERSION} (read-only)")
    import platform
    say(f"System: {platform.system()} {platform.release()} {platform.machine()}; "
        f"Python {platform.python_version()} at {sys.executable}")
    herdr = shutil.which("herdr")
    say(f"Herdr: {herdr or 'not on PATH'}")

    config_path = herdr_config_path()
    source = "HERDR_CONFIG_PATH" if os.environ.get("HERDR_CONFIG_PATH") else "default"
    say(f"Herdr config: {config_path} ({source})")
    entries, sync_on = [], False
    if not config_path.exists():
        say("  missing")
        problem("Herdr config not found.", "Run manage.py install.")
    else:
        try:
            state = entry_state(config_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError) as e:
            state = {"error": str(e), "entries": []}
        if state["error"]:
            problem(f"Herdr config cannot be read: {state['error']}", "Fix it, or run manage.py restore.")
        entries = state["entries"]
        if not entries and not state["error"]:
            say("  UsageBar entry: not found")
            problem("No UsageBar entry in tab_bar_right.", "Run manage.py install (or merge manage.py show).")
        if len(entries) > 1:
            problem(f"{len(entries)} UsageBar entries in tab_bar_right.", "Run manage.py install to keep one.")
        for item in entries:
            parsed = parse_command(item["command"])
            if not parsed:
                say(f"  UsageBar entry: unrecognised command {item['command']}")
                problem("The UsageBar entry has an unexpected command.", "Run manage.py install.")
                continue
            python, script, sync = parsed
            sync_on = sync_on or sync
            say(f"  UsageBar entry: python {python} ({'ok' if python.exists() else 'missing'})")
            say(f"                  script {script} ({'ok' if script.exists() else 'missing'})"
                f"{', sync on' if sync else ''}")
            if not python.exists():
                problem("The Python in the Herdr entry no longer exists.", "Run manage.py install again.")
            if not script.exists():
                problem("The script in the Herdr entry no longer exists.", "Run manage.py install again.")
            elif script.resolve() != (app_dir() / "usage.py").resolve():
                problem("The Herdr entry runs a checkout instead of the installed copy.",
                        "Run manage.py install from the checkout to migrate.")
            if item.get("timeout_seconds", 0) > usage.HERDR_TIMEOUT:
                problem("timeout_seconds is above Herdr's limit.", "Run manage.py install.")

    runtime = app_dir() / "usage.py"
    installed = None
    if runtime.exists():
        match = re.search(r'^VERSION = "([^"]+)"', runtime.read_text(encoding="utf-8", errors="replace"), re.M)
        installed = match[1] if match else "unknown"
    say(f"Runtime copy: {app_dir()} ({'version ' + installed if installed else 'not installed'})")
    if installed and installed != usage.VERSION:
        say(f"  This checkout is {usage.VERSION}; run manage.py update from it to switch.")

    settings, settings_problem = usage.load_settings()
    configured = (usage.DATA / "config.json").exists()
    say(f"Settings: {usage.DATA / 'config.json'}"
        f" ({'invalid' if settings_problem else 'saved' if configured else 'none, every service is shown'})")
    if settings_problem:
        problem(settings_problem, "Run manage.py install --services auto to rewrite it.")

    say("Services:")
    for service in usage.SERVICES:
        selected = service in settings["services"]
        hit = usage.find(service, settings)
        where = f"{hit.path} [{hit.source}]" if hit else "not found"
        say(f"  {service:<7}{'selected' if selected else 'not selected':<14}{where}")
        if settings["paths"].get(service) and (not hit or hit.source != "custom"):
            problem(f"{service}: the custom path {settings['paths'][service]} is not executable.",
                    f"Run manage.py install --path {service}=PATH with a working path.")
        if not selected:
            continue
        state = usage.last_status(service)
        if state.get("exe") and (not hit or state["exe"] != str(hit.path) or state["source"] != hit.source):
            say(f"         the tab last ran {state['exe']} [{state['source']}] (Herdr's environment)")
        say(f"         last success {ago(last_success(service))}")
        if state.get("checked_at"):
            outcome = "ok" if not state.get("error") else state["error"]
            detail = f" ({state['detail']})" if state.get("detail") else ""
            say(f"         last check {ago(state['checked_at'])}: {outcome}{detail}")
        kind = state.get("error") if usage.failing(service) else None
        if not hit:
            kind = "missing"
        if kind:
            exe = PROBES[service]
            text = {"missing": "is not installed or not found",
                    "timeout": "did not answer in time",
                    "auth": "reports that it is not signed in",
                    "failed": "exited with an error",
                    "format": "replied in an unexpected format"}.get(kind, kind)
            problem(f"{service} {text}.", ACTIONS.get(kind, ACTIONS["failed"]).format(
                title=usage.TITLES[service], service=service, exe=exe))

    hosts = ()
    try:
        hosts = usage.remote_hosts()
        hosts_problem = None
    except (OSError, ValueError) as e:
        hosts_problem = str(e)
    say(f"SSH sync: {'on' if sync_on else 'off'}; hosts.json: "
        f"{'invalid' if hosts_problem else str(len(hosts)) + ' host(s)' if hosts else 'none'}")
    if hosts_problem:
        problem(f"hosts.json: {hosts_problem}", "Fix hosts.json; it must be an array of SSH aliases.")
    if sync_on and not hosts:
        problem("Sync is on but no hosts are configured.", "Add SSH aliases to hosts.json or install --no-sync.")
    for host in hosts:
        sent = usage.DATA / f"sent-{host}.txt"
        stamp = sent.stat().st_mtime if sent.exists() else 0
        say(f"  {host}: last delivery {ago(stamp)}")

    say()
    if problems:
        say(f"{len(problems)} problem(s):")
        for text, action in problems:
            say(f"  - {text}\n    Action: {action}")
    else:
        say("No problems found.")
    text = "\n".join(out)
    if args.redact:
        text = redactor(hosts)(text)
        text = "Redacted: home folder, user, machine name and SSH aliases are masked. Review before posting.\n" + text
    print(text)
    return 1 if problems else 0


# Entry point ---------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)

    def preview_flags(p):
        p.add_argument("--dry-run", action="store_true", help="show the preview only")
        p.add_argument("--yes", "-y", action="store_true", help="apply without asking")

    p = sub.add_parser("detect", help="list the CLIs that can be found")
    p.add_argument("--path", action="append", metavar="SERVICE=PATH")
    for name in ("install", "update"):
        p = sub.add_parser(name, help=f"{name} the Herdr entry and runtime copy")
        if name == "install":
            p.add_argument("--services", metavar="LIST", help="auto (default), all, or e.g. codex,claude")
        p.add_argument("--path", action="append", metavar="SERVICE=PATH",
                       help="use this executable for a service")
        p.add_argument("--sync", action=argparse.BooleanOptionalAction, default=None,
                       help="mirror the line to hosts.json over SSH (default: keep)")
        preview_flags(p)
    p = sub.add_parser("uninstall", help="remove the Herdr entry and runtime copy")
    p.add_argument("--purge", action="store_true", help="also delete caches and settings")
    preview_flags(p)
    p = sub.add_parser("doctor", help="read-only diagnostics")
    p.add_argument("--redact", action="store_true", help="mask paths, names and SSH aliases")
    p = sub.add_parser("show", help="print the entry for a manual merge")
    p.add_argument("--sync", action="store_true")
    p = sub.add_parser("restore", help="restore a Herdr config backup")
    p.add_argument("backup", nargs="?")
    p.add_argument("--list", action="store_true")
    preview_flags(p)
    args = parser.parse_args(argv)
    try:
        if args.action == "detect":
            return cmd_detect(args)
        if args.action in ("install", "update"):
            if args.action == "update":
                args.services = None
            return cmd_install(args, update=args.action == "update")
        if args.action == "uninstall":
            return cmd_uninstall(args)
        if args.action == "doctor":
            return cmd_doctor(args)
        if args.action == "show":
            return cmd_show(args)
        return cmd_restore(args)
    except (SetupError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
