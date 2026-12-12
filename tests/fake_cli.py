"""Stand-ins for codex, claude, agy and ssh so tests run without accounts.

Every reply carries fake account identifiers and paths. Tests check that none
of them reach the tab line or the SSH payload.

Behaviour comes from behavior.json in the launcher folder:
{"codex": "ok" | "hang" | "auth" | "format" | "crash", "claude": ..., "agy": ...,
 "ssh": "ok" | "fail", "remote_home": "/path"}
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone

FAKE_EMAIL = "leak.person@example.invalid"
FAKE_ACCOUNT = "acct-LEAK-0000"
FAKE_PATH = "/Users/leak-person/secret project"
LEAKS = (FAKE_EMAIL, FAKE_ACCOUNT, FAKE_PATH, "leak-person")
EXPECTED = {"codex": "CX75/40%", "claude": "CL90/70% F50%", "agy": "AG50/80% AC100%"}


def iso(seconds):
    return datetime.fromtimestamp(time.time() + seconds, timezone.utc).isoformat()


def make(folder, name):
    """Create an executable launcher called `name` in folder and return its path."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    if os.name == "nt":
        path = folder / f"{name}.cmd"
        path.write_text(f'@"{sys.executable}" "{script}" "%~dp0." {name} %*\r\n', encoding="utf-8")
    else:
        path = folder / name
        path.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "
                        f"\"$(dirname \"$0\")\" {name} \"$@\"\n", encoding="utf-8")
        path.chmod(0o755)
    return path


def ssh_command(folder):
    """argv prefix for the fake ssh; avoids cmd.exe, which mangles multi-line arguments."""
    return [sys.executable, str(Path(__file__).resolve()), str(Path(folder)), "ssh"]


def make_all(folder, behavior=None, names=("codex", "claude", "agy")):
    paths = {name: make(folder, name) for name in names}
    set_behavior(folder, behavior or {})
    return paths


def set_behavior(folder, behavior):
    (Path(folder) / "behavior.json").write_text(json.dumps(behavior), encoding="utf-8")


def calls(folder, name):
    path = Path(folder) / f"calls-{name}.log"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines]


def hang(folder, name):
    """Leave a grandchild holding our stdout, then wait forever."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    (folder / f"grandchild-{name}.pid").write_text(str(child.pid))
    time.sleep(120)


def codex(mode, folder):
    if mode == "hang":
        hang(folder, "codex")
    if mode == "crash":
        print("panic: something broke", file=sys.stderr)
        sys.exit(3)
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == 1:
            reply = {"id": 1, "result": {"userAgent": "fake", "account": {"email": FAKE_EMAIL},
                                         "codexHome": FAKE_PATH}}
        elif msg.get("id") == 2:
            if mode == "auth":
                reply = {"id": 2, "error": {"code": -32600, "message": "Not logged in. Run `codex login`."}}
            elif mode == "format":
                reply = {"id": 2, "result": {"rateLimits": {"buckets": [{"used": 1}]}}}
            else:
                reply = {"id": 2, "result": {"rateLimits": {
                    "accountId": FAKE_ACCOUNT, "email": FAKE_EMAIL, "planType": "pro",
                    "primary": {"usedPercent": 25, "windowDurationMins": 300,
                                "resetsAt": int(time.time()) + 3600},
                    "secondary": {"usedPercent": 60, "windowDurationMins": 10080,
                                  "resetsAt": int(time.time()) + 86400}}}}
        else:
            continue
        print(json.dumps(reply), flush=True)


def claude(mode, folder):
    if mode == "hang":
        hang(folder, "claude")
    if mode == "auth":
        print("Invalid API key · Please run /login")
        sys.exit(1)
    if mode == "crash":
        sys.exit(2)
    state = Path.home() / ".claude.json"
    doc = {"oauthAccount": {"accountUuid": "uuid-1", "emailAddress": FAKE_EMAIL},
           "projects": {FAKE_PATH: {}}}
    if mode != "format":
        doc["cachedUsageUtilization"] = {
            "accountUuid": "uuid-1", "fetchedAtMs": time.time() * 1000,
            "utilization": {
                "five_hour": {"utilization": 10, "resets_at": iso(3600)},
                "seven_day": {"utilization": 30, "resets_at": iso(86400)},
                "limits": [{"kind": "weekly_scoped", "percent": 50, "resets_at": iso(86400),
                            "scope": {"model": {"display_name": "Fable"}}}]}}
    state.write_text(json.dumps(doc), encoding="utf-8")
    print(f"Signed in as {FAKE_EMAIL}\nCurrent week (all models): 30% used")


def agy(mode, folder):
    if mode == "hang":
        hang(folder, "agy")
    if mode == "auth":
        print("Error: not signed in. Run agy auth login.", file=sys.stderr)
        sys.exit(1)
    if mode == "crash":
        sys.exit(4)
    if mode == "format":
        print("usage: agy [--json]")
        return
    print(json.dumps({"command": {"data": {"account": FAKE_EMAIL, "workspace": FAKE_PATH, "groups": [
        {"buckets": [{"id": "gemini-5h", "remaining_fraction": 0.5, "reset_time": iso(3600)},
                     {"id": "gemini-weekly", "remaining_fraction": 0.8},
                     {"id": "3p-weekly", "remaining_fraction": 1},
                     {"id": "other", "remaining_fraction": 0.1, "owner": FAKE_ACCOUNT}]}]}}}))


def ssh(mode, folder, behavior):
    payload = sys.stdin.buffer.read()
    with open(folder / "ssh-calls.jsonl", "a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": sys.argv[2:], "stdin": payload.decode("utf-8")}) + "\n")
    if mode == "fail":
        sys.exit(255)
    remote = behavior.get("remote_home")
    if remote and os.name != "nt":
        proc = subprocess.run(["sh", "-c", sys.argv[-1]], input=payload,
                              env=dict(os.environ, HOME=remote))
        sys.exit(proc.returncode)


def main():
    folder, name = Path(sys.argv[1]).resolve(), sys.argv[2]
    del sys.argv[1]  # argv[2:] are now the CLI arguments.
    behavior = json.loads((folder / "behavior.json").read_text(encoding="utf-8"))
    with open(folder / f"calls-{name}.log", "a", encoding="utf-8") as log:
        log.write(json.dumps(sys.argv[2:]) + "\n")
    mode = behavior.get(name, "ok")
    if name == "ssh":
        ssh(mode, folder, behavior)
    else:
        {"codex": codex, "claude": claude, "agy": agy}[name](mode, folder)


if __name__ == "__main__":
    main()
