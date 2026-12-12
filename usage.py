"""UsageBar data providers. No account credentials or conversation storage."""
import json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

WINDOWS = os.name == "nt"
CREATE_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
if WINDOWS:
    DATA = Path(os.environ["LOCALAPPDATA"]) / "UsageBar"
else:
    DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "UsageBar"
CACHE = DATA / "claude.json"
CODEX_CACHE = DATA / "codex.json"
AGY_CACHE = DATA / "agy.json"
AGY_EXE = DATA.parent / "agy/bin/agy.exe" if WINDOWS else "agy"
TTL = 300
CONFIG = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "settings.json"


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="", delete=False) as f:
        f.write(text)
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def remaining(used):
    return 100 - used


def window(pct, reset):
    if type(pct) not in (float, int) or not 0 <= pct <= 100:
        return None
    if type(reset) not in (float, int) or not math.isfinite(reset) or reset <= time.time():
        return None
    return [pct, int(reset)]


def normalize(snapshot):
    result = {}
    for key in ("primary", "secondary"):
        item = snapshot.get(key) or {}
        minutes = item.get("windowDurationMins")
        value = window(item.get("usedPercent"), item.get("resetsAt"))
        if value and minutes in (300, 10080):
            result[str(minutes)] = value
    return result


def codex():
    exe = DATA.parent / "Programs/OpenAI/Codex/bin/codex.exe" if WINDOWS else "codex"
    with subprocess.Popen([exe, "app-server"], stdin=-1, stdout=-1, stderr=-3,
                          cwd=Path.home(), text=True, encoding="utf-8",
                          creationflags=CREATE_FLAGS) as proc:
        timer = threading.Timer(20, proc.kill)
        timer.start()
        try:
            def send(**data):
                print(json.dumps(data), file=proc.stdin, flush=True)

            send(id=1, method="initialize", params={"clientInfo": {
                "name": "usage_bar", "title": "UsageBar", "version": "0.1.0"}})
            for line in proc.stdout:
                msg = json.loads(line)
                if msg.get("id") == 1:
                    if "error" in msg:
                        break
                    send(method="initialized")
                    send(id=2, method="account/rateLimits/read",
                         params={"excludeResetCreditDetails": True})
                elif msg.get("id") == 2:
                    data = normalize(msg.get("result", {}).get("rateLimits", {}))
                    if data:
                        return data
                    break
            raise RuntimeError("Codex limits unavailable")
        finally:
            timer.cancel()
            proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def claude_limits(payload):
    result = {}
    limits = payload.get("rate_limits") or {}
    for key, minutes in (("five_hour", "300"), ("seven_day", "10080")):
        item = limits.get(key) or {}
        value = window(item.get("used_percentage"), item.get("resets_at"))
        if value:
            result[minutes] = value
    return result


def claude_snapshot():
    """Read only quota fields from the signed-in CLI's /usage cache."""
    try:
        doc = json.loads(Path(str(CONFIG.parent) + ".json").read_bytes())
        record = doc["cachedUsageUtilization"]
        if record.get("accountUuid") != doc.get("oauthAccount", {}).get("accountUuid"):
            return 0, {}
        limits = record["utilization"]
        result = {}

        def add(key, item, field):
            if not item or not item.get("resets_at"):
                return
            reset = datetime.fromisoformat(item["resets_at"]).timestamp()
            pair = window(item.get(field), reset)
            if pair:
                result[key] = pair

        add("300", limits.get("five_hour"), "utilization")
        add("10080", limits.get("seven_day"), "utilization")
        for row in limits.get("limits") or []:
            model = (row.get("scope") or {}).get("model") or {}
            if row.get("kind") == "weekly_scoped" and model.get("display_name") == "Fable":
                add("fable", row, "percent")
        for model in limits.get("model_scoped") or []:
            if model.get("display_name") == "Fable":
                add("fable", model, "utilization")
        return record["fetchedAtMs"] / 1000, result
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return 0, {}


def refresh_claude():
    stamp, data = claude_snapshot()
    if data and 0 <= time.time() - stamp < TTL:
        return
    marker = DATA / "claude-refresh"
    if marker.exists() and 0 <= time.time() - marker.stat().st_mtime < TTL:
        return
    marker.touch()
    exe = Path.home() / ".local/bin/claude.exe" if WINDOWS else "claude"
    subprocess.run([exe, "-p", "/usage", "--no-session-persistence"],
                   cwd=DATA, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15, check=True,
                   creationflags=CREATE_FLAGS)


def herdr_item(name, path):
    data, stamp = {}, 0
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data, stamp = raw, path.stat().st_mtime
    except (OSError, ValueError):
        pass
    fable_stamp = 0
    if path == CACHE:
        fable_stamp, snapshot = claude_snapshot()
        data = data | snapshot if fable_stamp >= stamp else snapshot | data
        stamp = max(stamp, fable_stamp)

    def value(key):
        pair = data.get(key)
        if isinstance(pair, list) and len(pair) == 2 and window(*pair):
            return f"{remaining(pair[0]):.0f}%"
        return "--"

    short, week = value("300"), value("10080")
    prefix = "CX" if name == "Codex" else "CL"
    text = prefix + compact_pair(short, week)
    if time.time() - stamp >= TTL and (short, week) != ("--", "--"):
        text += "*"
    if name == "Claude":
        fable = value("fable")
        if fable != "--":
            text += " F" + fable
            if time.time() - fable_stamp >= TTL:
                text += "*"
    return text


def compact_pair(short, week):
    """One value means weekly. A pair always means 5h/7d."""
    if short == "--":
        return week
    if week == "--":
        return short + "/--"
    return short.removesuffix("%") + "/" + week


