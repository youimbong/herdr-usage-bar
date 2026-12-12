"""UsageBar runtime: remaining Codex, Claude Code and Antigravity quotas for Herdr.

Standard library only. Reads quota figures from CLIs the user has already
signed in to. Credentials and conversation text are never read or stored.
"""
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

VERSION = "1.0.0-rc.1"
WINDOWS = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
HOME = Path.home()


def data_dir():
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else HOME / "AppData/Local") / "UsageBar"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else HOME / ".local/share"
    return base / "UsageBar"


DATA = data_dir()
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or HOME / ".claude")
if os.environ.get("CLAUDE_CONFIG_DIR"):
    CLAUDE_STATE = (CLAUDE_DIR / ".claude.json", Path(str(CLAUDE_DIR) + ".json"))
else:
    CLAUDE_STATE = (HOME / ".claude.json",)

SERVICES = ("codex", "claude", "agy")
TITLES = {"codex": "Codex CLI", "claude": "Claude Code", "agy": "Antigravity CLI"}

# Time budget. Herdr kills a tab command after timeout_seconds (29 is its
# current maximum), so the slowest path below must finish well inside it:
# providers run in parallel, then SSH delivery runs once.
TTL = 300
HERDR_TIMEOUT = 29
PROVIDER_TIMEOUT = 15
KILL_GRACE = 2
COLLECT_DEADLINE = PROVIDER_TIMEOUT + 2 * KILL_GRACE + 1
SSH_TIMEOUT = 5

# Only phrases a CLI prints when it is not signed in count as login evidence.
AUTH = re.compile(
    r"not (?:logged|signed) in|(?:log|sign) ?in (?:required|again)|please (?:log|sign) ?in"
    r"|run .{0,40}\blogin\b|/login\b|unauthori[sz]ed|authentication (?:required|failed)"
    r"|invalid api key|(?:token|session|credentials?) (?:has |have )?expired", re.I)


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="",
                                     delete=False) as f:
        f.write(text)
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def read_json(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


# Settings ------------------------------------------------------------------

def default_settings():
    return {"services": list(SERVICES), "paths": {}, "detected": {}, "ssh": None}


def load_settings():
    """Return (settings, problem). Without config.json every service is shown."""
    settings = default_settings()
    path = DATA / "config.json"
    try:
        raw = json.loads(path.read_bytes())
    except FileNotFoundError:
        return settings, None
    except (OSError, ValueError):
        return settings, "config.json is not valid JSON"
    if not isinstance(raw, dict):
        return settings, "config.json must be a JSON object"
    services = raw.get("services", settings["services"])
    if (not isinstance(services, list) or not services or len(set(services)) != len(services)
            or not all(s in SERVICES for s in services)):
        return settings, "config.json services must list codex, claude or agy"
    for key in ("paths", "detected"):
        value = raw.get(key, {})
        if not isinstance(value, dict) or not all(
                k in SERVICES and isinstance(v, str) and v for k, v in value.items()):
            return settings, f"config.json {key} must map service names to paths"
        settings[key] = dict(value)
    ssh = raw.get("ssh")
    if ssh is not None and not (isinstance(ssh, str) and ssh) and not (
            isinstance(ssh, list) and ssh and all(isinstance(a, str) and a for a in ssh)):
        return default_settings(), "config.json ssh must be a path or a command list"
    settings["services"] = [s for s in SERVICES if s in services]
    settings["ssh"] = ssh
    return settings, None


# Executable discovery ------------------------------------------------------

class Found:
    __slots__ = ("path", "source")

    def __init__(self, path, source):
        self.path, self.source = Path(path), source

    def __repr__(self):
        return f"Found({str(self.path)!r}, {self.source!r})"


def default_locations(service):
    if WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or HOME / "AppData/Roaming")
        specific = {
            "codex": [local / "Programs/OpenAI/Codex/bin/codex.exe"],
            "claude": [HOME / ".local/bin/claude.exe"],
            "agy": [local / "agy/bin/agy.exe"],
        }[service]
        return specific + [roaming / "npm" / f"{service}.cmd"]
    dirs = [HOME / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
            HOME / ".npm-global/bin", HOME / ".bun/bin", HOME / ".volta/bin"]
    specific = [HOME / ".claude/local/claude"] if service == "claude" else []
    return specific + [d / service for d in dirs]


