<div align="center">
  <h1>Kitty Setup</h1>
  <p><strong>Kitty installation and desktop integration for Ubuntu GNOME</strong></p>
  <p><strong>🌎 English</strong>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="README.zh-CN.md">🇨🇳 中文</a></p>
</div>

## Usage

Copy `scripts/kitty/` to the new machine, with or without the rest of the dotfiles repository. Run as a regular user in an Ubuntu GNOME desktop terminal. System dependencies and the default terminal setting use `sudo` when needed.

```bash
cd ~/Coding/GitHub/dotfiles/scripts/kitty
./install.sh
# Toggle 1–8; option 8 is uninstall; a selects all; n clears all; Enter starts; q exits

./install.sh --all --dry-run  # Preview all steps without changes
./install.sh --all           # Install everything without the selection screen
./install.sh --steps desktop,path,shortcut
./install.sh --steps config,session  # Replace Kitty config and install Kitty+Tmux session persistence
./install.sh --uninstall     # Remove Kitty and revert this script's changes
./install.sh --uninstall --yes  # Uninstall without the confirmation prompt
```

## Common shortcuts

Only `Ctrl+Alt+T` is needed routinely to open a terminal. Mouse selection copies automatically. Inside tmux, drag directly to copy; if that is intercepted, hold `Shift` and select with the left mouse button.

| Shortcut | Action |
| --- | --- |
| `Ctrl+Alt+T` | Open a terminal (GNOME) |
| `Ctrl+Shift+T` | New tab |
| `Alt+1` … `Alt+9` | Switch to tab 1–9 |
| `Ctrl+Shift+R` | Rename the current tab |
| `Ctrl+Shift+Q` | Close the current tab |
| `Ctrl+Shift+Alt+S` | Manually save Kitty tabs, SSH targets & Tmux attachments (`kitty-session-save`) |
| `<prefix> + Ctrl-s` | Save Tmux layout/scrollback, AI conversation UUIDs & Kitty tabs (`tmux-resurrect`) |

## Installation steps

All seven options are selected by default. Required dependencies are installed first, followed by download, PATH, menu entries, shortcut, context menu, configuration, and session persistence. Option 8, or `--uninstall`, selects uninstall instead of the installation steps.

| Step | Action |
| --- | --- |
| `download` | Install or update the latest stable release in `~/.local/kitty.app` using the official installer, without opening a window |
| `desktop` | Register `kitty.desktop` and `kitty-open.desktop`, set icons and absolute executable paths, and refresh the menu cache |
| `path` | Link `kitty` and `kitten` into `~/.local/bin`; add deduplicated PATH setup to `.profile`, `.bashrc`, `.zprofile`, and `.zshrc` |
| `shortcut` | Set Kitty as `x-terminal-emulator`, configure GNOME's `Ctrl+Alt+T`, and put `kitty.desktop` first in `xdg-terminals.list` |
| `context` | Install `nautilus-open-any-terminal` 0.8.3 and dependencies; configure Open Kitty Here to open a new window in the current directory |
| `config` | Replace the configuration with the bundled `kitty.conf`; install CaskaydiaCove Nerd Font from the repository's `fonts/` directory, or download v3.5.1 from Nerd Fonts when the repository font is absent |
| `session` | Install the 7 Kitty + Tmux Scheme A scripts into `~/.local/bin/` (plus `kitty-session-restore` symlink), register `kitty-restore.desktop`, and manage the marked `# >>> kitty-tmux-session >>>` hook block in `~/.tmux.conf.local` when present |

## Kitty + Tmux Scheme A session persistence

The `session` step pairs Kitty socket remote control (`allow_remote_control socket-only`, `listen_on unix:${XDG_RUNTIME_DIR}/kitty-{kitty_pid}`) with `tmux-resurrect` / `tmux-continuum` without setting a global `startup_session`, so `Ctrl+Alt+T` always opens a clean terminal:

