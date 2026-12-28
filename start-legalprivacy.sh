#!/usr/bin/env bash
# Double-click (macOS: .command; Linux: "Run in terminal") to run legalPrivacy from source.
# Sets up a private environment on first run, and updates it whenever the requirements change.
#
#   ./start-legalprivacy.sh                    start it in the BACKGROUND (Linux): no terminal needs to stay open, closing
#                                              this window does not stop it; prints the link. If it is installed as a
#                                              service, the service is restarted instead (never two copies).
#                                              A copy that is already running is stopped first, so running this again
#                                              always leaves exactly one fresh copy (safe to run any number of times)
#   ./start-legalprivacy.sh --foreground       the old way: run it in this window until you close it or press Ctrl+C
#                                              (also stops a copy already running first)
#   ./start-legalprivacy.sh --stop             stop it (the service, or the background copy)
#   ./start-legalprivacy.sh --service          Linux: install (or refresh) it as a system service that runs as YOU (not
#                                              root), starts at boot, and any account on this computer can control with
#                                              plain systemctl (start, stop, restart, status). Restarts it and prints
#                                              the dashboard link. Needs your password (sudo) only when the
#                                              service file is new or changed.
#   ./start-legalprivacy.sh --update           git pull, then everything that must follow: dependencies, the service
#                                              file, and a restart; prints the dashboard link
#   ./start-legalprivacy.sh --update --force   when a normal update is stuck (edited files, a half-done merge, another
#                                              branch, files owned by root): switch to the newest master anyway. Your
#                                              own changes are saved first (git stash, and a backup branch), not deleted
#   ./start-legalprivacy.sh --uninstall-service   remove that service again
#   ./start-legalprivacy.sh --url              print the dashboard link (for the service, or a running copy)
cd "$(dirname "$0")" || exit 1
# Run as yourself, never as root: with sudo the service, its settings and the git checkout would end up owned by root
# (then a later git pull fails with "insufficient permission"). Give the files back and start again as you.
if [ "$(id -u)" = 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
  if find . -xdev -user 0 -print -quit 2>/dev/null | grep -q .; then
    chown -R "$SUDO_USER":"$(id -gn "$SUDO_USER")" . && echo "Gave the files in $(pwd) back to $SUDO_USER (some were owned by root)."
  fi
  echo "No need for sudo: running as $SUDO_USER (it asks for your password itself when it needs it)."
  exec sudo -u "$SUDO_USER" -H bash "$0" "$@"
fi
# Which version is this? (and a warning when a git pull could not have updated it)
if [ -d .git ] && command -v git >/dev/null 2>&1; then
  BR=$(git rev-parse --abbrev-ref HEAD 2>/dev/null); REV=$(git rev-parse --short HEAD 2>/dev/null)
  echo "legalPrivacy from git: ${REV:-?} on branch ${BR:-?}"
  case "$BR" in master|main) ;; *) echo "  Note: this is branch '$BR', not master. To get updates:  git checkout master && git pull" ;; esac
  if find .git -xdev ! -user "$(id -u)" -print -quit 2>/dev/null | grep -q .; then
    echo "  Note: some files in .git belong to another account (root?), so git pull may fail. Fix:  sudo chown -R $(id -un): $(pwd)"
  fi
fi
PY=$(command -v python3 || command -v python) || { echo "Python 3.10+ is required."; read -r -p "Press Enter…"; exit 1; }
NEED=0
# A first run that was cancelled (or a missing python3-venv, or a Python upgrade) can leave .venv with a python
# but no pip: check pip really works, and if not, make the environment again from scratch.
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  echo "Setting things up, one moment…"
  if ! { "$PY" -m venv --clear .venv && .venv/bin/python -m pip --version >/dev/null 2>&1; }; then
    rm -rf .venv
    echo "Could not create the environment. On Debian or Ubuntu first run:  sudo apt install python3-venv"
    read -r -p "Press Enter…"; exit 1
  fi
  NEED=1
fi
SUM=$(cksum pyproject.toml | cut -d' ' -f1)
[ "$(cat .venv/.installed 2>/dev/null)" = "$SUM" ] || NEED=1
if [ "$NEED" = 1 ]; then
  echo "Installing or updating what legalPrivacy needs…"
  .venv/bin/python -m pip install --quiet -e ".[remote]" || { echo "Install failed"; read -r -p "Press Enter…"; exit 1; }
  echo "$SUM" > .venv/.installed
