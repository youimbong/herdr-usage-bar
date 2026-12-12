# Changelog

## 1.0.0-rc.1 (unreleased)

First public release candidate.

### Added

- Service selection. `manage.py install` shows which of `codex`, `claude` and `agy` it found and where, selects the ones it found, and accepts `--services` and `--path SERVICE=PATH`. Unselected services start no process and do not appear in the tab.
- Executable discovery in a fixed order: custom path, `PATH`, per-OS default locations, then the path recorded at install. The CLI's own folder is put first on `PATH` for the child process, so npm and fnm installs find `node` even when Herdr's `PATH` is minimal.
- `manage.py doctor`: read-only diagnostics for the Herdr config, entry, runtime copy, selected services, executable paths, last success, last error with one action each, and SSH sync. `--redact` masks the home folder, user name, machine name and SSH aliases.
- `manage.py detect`, `update`, `restore` and `uninstall --purge`.
- Install previews every file and shows a diff of the Herdr config. It asks before writing, or takes `--yes`. `--dry-run` writes nothing.
- The runtime is copied to the UsageBar data folder (`app/`), so the checkout can be moved or deleted.
- An `!` in the tab marks a failed check with no earlier value to show.
- CI on Windows, macOS and Linux with Python 3.11 and the newest stable release. Tests use fake CLIs and need no accounts.

### Changed

- Existing `tab_bar_right` arrays are edited in place when it is safe: the entry is added as the first value and later removed without touching other values or comments. Every edit is verified by parsing the result. Anything else falls back to a manual merge.
- Reinstalling leaves exactly one UsageBar entry and migrates entries and the Claude Code statusLine hook that point to an old checkout.
- If `herdr config check` accepted the old config but rejects the new one, every file is restored.
- Slow or hanging CLIs, including their child processes, are stopped after 15 seconds; the line is always printed inside Herdr's 29-second limit.
- Errors are recorded per service as missing, timeout, not signed in (only when the CLI says so), failed or unexpected format.

### Removed

- `usage.py check`. Use `manage.py doctor`, or `usage.py herdr` to refresh.
