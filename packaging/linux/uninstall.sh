#!/bin/sh
# Removes what install.sh added: the app folder and its launcher entry (SPEC §11).
# Puzzle history, settings and logs are kept; the message below says where they are.
set -eu

APP_ID=chess-puzzle-trainer
INSTALL_DIR="$HOME/.local/opt/$APP_ID"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

rm -f "$APPLICATIONS_DIR/$APP_ID.desktop"
rm -rf "$INSTALL_DIR"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

echo "Chess Puzzle Trainer has been removed."
echo "Your puzzle history and settings are kept in"
echo "  ${XDG_DATA_HOME:-$HOME/.local/share}/$APP_ID"
echo "  ${XDG_CONFIG_HOME:-$HOME/.config}/$APP_ID"
echo "Delete those folders too to remove everything."
