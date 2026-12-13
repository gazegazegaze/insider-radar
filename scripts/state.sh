#!/usr/bin/env bash
# Hält den Zustand (Datenbank) im Branch "data" als EINEN Commit, damit die Git-Historie
# nicht mit jedem Lauf wächst. Das Dashboard landet im Branch "site" – aber nur, wenn sich
# sein Inhalt geändert hat (schont z. B. das Build-Kontingent von Cloudflare Pages).
set -euo pipefail
cmd="${1:?load|save}"
remote="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
mkdir -p data site

push_single_commit() {   # $1 = Branch, restliche Argumente = Dateien
  local branch="$1"; shift
  local tmp; tmp="$(mktemp -d)"
  cp "$@" "$tmp/"
  ( cd "$tmp"
    git init -q -b "$branch"
    git add -A
    git -c user.name="insider-radar" -c user.email="actions@users.noreply.github.com" \
        commit -qm "Stand $(date -u +%Y-%m-%dT%H:%MZ)"
    git push -qf "$remote" "$branch" )
}

if [ "$cmd" = "load" ]; then
  if git ls-remote --exit-code --heads "$remote" data >/dev/null 2>&1; then
    git fetch -q --depth=1 "$remote" data:refs/remotes/state/data
    git show state/data:radar.db > data/radar.db
    git show state/data:site.hash > data/site.hash 2>/dev/null || true
    echo "Zustand geladen ($(du -h data/radar.db | cut -f1))"
  else
    echo "Noch kein Zustand vorhanden – Start mit leerer Datenbank"
  fi

elif [ "$cmd" = "save" ]; then
  if [ -f site/index.html ]; then
    # Prüfsumme ohne die Zeitstempel-Zeile: ändert sich nur bei neuen Inhalten
    new_hash="$(sed -E 's/Stand [0-9.]+ [0-9:]+ UTC//' site/index.html | sha256sum | cut -c1-16)"
    old_hash="$(cat data/site.hash 2>/dev/null || true)"
    if [ "$new_hash" != "$old_hash" ]; then
      push_single_commit site site/index.html
      echo "$new_hash" > data/site.hash
      echo "Dashboard aktualisiert"
    else
      echo "Dashboard unverändert – kein Push"
    fi
  fi
  # Keepalive: GitHub deaktiviert Zeitpläne in öffentlichen Repos nach 60 Tagen ohne Aktivität.
  # Ist der letzte Commit im Hauptbranch älter als 45 Tage, wird ein leerer Commit gepusht.
  if [ -n "${GITHUB_REF_NAME:-}" ] && last="$(git log -1 --format=%ct 2>/dev/null)"; then
    if [ $(( $(date +%s) - last )) -gt $(( 45 * 86400 )) ]; then
      git -c user.name="insider-radar" -c user.email="actions@users.noreply.github.com" \
          commit -q --allow-empty -m "Keepalive: Zeitpläne aktiv halten"
      git push -q "$remote" "HEAD:${GITHUB_REF_NAME}" && echo "Keepalive-Commit gepusht"
    fi
  fi
  files=(data/radar.db)
  [ -f data/site.hash ] && files+=(data/site.hash)
  push_single_commit data "${files[@]}"
  echo "Zustand gespeichert"
fi