def executable(path):
    try:
        return path.is_file() and (WINDOWS or os.access(path, os.X_OK))
    except OSError:
        return False


def stable(path):
    """Resolve the directory but keep the file name.

    Version managers hand out per-shell directories (fnm) or symlink the
    command to a script; resolving only the parent keeps a path that still
    exists later and still sits next to its runtime (for example node).
    """
    path = Path(path).absolute()
    try:
        return path.parent.resolve() / path.name
    except OSError:
        return path


def find(service, settings):
    """Search the user-specified path, PATH, default locations, then the install-time path."""
    custom = settings["paths"].get(service)
    if custom and executable(Path(custom).expanduser()):
        return Found(stable(Path(custom).expanduser()), "custom")
    hit = shutil.which(service)
    if hit:
        return Found(stable(hit), "PATH")
    for path in default_locations(service):
        if executable(path):
            return Found(stable(path), "default")
    pinned = settings["detected"].get(service)
    if pinned and executable(Path(pinned)):
        return Found(pinned, "install")
    return None


# Processes -----------------------------------------------------------------

class ProviderError(Exception):
    """kind: missing, timeout, auth, failed or format."""

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind, self.detail = kind, detail


def failure(text, code):
    return ProviderError("auth" if AUTH.search(text or "") else "failed", f"exit code {code}")


def spawn(found, args, **kwargs):
    env = dict(os.environ)
    env["PATH"] = str(found.path.parent) + os.pathsep + env.get("PATH", "")
    if WINDOWS:
        kwargs["creationflags"] = NO_WINDOW | NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen([str(found.path), *args], cwd=DATA, env=env, **kwargs)
    except FileNotFoundError:
        raise ProviderError("missing", "executable disappeared") from None
    except OSError as e:
        raise ProviderError("failed", type(e).__name__) from None