fi
DIR=$(pwd)
ME=$(id -un); MYGROUP=$(id -gn)
UNIT="/etc/systemd/system/legalprivacy.service"               # system service, runs as you
POLKIT="/etc/polkit-1/rules.d/49-legalprivacy.rules"          # lets any local account start/stop/restart it
OLD_UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/legalprivacy.service"   # the older per-login (user) service
# systemctl --user needs these; a plain ssh or su shell often lacks them ("Failed to connect to user scope bus").
[ -n "${XDG_RUNTIME_DIR:-}" ] || { [ -d "/run/user/$(id -u)" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"; }
[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] || { [ -S "${XDG_RUNTIME_DIR:-/nonexistent}/bus" ] && export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"; }
# A running copy is named "legalprivacy"; older versions showed up as this folder's python running "-m legalprivacy".
is_running() { pgrep -x legalprivacy >/dev/null 2>&1 || pgrep -f "$DIR/.venv/bin/python -m legalprivacy( |$)" >/dev/null 2>&1; }
has_service() { [ -f "$UNIT" ] && command -v systemctl >/dev/null 2>&1; }
service_active() { command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet legalprivacy.service 2>/dev/null; }
old_service_active() { command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet legalprivacy.service 2>/dev/null; }
# systemctl for the service: without a password where the polkit rule allows it, else with sudo.
sctl() { systemctl --no-ask-password "$@" 2>/dev/null || sudo systemctl "$@"; }
# Wait until the dashboard answers with a valid link (up to 30 s) and print it; if it never does, say so and show why.
# The link is re-read on every attempt, and the probe asks for /api/state with the token from that link and wants
# a version back: the old probe stripped the token and treated any answer — including the "wrong link" page — as
# up, so it could print a stale link and declare success while the server rejected that token.
show_url() {
  U=""
  for _ in $(seq 1 30); do
    U=$(.venv/bin/python -m legalprivacy.launcher --url 2>/dev/null)
    if .venv/bin/python - "${U%%\?*}" "${U##*t=}" <<'PYEOF' 2>/dev/null; then echo "Dashboard:  $U"; return 0; fi
import json, sys, urllib.request
base, tok = sys.argv[1], sys.argv[2]
req = urllib.request.Request(base + "/api/state", headers={"X-Token": tok})
try:
    with urllib.request.urlopen(req, timeout=2) as r:
        sys.exit(0 if r.status == 200 and "version" in json.loads(r.read().decode() or "{}") else 1)
except Exception:
    sys.exit(1)
PYEOF
    sleep 1
  done
  echo "The dashboard did not answer with a valid link (last tried $U)."
  echo "The running copy's current link is on 'systemctl status legalprivacy', or run './start-legalprivacy.sh --url'."
  if has_service; then
    echo "The service's state and last messages:"
    systemctl status legalprivacy.service --no-pager -n 15 2>/dev/null | sed 's/^/  /'
    echo "Full log:  journalctl -u legalprivacy -n 50 --no-pager"
  fi
  return 1
}
remove_old_user_service() {
  if [ -f "$OLD_UNIT" ]; then
    systemctl --user disable --now legalprivacy.service >/dev/null 2>&1
    rm -f "$OLD_UNIT"
    systemctl --user daemon-reload >/dev/null 2>&1
    echo "Removed the older per-login service ($OLD_UNIT)."
  fi
}
# Stop every running copy: the tidy way first (as Ctrl+C: Tor and the relay stop too), then by force after 12 s.
stop_running() {
  service_active && sctl stop legalprivacy.service
  old_service_active && systemctl --user stop legalprivacy.service 2>/dev/null
  is_running || return 1
  killall legalprivacy 2>/dev/null; pkill -x legalprivacy 2>/dev/null
  pkill -f "$DIR/.venv/bin/python -m legalprivacy( |$)" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do is_running || return 0; sleep 1; done
  killall -9 legalprivacy 2>/dev/null; pkill -9 -x legalprivacy 2>/dev/null
  pkill -9 -f "$DIR/.venv/bin/python -m legalprivacy( |$)" 2>/dev/null
  sleep 1
  ! is_running
}
# After writing the file and daemon-reload, systemd must know the service; if it still doesn't, say exactly why.
ensure_known() {
  systemctl cat legalprivacy.service >/dev/null 2>&1 && return 0
  echo "systemd still does not see $UNIT. What is there:"
  ls -lZ "$UNIT" 2>/dev/null | sed 's/^/  /' || echo "  (no such file)"
  sudo systemd-analyze verify "$UNIT" 2>&1 | head -5 | sed 's/^/  /'
  echo "Please send these lines. Nothing was started."
  exit 1
}
install_service() {
  # Inside a toolbox/distrobox container, /etc/systemd is the container's, not your computer's ("Unit ... not found").
  if [ -f /run/.toolboxenv ] || [ -n "${DISTROBOX_ENTER_PATH:-}" ]; then
    echo "This terminal is inside a toolbox/distrobox container, where the service can't be managed. Run this script from a normal terminal."
    exit 1
  fi
  BASH_BIN=$(command -v bash); BASH_BIN=$(readlink -f "$BASH_BIN" 2>/dev/null || echo "$BASH_BIN")
  command -v systemctl >/dev/null 2>&1 || { echo "systemd was not found: --service needs a Linux system with systemd."; exit 1; }
  TMPU=$(mktemp); TMPP=$(mktemp)
  cat > "$TMPU" <<UNITEOF
# Written by start-legalprivacy.sh. Runs as $ME (not root), so it uses your own Firefox and settings, headless.
[Unit]
Description=legalPrivacy (background noise, dashboard on 127.0.0.1)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$ME
Group=$MYGROUP
WorkingDirectory=$DIR
Environment=LEGALPRIVACY_SERVICE=1
# Through this script, so a changed requirements list is installed before every start (a git pull never breaks it).
# Through bash: SELinux (Fedora) does not let a system service run a script that lives in a home folder directly.
ExecStart=$BASH_BIN "$DIR/start-legalprivacy.sh" --run-service
NotifyAccess=main
Restart=always
RestartSec=15
TimeoutStopSec=30
KillMode=control-group
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNITEOF
  cat > "$TMPP" <<'POLEOF'
// Written by start-legalprivacy.sh: any account logged in on this computer may start, stop or restart legalPrivacy
// with plain systemctl (no sudo). Only this one service; nothing else is allowed.
polkit.addRule(function(action, subject) {
  if (action.id == "org.freedesktop.systemd1.manage-units" && action.lookup("unit") == "legalprivacy.service" &&
      subject.local && subject.active) {
    var verb = action.lookup("verb");
    if (verb == "start" || verb == "stop" || verb == "restart" || verb == "try-restart" || verb == "reload-or-restart")
      return polkit.Result.YES;
  }
});
POLEOF
  # Only a new or changed service file needs your password (sudo); otherwise it is just restarted, with no password.
  same_polkit=1
  [ -d /etc/polkit-1/rules.d ] && ! cmp -s "$TMPP" "$POLKIT" && same_polkit=0
  if cmp -s "$TMPU" "$UNIT" && [ "$same_polkit" = 1 ]; then
    rm -f "$TMPU" "$TMPP"
    remove_old_user_service
    is_running && ! service_active && { killall legalprivacy 2>/dev/null; sleep 2; }
    if ! systemctl cat legalprivacy.service >/dev/null 2>&1; then    # the file is there but systemd hasn't read it
      echo "Telling systemd about the service file (needs your password for sudo)…"
      command -v restorecon >/dev/null 2>&1 && sudo restorecon "$UNIT" "$POLKIT" 2>/dev/null
      sudo systemctl daemon-reload
      ensure_known
      sudo systemctl enable legalprivacy.service >/dev/null 2>&1
    fi
    sctl restart legalprivacy.service \
      || { echo "It did not start. See why:  journalctl -u legalprivacy -n 50"; exit 1; }
  else
    echo "Installing the service file in /etc/systemd/system (needs your password for sudo; only when the file is new or changed)…"
    # tee writes in place, so the file gets the label systemd may read (SELinux); restorecon makes sure of it.
    sudo tee "$UNIT" <"$TMPU" >/dev/null && sudo chmod 0644 "$UNIT" || { rm -f "$TMPU" "$TMPP"; echo "Could not write $UNIT"; exit 1; }
    if [ -d /etc/polkit-1/rules.d ]; then sudo tee "$POLKIT" <"$TMPP" >/dev/null && sudo chmod 0644 "$POLKIT"; fi
    command -v restorecon >/dev/null 2>&1 && sudo restorecon "$UNIT" "$POLKIT" 2>/dev/null
    rm -f "$TMPU" "$TMPP"
    remove_old_user_service
    is_running && ! service_active && { killall legalprivacy 2>/dev/null; sleep 2; }   # a background copy would hold the port
    sudo systemctl daemon-reload
    ensure_known
    sudo systemctl enable legalprivacy.service >/dev/null 2>&1; sudo systemctl restart legalprivacy.service \
      || { echo "The service file is in place but it did not start. See why:  journalctl -u legalprivacy -n 50"; exit 1; }
  fi
  echo
  show_url || exit 1
  echo "legalPrivacy is running as a system service (as $ME), and starts at boot."
  echo "Control it (any account):  systemctl status|restart|stop|start legalprivacy"
  echo "See its messages:           journalctl -u legalprivacy -f"
  echo "Update it:                  ./start-legalprivacy.sh --update"
  echo "Remove it:                  ./start-legalprivacy.sh --uninstall-service"
}
# The repository's public HTTPS address, even when this copy was cloned with git@github.com:… : the repository is
# public, so an update never needs a GitHub login or an SSH key (which the service or a new terminal may not have).
public_url() {
  local u
  u=$(git remote get-url origin 2>/dev/null)
  case "$u" in
    git@github.com:*) echo "https://github.com/${u#git@github.com:}" ;;
    ssh://git@github.com/*) echo "https://github.com/${u#ssh://git@github.com/}" ;;
    https://github.com/*) echo "$u" ;;
    *) echo "https://github.com/asonpeikoff/legalprivacy.git" ;;
  esac
}

# --update --force: make this checkout the newest master whatever state it is in. Nothing of yours is thrown away:
# local commits stay on a backup branch and edited or new files go into git stash. Ignored files (.venv) are untouched.
force_update() {
  local url stamp g
  url=$(public_url); stamp=$(date +%Y%m%d-%H%M%S)-$$
  g() { git -c user.name=legalPrivacy -c user.email=update@localhost -c credential.helper= -c core.hooksPath=/dev/null "$@"; }
  if find . -xdev ! -user "$(id -u)" -print -quit 2>/dev/null | grep -q .; then
    echo "Some files belong to another account; taking them back (needs your password for sudo)…"
    sudo chown -R "$(id -un):$(id -gn)" . || return 1
  fi
  if ! pgrep -x git >/dev/null 2>&1; then rm -f .git/index.lock; fi   # left behind by an interrupted git
  # Download first: with no network, nothing here is changed.
  GIT_TERMINAL_PROMPT=0 g fetch "$url" master || return 1
  g rev-parse --verify -q HEAD >/dev/null || return 1
  g branch "backup-$stamp" HEAD || return 1
  g merge --quit >/dev/null 2>&1; g rebase --quit >/dev/null 2>&1; g cherry-pick --quit >/dev/null 2>&1
  g reset -q || return 1                        # clears conflict markers from the index; the files stay as they are
  if [ -n "$(g status --porcelain)" ]; then
    g stash push -q -u -m "before forced update $stamp" || return 1
    echo "Your changed files were saved. See them with: git stash list"
  fi
  g checkout -q -f -B master FETCH_HEAD || return 1
  g update-ref refs/remotes/origin/master HEAD
  echo "Now on the newest master. Your previous commit is kept as branch backup-$stamp."
}

case "${1:-}" in
  --stop)
    if is_running || service_active || old_service_active; then
      stop_running
      is_running && { echo "It did not stop; force it with: killall -9 legalprivacy"; exit 1; }
      echo "legalPrivacy stopped."
      has_service && echo "(The service starts again at boot, or now with: systemctl start legalprivacy)"
    else
      echo "legalPrivacy is not running."
    fi
    exit 0 ;;
  --foreground)
    shift
    stop_running && echo "Stopped the copy that was already running."
    exec .venv/bin/python -m legalprivacy "$@" ;;
  --run-service)                       # what the service runs (the requirements check above has just run)
    exec .venv/bin/python -m legalprivacy --no-browser ;;
  --url)
    exec .venv/bin/python -m legalprivacy.launcher --url ;;
  --service)
    install_service
    exit 0 ;;
  --update)
    [ -z "${2:-}" ] || [ "$2" = --force ] || { echo "Unknown option '$2'. Use: --update or --update --force"; exit 1; }
    if [ -d .git ] && [ "${2:-}" = --force ]; then
      echo "Forcing the newest version…"
      force_update || { echo "The forced update did not work (see above). Nothing was restarted."; exit 1; }
    elif [ -d .git ]; then
      echo "Getting the newest version…"
      # Always over public HTTPS (public_url): an update never needs a GitHub login or SSH key.
      URL=$(public_url)
      BR=$(git rev-parse --abbrev-ref HEAD 2>/dev/null); [ "$BR" = HEAD ] && BR=master
      # fileMode=false: a "chmod +x" on this script is not an edit, and must not make git refuse the update.
      GIT_TERMINAL_PROMPT=0 git -c credential.helper= -c core.fileMode=false pull --ff-only "$URL" "$BR" \
        || { echo "git pull did not work (see above). Nothing was restarted. To update anyway:  ./start-legalprivacy.sh --update --force"; exit 1; }
      git update-ref "refs/remotes/origin/$BR" HEAD 2>/dev/null   # so "git status" does not say you are behind
    fi
    # Run again on the new script, so its new requirements check and service file are the ones used.
    # Through bash, so it works even when the file is not marked executable ("Permission denied" otherwise).
    if has_service || [ -f "$OLD_UNIT" ]; then exec bash "$DIR/start-legalprivacy.sh" --service; fi
    exec bash "$DIR/start-legalprivacy.sh" ;;
  --uninstall-service)
    if [ -f "$UNIT" ]; then
      sudo systemctl disable --now legalprivacy.service 2>/dev/null
      sudo rm -f "$UNIT" "$POLKIT"
      sudo systemctl daemon-reload 2>/dev/null
    fi
    remove_old_user_service
    echo "The legalPrivacy service was removed."
    exit 0 ;;
