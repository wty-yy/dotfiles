#!/usr/bin/env bash
# Ubuntu/GNOME Kitty setup. Run as the desktop user; sudo is used only when needed.
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"
KITTY_APP="$HOME/.local/kitty.app"
BIN_DIR="$HOME/.local/bin"
SESSION_BIN_DIR="$SCRIPT_DIR/bin"
SESSION_SCRIPTS=(kitty-session-save kitty-tmux-restore kitty-tmux-attach kitty-prefill-cmd tmux-ai-save tmux-ai-restore tmux-ai-resume)
TMUX_BLOCK_START='# >>> kitty-tmux-session >>>'
TMUX_BLOCK_END='# <<< kitty-tmux-session <<<'
FONT_FILE="$SCRIPT_DIR/../../fonts/Caskaydia Cove Nerd Font Complete.ttf"
FONT_VERSION=3.5.1
FONT_URL="https://github.com/ryanoasis/nerd-fonts/releases/download/v$FONT_VERSION/CascadiaCode.zip"
PLUGIN_VERSION=0.8.3
PLUGIN_SCHEMA=com.github.stunkymonkey.nautilus-open-any-terminal
STEP_IDS=(download desktop path shortcut context config session)
STEP_LABELS=(
    'Download / update the latest stable Kitty release'
    'Register menu icons and launchers'
    'Add kitty and kitten to PATH'
    'Set Ctrl+Alt+T and the default terminal'
    'Add the Open Kitty Here context menu'
    'Replace Kitty config and install the bundled font (with backup)'
    'Install Kitty + Tmux Scheme A session persistence scripts & hooks'
)
UNINSTALL_LABEL='Uninstall Kitty and revert the changes made by this script'
SELECTED=(1 1 1 1 1 1 1)
MODE=tui
DRY_RUN=0
WORK_DIR=''
BACKUP_DIR=''
BACKUP_DIRS=()
UNINSTALL=0
ASSUME_YES=0
CURRENT_STEP=preflight
KITTY_ARCHIVE=''

log() { printf '\n%s\n' "$*"; }
die() { printf '\nError: %s\n' "$*" >&2; exit 1; }
cleanup() { [[ -z "$WORK_DIR" ]] || rm -rf -- "$WORK_DIR"; }
trap cleanup EXIT
trap 'printf "\nStep %s failed at line %s. Resolve the error and rerun the script.\n" "$CURRENT_STEP" "$LINENO" >&2' ERR

usage() {
    cat <<'EOF'
Usage: ./install.sh [--all | --steps download,desktop,path,shortcut,context,config,session] [--dry-run]
       ./install.sh --all --archive /path/to/kitty-VERSION-ARCH.txz
       ./install.sh --uninstall [--yes]

The TUI selects all seven steps by default. Toggle by number; Enter starts; q exits.
Option 8 selects uninstall instead of the installation steps.
  --all          Select all steps without opening the selection screen
  --steps LIST   Run only the listed steps in dependency order
  --archive FILE Install a local Kitty .txz instead of downloading (requires download step)
  --uninstall    Remove Kitty and revert this script's changes
  --yes, -y      Skip the uninstall confirmation prompt
  --dry-run      Preview the plan without downloads, installation, or changes
  -h, --help     Show this help

Run as your Ubuntu GNOME desktop user. Do not run the entire script with sudo.
EOF
}

parse_args() {
    while (($#)); do
        case "$1" in
            --all)
                ((UNINSTALL)) && die '--uninstall cannot be combined with --all or --steps'
                MODE=all; SELECTED=(1 1 1 1 1 1 1) ;;
            --steps)
                ((UNINSTALL)) && die '--uninstall cannot be combined with --all or --steps'
                (($# >= 2)) && [[ -n "$2" ]] || die '--steps requires a comma-separated list of step names'
                MODE=steps; SELECTED=(0 0 0 0 0 0 0)
                local items item index found
                IFS=, read -r -a items <<< "$2"
                for item in "${items[@]}"; do
                    found=0
                    for index in "${!STEP_IDS[@]}"; do
                        if [[ "$item" == "${STEP_IDS[index]}" ]]; then
                            SELECTED[index]=1; found=1
                        fi
                    done
                    ((found)) || die "Unknown step: $item"
                done
                shift ;;
            --uninstall)
                [[ "$MODE" == tui ]] || die '--uninstall cannot be combined with --all or --steps'
                UNINSTALL=1; MODE=uninstall ;;
            --archive)
                (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || die '--archive requires a local .txz file'
                KITTY_ARCHIVE="$2"; shift ;;
            --yes|-y) ASSUME_YES=1 ;;
            --dry-run) DRY_RUN=1 ;;
            -h|--help) usage; exit 0 ;;
            *) die "Unknown argument: $1" ;;
        esac
        shift
    done
    ((ASSUME_YES && !UNINSTALL)) && die '--yes is only valid with --uninstall'
    return 0
}

