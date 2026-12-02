#!/usr/bin/env bash
# Encrypted persistence of state.json on the orphan branch "state".
#
#   state.sh load   -> fetch state.enc from branch "state" and decrypt to state.json
#   state.sh save   -> encrypt state.json and force-push it as a single commit
#
# The repo is public: state.json (alerts, chat id, locations) is NEVER committed
# in clear. It is encrypted with AES-256 using the STATE_KEY secret.
set -euo pipefail

BRANCH="${STATE_BRANCH:-state}"
STATE_FILE="${STATE_FILE:-state.json}"

if [ -z "${STATE_KEY:-}" ]; then
  echo "::error::Secret STATE_KEY manquant (voir README). Rien n'est sauvegardé en clair."
  exit 1
fi

case "${1:-}" in
  load)
    if git fetch --quiet --depth=1 origin "refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" 2>/dev/null; then
      git show "origin/$BRANCH:state.enc" > /tmp/state.enc
      if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:STATE_KEY \
             -in /tmp/state.enc -out /tmp/state.dec \
         || ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" /tmp/state.dec; then
        echo "::error::Impossible de déchiffrer l'état (STATE_KEY a changé ?). Rien n'est écrasé."
        rm -f /tmp/state.enc /tmp/state.dec
        exit 1
      fi
      mv /tmp/state.dec "$STATE_FILE"
      rm -f /tmp/state.enc
      echo "État restauré."
    else
      echo "Aucun état sauvegardé : premier démarrage."
    fi
    ;;
  save)
    if [ ! -f "$STATE_FILE" ]; then
      echo "Pas de $STATE_FILE à sauvegarder."
      exit 0
    fi
    openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:STATE_KEY \
      -in "$STATE_FILE" -out /tmp/state.enc
    blob=$(git hash-object -w /tmp/state.enc)
    rm -f /tmp/state.enc
    tree=$(printf '100644 blob %s\tstate.enc\n' "$blob" | git mktree)
    commit=$(GIT_AUTHOR_NAME="geev-bot" GIT_AUTHOR_EMAIL="geev-bot@users.noreply.github.com" \
             GIT_COMMITTER_NAME="geev-bot" GIT_COMMITTER_EMAIL="geev-bot@users.noreply.github.com" \
             git commit-tree "$tree" -m "state (encrypted)")
    git push --quiet --force origin "$commit:refs/heads/$BRANCH"
    echo "État chiffré sauvegardé."
    ;;
  *)
    echo "usage: $0 load|save" >&2
    exit 2
    ;;
esac