esac
if [ "$(uname -s)" = "Linux" ] && command -v systemctl >/dev/null 2>&1 && { [ -f "$UNIT" ] || [ -f "$OLD_UNIT" ]; }; then
  # Installed as a service (or the older per-login one): refresh its file if this version writes it differently (sudo only then), restart it, and
  # check the dashboard answers. Never a second copy beside it.
  install_service
  exit 0
fi
if [ "$(uname -s)" = "Linux" ]; then
  # Background by default: detached from this terminal (its own session, no hang-up signal), output discarded
  # (the app keeps its log in memory; read it in the dashboard's App log). Its process name is "legalprivacy".
  # Always one fresh copy: a copy that is already running (maybe an old version, or a stuck one that only looks like it
  # works) is stopped first, so running this script again is safe and never leaves two copies fighting over the port.
  if stop_running; then
    echo "Stopped the copy that was already running; starting a fresh one."
  fi
  if is_running; then
    echo "A running copy would not stop. Stop it by force with:  killall -9 legalprivacy   then run this again."
    exit 1
  else
    if command -v setsid >/dev/null 2>&1; then
      LEGALPRIVACY_BACKGROUND=1 setsid nohup .venv/bin/python -m legalprivacy "$@" >/dev/null 2>&1 </dev/null &
    else
      LEGALPRIVACY_BACKGROUND=1 nohup .venv/bin/python -m legalprivacy "$@" >/dev/null 2>&1 </dev/null &
    fi
    disown 2>/dev/null || true
    for _ in $(seq 1 20); do is_running && break; sleep 1; done
    is_running || { echo "It did not start. Run it in this window to see why:  ./start-legalprivacy.sh --foreground"; exit 1; }
    sleep 2
  fi
  show_url
  echo "Stop it:    killall legalprivacy      (or ./start-legalprivacy.sh --stop)"
  echo "It keeps running when this window closes. For a copy that also starts when you log in: ./start-legalprivacy.sh --service"
  exit 0
fi
exec .venv/bin/python -m legalprivacy "$@"
