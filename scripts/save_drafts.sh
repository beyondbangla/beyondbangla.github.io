#!/usr/bin/env bash
# Replace the "draft-cards" branch with ONE fresh commit holding the draft folder (cards + report).
# Usage: bash scripts/save_drafts.sh <remote-url> <folder>
set -euo pipefail
REMOTE_URL="$1"
DIR="${2:-draft_out}"
cd "$DIR"
rm -rf .git
git init -q -b draft-cards
git config user.name "news-bot"
git config user.email "news-bot@users.noreply.github.com"
git add -A
git commit -q --allow-empty -m "drafts $(date -u +%Y-%m-%dT%H:%MZ)"
git remote add origin "$REMOTE_URL"
AUTH="$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
git -c "http.extraheader=AUTHORIZATION: basic ${AUTH}" push -q --force origin draft-cards
echo "Saved draft-cards branch."
