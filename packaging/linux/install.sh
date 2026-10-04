#!/bin/sh
# Installs Chess Puzzle Trainer for the current user and adds it to the app launcher
# (SPEC §11). Run it from the extracted release folder; no root needed. Running it again
# replaces an earlier install. Puzzle history and settings live elsewhere and are kept.
set -eu

APP_ID=chess-puzzle-trainer
SOURCE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
INSTALL_DIR="$HOME/.local/opt/$APP_ID"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="$APPLICATIONS_DIR/$APP_ID.desktop"

if [ ! -x "$SOURCE_DIR/$APP_ID" ]; then
    echo "error: $SOURCE_DIR/$APP_ID not found; run install.sh from the extracted folder" >&2
    exit 1
fi

if [ "$SOURCE_DIR" != "$INSTALL_DIR" ]; then
    rm -rf "$INSTALL_DIR"
    mkdir -p "$(dirname -- "$INSTALL_DIR")"
    cp -R "$SOURCE_DIR" "$INSTALL_DIR"
fi

mkdir -p "$APPLICATIONS_DIR"
cat > "$DESKTOP_FILE" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Chess Puzzle Trainer
Comment=Train chess tactics with the Woodpecker method
Exec="$INSTALL_DIR/$APP_ID"
Icon=$INSTALL_DIR/$APP_ID.png
Terminal=false
Categories=Game;BoardGame;
Keywords=chess;puzzle;tactics;woodpecker;
StartupWMClass=$APP_ID
DESKTOP

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

echo "Installed to $INSTALL_DIR"
echo "Chess Puzzle Trainer is now in your app launcher (it may need a log out and back in)."
echo "To remove it, run $INSTALL_DIR/uninstall.sh"
