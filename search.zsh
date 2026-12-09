# search.zsh — fonction zsh `search`
#
# À sourcer depuis ~/.zshrc (install.sh le fait pour toi) :
#     source /chemin/vers/search/search.zsh
#
# La fonction se contente de lancer search.py : c'est lui qui ouvre le Finder
# et une nouvelle fenêtre de terminal dans le dossier choisi. Le terminal
# courant n'est pas modifié.

# Dossier où se trouve ce fichier (résolu au moment du `source`).
typeset -g _SEARCH_HOME="${${(%):-%x}:A:h}"

search() {
  python3 "$_SEARCH_HOME/search.py" "$@"
  local rc=$?
  # 1 = recherche annulée (Échap) : pas une vraie erreur, on renvoie 0.
  (( rc == 1 )) && return 0
  return $rc
}
