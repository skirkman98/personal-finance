#!/bin/bash
# Publish a release: tests, version bump, tag, push. Households update from the tag named in releases/latest.txt.
#   tools/release.sh v0.2.0
set -euo pipefail
cd "$(dirname "$0")/.."
TAG="${1:?usage: tools/release.sh vX.Y.Z}"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "tag must look like v1.2.3"; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "commit or stash your changes first"; exit 1; }
[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || { echo "release from main"; exit 1; }
git rev-parse "$TAG" >/dev/null 2>&1 && { echo "$TAG already exists"; exit 1; }
python3 -m unittest discover -s tests
osascript -l JavaScript tests/js/finance_core.js | tail -1
osascript -l JavaScript tests/js/retirement_core.js | tail -1
echo "${TAG#v}" > VERSION
echo "$TAG" > releases/latest.txt
git add VERSION releases/latest.txt
git commit -m "Release $TAG"
git tag "$TAG"
git push origin "$TAG"      # the tag first, so latest.txt never names a release that does not exist yet
git push origin main
echo "Released $TAG"
