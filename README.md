# search

Recherche interactive de fichiers et dossiers dans le terminal (zsh, macOS), avec une interface sobre inspirée de Claude Code.

```
 ✻ search · Documents · Bureau · Téléchargements
╭──────────────────────────────────────────────────────────────╮
│ > rapport█                                                   │
╰──────────────────────────────────────────────────────────────╯
  ❯ rapport_final.pdf     ~/Documents/Travail
    Rapport-été.docx      ~/Documents/Travail/Clients
    rapports/             ~/Desktop

  ⠋ indexation… 12 480 · 3 résultats
  ↑↓ naviguer · ⏎ ouvrir · esc quitter · tab tout dossiers fichiers
```

Tu tapes `search`, tu écris un nom, tu choisis avec les flèches, tu appuies sur **Entrée**. Ensuite :

- le **Finder** s'ouvre sur l'élément choisi : un fichier y est sélectionné, un dossier y est ouvert ;
- si tu l'as activé avec **Ctrl-T** (désactivé par défaut), une **nouvelle fenêtre de terminal** s'ouvre dans le dossier : celui qui contient le fichier, ou le dossier lui-même. Le terminal où tu as tapé `search` ne bouge pas.

```
⏺ rapport_final.pdf
  ⎿  Finder ouvert · nouveau terminal (Terminal) · ~/Documents/Travail
```

## Installation

```zsh
cd ~/Documents/search
zsh install.sh
source ~/.zshrc        # ou ouvre simplement un nouveau terminal
```

`install.sh` ajoute une seule ligne à la fin de `~/.zshrc` :

```zsh
source "/Users/<toi>/Documents/search/search.zsh"
```

Tu peux le relancer sans risque : il ne crée pas de doublon.

**Prérequis :** macOS, zsh et `python3`. Aucune bibliothèque à installer, le programme n'utilise que la bibliothèque standard de Python.

> **Permissions macOS :** à la première utilisation, macOS peut demander si Terminal (ou iTerm, VS Code…) a le droit d'accéder à Documents, Bureau et Téléchargements. Accepte. Si tu as refusé, la barre d'état affiche « accès refusé ». Va alors dans *Réglages Système → Confidentialité et sécurité → Fichiers et dossiers* et autorise ton terminal.

## Utilisation

| Commande | Effet |
|---|---|
| `search` | ouvre la recherche |
| `search facture 2024` | ouvre la recherche avec le texte déjà saisi |

### Raccourcis clavier

