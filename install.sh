#!/usr/bin/env zsh
# install.sh — ajoute la commande `search` à ton zsh.
#
# Ajoute une ligne `source …/search.zsh` à la fin de ~/.zshrc (une seule fois :
# relancer le script ne crée pas de doublon).

set -e

DIR="${0:A:h}"
ZSHRC="${ZDOTDIR:-$HOME}/.zshrc"
# ${(qq)…} : chemin entre apostrophes, échappé par zsh. Un nom de dossier
# contenant « " », « $ » ou « ` » ne peut donc pas injecter de commande dans
# ~/.zshrc.
LINE="source ${(qq)DIR}/search.zsh"

if ! command -v python3 >/dev/null 2>&1; then
  echo "✗ python3 introuvable. Installe-le (ex. : brew install python) puis relance."
  exit 1
fi

touch "$ZSHRC"
if grep -qF "$DIR/search.zsh" "$ZSHRC"; then
  echo "✓ déjà installé dans $ZSHRC"
else
  printf '\n# search — recherche interactive (Documents, Bureau, Téléchargements)\n%s\n' "$LINE" >> "$ZSHRC"
  echo "✓ ajouté à $ZSHRC"
fi

echo "→ ouvre un nouveau terminal (ou tape : source $ZSHRC) puis tape : search"