select_steps() {
    [[ -t 0 && -t 1 ]] || die 'No interactive terminal available. Use --all or --steps.'
    local input index mark
    while true; do
        [[ "${TERM:-dumb}" == dumb ]] || printf '\033[2J\033[H'
        printf '╔══════════════════════════════════════════════════════╗\n'
        printf '║              Kitty Installation & Setup              ║\n'
        printf '╚══════════════════════════════════════════════════════╝\n\n'
        for index in "${!STEP_IDS[@]}"; do
            mark=' '; ((SELECTED[index])) && mark=x
            printf '  %s. [%s] %s\n' "$((index + 1))" "$mark" "${STEP_LABELS[index]}"
        done
        mark=' '; ((UNINSTALL)) && mark=x
        printf '  %s. [%s] %s\n' "$((${#STEP_IDS[@]} + 1))" "$mark" "$UNINSTALL_LABEL"
        printf '\n  1-8 toggle | a select all | n clear all | Enter start | q quit\n'
        printf '  Existing files are backed up; dependencies follow the selected steps.\n\n> '
        IFS= read -r input || exit 0
        case "$input" in
            [1-7]) index=$((input - 1)); SELECTED[index]=$((1 - SELECTED[index])); UNINSTALL=0 ;;
            8) UNINSTALL=$((1 - UNINSTALL)); ((UNINSTALL)) && SELECTED=(0 0 0 0 0 0 0) ;;
            a|A) SELECTED=(1 1 1 1 1 1 1); UNINSTALL=0 ;;
            n|N) SELECTED=(0 0 0 0 0 0 0); UNINSTALL=0 ;;
            '') return ;;
            q|Q) exit 0 ;;
        esac
    done
}

ensure_backup_dir() {
    if [[ -z "$BACKUP_DIR" ]]; then
        mkdir -p -- "$STATE_HOME/kitty-setup/backups"
        BACKUP_DIR="$(mktemp -d "$STATE_HOME/kitty-setup/backups/$(date +%Y%m%d-%H%M%S).XXXXXX")"
        printf 'Backup directory: %s\n' "$BACKUP_DIR"
    fi
}

backup_file() {
    local file="$1"
    if [[ -e "$file" || -L "$file" ]]; then
        ensure_backup_dir
        mkdir -p -- "$BACKUP_DIR/files$(dirname -- "$file")"
        cp -a -- "$file" "$BACKUP_DIR/files$file"
        if [[ -L "$file" && -f "$file" ]]; then
            mkdir -p -- "$BACKUP_DIR/symlink-contents$(dirname -- "$file")"
            cp -L -- "$file" "$BACKUP_DIR/symlink-contents$file"
        fi
    fi
}

install_file() {
    local source="$1" target="$2"
    if [[ -f "$target" && ! -L "$target" ]] && cmp -s -- "$source" "$target"; then return; fi
    backup_file "$target"
    mkdir -p -- "$(dirname -- "$target")"
    # Replace a symlink instead of overwriting the file it points to.
    [[ ! -L "$target" ]] || rm -- "$target"
    install -m 644 -- "$source" "$target"
}

install_executable() {
    local source="$1" target="$2"
    if [[ -f "$target" && ! -L "$target" && -x "$target" ]] && cmp -s -- "$source" "$target"; then return; fi
    backup_file "$target"
    mkdir -p -- "$(dirname -- "$target")"
    [[ ! -L "$target" ]] || rm -- "$target"
    install -m 755 -- "$source" "$target"
}

save_settings() {
    ensure_backup_dir
    gsettings list-recursively "$1" > "$BACKUP_DIR/$1.txt"
}

preflight() {
    ((EUID != 0)) || die 'Run as a regular desktop user; the script uses sudo when needed.'
    [[ "$(uname -s)" == Linux && -f /etc/os-release ]] || die 'Only Ubuntu GNOME is supported.'
    # shellcheck disable=SC1091
    source /etc/os-release
    [[ "$ID" == ubuntu ]] || die 'This script requires Ubuntu GNOME.'
    if ((SELECTED[1] || SELECTED[2] || SELECTED[3] || SELECTED[4])); then
        if ((!SELECTED[0])); then
            [[ -x "$KITTY_APP/bin/kitty" ]] || die 'Kitty was not found in the official installation directory. Select download too.'
        fi
    fi
    if ((SELECTED[4] && !SELECTED[2])); then
        command -v kitty >/dev/null || die 'The context menu requires the kitty command. Select path too.'
    fi
    if ((SELECTED[3] || SELECTED[4])); then
        [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]] || die 'Shortcut and context menu setup require a GNOME desktop session.'
        [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]] || die 'No desktop D-Bus session found. Run this script in a desktop terminal.'
        command -v gsettings >/dev/null || die 'gsettings was not found.'
    fi
    if ((SELECTED[3])); then
        gsettings get org.gnome.settings-daemon.plugins.media-keys terminal >/dev/null
        gsettings get org.gnome.desktop.default-applications.terminal exec >/dev/null
    fi
    if ((SELECTED[5])); then
        [[ -f "$SCRIPT_DIR/kitty.conf" ]] || die 'Missing kitty.conf. Keep it next to install.sh.'
    fi
    if ((SELECTED[6])); then
        local script
        for script in "${SESSION_SCRIPTS[@]}"; do
            [[ -f "$SESSION_BIN_DIR/$script" ]] || die "Missing session script: $SESSION_BIN_DIR/$script"
        done
    fi
}

