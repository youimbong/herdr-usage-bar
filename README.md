# herdr-usage-bar

[한국어](README.ko.md)

Show the remaining Codex, Claude Code and Antigravity quotas in the [Herdr](https://herdr.dev/) tab bar on Windows, macOS and Linux. One signed-in CLI is enough. Optionally mirror the same line to other machines over SSH.

```text
CX74% CL82/46% F38% AG96/85% AC100/90%
```

A single number is the weekly balance. A pair is **5-hour / weekly**. `CL82/46%` means 82% left in the current 5-hour window and 46% left this week. If a service does not report a 5-hour window, that part is left out.

| Label | Quota |
| --- | --- |
| CX | Codex |
| CL | Claude Code, all models |
| F | Claude Fable weekly limit, when Claude reports one |
| AG | Antigravity Gemini |
| AC | Antigravity Claude and GPT group |

| Mark | Meaning |
| --- | --- |
| `0%` | Really nothing left. Zero is always shown. |
| `--` | No value yet, or the service does not report this window. |
| `*` after a value | The value is older than five minutes because the latest check failed. |
| `!` | The latest check failed and there is no earlier value. Run `manage.py doctor` to see why. |

## Requirements

- Python 3.11 or newer. Nothing to install with pip.
- Herdr with `command` entries in `tab_bar_right` (tested with Herdr 0.9.5).
- At least one of these CLIs, signed in: `codex`, `claude` (Claude Code) or `agy` (Antigravity).

## Install

Download the release or clone the repository, open a terminal in that folder and run the installer. On Windows use `python` instead of `python3`.

```sh
python3 manage.py install
herdr server reload-config
```

The installer first shows a preview and asks before writing anything:

1. **CLIs found** and where, searched in this order: a path you gave with `--path`, your `PATH`, then the usual install locations for your OS.
2. **Selected services.** By default, every CLI that was found. Unselected services never run and do not appear in the tab.
3. **Every file it writes**, and a diff of your Herdr config.

When you confirm, it copies the runtime into the UsageBar data folder (see [Files](#files)), saves your choices in `config.json`, backs up the Herdr config and adds one entry to `tab_bar_right`. If Herdr is on your `PATH`, it runs `herdr config check`. If the old config passed and the new one fails, every file is put back. You can move or delete the checkout afterwards.

Useful options:

```sh
python3 manage.py detect                         # only list the CLIs that can be found
python3 manage.py install --dry-run              # preview only
python3 manage.py install --services codex       # show only Codex
python3 manage.py install --services codex,claude
python3 manage.py install --path codex=/opt/codex/bin/codex
python3 manage.py install --yes                  # no question, for scripts
```

An existing `tab_bar_right` array is edited in place. The UsageBar entry goes first, and your other entries and comments stay as they are. The installer parses the result and only writes it if nothing but that entry changed. If it cannot be sure, for example with `[[ui.tab_bar_right]]` tables or dotted `ui.tab_bar_right` keys, it leaves the config alone and prints the value to merge yourself. `python3 manage.py show` prints that value at any time.

The command in the Herdr entry uses the Python that ran the installer. If that Python belongs to a virtual environment, the preview warns you, because deleting the environment breaks the tab.

## Check and troubleshoot

```sh
python3 manage.py doctor
```

`doctor` only reads files and changes nothing. It reports:

- the Herdr config, the entry, the Python and script the entry runs, and the runtime version
- for each service, whether it is selected, the executable it found, the executable the tab last used (Herdr may have a different `PATH`), the last success and the last check
- SSH sync and the last delivery to each host

Each problem comes with one action. Problems are reported as *not found*, *did not answer in time*, *not signed in*, *exited with an error* or *replied in an unexpected format*. A service is only reported as not signed in when its CLI says so.

To attach diagnostics to a public issue, run `python3 manage.py doctor --redact`. It masks your home folder, user name, machine name and SSH aliases. Read the output before posting it.

Values refresh at most every five minutes. To refresh now, run the command from the Herdr entry yourself, or `python3 usage.py herdr` in the checkout.

## Update

Get the new version, then run this in its folder:

```sh
python3 manage.py update
herdr server reload-config
```

`update` keeps your selected services, custom paths and sync setting. `install` does the same, and also takes new options. Running either one again never adds a second entry.

### From an earlier version

Earlier versions ran `usage.py` from the checkout and showed all three services. Run `python3 manage.py install` from the new checkout. It replaces the old entry with one that runs the installed copy, moves the optional Claude Code status line hook too, and selects only the CLIs it finds. The preview shows these changes.

## Uninstall and restore

```sh
python3 manage.py uninstall
herdr server reload-config
```

Run this from any checkout, or from the installed copy, for example `python3 ~/.local/share/UsageBar/app/manage.py uninstall`. It shows a preview, backs up the Herdr config, removes only the UsageBar entry and the status line hook it added, and deletes the runtime copy. Caches, `config.json` and `hosts.json` stay; add `--purge` to delete them as well. Remote files are not touched.

Every change to the Herdr config leaves a backup next to it, named `config.toml.usagebar-<time>.bak`. To put the latest backup back:

```sh
python3 manage.py restore --list
python3 manage.py restore            # or: restore <backup file>
```

## Claude Code status line (optional)

`python3 usage.py enable` adds a status line to Claude Code with the 5-hour and weekly balances, and also keeps the CL value fresh. Restart Claude Code afterwards. An existing status line from another tool is left alone. `python3 usage.py disable` removes it.

## SSH mirroring (optional)

Mirroring shows the **sending machine's** balances on other machines, for example a development server you reach over SSH. Nothing is sent unless you set it up. The receiving machine needs no CLI logins. It needs Herdr, a POSIX shell and `stat`: macOS, Linux or WSL.

1. On the sending machine, create `hosts.json` in the UsageBar data folder with your SSH aliases, as in [hosts.example.json](hosts.example.json). Each alias must already connect without a password prompt and with a known host key. Keep this file private.
2. On each receiving machine, copy [usage-bar.sh](usage-bar.sh) to `~/.config/herdr/usage-bar.sh` and add this to `tab_bar_right` under `[ui]` in `~/.config/herdr/config.toml`:

   ```toml
   tab_bar_right = [
     { type = "command", command = 'sh "$HOME/.config/herdr/usage-bar.sh"', interval_seconds = 30, timeout_seconds = 3 },
   ]
   ```

   Then run `herdr config check` and `herdr server reload-config` there.
3. On the sending machine, run `python3 manage.py install --sync` and reload Herdr. `--no-sync` turns it off again.

A changed line is sent on the next run and an unchanged line every five minutes. Failed deliveries are retried on the next run. The receiver adds ` *` after 11 minutes without an update. The SSH payload is the displayed line and nothing else. To check a receiver, run `sh ~/.config/herdr/usage-bar.sh` on it.

## Files

| What | Windows | macOS and Linux |
| --- | --- | --- |
| Runtime copy | `%LOCALAPPDATA%\UsageBar\app` | `$XDG_DATA_HOME/UsageBar/app`, by default `~/.local/share/UsageBar/app` |
| Settings | `config.json`, `hosts.json` in `%LOCALAPPDATA%\UsageBar` | `config.json`, `hosts.json` in the same `UsageBar` folder |
| Caches and status | `codex.json`, `claude.json`, `agy.json`, `status-*.json`, `sent-*.txt` | same |
| Herdr config | `%APPDATA%\herdr\config.toml` | `~/.config/herdr/config.toml` |
| Backups | next to the Herdr config | next to the Herdr config |

`HERDR_CONFIG_PATH` overrides the Herdr config location for both Herdr and the installer.

## Privacy

The CLIs contact their own providers. UsageBar runs them, reads quota fields from their replies and from Claude Code's local usage cache, and stores only percentages, reset times, executable paths and check results. It does not read credentials or conversation text. SSH is off by default; when it is on, only the formatted line goes to the aliases in `hosts.json`. Treat the balances, `hosts.json` and doctor output as private.

## Support status

| Environment | Status |
| --- | --- |
| Linux (Rocky Linux 10 on WSL2), Herdr 0.9.5, Python 3.12 | Install, update, uninstall, restore and the tab command verified on 2026-12-12, including a minimal `PATH` like Herdr's. Claude Code 2.1.346 values matched its `/usage` screen. Codex CLI 0.177.3 values were read; not yet compared with the Codex limits screen. |
| Linux, macOS and Windows in CI, Python 3.11 and newest | Offline suite with fake CLIs, including install from a deleted checkout, paths with spaces and Korean, timeouts and SSH payloads. Current results are in the repository's Actions tab. |
| macOS on a real machine | Not yet verified for this release. |
| Windows on a real machine | The previous version was used with Herdr 0.9.5. This release is not yet verified on a real machine. |
| Antigravity (`agy`) with a real account | Not yet verified for this release; covered by fake CLI tests only. |

Please report results for untested combinations with the issue form.

## Known limitations

- Herdr starts tab commands with its own environment. The installer records where each CLI was found, and CLIs installed with npm or fnm get their own folder added to `PATH`. If a CLI moves later, for example after a Node version change, run `install` again. `doctor` shows the executable the tab last used.
- Claude values come from Claude Code's local `/usage` cache. UsageBar runs `claude -p /usage` at most every five minutes. The 5-hour value appears when Claude reports it, or when the optional status line hook is enabled.
- Herdr allows at most 29 seconds for a tab command. A CLI that has not answered within 15 seconds is stopped, together with its child processes, and the line is printed with the other values.
- On Windows, paths that contain `%` or `!` cannot be used in the Herdr command.
- A symlinked Herdr config is not edited. Set `HERDR_CONFIG_PATH` to the real file.
- SSH receivers must be macOS, Linux or WSL.
- Narrow Herdr windows can clip the line.

## Development

```sh
python3 -m unittest -v                          # offline, no accounts needed
USAGEBAR_SLOW_TESTS=1 python3 -m unittest -v    # adds the real 29-second budget test
```

Tests run against fake `codex`, `claude`, `agy` and `ssh` programs in temporary home folders and never touch your real configuration. CI runs them on Windows, macOS and Linux with Python 3.11 and the newest release. See [CHANGELOG.md](CHANGELOG.md) for changes.