def refresh_codex():
    try:
        age = time.time() - CODEX_CACHE.stat().st_mtime
        if 0 <= age < TTL and "%" in herdr_item("Codex", CODEX_CACHE):
            return
    except FileNotFoundError:
        pass
    atomic_write(CODEX_CACHE, json.dumps(codex()))


def agy_limits(payload):
    result = {}
    for group in payload["command"]["data"]["groups"]:
        for bucket in group.get("buckets", []):
            key = bucket.get("id")
            if key not in ("gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"):
                continue
            fraction = bucket.get("remaining_fraction")
            if type(fraction) not in (float, int) or not 0 <= fraction <= 1:
                continue
            reset = bucket.get("reset_time")
            if reset:
                reset = datetime.fromisoformat(reset).timestamp()
            result[key] = [fraction, reset]
    return result


def agy_summary(data):
    def percentage(key):
        fraction, reset = data.get(key, (None, None))
        if fraction is None or (reset and reset <= time.time()):
            return "--"
        return f"{fraction * 100:.1f}".removesuffix(".0") + "%"

    def pair(group):
        return compact_pair(percentage(group + "-5h"), percentage(group + "-weekly"))

    return f"AG{pair('gemini')} AC{pair('3p')}"


def agy_item():
    previous = "AG-- AC--"
    try:
        data = json.loads(AGY_CACHE.read_bytes())
        age = time.time() - AGY_CACHE.stat().st_mtime
        text = agy_summary(data)
        if 0 <= age < TTL and "%" in text:
            return text
        if "%" in text:
            previous = text + "*"
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        proc = subprocess.run([AGY_EXE, "usage", "--json"], cwd=DATA,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=15, check=True,
                              creationflags=CREATE_FLAGS)
        limits = agy_limits(json.loads(proc.stdout))
        if limits:
            atomic_write(AGY_CACHE, json.dumps(limits))
            return agy_summary(limits)
    except (OSError, ValueError, AttributeError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return previous


def remote_hosts():
    """Only allow explicit SSH aliases from the current user's private settings."""
    try:
        hosts = json.loads((DATA / "hosts.json").read_bytes())
    except FileNotFoundError:
        return ()
    if not isinstance(hosts, list) or not all(
        isinstance(host, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", host)
        for host in hosts
    ):
        raise ValueError("hosts.json must be an array of SSH aliases")
    return tuple(dict.fromkeys(hosts))


SSH = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe" if WINDOWS else "ssh"
PUBLISH = """umask 077
cd "$HOME/.config/herdr" || exit 1
test -f usage-bar.sh || exit 1
tmp=$(mktemp .usage-bar.XXXXXXXX) || exit 1
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" && test -s "$tmp" && mv -f "$tmp" usage-bar.txt
"""


def publish(host, line):
    """Send the formatted, account-free status line only. Retry failures next tick."""
    sent = DATA / f"sent-{host}.txt"
    try:
        if (sent.exists() and 0 <= time.time() - sent.stat().st_mtime < TTL
                and sent.read_text(encoding="utf-8") == line):
            return
        subprocess.run([SSH, "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                        "-oConnectTimeout=3", "-oClearAllForwardings=yes",
                        "-oForwardAgent=no", "-T", host, PUBLISH],
                       input=(line + "\n").encode(), cwd=DATA,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=True, creationflags=CREATE_FLAGS)
        atomic_write(sent, line)
    except (OSError, subprocess.SubprocessError):
        return


def herdr(sync=False):
    sys.stdout.reconfigure(encoding="utf-8")
    DATA.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        agy = pool.submit(agy_item)
        for job in [pool.submit(refresh_codex), pool.submit(refresh_claude)]:
            try:
                job.result()
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass  # Keep the other provider available during failures.
    line = " ".join([herdr_item("Codex", CODEX_CACHE), herdr_item("Claude", CACHE), agy.result()])
    print(line, flush=True)
    if sync:
        try:
            hosts = remote_hosts()
        except (OSError, ValueError):
            print("Check the local UsageBar hosts.json file. Sync skipped.", file=sys.stderr)
            return
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda host: publish(host, line), hosts))


def status():
    data = claude_limits(json.load(sys.stdin.buffer))
    if data:
        atomic_write(CACHE, json.dumps(data))
    print("  ".join(f"{label} {remaining(data[key][0]):.0f}% left" for key, label in
                    (("300", "5h"), ("10080", "7d")) if key in data) or "Claude")


def integration():
    import shlex
    python = Path(sys.executable)
    if WINDOWS:
        python = python.with_name("python.exe")
    return {"type": "command", "command": shlex.join([
        python.as_posix(),
        "-I", Path(__file__).resolve().as_posix(), "status"])}


def configure(enable):
    original = CONFIG.read_bytes() if CONFIG.exists() else b"{}"
    cfg = json.loads(original)
    current = cfg.get("statusLine")
    if enable:
        if current == integration():
            return
        if "statusLine" in cfg:
            raise ValueError("Existing Claude statusLine preserved")
        cfg["statusLine"] = integration()
    elif current == integration():
        del cfg["statusLine"]
    else:
        return
    if CONFIG.exists() and CONFIG.read_bytes() != original:
        raise ValueError("Claude settings changed during setup")
    atomic_write(CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["status"]:
        status()
    elif sys.argv[1:] in (["herdr"], ["herdr", "--sync"]):
        herdr(sync="--sync" in sys.argv)
    elif sys.argv[1:] == ["check"]:
        print(codex())
    elif sys.argv[1:] in (["enable"], ["disable"]):
        configure(sys.argv[1] == "enable")