def kill_tree(proc):
    """Stop the CLI and anything it started, such as node behind an npm shim."""
    try:
        if WINDOWS:
            root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
            subprocess.run([str(root / "System32/taskkill.exe"), "/F", "/T", "/PID", str(proc.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=KILL_GRACE, creationflags=NO_WINDOW)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def finish(proc):
    try:
        proc.wait(KILL_GRACE)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.wait(KILL_GRACE)
        except subprocess.TimeoutExpired:
            pass


def run_cli(found, *args):
    """Run a CLI with files instead of pipes so leftover child processes cannot block us."""
    with tempfile.TemporaryFile(dir=DATA) as out, tempfile.TemporaryFile(dir=DATA) as err:
        proc = spawn(found, args, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        try:
            code = proc.wait(PROVIDER_TIMEOUT)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            finish(proc)
            raise ProviderError("timeout", f"no reply within {PROVIDER_TIMEOUT}s") from None
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read(1 << 16)
    if code:
        text = (stderr + stdout[:1 << 16]).decode("utf-8", "replace")
        raise failure(text, code)
    return stdout


# Status records for the doctor ---------------------------------------------

def record(service, found, error=None, detail=""):
    path = DATA / f"status-{service}.json"
    previous = read_json(path)
    previous = previous if isinstance(previous, dict) else {}
    now = time.time()
    state = {"checked_at": now, "ok_at": now if error is None else previous.get("ok_at"),
             "error": error, "detail": detail,
             "exe": str(found.path) if found else None, "source": found.source if found else None}
    try:
        atomic_write(path, json.dumps(state))
    except OSError:
        pass


def last_status(service):
    state = read_json(DATA / f"status-{service}.json")
    return state if isinstance(state, dict) else {}


# Formatting ----------------------------------------------------------------

def remaining(used):
    return 100 - used


def window(pct, reset):
    if type(pct) not in (float, int) or not 0 <= pct <= 100:
        return None
    if type(reset) not in (float, int) or not math.isfinite(reset) or reset <= time.time():
        return None
    return [pct, int(reset)]


def percent(pair):
    if isinstance(pair, list) and len(pair) == 2 and window(*pair):
        return f"{remaining(pair[0]):.0f}%"
    return "--"


def compact_pair(short, week):
    """One value means weekly. A pair always means 5h/7d."""
    if short == "--":
        return week
    if week == "--":
        return short + "/--"
    return short.removesuffix("%") + "/" + week


def fresh(stamp):
    # Filesystem timestamps can lead the Windows wall clock by a clock tick.
    return -1 <= time.time() - stamp < TTL


def read_cache(path):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw, path.stat().st_mtime
    except (OSError, ValueError):
        pass
    return {}, 0


# Codex ---------------------------------------------------------------------

def normalize(snapshot):
    result = {}
    for key in ("primary", "secondary"):
        item = snapshot.get(key) or {}
        if not isinstance(item, dict):
            continue
        minutes = item.get("windowDurationMins")
        value = window(item.get("usedPercent"), item.get("resetsAt"))
        if value and minutes in (300, 10080):
            result[str(minutes)] = value
    return result


def rpc_error(msg):
    error = msg.get("error")
    text = error if isinstance(error, str) else json.dumps(error)
    return ProviderError("auth" if AUTH.search(text) else "failed", "app-server returned an error")


def codex(found):
    """Ask `codex app-server` for the account's rate limit windows."""
    with tempfile.TemporaryFile(dir=DATA) as err:
        proc = spawn(found, ["app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=err, text=True, encoding="utf-8", errors="replace")
        expired = threading.Event()

        def expire():
            expired.set()
            kill_tree(proc)

        timer = threading.Timer(PROVIDER_TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        problem = None
        try:
            def send(**data):
                proc.stdin.write(json.dumps(data) + "\n")
                proc.stdin.flush()

            send(id=1, method="initialize", params={"clientInfo": {
                "name": "usage_bar", "title": "UsageBar", "version": VERSION}})
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == 1:
                    if "error" in msg:
                        problem = rpc_error(msg)
                        break
                    send(method="initialized")
                    send(id=2, method="account/rateLimits/read",
                         params={"excludeResetCreditDetails": True})
                elif msg.get("id") == 2:
                    if "error" in msg:
                        problem = rpc_error(msg)
                        break
                    result = msg.get("result")
                    limits = result.get("rateLimits") if isinstance(result, dict) else None
                    data = normalize(limits) if isinstance(limits, dict) else {}
                    if data:
                        return data
                    problem = ProviderError("format", "no 5-hour or weekly window in the reply")
                    break
        except OSError:
            pass  # The process exited early; classified below.
        finally:
            timer.cancel()
            for stream in (proc.stdin, proc.stdout):
                try:
                    stream.close()
                except OSError:
                    pass
            finish(proc)
        if expired.is_set():
            raise ProviderError("timeout", f"no reply within {PROVIDER_TIMEOUT}s")
        if problem:
            raise problem
        err.seek(0)
        text = err.read(1 << 16).decode("utf-8", "replace")
        if proc.returncode:
            raise failure(text, proc.returncode)
        raise ProviderError("format", "app-server closed without a rate limit reply")


def refresh_codex(found):
    path = DATA / "codex.json"
    data, stamp = read_cache(path)
    if fresh(stamp) and "%" in codex_item():
        return False
    if found is None:
        raise ProviderError("missing")
    atomic_write(path, json.dumps(codex(found)))
    return True


def codex_item():
    data, stamp = read_cache(DATA / "codex.json")
    short, week = percent(data.get("300")), percent(data.get("10080"))
    text = "CX" + compact_pair(short, week)
    if (short, week) != ("--", "--") and not fresh(stamp):
        text += "*"
    return text


# Claude Code ---------------------------------------------------------------

def claude_limits(payload):
    result = {}
    limits = payload.get("rate_limits") or {}
    for key, minutes in (("five_hour", "300"), ("seven_day", "10080")):
        item = limits.get(key) or {}
        value = window(item.get("used_percentage"), item.get("resets_at"))
        if value:
            result[minutes] = value
    return result


def claude_window(result, key, item, field):
    if not item or not item.get("resets_at"):
        return
    pair = window(item.get(field), datetime.fromisoformat(item["resets_at"]).timestamp())
    if pair:
        result[key] = pair


def claude_snapshot():
    """Read only quota fields from the signed-in CLI's /usage cache."""
    for path in CLAUDE_STATE:
        try:
            doc = json.loads(path.read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return 0, {}
        try:
            cached = doc["cachedUsageUtilization"]
            if cached.get("accountUuid") != (doc.get("oauthAccount") or {}).get("accountUuid"):
                return 0, {}
            limits = cached["utilization"]
            result = {}
            claude_window(result, "300", limits.get("five_hour"), "utilization")
            claude_window(result, "10080", limits.get("seven_day"), "utilization")
            for row in limits.get("limits") or []:
                model = (row.get("scope") or {}).get("model") or {}
                if row.get("kind") == "weekly_scoped" and model.get("display_name") == "Fable":
                    claude_window(result, "fable", row, "percent")
            for model in limits.get("model_scoped") or []:
                if model.get("display_name") == "Fable":
                    claude_window(result, "fable", model, "utilization")
            return cached["fetchedAtMs"] / 1000, result
        except (KeyError, TypeError, ValueError, AttributeError):
            return 0, {}
    return 0, {}


def refresh_claude(found):
    stamp, data = claude_snapshot()
    if data and fresh(stamp):
        return False
    marker = DATA / "claude-refresh"
    if marker.exists() and fresh(marker.stat().st_mtime):
        return False
    if found is None:
        raise ProviderError("missing")
    marker.touch()
    run_cli(found, "-p", "/usage", "--no-session-persistence")
    stamp, data = claude_snapshot()
    if not data or not fresh(stamp):
        raise ProviderError("format", "/usage did not update the usage cache")
    return True


def claude_item():
    data, stamp = read_cache(DATA / "claude.json")
    snap_stamp, snapshot = claude_snapshot()
    data = data | snapshot if snap_stamp >= stamp else snapshot | data
    stamp = max(stamp, snap_stamp)
    short, week = percent(data.get("300")), percent(data.get("10080"))
    text = "CL" + compact_pair(short, week)
    if (short, week) != ("--", "--") and not fresh(stamp):
        text += "*"
    fable = percent(data.get("fable"))
    if fable != "--":
        text += " F" + fable
        if not fresh(snap_stamp):
            text += "*"
    return text


# Antigravity ---------------------------------------------------------------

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
        try:
            fraction, reset = data.get(key, (None, None))
            if type(fraction) not in (float, int) or (reset and reset <= time.time()):
                return "--"
        except (TypeError, ValueError):
            return "--"
        return f"{fraction * 100:.1f}".removesuffix(".0") + "%"

    def pair(group):
        return compact_pair(percentage(group + "-5h"), percentage(group + "-weekly"))

    return f"AG{pair('gemini')} AC{pair('3p')}"


def refresh_agy(found):
    path = DATA / "agy.json"
    data, stamp = read_cache(path)
    if fresh(stamp) and "%" in agy_summary(data):
        return False
    if found is None:
        raise ProviderError("missing")
    out = run_cli(found, "usage", "--json")
    try:
        limits = agy_limits(json.loads(out))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProviderError("format", "unexpected `agy usage --json` output") from None
    if not limits:
        raise ProviderError("format", "no known quota buckets")
    atomic_write(path, json.dumps(limits))
    return True


def agy_item():
    data, stamp = read_cache(DATA / "agy.json")
    text = agy_summary(data)
    if "%" in text and not fresh(stamp):
        text += "*"
    return text


# Collection ----------------------------------------------------------------

REFRESH = {"codex": refresh_codex, "claude": refresh_claude, "agy": refresh_agy}
ITEM = {"codex": codex_item, "claude": claude_item, "agy": agy_item}
EMPTY = {"codex": "CX--", "claude": "CL--", "agy": "AG-- AC--"}


def refresh(service, settings):
    """Refresh one service. Never raises, so one failure cannot hide the others."""
    found = None
    try:
        found = find(service, settings)
        if REFRESH[service](found):
            record(service, found)
    except ProviderError as e:
        record(service, found, e.kind, e.detail)
    except Exception as e:  # Unexpected reply shapes or bugs stay local to this service.
        record(service, found, "failed", type(e).__name__)


def failing(service):
    state = last_status(service)
    return bool(state.get("error")) and (state.get("ok_at") or 0) < (state.get("checked_at") or 0)


def render(service):
    """Values: real 0% stays visible, -- is unavailable, * is stale, ! is a failed check."""
    try:
        text = ITEM[service]()
    except Exception:
        text = EMPTY[service]
    if "%" not in text and failing(service):
        text = re.sub(r"--(?=\s|$)", "!", text)
    return text


def collect(settings):
    """Return (line, finished). Finishes within COLLECT_DEADLINE seconds."""
    services = settings["services"]
    DATA.mkdir(parents=True, exist_ok=True)
    pool = ThreadPoolExecutor(max_workers=max(1, len(services)), thread_name_prefix="usagebar")
    jobs = [pool.submit(refresh, service, settings) for service in services]
    _, pending = wait(jobs, timeout=COLLECT_DEADLINE)
    pool.shutdown(wait=False, cancel_futures=True)
    line = " ".join(render(service) for service in services)
    return line or "UsageBar: no services selected", not pending


# SSH delivery --------------------------------------------------------------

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


def ssh_command(settings=None):
    """The ssh client as an argument list; config.json "ssh" may override it."""
    custom = (settings or {}).get("ssh")
    if custom:
        return [custom] if isinstance(custom, str) else list(custom)
    if WINDOWS:
        return [str(Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32/OpenSSH/ssh.exe")]
    return ["ssh"]


PUBLISH = """umask 077
cd "$HOME/.config/herdr" || exit 1
test -f usage-bar.sh || exit 1
tmp=$(mktemp .usage-bar.XXXXXXXX) || exit 1
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" && test -s "$tmp" && mv -f "$tmp" usage-bar.txt
"""


def publish(host, line, ssh=None):
    """Send the formatted, account-free status line only. Retry failures next tick."""
    sent = DATA / f"sent-{host}.txt"
    try:
        if (sent.exists() and fresh(sent.stat().st_mtime)
                and sent.read_text(encoding="utf-8") == line):
            return
        subprocess.run([*(ssh or ssh_command()), "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                        "-oConnectTimeout=3", "-oClearAllForwardings=yes",
                        "-oForwardAgent=no", "-T", host, PUBLISH],
                       input=(line + "\n").encode(), cwd=DATA,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=SSH_TIMEOUT, check=True, creationflags=NO_WINDOW)
        atomic_write(sent, line)
    except (OSError, subprocess.SubprocessError):
        return


def sync(line, settings):
    try:
        hosts = remote_hosts()
    except (OSError, ValueError):
        print("Check the local UsageBar hosts.json file. Sync skipped.", file=sys.stderr)
        return
    if hosts:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda host: publish(host, line, ssh_command(settings)), hosts))


def herdr(sync_hosts=False):
    """Print one line for Herdr. Returns False if a provider is still running."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    settings, problem = load_settings()
    if problem:
        print(f"UsageBar: {problem}; showing every service.", file=sys.stderr)
    line, finished = collect(settings)
    print(line, flush=True)
    if sync_hosts:
        sync(line, settings)
    return finished


# Claude Code status line (optional) ----------------------------------------

def hook_args(command, action):
    """Recognise the complete argv produced by the current and legacy installers."""
    import shlex
    from pathlib import PurePosixPath, PureWindowsPath

    if not isinstance(command, str):
        return None
    windows = re.fullmatch(r'""([^"]+)" -I "([^"]+)" (herdr|status)( --sync)?"', command)
    if windows:
        parts = [windows[1], "-I", windows[2], windows[3]]
        if windows[4]:
            parts.append("--sync")
    else:
        try:
            parts = shlex.split(command)
        except ValueError:
            return None
    if len(parts) < 4 or parts[1] != "-I":
        return None
    if parts[3:] != [action] and not (action == "herdr" and parts[3:] == ["herdr", "--sync"]):
        return None
    python, script = map(PureWindowsPath, (parts[0], parts[2]))
    if not (PurePosixPath(parts[2]).is_absolute() or script.is_absolute()) or script.name != "usage.py":
        return None
    if not re.fullmatch(r"(?:pythonw?|pypy)(?:[0-9.]+)?(?:t)?(?:\.exe)?", python.name, re.I):
        return None
    return parts


def python_exe():
    python = Path(sys.executable).absolute()
    if WINDOWS and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return python


def installed_script():
    return DATA / "app" / "usage.py"


def integration(script=None):
    import shlex
    if script is None:
        script = installed_script() if installed_script().exists() else Path(__file__).resolve()
    return {"type": "command", "command": shlex.join([
        python_exe().as_posix(), "-I", Path(script).as_posix(), "status"])}


def is_our_statusline(value):
    return (isinstance(value, dict) and value.get("type") == "command"
            and isinstance(value.get("command"), str) and hook_args(value["command"], "status") is not None)


def statusline_edit(enable, script=None, migrate_only=False):
    """Return (path, before, after) for Claude's settings.json; after is None if unchanged."""
    path = CLAUDE_DIR / "settings.json"
    before = path.read_text(encoding="utf-8") if path.exists() else None
    cfg = json.loads(before) if before and before.strip() else {}
    if not isinstance(cfg, dict):
        raise ValueError("Claude settings.json is not a JSON object")
    current = cfg.get("statusLine")
    ours = is_our_statusline(current)
    want = integration(script)
    if enable:
        if current == want or (migrate_only and not ours):
            return path, before, None
        if "statusLine" in cfg and not ours:
            raise ValueError("Existing Claude statusLine preserved")
        cfg["statusLine"] = want
    elif ours:
        del cfg["statusLine"]
    else:
        return path, before, None
    return path, before, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"


def configure(enable):
    path, before, after = statusline_edit(enable)
    if after is None:
        return
    if (path.read_text(encoding="utf-8") if path.exists() else None) != before:
        raise ValueError("Claude settings changed during setup")
    atomic_write(path, after)


def status():
    data = claude_limits(json.load(sys.stdin.buffer))
    if data:
        atomic_write(DATA / "claude.json", json.dumps(data))
    print("  ".join(f"{label} {remaining(data[key][0]):.0f}% left" for key, label in
                    (("300", "5h"), ("10080", "7d")) if key in data) or "Claude")


USAGE = """usage: usage.py herdr [--sync] | status | enable | disable | --version
  herdr     print the tab bar line (add --sync to mirror it over SSH)
  status    Claude Code statusLine hook (reads JSON on stdin)
  enable    add the Claude Code statusLine hook
  disable   remove the Claude Code statusLine hook"""


def main(argv):
    if argv == ["status"]:
        status()
    elif argv in (["herdr"], ["herdr", "--sync"]):
        if not herdr(sync_hosts="--sync" in argv):
            sys.stdout.flush()
            os._exit(0)  # A provider ignored its kill; do not let it hold Herdr's slot.
    elif argv in (["enable"], ["disable"]):
        try:
            configure(argv[0] == "enable")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
    elif argv == ["--version"]:
        print(VERSION)
    else:
        print(USAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