- **Save**: `tmux-continuum` auto-saves every 15 minutes (and triggers `tmux-ai-save` → `kitty-session-save --auto --quiet`). Press `Ctrl+Shift+Alt+S` in Kitty, `<prefix> + Ctrl-s` in tmux, or run `kitty-session-save` / `tmux-ai-save` manually anytime.
- **Scheme A lazy restore**: After reboot, launch **Kitty Workbench (Restore Tabs & Tmux)** from the app menu or run `kitty-tmux-restore`. It bootstraps `tmux-resurrect` once under a single-flight lock, reopens all saved Kitty windows/tabs attached to their exact tmux sessions, pre-fills SSH commands via `kitty-prefill-cmd` without pressing Enter, and pre-fills exact AI conversation resume commands (`agy` / `agy2` / `codex` / `claude`) inside idle tmux panes without auto-executing them.
- **Inspect & batch wake-up**: Use `kitty-tmux-restore --list` / `--dry-run` to preview Kitty tabs, and `tmux-ai-resume --list` / `--prefill` / `--run --session <name>` to inspect or wake saved AI panes.
- **Per-boot `tmpfs` anti-overwrite guard**: Automatic saves (`--auto`) refuse to overwrite pre-reboot snapshots until armed in the current boot via `kitty-tmux-restore`, `tmux-ai-restore`, or a manual save (armed stamps live in `${XDG_RUNTIME_DIR}/{kitty-session,tmux-ai}-armed` and reset automatically on reboot).

When `download` is unchecked, desktop integration steps require Kitty in the official installation directory. Installing the context menu alone requires an existing `kitty` command or selecting `path` too. The shortcut and context menu steps require a running GNOME desktop session.

Menu registration adds an application launcher; pinning it to the Dock is a manual GNOME action. `kitty-open.desktop` also registers file and URL handling capabilities. `shortcut` changes the system default terminal and may affect other users. Remove any conflicting custom `Ctrl+Alt+T` binding in GNOME Settings.

## Configuration and backups

- `kitty.conf` contains the current machine's complete configuration and can be edited in the repository.
- When `fonts/Caskaydia Cove Nerd Font Complete.ttf` is absent, `config` downloads CaskaydiaCove Nerd Font v3.5.1 from the Nerd Fonts release and installs its TTFs into the user font directory.
- Settings include a 15-point font, copy on selection, a top tab bar, tab switching, and a fullscreen shortcut.
- Existing files are backed up before replacement to `${XDG_STATE_HOME:-~/.local/state}/kitty-setup/backups/timestamp.random-suffix/`; identical files are left untouched.
- `files/` preserves original absolute paths; GNOME settings and the previous default terminal are saved separately as text snapshots.
- User configuration and data follow `XDG_CONFIG_HOME` and `XDG_DATA_HOME`. The application always installs in `~/.local/kitty.app`.
- Log out and back in to activate the desktop PATH and Nautilus extension. New Kitty windows load the new configuration.
- Run `download` again to update Kitty. No background auto-update is configured.

## Uninstall

Option 8 in the TUI or `--uninstall` removes `~/.local/kitty.app`, shell PATH snippets, the `kitty` and `kitten` links, the 7 session persistence scripts (`~/.local/bin/{kitty-session-save,kitty-tmux-restore,kitty-tmux-attach,kitty-prefill-cmd,tmux-ai-save,tmux-ai-restore,tmux-ai-resume}` + `kitty-session-restore` symlink), `kitty-restore.desktop`, the managed `# >>> kitty-tmux-session >>>` block in `~/.tmux.conf.local`, menu entries, the Nautilus extension, the configuration, and the installed fonts. User snapshot data in `~/.local/share/kitty/` and `~/.local/share/tmux/resurrect/` is preserved. Files with a saved backup are restored; other installed files are deleted. The previous `x-terminal-emulator` alternative and GNOME terminal settings are restored when a snapshot exists. Removed or replaced files are copied to a new backup directory first, and its path is printed at the end.

References: [Kitty installation and desktop integration](https://sw.kovidgoyal.net/kitty/binary/), [Nautilus extension](https://github.com/Stunkymonkey/nautilus-open-any-terminal).