| Touche | Action |
|---|---|
| *taper du texte* | filtre en direct |
| `↑` `↓` (ou `Ctrl-P` / `Ctrl-N`) | changer de résultat |
| `Page ↑` `Page ↓` | sauter de 10 résultats |
| `Entrée` | ouvrir dans le Finder (et dans un nouveau terminal si activé) |
| `Tab` / `Shift-Tab` | filtre : tout → dossiers → fichiers |
| `Ctrl-T` | activer / désactiver l'ouverture d'un nouveau terminal (`on` / `off` dans la barre d'aide, `off` par défaut) |
| `←` `→`, `Ctrl-A` / `Ctrl-E` | déplacer le curseur, aller en début / fin de ligne |
| `Option-←` / `Option-→` | sauter un mot |
| `Ctrl-W` / `Option-⌫` | effacer le mot précédent |
| `Ctrl-U` / `Ctrl-K` | effacer jusqu'au début / jusqu'à la fin |
| `Échap` / `Ctrl-C` | quitter sans rien faire |

### Comment la recherche fonctionne

- Elle **ignore la casse et les accents** : `ete` trouve `Été`.
- Avec **plusieurs mots**, chaque mot doit apparaître dans le nom ou dans un dossier parent. Par exemple, `clients rapport` trouve `~/Documents/Clients/rapport.pdf`.
- Les résultats sont classés de la façon suivante :
  - un nom exact, ou un nom exact sans l'extension, passe en premier ;
  - un nom qui commence par le texte, ou un mot du nom qui commence par le texte (après `-`, `_`, `.` ou un espace), est favorisé ;
  - les éléments proches de la racine passent avant ceux qui sont rangés profondément ;
  - les noms courts passent avant les noms longs.
- S'il y a peu de correspondances exactes, une **recherche floue** complète la liste : les lettres doivent apparaître dans l'ordre, mais pas forcément côte à côte. Par exemple, `rprtfnl` trouve `rapport_final.pdf`.
- L'indexation se fait **en arrière-plan** : les résultats apparaissent pendant qu'elle avance, et le spinner indique qu'elle tourne encore.

### Ce qui est ignoré

- Les fichiers et dossiers cachés (nom commençant par `.`, comme `.git` ou `.DS_Store`).
- Les dossiers lourds et sans intérêt : `node_modules`, `__pycache__`, `venv`, `site-packages`, `Library`, `DerivedData`, `Pods`…
- L'intérieur des « paquets » macOS (`.app`, `.photoslibrary`, `.xcodeproj`…). Ces paquets apparaissent dans les résultats, mais leur contenu n'est pas exploré.
- Les liens symboliques ne sont pas suivis, pour éviter les boucles.

## Personnalisation

### Chercher dans d'autres dossiers

Définis `SEARCH_ROOTS` (chemins séparés par `:`) dans `~/.zshrc`, avant la ligne `source` :

```zsh
export SEARCH_ROOTS="$HOME/Documents:$HOME/Desktop:$HOME/Downloads:$HOME/Projets"
```

### Choisir l'application de terminal

Par défaut, la nouvelle fenêtre s'ouvre dans **la même application que celle où tu lances `search`**. Cette application est détectée grâce à `$TERM_PROGRAM` :

- Terminal ;
- iTerm ;
- Ghostty ;
- Warp ;
- WezTerm.

Si `search` est lancé depuis un terminal non reconnu, par exemple le terminal intégré de VS Code, c'est **Terminal.app** qui s'ouvre. Pour forcer une application, ajoute dans `~/.zshrc` :

```zsh
export SEARCH_TERMINAL="Ghostty"   # nom de l'application dans /Applications
```

### Autres réglages

Ils se trouvent en haut de [search.py](search.py), dans la section *Configuration* :

| Constante | Rôle |
|---|---|
| `DEFAULT_ROOTS` | dossiers explorés par défaut |
| `SKIP_DIRS` | noms de dossiers jamais explorés |
| `PACKAGE_EXTS` | extensions traitées comme des paquets (non explorés) |
| `MAX_DEPTH` | profondeur maximale (15) |
| `MAX_RESULTS` | nombre maximal de résultats gardés (200) |
| `ACCENT`, `DIRCOL`… | couleurs (codes ANSI 256 couleurs) |

### Options de search.py

```
python3 search.py [texte…] [--no-finder] [--terminal]
```

- `--no-finder` : n'ouvre pas le Finder.
- `--terminal` : démarre avec l'ouverture du terminal activée (`on`). Sans cette option, elle est désactivée (`off`) ; `Ctrl-T` bascule dans l'interface.

Codes de sortie : `0` = un élément a été choisi, `1` = annulé, `2` = pas de terminal interactif.

## Architecture

```
search/
├── search.py    # moteur et interface (Python, bibliothèque standard uniquement)
├── search.zsh   # fonction zsh `search` (lance search.py)
├── install.sh   # ajoute le `source` dans ~/.zshrc
└── README.md
```

### Ce qui se passe quand tu appuies sur Entrée

1. `search` (la fonction zsh) lance `search.py`, qui affiche l'interface.
2. Quand tu valides un élément, `search.py` ouvre le Finder : `open -R` pour un fichier, `open` pour un dossier.
3. Si l'option terminal est sur `on` (Ctrl-T), il ouvre aussi une nouvelle fenêtre de terminal dans le dossier avec `open -a <Terminal> <dossier>`.

### Organisation de search.py

| Section | Contenu |
|---|---|
| **Configuration** | dossiers, exclusions, couleurs |
| **Utilitaires texte** | `normalize()` (minuscules, sans accents, longueur conservée pour le surlignage), calcul de largeur et troncature pour l'affichage |
| **Indexation** | `Indexer`, un thread qui parcourt les dossiers avec `os.scandir` et remplit la liste progressivement |
| **Recherche & classement** | `search()`, avec le score exact (`_score_exact`) et le score flou (`_score_fuzzy`) |
| **Terminal** | `RawTerminal`, qui passe le terminal en mode brut, lit les touches et décode les séquences d'échappement et l'UTF-8 |
| **Interface** | `App`, qui contient l'état, le rendu et la boucle d'événements |
| **Action finale** | `target_directory()`, `reveal_in_finder()`, `terminal_app()` (détection du terminal) et `open_terminal()` |

### Rendu « inline »

Comme Claude Code, l'interface **n'utilise pas tout l'écran**. Elle se dessine sous ton prompt. À chaque rafraîchissement, elle remonte de la hauteur de l'image précédente (`ESC[nA`), efface jusqu'en bas (`ESC[J`) et redessine. Si rien n'a changé, elle n'écrit rien, ce qui évite le scintillement. Quand tu quittes, elle s'efface entièrement : il ne reste que le récapitulatif `⏺ … ⎿ …`.

## Désinstallation

Supprime le bloc `# search — …` / `source …/search.zsh` de `~/.zshrc`, puis supprime le dossier `search`.
