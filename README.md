# herdr-usage-bar

[한국어](README.ko.md)

Show remaining Codex, Claude Code and Antigravity quotas in the Herdr tab bar on Windows, macOS and Linux. Optionally mirror the same line to macOS, Linux and WSL over SSH.

```text
CX74% CL82/46% F38% AG96/85% AC100/90%
```

One number shows the weekly balance. A pair shows **5-hour / weekly** balances. For example, `CL82/46%` means 82% left for this session and 46% left this week. Missing 5-hour windows disappear. A real zero stays visible.

| Label | Quota |
| --- | --- |
| CX | Codex |
| CL | Claude Code, all models |
| F | Claude Fable, weekly when available |
| AG | Antigravity Gemini |
| AC | Antigravity Claude / GPT group |

`--` means unavailable. An asterisk marks a stale reading. Narrow Herdr windows can clip the line.

## macOS and Linux setup

Install Python 3.11+ and Herdr. Sign in to the CLIs you use (`codex`, `claude`, `agy`) and include them in the PATH available to Herdr. Run from the checkout.

```sh
python3 -I usage.py herdr
python3 manage.py install
herdr config check
herdr server reload-config
```

Caches and the optional `hosts.json` live in `$XDG_DATA_HOME/UsageBar` (default `~/.local/share/UsageBar`). For an existing tab configuration, merge the entry from `python3 manage.py show`.

## Windows setup

Use Python 3.11+ and [Herdr TUI](https://herdr.dev/tui/docs/configuration/) with command support in `tab_bar_right`. Tested with Herdr 0.9.5. No pip packages or tray process are required. Sign in to the CLIs you use. The collector looks for these executables in their default locations.

| Provider | Executable | Source |
| --- | --- | --- |
| Codex | `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe` | App server quota request |
| Claude Code | `%USERPROFILE%\.local\bin\claude.exe` | Local usage cache and `/usage` |
| Antigravity | `%LOCALAPPDATA%\agy\bin\agy.exe` | `agy usage --json` |

In PowerShell, run these commands from the checkout you plan to keep.

```powershell
python -I usage.py herdr
python manage.py install
herdr config check
herdr server reload-config
```

The installer backs up an existing Herdr config and adds a command under `[ui]`. It respects `HERDR_CONFIG_PATH` and leaves existing custom entries alone. If you already use `tab_bar_right`, run `python manage.py show` and merge the printed command into your array. Keep the checkout in place because the command uses absolute paths.

Optionally run `python usage.py enable` and restart Claude Code to show balances in its own status line. It preserves an existing third-party status line. Fable availability depends on the plan and the CLI cache format.

## Optional SSH mirroring

The remote line reflects the **sending machine’s account balances**, even if the remote machine uses other accounts. Each target needs macOS, Linux or WSL, Herdr, a POSIX shell and `stat`. Use trusted SSH aliases that already work without prompts.

1. On the sending machine, copy [hosts.example.json](hosts.example.json) to `hosts.json` in the platform’s UsageBar data directory. Replace the examples with your SSH aliases. Keep that file private.
2. On each target, place [usage-bar.sh](usage-bar.sh) at `~/.config/herdr/usage-bar.sh`. Add the following command under `[ui]` in `~/.config/herdr/config.toml`. Merge with any existing array.

```toml
tab_bar_right = [
  { type = "command", command = 'sh "$HOME/.config/herdr/usage-bar.sh"', interval_seconds = 30, timeout_seconds = 3 },
]
```

3. Run `herdr config check` and `herdr server reload-config` on each target. On the sending machine, repeat the setup with `python manage.py install --sync` and reload Herdr. For manual configurations, use `python manage.py show --sync`.

Herdr runs the command every 30 seconds. A changed line is sent on the next run and an unchanged line is sent every five minutes. A trailing star appears on the remote after 11 minutes without an update. Check `sh ~/.config/herdr/usage-bar.sh` on a target to verify delivery.

## Data and removal

The CLIs may contact their providers. UsageBar reads local Claude metadata and caches quota figures, reset times and delivery state in `%LOCALAPPDATA%\UsageBar`. It sends only the formatted quota line as the SSH data payload. Provider credentials and conversation text stay out of the payload. Treat the displayed balances and host list as private.

Run `python -m unittest -v` for offline tests. To remove the integration, run `python manage.py uninstall` and, if enabled, `python usage.py disable` before moving the checkout. Remove manually added entries separately. Check and reload Herdr. Remote files are `usage-bar.sh` and `usage-bar.txt` under `~/.config/herdr`. Local caches, host settings and config backups are retained.
