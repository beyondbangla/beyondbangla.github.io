#!/usr/bin/env bash
# Replace a draft branch ("draft-cards" unless told otherwise) with ONE fresh commit holding the draft folder.
# Usage: bash scripts/save_drafts.sh <remote-url> <folder> [branch]
set -euo pipefail
REMOTE_URL="$1"
DIR="${2:-draft_out}"
BRANCH="${3:-draft-cards}"
cd "$DIR"
rm -rf .git
git init -q -b "$BRANCH"
git config user.name "news-bot"
git config user.email "news-bot@users.noreply.github.com"
git add -A
git commit -q --allow-empty -m "drafts $(date -u +%Y-%m-%dT%H:%MZ)"
git remote add origin "$REMOTE_URL"
AUTH="$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
git -c "http.extraheader=AUTHORIZATION: basic ${AUTH}" push -q --force origin "$BRANCH"
echo "Saved $BRANCH branch."
