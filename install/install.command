#!/bin/bash
# Personal Finance installer for Mac.
#   Double-click this file (the first time: right-click, Open), or paste in Terminal:
#   curl -fsSL https://raw.githubusercontent.com/skirkman98/personal-finance/main/install/install.command | bash
# Safe to run again: it updates in place and never touches your data.
set -euo pipefail

REPO="${HOUSEHOLD_REPO:-skirkman98/personal-finance}"
RAW="${HOUSEHOLD_RAW_BASE:-https://raw.githubusercontent.com/$REPO/main}"
ARCHIVE="${HOUSEHOLD_ARCHIVE_BASE:-https://github.com/$REPO/archive/refs/tags}"
APP_HOME="${HOUSEHOLD_APP_HOME:-$HOME/Library/Application Support/Household-App}"
say() { printf '%s\n' "$*"; }

[ "$(uname)" = "Darwin" ] || { say "Personal Finance runs on a Mac."; exit 1; }

# 1. Python comes with Apple's Command Line Tools
if ! xcode-select -p >/dev/null 2>&1 || ! /usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
  say "Personal Finance needs Apple's free Command Line Tools (they include Python)."
  say "A window will ask to install them. Click Install, wait for it to finish, then run this installer again."
  xcode-select --install 2>/dev/null || true
  exit 0
fi

# 2. the newest release
TAG="$(curl -fsSL --max-time 30 "$RAW/releases/latest.txt" | tr -d '[:space:]')"
case "$TAG" in v[0-9]*.[0-9]*.[0-9]*) ;; *) say "Could not read the latest version. Check your internet connection and try again."; exit 1 ;; esac
say "Installing Personal Finance $TAG ..."

VERSIONS="$APP_HOME/versions"
DEST="$VERSIONS/$TAG"
if [ ! -d "$DEST" ]; then
  mkdir -p "$VERSIONS"
  WORK="$(mktemp -d "$VERSIONS/.incoming-XXXXXX")"
  trap 'rm -rf "$WORK"' EXIT
  curl -fsSL --max-time 120 "$ARCHIVE/$TAG.tar.gz" -o "$WORK/release.tar.gz"
  mkdir "$WORK/x"
  tar -xzf "$WORK/release.tar.gz" -C "$WORK/x" --strip-components 1
  for need in pipeline/__main__.py app/finance.html app/retirement.html app/ui.css VERSION; do
    [ -e "$WORK/x/$need" ] || { say "The download is incomplete ($need is missing). Try again."; exit 1; }
  done
  mv "$WORK/x" "$DEST"
fi
ln -sfn "versions/$TAG" "$APP_HOME/current.tmp" && mv -fh "$APP_HOME/current.tmp" "$APP_HOME/current"

# 3. the Dock app, the background service and the schedule
cd "$APP_HOME/current"
/usr/bin/python3 -m pipeline install

say ""
say "Done. Personal Finance is in your Applications folder (~/Applications). Drag it to the Dock to keep it there."
say "Your data stays on this Mac, in ~/Library/Application Support/Household."
say "Tip: on Home there is a Dock section with steps for keeping it in the Dock using Safari."
