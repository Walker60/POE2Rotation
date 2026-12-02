#!/bin/sh
# Fallback launcher for when the non-sudo setup (packaging/
# setup-steamdeck-permissions.sh + the ensure_root() patch in
# poe2bot/hotkeys.py) still isn't enough on your particular setup --
# just runs poe2bot under sudo instead, prompting for your password every
# time. Right-click this file in Dolphin and choose "Run in Konsole" (it
# needs a real terminal to show the password prompt in -- a plain
# double-click with no terminal attached fails with "no tty present").
#
# DISPLAY/XAUTHORITY are captured from your own (non-root) session before
# sudo switches to root, and handed to poe2bot explicitly -- otherwise it
# can't connect to your X11 session at all as root (a bare `sudo poe2bot`
# looks for a root-owned Xauthority that doesn't exist, and fails to even
# open a window).
#
# Everything poe2bot writes while running as root (logs/, rotations/,
# templates/, trash/, app_state.json -- and, after a self-update, the whole
# freshly extracted install folder) would be left root-owned, breaking any
# later non-sudo launch (e.g. poe2bot.sh from Steam) with permission errors.
# So once poe2bot exits, ownership of this folder is handed back to you, in
# the same root shell -- no second password prompt.

DIR="$(cd "$(dirname "$0")" && pwd)"
XAUTH="${XAUTHORITY:-$HOME/.Xauthority}"
USER_ID="$(id -u)"
GROUP_ID="$(id -g)"
cd "$DIR" || exit 1
exec sudo env DISPLAY="$DISPLAY" XAUTHORITY="$XAUTH" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
    POE2BOT_OWNER="$USER_ID:$GROUP_ID" POE2BOT_DIR="$DIR" \
    sh -c '"$POE2BOT_DIR/poe2bot" "$@"; rc=$?; chown -R "$POE2BOT_OWNER" "$POE2BOT_DIR"; exit $rc' \
    poe2bot "$@"
