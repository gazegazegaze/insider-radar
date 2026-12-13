#!/usr/bin/env bash
# Hält den Zustand (Datenbank + Dashboard) im Branch "data" als EINEN Commit.
# So wächst die Git-Historie nicht mit jedem Lauf um eine neue Datenbank-Kopie.
set -euo pipefail
cmd="${1:?load|save}"
remote="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
mkdir -p data site

if [ "$cmd" = "load" ]; then
  if git ls-remote --exit-code --heads "$remote" data >/dev/null 2>&1; then
    git fetch -q --depth=1 "$remote" data:refs/remotes/state/data
    git show state/data:radar.db > data/radar.db
    echo "Zustand geladen ($(du -h data/radar.db | cut -f1))"
  else
    echo "Noch kein Zustand vorhanden – Start mit leerer Datenbank"
  fi
elif [ "$cmd" = "save" ]; then
  tmp="$(mktemp -d)"
  cp data/radar.db "$tmp/radar.db"
  [ -f site/index.html ] && cp site/index.html "$tmp/index.html"
  cd "$tmp"
  git init -q -b data
  git add -A
  git -c user.name="insider-radar" -c user.email="actions@users.noreply.github.com" \
      commit -qm "Zustand $(date -u +%Y-%m-%dT%H:%MZ)"
  git push -qf "$remote" data
  echo "Zustand gespeichert"
fi