install_dependencies() {
    local packages=() missing=() package
    ((SELECTED[0] || SELECTED[4])) && packages+=(curl ca-certificates xz-utils)
    ((SELECTED[1] || SELECTED[6])) && packages+=(python3 desktop-file-utils)
    ((SELECTED[3])) && packages+=(libglib2.0-bin)
    ((SELECTED[4])) && packages+=(python3-nautilus gir1.2-gtk-4.0 libglib2.0-bin gettext make)
    if ((SELECTED[5])); then
        packages+=(fontconfig)
        [[ -f "$FONT_FILE" ]] || packages+=(curl ca-certificates unzip)
    fi
    for package in "${packages[@]}"; do
        if [[ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)" != 'install ok installed' ]]; then
            missing+=("$package")
        fi
    done
    if ((${#missing[@]})); then
        log "Installing dependencies: ${missing[*]}"
        sudo apt-get update
        sudo apt-get install -y "${missing[@]}"
    fi
}

download() {
    local archive="$KITTY_ARCHIVE" arch version filename cache url staged previous=''
    if [[ -z "$archive" ]]; then
        case "$(uname -m)" in
            x86_64|amd64) arch=x86_64 ;;
            aarch64|armv8*) arch=arm64 ;;
            *) die "No Kitty binary available for architecture $(uname -m)" ;;
        esac
        if ! curl -fL --connect-timeout 15 --max-time 60 --retry 3 --retry-all-errors \
            https://sw.kovidgoyal.net/kitty/current-version.txt -o "$WORK_DIR/version.txt"; then
            die 'Could not fetch the latest version. To install offline, rerun with --archive /path/to/kitty-VERSION-ARCH.txz.'
        fi
        version="$(tr -d '\r\n' < "$WORK_DIR/version.txt")"
        [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Invalid Kitty release version: $version"
        filename="kitty-$version-$arch.txz"
        cache="${XDG_CACHE_HOME:-$HOME/.cache}/kitty-setup"
        mkdir -p -- "$cache"
        archive="$cache/$filename"
        url="https://github.com/kovidgoyal/kitty/releases/download/v$version/$filename"
        if [[ ! -f "$archive" ]]; then
            log "Downloading $url (partial downloads are kept in $cache)"
            if ! curl -fL --connect-timeout 15 --max-time 1800 --speed-limit 1024 --speed-time 60 \
                --retry 3 --retry-all-errors --continue-at - "$url" -o "$archive.part"; then
                die "Download failed: $url
Rerun to resume, or download the file in your browser and rerun with --archive /path/to/$filename.
If the server refuses resume, remove $archive.part and retry."
            fi
            if ! xz -t -- "$archive.part"; then
                die "Downloaded archive is incomplete or corrupt: $archive.part. Remove it and retry, or use --archive."
            fi
            mv -- "$archive.part" "$archive"
        fi
    fi
    [[ -f "$archive" && -r "$archive" ]] || die "Cannot read local archive: $archive"
    log "Installing from $archive"
    xz -t -- "$archive" || die "Archive is incomplete or corrupt: $archive. Download it again."
    staged="$WORK_DIR/kitty.app"
    mkdir -p -- "$staged"
    tar --extract --xz --no-same-owner --file "$archive" --directory "$staged"
    [[ -x "$staged/bin/kitty" && -x "$staged/bin/kitten" \
        && -f "$staged/share/applications/kitty.desktop" \
        && -f "$staged/share/applications/kitty-open.desktop" ]] || die 'The archive does not contain a complete Kitty installation.'
    "$staged/bin/kitty" --version || die 'The Kitty binary cannot run on this system; check the archive architecture.'
    mkdir -p -- "$(dirname -- "$KITTY_APP")"
    if [[ -e "$KITTY_APP" || -L "$KITTY_APP" ]]; then
        ensure_backup_dir
        previous="$BACKUP_DIR/kitty.app"
        mv -- "$KITTY_APP" "$previous"
    fi
    if ! mv -- "$staged" "$KITTY_APP"; then
        [[ -z "$previous" ]] || mv -- "$previous" "$KITTY_APP"
        die 'Could not install Kitty; the previous installation was restored if present.'
    fi
}

desktop() {
    local filename
    for filename in kitty.desktop kitty-open.desktop; do
        python3 - "$KITTY_APP" "$filename" "$WORK_DIR/$filename" <<'PY'
import pathlib
import sys

app, name, output = sys.argv[1:]
# Desktop Entry Exec quoting differs from shell quoting.
binary = app + '/bin/kitty'
escaped = ''.join('\\' + c if c in '\\"`$' else c for c in binary)
escaped = escaped.replace('%', '%%').replace('\\', '\\\\')
lines = (pathlib.Path(app) / 'share/applications' / name).read_text().splitlines()
for index, line in enumerate(lines):
    if line.startswith('Exec=kitty'):
        lines[index] = 'Exec="' + escaped + '"' + line[len('Exec=kitty'):]
    elif line.startswith('TryExec='):
        lines[index] = 'TryExec=' + binary.replace('\\', '\\\\')
    elif line.startswith('Icon='):
        lines[index] = 'Icon=' + app.replace('\\', '\\\\') + '/share/icons/hicolor/256x256/apps/kitty.png'
pathlib.Path(output).write_text('\n'.join(lines) + '\n')
PY
        desktop-file-validate "$WORK_DIR/$filename"
        install_file "$WORK_DIR/$filename" "$DATA_HOME/applications/$filename"
    done
    update-desktop-database "$DATA_HOME/applications"
}

path() {
    local executable rc
    mkdir -p -- "$BIN_DIR"
    for executable in kitty kitten; do
        [[ -x "$KITTY_APP/bin/$executable" ]] || die "$executable was not found. Select download first."
        if [[ "$(readlink -- "$BIN_DIR/$executable" 2>/dev/null || true)" != "$KITTY_APP/bin/$executable" ]]; then
            [[ ! -d "$BIN_DIR/$executable" ]] || die "$BIN_DIR/$executable is a directory and cannot be replaced."
            backup_file "$BIN_DIR/$executable"
            ln -sfn -- "$KITTY_APP/bin/$executable" "$BIN_DIR/$executable"
        fi
    done
    for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zprofile" "$HOME/.zshrc"; do
        configure_shell_path "$rc"
    done
    export PATH="$BIN_DIR:$PATH"
}

configure_shell_path() {
    local rc="$1" snippet
    snippet='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
    if ! grep -Fqx "$snippet" "$rc" 2>/dev/null; then
        backup_file "$rc"
        printf '\n# Kitty setup: user executables\n%s\n' "$snippet" >> "$rc"
    fi
}

shortcut() {
    save_settings org.gnome.settings-daemon.plugins.media-keys
    save_settings org.gnome.desktop.default-applications.terminal
    update-alternatives --query x-terminal-emulator > "$BACKUP_DIR/x-terminal-emulator.txt" 2>/dev/null || true
    sudo update-alternatives --install /usr/bin/x-terminal-emulator x-terminal-emulator "$KITTY_APP/bin/kitty" 50
    sudo update-alternatives --set x-terminal-emulator "$KITTY_APP/bin/kitty"
    gsettings set org.gnome.desktop.default-applications.terminal exec x-terminal-emulator
    gsettings set org.gnome.desktop.default-applications.terminal exec-arg '-e'
    gsettings set org.gnome.settings-daemon.plugins.media-keys terminal "['<Primary><Alt>t']"
    # Preserve other terminal fallbacks, but put Kitty first.
    { printf 'kitty.desktop\n'; grep -vxF 'kitty.desktop' "$CONFIG_HOME/xdg-terminals.list" 2>/dev/null || true; } > "$WORK_DIR/xdg-terminals.list"
    install_file "$WORK_DIR/xdg-terminals.list" "$CONFIG_HOME/xdg-terminals.list"
}

context() {
    local source="$WORK_DIR/nautilus-open-any-terminal-$PLUGIN_VERSION"
    local schemas="$DATA_HOME/glib-2.0/schemas"
    local staged="$WORK_DIR/plugin/share" file relative
    curl -fL --retry 3 "https://github.com/Stunkymonkey/nautilus-open-any-terminal/archive/refs/tags/$PLUGIN_VERSION.tar.gz" -o "$WORK_DIR/context.tar.gz"
    tar -xzf "$WORK_DIR/context.tar.gz" -C "$WORK_DIR"
    make -C "$source"
    make -C "$source" install-nautilus "DESTDIR=$WORK_DIR/plugin" PREFIX=
    while IFS= read -r -d '' file; do
        relative="${file#"$staged/"}"
        install_file "$file" "$DATA_HOME/$relative"
    done < <(find "$staged" -type f -print0)
    glib-compile-schemas "$schemas"
    GSETTINGS_SCHEMA_DIR="$schemas" save_settings "$PLUGIN_SCHEMA"
    local key value
    while read -r key value; do
        GSETTINGS_SCHEMA_DIR="$schemas" gsettings set "$PLUGIN_SCHEMA" "$key" "$value"
    done <<'EOF'
terminal kitty
use-generic-terminal-name false
new-tab false
flatpak off
keybindings <Ctrl><Alt>t
EOF
    printf 'Context menu installed. Log out and back in to load the extension and updated PATH.\n'
}

config() {
    install_file "$SCRIPT_DIR/kitty.conf" "$CONFIG_HOME/kitty/kitty.conf"
    if [[ -f "$FONT_FILE" ]]; then
        install_file "$FONT_FILE" "$DATA_HOME/fonts/$(basename -- "$FONT_FILE")"
    else
        log "Repository font not found. Downloading CaskaydiaCove Nerd Font v$FONT_VERSION."
        curl -fL --retry 3 "$FONT_URL" -o "$WORK_DIR/font.zip"
        unzip -qo "$WORK_DIR/font.zip" 'CaskaydiaCoveNerdFont-*.ttf' -d "$WORK_DIR/font"
        local font
        for font in "$WORK_DIR"/font/CaskaydiaCoveNerdFont-*.ttf; do
            install_file "$font" "$DATA_HOME/fonts/$(basename -- "$font")"
        done
    fi
    fc-cache -f "$DATA_HOME/fonts"
}

configure_tmux_session_hooks() {
    local tmux_local="$HOME/.tmux.conf.local" staged="$WORK_DIR/tmux.conf.local" mode
    if [[ ! -f "$tmux_local" ]]; then
        printf 'Note: %s not found; skipped tmux Scheme A hook setup (rerun --steps session after installing tmux config).\n' "$tmux_local"
        return 0
    fi
    python3 - "$tmux_local" "$staged" "$TMUX_BLOCK_START" "$TMUX_BLOCK_END" <<'PY'
import pathlib
import re
import sys

src, dst, start_marker, end_marker = sys.argv[1:]
text = pathlib.Path(src).read_text(encoding="utf-8")

block_lines = [
    start_marker,
    "# Scheme A: tmux layout, scrollback & AI conversation persistence.",
    "# Preserves panes, scrollback, and pre-fills exact AI resume commands",
    "# (agy / agy2 / codex / claude) without auto-pressing Enter on restore.",
    "# Use `tmux-ai-resume --list | --prefill | --run` for interactive control.",
]
if "tmux_conf_update_plugins_on_launch" in text or "tmux_conf_uninstall_plugins_on_reload" in text:
    block_lines.extend([
        "# Avoid blocking cold tmux restore on GitHub plugin updates or auto-uninstalling TPM on race.",
        "tmux_conf_update_plugins_on_launch=false",
        "tmux_conf_uninstall_plugins_on_reload=false",
    ])
block_lines.extend([
    "set -g history-limit 20000",
    "set -g @resurrect-capture-pane-contents 'on'",
    "set -g @resurrect-processes 'false'",
    "set -g @continuum-restore 'on'",
    "set -g @resurrect-hook-post-save-all '~/.local/bin/tmux-ai-save'",
    "set -g @resurrect-hook-post-restore-all '~/.local/bin/tmux-ai-restore'",
    end_marker,
])
block = "\n".join(block_lines)

pattern = re.compile(
    re.escape(start_marker) + r".*?" + re.escape(end_marker),
    re.DOTALL,
)
if pattern.search(text):
    updated = pattern.sub(lambda _: block, text, count=1)
else:
    lines = text.splitlines()
    inserted = False
    for idx, line in enumerate(lines):
        if "tmux-plugins/tmux-continuum" in line and not line.lstrip().startswith("#"):
            end_idx = idx + 1
            if end_idx < len(lines) and re.match(r"^\s*#\s*set\s+-g\s+@continuum-restore\b", lines[end_idx]):
                # Replace commented default @continuum-restore line with the managed block
                lines[end_idx:end_idx + 1] = ["", *block.splitlines()]
            else:
                lines[end_idx:end_idx] = ["", *block.splitlines()]
            inserted = True
            break
    if not inserted:
        for idx, line in enumerate(lines):
            if line.strip().startswith("# -- custom variables") or line.strip() == "# EOF":
                lines[idx:idx] = [*block.splitlines(), ""]
                inserted = True
                break
    if not inserted:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(block.splitlines())
    updated = "\n".join(lines) + "\n"

pathlib.Path(dst).write_text(updated, encoding="utf-8")
PY
    if cmp -s -- "$staged" "$tmux_local"; then
        return 0
    fi
    mode="$(stat -Lc %a -- "$tmux_local")"
    backup_file "$tmux_local"
    [[ ! -L "$tmux_local" ]] || rm -- "$tmux_local"
    install -m "$mode" -- "$staged" "$tmux_local"
    printf 'Updated %s with Scheme A tmux-resurrect/continuum hooks.\n' "$tmux_local"
}

session() {
    local script link="$BIN_DIR/kitty-session-restore" desktop_out="$WORK_DIR/kitty-restore.desktop"
    mkdir -p -- "$BIN_DIR"
    for script in "${SESSION_SCRIPTS[@]}"; do
        install_executable "$SESSION_BIN_DIR/$script" "$BIN_DIR/$script"
    done
    if [[ "$(readlink -- "$link" 2>/dev/null || true)" != 'kitty-tmux-restore' ]]; then
        [[ ! -d "$link" ]] || die "$link is a directory and cannot be replaced."
        backup_file "$link"
        ln -sfn -- 'kitty-tmux-restore' "$link"
    fi

    python3 - "$BIN_DIR/kitty-tmux-restore" "$KITTY_APP" "$desktop_out" <<'PY'
import pathlib
import sys

restore_bin, app_dir, output = sys.argv[1:]
escaped_exec = ''.join('\\' + c if c in '\\"`$' else c for c in restore_bin)
escaped_exec = escaped_exec.replace('%', '%%').replace('\\', '\\\\')
try_exec = restore_bin.replace('\\', '\\\\')
icon_path = (app_dir + '/share/icons/hicolor/256x256/apps/kitty.png').replace('\\', '\\\\')

content = "\n".join([
    "[Desktop Entry]",
    "Version=1.0",
    "Type=Application",
    "Name=Kitty Workbench (Restore Tabs & Tmux)",
    "GenericName=Terminal Workbench Restorer",
    "Comment=Restore saved Kitty OS windows, tabs, SSH prefills, and Tmux Scheme A sessions",
    f"TryExec={try_exec}",
    f'Exec="{escaped_exec}"',
    f"Icon={icon_path}",
    "Categories=System;TerminalEmulator;",
    "StartupNotify=true",
    "Terminal=false",
    "",
])
pathlib.Path(output).write_text(content, encoding="utf-8")
PY
    desktop-file-validate "$desktop_out"
    install_file "$desktop_out" "$DATA_HOME/applications/kitty-restore.desktop"
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database "$DATA_HOME/applications" 2>/dev/null || true
    fi

    configure_tmux_session_hooks
    printf 'Session persistence installed. Run `kitty-session-save` to snapshot now, `kitty-tmux-restore` after reboot, and `tmux-ai-resume --list` to inspect AI panes.\n'
}

load_backup_dirs() {
    local dir
    for dir in "$STATE_HOME/kitty-setup/backups"/*/; do
        if [[ -d "$dir" ]]; then
            BACKUP_DIRS+=("$dir")
        fi
    done
}

find_backup_entry() {
    local relative="$1" dir found=''
    for dir in "${BACKUP_DIRS[@]}"; do
        if [[ -e "$dir$relative" || -L "$dir$relative" ]]; then
            found="$dir$relative"
        fi
    done
    printf '%s' "$found"
}

restore_or_remove() {
    local target="$1" entry mode
    entry="$(find_backup_entry "files$target")"
    if [[ -n "$entry" ]]; then
        backup_file "$target"
        mode="$(stat -c %a -- "$entry")"
        install -Dm "$mode" -- "$entry" "$target"
        printf 'Restored %s\n' "$target"
    elif [[ -e "$target" || -L "$target" ]]; then
        backup_file "$target"
        rm -f -- "$target"
        printf 'Removed %s\n' "$target"
    fi
}

remove_bin_link() {
    local link="$1" expected="$2" entry
    if [[ -L "$link" && "$(readlink -- "$link")" == "$expected" ]]; then
        entry="$(find_backup_entry "files$link")"
        backup_file "$link"
        rm -f -- "$link"
        if [[ -n "$entry" ]]; then
            cp -a -- "$entry" "$link"
            printf 'Restored %s\n' "$link"
        else
            printf 'Removed %s\n' "$link"
        fi
    fi
}

remove_shell_path() {
    local rc="$1" snippet tmp
    [[ -f "$rc" ]] || return 0
    snippet='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
    grep -qF -- "$snippet" "$rc" || return 0
    backup_file "$rc"
    tmp="$(mktemp)"
    grep -vxF -e "$snippet" -e '# Kitty setup: user executables' -- "$rc" > "$tmp" || true
    install -m "$(stat -c %a -- "$rc")" -- "$tmp" "$rc"
    rm -f -- "$tmp"
    printf 'Cleaned PATH setup in %s\n' "$rc"
}

restore_gsettings() {
    local schema="$1" entry
    entry="$(find_backup_entry "$schema.txt")"
    if [[ -n "$entry" ]]; then
        while read -r name key value; do
            gsettings set "$name" "$key" "$value" || true
        done < "$entry"
        printf 'Restored GNOME settings: %s\n' "$schema"
        return 0
    fi
    case "$schema" in
        org.gnome.desktop.default-applications.terminal)
            gsettings reset "$schema" exec || true
            gsettings reset "$schema" exec-arg || true ;;
        org.gnome.settings-daemon.plugins.media-keys)
            gsettings reset "$schema" terminal || true ;;
    esac
    return 0
}

uninstall_context() {
    local schemas="$DATA_HOME/glib-2.0/schemas" mo
    if [[ -f "$schemas/$PLUGIN_SCHEMA.gschema.xml" ]] && [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]] && command -v gsettings >/dev/null; then
        GSETTINGS_SCHEMA_DIR="$schemas" gsettings reset-recursively "$PLUGIN_SCHEMA" 2>/dev/null || true
    fi
    restore_or_remove "$DATA_HOME/nautilus-python/extensions/nautilus_open_any_terminal.py"
    restore_or_remove "$schemas/$PLUGIN_SCHEMA.gschema.xml"
    for mo in "$DATA_HOME"/locale/*/LC_MESSAGES/nautilus-open-any-terminal.mo; do
        if [[ -e "$mo" ]]; then
            restore_or_remove "$mo"
        fi
    done
    if [[ -d "$schemas" ]] && command -v glib-compile-schemas >/dev/null; then
        glib-compile-schemas "$schemas"
    fi
    rmdir -- "$DATA_HOME/nautilus-python/extensions" "$DATA_HOME/nautilus-python" 2>/dev/null || true
    printf 'Context menu integration removed.\n'
}

uninstall_shortcut() {
    local file="$CONFIG_HOME/xdg-terminals.list" tmp entry previous=''
    if [[ -f "$file" ]]; then
        backup_file "$file"
        tmp="$(mktemp)"
        grep -vxF 'kitty.desktop' -- "$file" > "$tmp" || true
        if grep -q '[^[:space:]]' -- "$tmp"; then
            install -m "$(stat -c %a -- "$file")" -- "$tmp" "$file"
        else
            rm -f -- "$file"
        fi
        rm -f -- "$tmp"
    fi
    entry="$(find_backup_entry 'x-terminal-emulator.txt')"
    if [[ -n "$entry" ]]; then
        previous="$(sed -n 's/^Value: //p' "$entry" | head -n 1)"
    fi
    if update-alternatives --query x-terminal-emulator 2>/dev/null | grep -Fqx "Alternative: $KITTY_APP/bin/kitty"; then
        sudo update-alternatives --remove x-terminal-emulator "$KITTY_APP/bin/kitty" || true
        if [[ -n "$previous" && "$previous" != "$KITTY_APP/bin/kitty" && -x "$previous" ]]; then
            sudo update-alternatives --set x-terminal-emulator "$previous"
        fi
    fi
    if [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]] && command -v gsettings >/dev/null; then
        restore_gsettings org.gnome.desktop.default-applications.terminal
        restore_gsettings org.gnome.settings-daemon.plugins.media-keys
    else
        printf 'No desktop session detected; skipped GNOME terminal settings.\n'
    fi
}

uninstall_path() {
    local executable rc
    for executable in kitty kitten; do
        remove_bin_link "$BIN_DIR/$executable" "$KITTY_APP/bin/$executable"
    done
    for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zprofile" "$HOME/.zshrc"; do
        remove_shell_path "$rc"
    done
}

uninstall_desktop() {
    local filename
    for filename in kitty.desktop kitty-open.desktop; do
        restore_or_remove "$DATA_HOME/applications/$filename"
    done
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database "$DATA_HOME/applications" 2>/dev/null || true
    fi
}

uninstall_config() {
    local bundled font
    restore_or_remove "$CONFIG_HOME/kitty/kitty.conf"
    rmdir -- "$CONFIG_HOME/kitty" 2>/dev/null || true
    bundled="$DATA_HOME/fonts/$(basename -- "$FONT_FILE")"
    restore_or_remove "$bundled"
    for font in "$DATA_HOME"/fonts/CaskaydiaCoveNerdFont-*.ttf; do
        if [[ -e "$font" ]]; then
            restore_or_remove "$font"
        fi
    done
    if [[ -d "$DATA_HOME/fonts" ]] && command -v fc-cache >/dev/null; then
        fc-cache -f "$DATA_HOME/fonts" >/dev/null
    fi
}

uninstall_session() {
    local script tmux_local="$HOME/.tmux.conf.local" tmp mode
    for script in "${SESSION_SCRIPTS[@]}"; do
        restore_or_remove "$BIN_DIR/$script"
    done
    remove_bin_link "$BIN_DIR/kitty-session-restore" 'kitty-tmux-restore'
    restore_or_remove "$DATA_HOME/applications/kitty-restore.desktop"
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database "$DATA_HOME/applications" 2>/dev/null || true
    fi
    if [[ -f "$tmux_local" ]] && grep -Fq -- "$TMUX_BLOCK_START" "$tmux_local"; then
        tmp="$(mktemp)"
        python3 - "$tmux_local" "$tmp" "$TMUX_BLOCK_START" "$TMUX_BLOCK_END" <<'PY'
import pathlib
import re
import sys

src, dst, start_marker, end_marker = sys.argv[1:]
text = pathlib.Path(src).read_text(encoding="utf-8")
pattern = re.compile(
    r"\n?" + re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\n?",
    re.DOTALL,
)
cleaned = pattern.sub("\n", text)
cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
if cleaned and not cleaned.endswith("\n"):
    cleaned += "\n"
pathlib.Path(dst).write_text(cleaned, encoding="utf-8")
PY
        mode="$(stat -Lc %a -- "$tmux_local")"
        backup_file "$tmux_local"
        [[ ! -L "$tmux_local" ]] || rm -- "$tmux_local"
        install -m "$mode" -- "$tmp" "$tmux_local"
        rm -f -- "$tmp"
        printf 'Removed kitty-tmux-session block from %s\n' "$tmux_local"
    fi
    printf 'Session persistence removed (user snapshots preserved in %s/kitty and %s/tmux/resurrect).\n' "$DATA_HOME" "$DATA_HOME"
}

uninstall_download() {
    if [[ -d "$KITTY_APP" ]]; then
        rm -rf -- "$KITTY_APP"
        printf 'Removed %s\n' "$KITTY_APP"
    fi
}

preflight_uninstall() {
    ((EUID != 0)) || die 'Run as a regular desktop user; the script uses sudo when needed.'
    [[ "$(uname -s)" == Linux && -f /etc/os-release ]] || die 'Only Ubuntu GNOME is supported.'
    # shellcheck disable=SC1091
    source /etc/os-release
    [[ "$ID" == ubuntu ]] || die 'This script requires Ubuntu GNOME.'
}

confirm_uninstall() {
    local answer
    printf "This removes Kitty and reverts this script's changes. Type yes to continue: "
    IFS= read -r answer || true
    [[ "$answer" == yes ]] || die 'Uninstall cancelled.'
}

uninstall() {
    CURRENT_STEP=uninstall
    load_backup_dirs
    uninstall_session
    uninstall_context
    uninstall_shortcut
    uninstall_path
    uninstall_desktop
    uninstall_config
    uninstall_download
    log 'Uninstall complete. Log out and back in to finish removing the desktop integration.'
    [[ -z "$BACKUP_DIR" ]] || printf 'Safety backup of removed files: %s\n' "$BACKUP_DIR"
}

uninstall_main() {
    if ((DRY_RUN)); then
        printf '  [uninstall] %s\n' "$UNINSTALL_LABEL"
        log 'Preview complete. No installation or configuration changes were made.'
        return 0
    fi
    preflight_uninstall
    ((ASSUME_YES)) || confirm_uninstall
    uninstall
}

main() {
    parse_args "$@"
    if [[ "$MODE" == tui ]] && ((!DRY_RUN)); then select_steps; fi
    if [[ -n "$KITTY_ARCHIVE" ]]; then
        ((!UNINSTALL && SELECTED[0])) || die '--archive requires the download step and cannot be combined with --uninstall'
        [[ -f "$KITTY_ARCHIVE" && -r "$KITTY_ARCHIVE" ]] || die "Cannot read local archive: $KITTY_ARCHIVE"
        printf '  Local archive: %s\n' "$KITTY_ARCHIVE"
    fi
    if ((UNINSTALL)); then uninstall_main; return; fi
    local index count=0 total=0
    for index in "${!STEP_IDS[@]}"; do
        if ((SELECTED[index])); then
            total=$((total + 1))
            printf '  [%s] %s\n' "${STEP_IDS[index]}" "${STEP_LABELS[index]}"
        fi
    done
    ((total)) || { log 'No steps selected.'; return; }
    if ((DRY_RUN)); then log 'Preview complete. No installation or configuration changes were made.'; return; fi
    preflight
    WORK_DIR="$(mktemp -d)"
    install_dependencies
    # PATH comes before desktop integrations regardless of the menu order.
    for index in 0 2 1 3 4 5 6; do
        if ((SELECTED[index])); then
            count=$((count + 1)); CURRENT_STEP="${STEP_IDS[index]}"
            log "[$count/$total] ${STEP_LABELS[index]}"
            "${STEP_IDS[index]}"
        fi
    done
    log 'All selected steps completed. New terminals load the updated config. Log out and back in to activate the desktop PATH and context menu.'
    [[ -z "$BACKUP_DIR" ]] || printf 'Original configuration backup: %s\n' "$BACKUP_DIR"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
