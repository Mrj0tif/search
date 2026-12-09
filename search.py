#!/usr/bin/env python3
"""
search — recherche interactive de fichiers et dossiers dans le terminal.

Lance une interface inline (style Claude Code) : une zone de saisie encadrée,
la liste des résultats filtrée en direct, et une barre d'aide en bas.
Quand l'utilisateur valide un résultat avec Entrée :

  * le Finder s'ouvre sur l'élément (fichier mis en évidence, ou dossier ouvert) ;
  * une NOUVELLE fenêtre de terminal s'ouvre dans le dossier cible
    (le terminal où `search` a été lancé reste là où il était).

Aucune dépendance externe : uniquement la bibliothèque standard Python.
"""

from __future__ import annotations

import argparse
import codecs
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import tty
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

HOME = os.path.expanduser("~")

#: Dossiers dans lesquels on cherche (surchargeable via SEARCH_ROOTS="a:b:c").
DEFAULT_ROOTS = [
    os.path.join(HOME, "Documents"),
    os.path.join(HOME, "Desktop"),  # « Bureau » dans le Finder
    os.path.join(HOME, "Downloads"),  # « Téléchargements » dans le Finder
]

#: Dossiers jamais explorés (trop volumineux / sans intérêt pour l'utilisateur).
SKIP_DIRS = {
    "node_modules", "__pycache__", "venv", "site-packages",
    "Library", "DerivedData", "Pods", "bower_components",
}

#: « Paquets » macOS : listés comme résultats, mais on n'explore pas l'intérieur.
PACKAGE_EXTS = (
    ".app", ".bundle", ".framework", ".photoslibrary", ".musiclibrary",
    ".imovielibrary", ".tvlibrary", ".xcodeproj", ".xcworkspace", ".pkg",
    ".plugin", ".kext", ".logicx", ".band", ".fcpbundle", ".rtfd",
)

MAX_DEPTH = 15          # profondeur maximale d'exploration
MAX_RESULTS = 200       # nombre max de résultats conservés après tri
FUZZY_THRESHOLD = 30    # si moins de N correspondances exactes → recherche floue

# Couleurs ANSI (256 couleurs : compatibles Terminal.app, iTerm2, etc.)
RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
INVERT = "\x1b[7m"
ACCENT = "\x1b[38;5;173m"   # orange « Claude »
DIRCOL = "\x1b[38;5;110m"   # bleu doux pour les dossiers
MATCH = "\x1b[38;5;173m\x1b[1m"
GREY = "\x1b[38;5;245m"

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


# ─────────────────────────────────────────────────────────────────────────────
# Utilitaires texte
# ─────────────────────────────────────────────────────────────────────────────

def normalize(text: str) -> str:
    """Minuscule + suppression des accents, caractère par caractère.

    La longueur du résultat est *identique* à celle de l'entrée : un index dans
    la chaîne normalisée correspond donc au même index dans l'originale, ce qui
    permet de surligner les correspondances dans le vrai nom.
    """
    out = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch)[0].lower()
        out.append(base[0] if base else ch)
    return "".join(out)


def char_width(ch: str) -> int:
    """Largeur d'affichage d'un caractère (2 pour les caractères « larges »)."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def text_width(text: str) -> int:
    return sum(char_width(c) for c in text)


def truncate(text: str, width: int, left: bool = False) -> str:
    """Coupe `text` pour qu'il tienne dans `width` colonnes (avec « … »).

    Si `left` est vrai, on coupe le début (utile pour les chemins : la fin est
    plus parlante que le début).
    """
    if width <= 0:
        return ""
    if text_width(text) <= width:
        return text
    chars = list(reversed(text)) if left else list(text)
    kept, used = [], 1  # 1 colonne réservée pour « … »
    for c in chars:
        w = char_width(c)
        if used + w > width:
            break
        kept.append(c)
        used += w
    if left:
        return "…" + "".join(reversed(kept))
    return "".join(kept) + "…"


def safe_display(text: str) -> str:
    """Rend un texte non fiable (nom de fichier) sûr à afficher dans le terminal.

    Sécurité : un nom de fichier peut contenir n'importe quel caractère, y
    compris ESC (\\x1b). Affiché tel quel, un fichier téléchargé pourrait donc
    injecter des séquences d'échappement dans le terminal (changer le titre,
    écrire dans le presse-papiers via OSC 52, brouiller l'affichage…).
    On remplace aussi les caractères de format invisibles (U+202E « right-to-left
    override », espaces de largeur nulle…) qui permettent de déguiser une
    extension : « facture\u202efdp.app » s'afficherait « facturepp a.pdf ».

    Chaque caractère dangereux devient « ? » (catégories Unicode Cc et Cf).
    """
    return "".join("?" if unicodedata.category(c) in ("Cc", "Cf") else c for c in text)


def pretty_path(path: str) -> str:
    """Remplace le dossier personnel par « ~ »."""
    if path == HOME:
        return "~"
    if path.startswith(HOME + os.sep):
        return "~" + path[len(HOME):]
    return path


# ─────────────────────────────────────────────────────────────────────────────
# Indexation
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Entry:
    """Un fichier ou dossier indexé."""
    name: str          # nom affiché (« rapport.pdf »)
    path: str          # chemin absolu
    is_dir: bool
    depth: int         # profondeur par rapport à la racine de recherche
    norm_name: str     # nom normalisé (minuscules, sans accents)
    norm_rel: str      # chemin relatif à ~ normalisé (pour les requêtes multi-mots)


class Indexer(threading.Thread):
    """Parcourt les dossiers racines en arrière-plan.

    Les entrées sont ajoutées au fur et à mesure dans `self.entries` : l'UI
    peut donc afficher des résultats avant la fin de l'indexation.
    (`list.append` est atomique en CPython, pas besoin de verrou.)
    """

    def __init__(self, roots: List[str]):
        super().__init__(daemon=True)
        self.roots = roots
        self.entries: List[Entry] = []
        self.done = False
        self.denied: List[str] = []   # racines inaccessibles (permissions macOS)

    def run(self) -> None:
        for root in self.roots:
            if os.path.isdir(root):
                self._walk(root, 0)
        self.done = True

    def _walk(self, directory: str, depth: int) -> None:
        """Parcours en profondeur itératif (pile) pour éviter la récursion."""
        stack = [(directory, depth)]
        while stack:
            current, d = stack.pop()
            try:
                with os.scandir(current) as it:
                    items = list(it)
            except PermissionError:
                if d == 0:
                    self.denied.append(current)
                continue
            except OSError:
                continue

            for item in items:
                name = item.name
                if name.startswith("."):
                    continue  # fichiers cachés (.DS_Store, .git, …)
                try:
                    is_dir = item.is_dir(follow_symlinks=False)
                except OSError:
                    continue

                rel = item.path[len(HOME) + 1:] if item.path.startswith(HOME) else item.path
                self.entries.append(Entry(
                    name=name,
                    path=item.path,
                    is_dir=is_dir,
                    depth=d,
                    norm_name=normalize(name),
                    norm_rel=normalize(rel),
                ))

                if (is_dir and d < MAX_DEPTH and name not in SKIP_DIRS
                        and not name.lower().endswith(PACKAGE_EXTS)):
                    stack.append((item.path, d + 1))


# ─────────────────────────────────────────────────────────────────────────────
# Recherche & classement
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Result:
    entry: Entry
    score: float
    spans: List[Tuple[int, int]] = field(default_factory=list)  # zones à surligner


def _score_exact(entry: Entry, tokens: List[str], full: str) -> Optional[Result]:
    """Score « sous-chaîne » : chaque mot doit apparaître dans le nom ou le chemin.

    Bonus quand le mot est dans le nom (plutôt que seulement dans le chemin),
    au début du nom, ou au début d'un « mot » (après - _ . espace).
    Malus léger pour la profondeur et la longueur du nom.
    """
    name = entry.norm_name
    score = 0.0
    spans = []
    for tok in tokens:
        i = name.find(tok)
        if i >= 0:
            s = 100.0
            if i == 0:
                s += 50
            elif name[i - 1] in " -_.()[]":
                s += 30
            score += s
            spans.append((i, i + len(tok)))
        elif tok in entry.norm_rel:
            score += 15  # présent seulement dans un dossier parent
        else:
            return None
    if name == full:
        score += 200
    elif name.rsplit(".", 1)[0] == full:
        score += 150  # « rapport » == « rapport.pdf »
    score -= entry.depth * 3 + len(name) * 0.2
    return Result(entry, score, spans)


def _score_fuzzy(entry: Entry, query: str) -> Optional[Result]:
    """Score « flou » : les lettres de la requête apparaissent dans l'ordre.

    Ex. « rprtfnl » trouve « rapport_final.pdf ». Score volontairement plus
    bas que les correspondances exactes.

    Sécurité : on parcourt le nom une seule fois avec str.find (temps linéaire).
    Une regex du type « r.*?p.*?r… » pouvait exploser en temps sur un nom de
    fichier piégé (ReDoS) et figer complètement l'interface.
    """
    name = entry.norm_name
    spans = []
    pos = 0
    for ch in query:
        i = name.find(ch, pos)
        if i < 0:
            return None
        spans.append((i, i + 1))
        pos = i + 1
    spread = spans[-1][1] - spans[0][0]
    score = 40.0 - spread - entry.depth * 3 - len(name) * 0.2
    return Result(entry, score, spans)


def search(entries: List[Entry], query: str, kind: str) -> List[Result]:
    """Filtre et classe `entries` selon `query`.

    `kind` vaut « tout », « dossiers » ou « fichiers ».
    """
    full = normalize(query.strip())
    tokens = full.split()
    if not tokens:
        return []

    snapshot = entries[:]  # copie : l'indexeur continue d'ajouter en parallèle
    if kind == "dossiers":
        snapshot = [e for e in snapshot if e.is_dir]
    elif kind == "fichiers":
        snapshot = [e for e in snapshot if not e.is_dir]

    results = []
    for e in snapshot:
        r = _score_exact(e, tokens, full)
        if r:
            results.append(r)

    # Peu de résultats exacts ? On complète par une recherche floue (un seul mot).
    if len(results) < FUZZY_THRESHOLD and len(tokens) == 1 and len(full) > 1:
        seen = {id(r.entry) for r in results}
        for e in snapshot:
            if id(e) in seen:
                continue
            r = _score_fuzzy(e, full)
            if r:
                results.append(r)

    results.sort(key=lambda r: (-r.score, r.entry.path))
    return results[:MAX_RESULTS]


# ─────────────────────────────────────────────────────────────────────────────
# Terminal : lecture clavier en mode brut
# ─────────────────────────────────────────────────────────────────────────────

class RawTerminal:
    """Context manager : met le terminal en mode brut et le restaure à la sortie.

    On lit/écrit directement sur /dev/tty pour fonctionner même si stdout est
    redirigé.
    """

    def __enter__(self) -> "RawTerminal":
        self.tty = open("/dev/tty", "r+b", buffering=0)
        self.fd = self.tty.fileno()
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        # cbreak + désactivation de ISIG (Ctrl-C géré par nous) et IXON (Ctrl-S/Q)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] &= ~termios.IXON
        attrs[3] &= ~(termios.ISIG | termios.ECHO)
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        self.write("\x1b[?25l")  # masque le curseur
        return self

    def __exit__(self, *exc) -> None:
        self.write("\x1b[?25h")  # ré-affiche le curseur
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        self.tty.close()

    def write(self, text: str) -> None:
        self.tty.write(text.encode("utf-8"))

    def size(self) -> Tuple[int, int]:
        """(colonnes, lignes) du terminal."""
        try:
            s = os.get_terminal_size(self.fd)
            return s.columns, s.lines
        except OSError:
            c, l = shutil.get_terminal_size()
            return c, l

    def read_keys(self, timeout: float) -> List[str]:
        """Retourne la liste des touches pressées (vide si timeout).

        Les touches spéciales sont renvoyées sous forme de noms : "up", "down",
        "left", "right", "home", "end", "enter", "esc", "tab", "backspace",
        "delete", "ctrl-c", "ctrl-u", "ctrl-w", etc. Les caractères normaux sont
        renvoyés tels quels.
        """
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return []
        data = os.read(self.fd, 4096)
        # Laisse une chance à la fin d'une séquence d'échappement d'arriver.
        while data.endswith(b"\x1b") or (data.startswith(b"\x1b") and len(data) < 3):
            r, _, _ = select.select([self.fd], [], [], 0.03)
            if not r:
                break
            data += os.read(self.fd, 4096)
        return self._parse(self.decoder.decode(data))

    @staticmethod
    def _parse(text: str) -> List[str]:
        escapes = {
            "\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left",
            "\x1bOA": "up", "\x1bOB": "down", "\x1bOC": "right", "\x1bOD": "left",
            "\x1b[H": "home", "\x1b[F": "end", "\x1b[1~": "home", "\x1b[4~": "end",
            "\x1b[3~": "delete", "\x1b[5~": "pageup", "\x1b[6~": "pagedown",
            "\x1b[Z": "shift-tab", "\x1b\x7f": "ctrl-w",  # Option+Backspace
            "\x1bb": "word-left", "\x1bf": "word-right",  # Option+←/→ (Terminal.app)
            "\x1b[1;3D": "word-left", "\x1b[1;3C": "word-right",
        }
        controls = {
            "\r": "enter", "\n": "enter", "\t": "tab", "\x7f": "backspace",
            "\x08": "backspace", "\x03": "ctrl-c", "\x04": "ctrl-d",
            "\x15": "ctrl-u", "\x17": "ctrl-w", "\x01": "home", "\x05": "end",
            "\x10": "up", "\x0e": "down", "\x0b": "ctrl-k",
            "\x14": "ctrl-t",
        }
        keys, i = [], 0
        while i < len(text):
            if text[i] == "\x1b":
                for seq in sorted(escapes, key=len, reverse=True):
                    if text.startswith(seq, i):
                        keys.append(escapes[seq])
                        i += len(seq)
                        break
                else:
                    # Séquence inconnue : on l'avale entièrement ; Échap seul = "esc".
                    m = re.match(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|O.)?", text[i:])
                    if m and m.group(1):
                        i += m.end()
                    else:
                        keys.append("esc")
                        i += 1
                continue
            ch = text[i]
            keys.append(controls.get(ch, ch))
            i += 1
        return keys


# ─────────────────────────────────────────────────────────────────────────────
# Interface
# ─────────────────────────────────────────────────────────────────────────────

class App:
    """État de l'interface + boucle principale."""

    KINDS = ["tout", "dossiers", "fichiers"]

    def __init__(self, term: RawTerminal, indexer: Indexer, query: str = "",
                 open_terminal: bool = False):
        self.term = term
        self.indexer = indexer
        self.query = query
        self.cursor = len(query)       # position du curseur dans la saisie
        self.kind = 0                  # index dans KINDS
        self.open_terminal = open_terminal  # ouvrir un terminal sur Entrée ? (Ctrl-T)
        self.selected = 0              # ligne sélectionnée dans les résultats
        self.offset = 0                # défilement de la liste
        self.results: List[Result] = []
        self.prev_height = 0           # hauteur de la frame précédente
        self.frame_no = 0
        self._last_frame: Tuple = ()   # dernière frame dessinée (anti-scintillement)
        # Mémoïsation : on ne relance la recherche que si quelque chose a changé.
        self._last_key: Tuple = ()
        self._last_search_time = 0.0

    # ── recherche ────────────────────────────────────────────────────────────

    def refresh_results(self, force: bool = False) -> None:
        count = len(self.indexer.entries)
        key = (self.query, self.kind)
        changed_query = (not self._last_key) or key != self._last_key[:2]
        grew = bool(self._last_key) and count != self._last_key[2]
        # Pendant l'indexation, on limite le rafraîchissement à ~3 fois/seconde.
        throttled = grew and not changed_query and time.time() - self._last_search_time < 0.3
        if not force and not changed_query and (not grew or throttled):
            return
        self.results = search(self.indexer.entries, self.query, self.KINDS[self.kind])
        self._last_key = (self.query, self.kind, count)
        self._last_search_time = time.time()
        if changed_query:
            self.selected = 0
            self.offset = 0
        self.selected = min(self.selected, max(0, len(self.results) - 1))

    # ── rendu ────────────────────────────────────────────────────────────────

    def render(self) -> None:
        cols, rows = self.term.size()
        width = max(20, cols - 1)                  # -1 évite le retour à la ligne auto
        inner = width - 4                          # largeur utile dans le cadre
        list_height = max(3, min(10, rows - 10))    # nb de résultats visibles

        lines: List[str] = []

        # En-tête
        roots = " · ".join(_root_label(r) for r in self.indexer.roots)
        header = f" {ACCENT}✻{RESET} {BOLD}search{RESET} {GREY}· {truncate(roots, width - 12)}{RESET}"
        lines.append(header)

        # Zone de saisie encadrée
        lines.append(GREY + "╭" + "─" * (width - 2) + "╮" + RESET)
        lines.append(GREY + "│" + RESET + " " + self._render_input(inner) + " " + GREY + "│" + RESET)
        lines.append(GREY + "╰" + "─" * (width - 2) + "╯" + RESET)

        # Résultats
        if not self.query.strip():
            lines.append(f"  {GREY}Tape le nom d'un fichier ou d'un dossier…{RESET}")
            lines.extend([""] * (list_height - 1))
        elif not self.results:
            msg = "Recherche…" if not self.indexer.done else "Aucun résultat"
            lines.append(f"  {GREY}{msg}{RESET}")
            lines.extend([""] * (list_height - 1))
        else:
            # Ajuste le défilement pour garder la sélection visible.
            if self.selected < self.offset:
                self.offset = self.selected
            elif self.selected >= self.offset + list_height:
                self.offset = self.selected - list_height + 1
            visible = self.results[self.offset:self.offset + list_height]
            for i, res in enumerate(visible):
                lines.append(self._render_result(res, self.offset + i == self.selected, width))
            lines.extend([""] * (list_height - len(visible)))

        # Barre d'état + aide
        lines.append("")
        lines.append(self._render_status(width))
        lines.append(self._render_help(width))

        self._draw(lines)

    def _render_input(self, width: int) -> str:
        """Ligne de saisie avec faux curseur (bloc inversé)."""
        prompt = f"{ACCENT}{BOLD}>{RESET} "
        avail = width - 2
        text = self.query
        before, after = text[:self.cursor], text[self.cursor:]
        # Si la saisie est trop longue, on fait défiler pour garder le curseur visible.
        if text_width(before) > avail - 1:
            before = truncate(before, avail - 1, left=True)
        cur_char = after[:1] or " "
        rest = truncate(after[1:], max(0, avail - text_width(before) - 1))
        shown = before + INVERT + cur_char + RESET + rest
        pad = avail - text_width(before) - 1 - text_width(rest)
        return prompt + shown + " " * max(0, pad)

    def _render_result(self, res: Result, selected: bool, width: int) -> str:
        e = res.entry
        marker = f"{ACCENT}❯{RESET}" if selected else " "
        name = safe_display(e.name) + ("/" if e.is_dir else "")
        parent = safe_display(pretty_path(os.path.dirname(e.path)))

        # Le nom prend au plus ~55 % de la largeur, le chemin parent le reste.
        name_w = min(text_width(name), max(10, int((width - 6) * 0.55)))
        shown_name = truncate(name, name_w)
        path_w = width - 6 - text_width(shown_name) - 2

        base = (DIRCOL if e.is_dir else "") + (BOLD if selected else "")
        styled = _highlight(shown_name, res.spans, base)
        path_txt = f"  {GREY}{truncate(parent, path_w, left=True)}{RESET}" if path_w > 5 else ""
        return f"  {marker} {styled}{path_txt}"

    def _render_status(self, width: int) -> str:
        count = len(self.indexer.entries)
        if self.indexer.done:
            state = f"{GREY}{count:,} éléments indexés{RESET}".replace(",", " ")
        else:
            spin = SPINNER[self.frame_no % len(SPINNER)]
            state = f"{ACCENT}{spin}{RESET} {GREY}indexation… {count:,}{RESET}".replace(",", " ")
        if self.query.strip():
            n = len(self.results)
            state += f"{GREY} · {n}{'+' if n == MAX_RESULTS else ''} résultat{'s' if n > 1 else ''}{RESET}"
        if self.indexer.denied:
            state += f" {ACCENT}· accès refusé : {', '.join(_root_label(d) for d in self.indexer.denied)}{RESET}"
        return "  " + state

    def _render_help(self, width: int) -> str:
        """Ligne d'aide : raccourcis, filtre actif et état du terminal (Ctrl-T).

        L'option active est mise en couleur d'accent : filtre courant
        (tout / dossiers / fichiers) et « terminal on » / « terminal off ».
        """
        filters = " ".join(
            f"{ACCENT}{k}{RESET}{GREY}" if i == self.kind else k
            for i, k in enumerate(self.KINDS)
        )
        term_state = (f"{ACCENT}on{RESET}{GREY}" if self.open_terminal else "off")
        toggle = f"^t terminal {term_state}"
        plain = ("↑↓ naviguer · ⏎ ouvrir · esc quitter · tab "
                 + " ".join(self.KINDS) + " · ^t terminal off")
        if text_width(plain) + 2 > width:  # terminal étroit : version courte
            return f"  {GREY}⏎ ouvrir · esc quitter · {toggle}{RESET}"
        return f"  {GREY}↑↓ naviguer · ⏎ ouvrir · esc quitter · tab {filters} · {toggle}{RESET}"

    def _draw(self, lines: List[str]) -> None:
        """Redessine la frame *sur place* (sans effacer tout l'écran).

        On remonte de la hauteur de la frame précédente, on efface jusqu'en bas
        de l'écran, puis on réécrit. Le curseur reste sur la dernière ligne.
        Si rien n'a changé (même contenu, même taille), on n'écrit rien :
        ça évite tout scintillement.
        """
        signature = (tuple(lines), self.term.size())
        if signature == self._last_frame:
            return
        self._last_frame = signature
        out = ["\r"]
        if self.prev_height > 1:
            out.append(f"\x1b[{self.prev_height - 1}A")
        out.append("\x1b[J")
        out.append("\r\n".join(lines))
        self.term.write("".join(out))
        self.prev_height = len(lines)

    def clear(self) -> None:
        """Efface la frame affichée (utilisé à la sortie)."""
        out = "\r"
        if self.prev_height > 1:
            out += f"\x1b[{self.prev_height - 1}A"
        self.term.write(out + "\x1b[J")
        self.prev_height = 0

    # ── clavier ──────────────────────────────────────────────────────────────

    def handle(self, key: str) -> Optional[str]:
        """Traite une touche. Retourne "quit" ou "open" pour sortir, sinon None."""
        q, c = self.query, self.cursor
        if key in ("esc", "ctrl-c") or (key == "ctrl-d" and not q):
            return "quit"
        if key == "enter":
            return "open" if self.results else None
        if key == "up":
            self.selected = max(0, self.selected - 1)
        elif key == "down":
            self.selected = min(len(self.results) - 1, self.selected + 1) if self.results else 0
        elif key == "pageup":
            self.selected = max(0, self.selected - 10)
        elif key == "pagedown":
            self.selected = min(max(0, len(self.results) - 1), self.selected + 10)
        elif key == "tab":
            self.kind = (self.kind + 1) % len(self.KINDS)
        elif key == "shift-tab":
            self.kind = (self.kind - 1) % len(self.KINDS)
        elif key == "left":
            self.cursor = max(0, c - 1)
        elif key == "right":
            self.cursor = min(len(q), c + 1)
        elif key == "home":
            self.cursor = 0
        elif key == "end":
            self.cursor = len(q)
        elif key == "word-left":
            self.cursor = _word_boundary_left(q, c)
        elif key == "word-right":
            m = re.compile(r"\s*\S+").match(q, c)
            self.cursor = m.end() if m else len(q)
        elif key == "backspace":
            if c > 0:
                self.query, self.cursor = q[:c - 1] + q[c:], c - 1
        elif key == "delete":
            self.query = q[:c] + q[c + 1:]
        elif key == "ctrl-u":
            self.query, self.cursor = q[c:], 0
        elif key == "ctrl-t":
            self.open_terminal = not self.open_terminal
        elif key == "ctrl-k":
            self.query = q[:c]
        elif key == "ctrl-w":
            start = _word_boundary_left(q, c)
            self.query, self.cursor = q[:start] + q[c:], start
        elif len(key) == 1 and key.isprintable():
            self.query, self.cursor = q[:c] + key + q[c:], c + 1
        return None

    # ── boucle principale ────────────────────────────────────────────────────

    def run(self) -> Optional[Entry]:
        """Boucle d'événements. Retourne l'entrée choisie, ou None si annulé."""
        # Redimensionnement : on ne fait rien de spécial, la boucle redessine
        # au plus tard au prochain tick (le handler empêche juste le signal
        # d'être ignoré silencieusement par certains shells).
        signal.signal(signal.SIGWINCH, lambda *_: None)
        while True:
            self.refresh_results()
            self.render()
            self.frame_no += 1
            # Tick court pendant l'indexation (spinner animé), plus lent ensuite
            # (suffisant pour réagir à un redimensionnement de la fenêtre).
            timeout = 0.08 if not self.indexer.done else 0.25
            for key in self.term.read_keys(timeout):
                action = self.handle(key)
                if action == "quit":
                    return None
                if action == "open":
                    self.refresh_results(force=True)
                    if self.results:
                        return self.results[self.selected].entry


def _root_label(path: str) -> str:
    """Nom lisible d'une racine de recherche (noms français du Finder)."""
    labels = {"Documents": "Documents", "Desktop": "Bureau", "Downloads": "Téléchargements"}
    base = os.path.basename(path.rstrip("/"))
    if os.path.dirname(path.rstrip("/")) == HOME and base in labels:
        return labels[base]
    return safe_display(pretty_path(path))


def _highlight(text: str, spans: List[Tuple[int, int]], base: str) -> str:
    """Applique `base` à `text` et surligne les zones `spans` (indices de caractères)."""
    mask = [False] * len(text)
    for a, b in spans:
        for i in range(max(0, a), min(len(text), b)):
            mask[i] = True
    out, current = [base], False
    for ch, hl in zip(text, mask):
        if hl != current:
            out.append(MATCH if hl else RESET + base)
            current = hl
        out.append(ch)
    out.append(RESET)
    return "".join(out)


def _word_boundary_left(text: str, pos: int) -> int:
    """Position du début du mot à gauche de `pos` (pour Ctrl-W / Option-←)."""
    i = pos
    while i > 0 and text[i - 1].isspace():
        i -= 1
    while i > 0 and not text[i - 1].isspace() and text[i - 1] not in "/-_.":
        i -= 1
    return i


# ─────────────────────────────────────────────────────────────────────────────
# Action finale : Finder + nouvelle fenêtre de terminal
# ─────────────────────────────────────────────────────────────────────────────

def target_directory(entry: Entry) -> str:
    """Dossier dans lequel la nouvelle fenêtre de terminal doit s'ouvrir.

    * dossier  → on entre dedans ;
    * fichier  → on va dans le dossier qui le contient.
    """
    return entry.path if entry.is_dir else os.path.dirname(entry.path)


def is_plain_folder(path: str) -> bool:
    """Vrai seulement pour un dossier « ordinaire », vérifié au moment de l'action.

    Sécurité : `open <chemin>` *lance* ce qu'on lui donne. Sur un dossier normal
    il ouvre une fenêtre Finder, mais sur un paquet (« Malware.app »,
    « x.workflow », « y.prefPane »…) il exécute ou installe le paquet. Et un
    élément indexé comme dossier peut avoir été remplacé par un fichier depuis.
    On exige donc, au moment même de l'action :
      * que ce soit un vrai dossier (pas un fichier, pas un lien symbolique) ;
      * que son nom n'ait pas d'extension (les paquets macOS en ont toujours une).
    """
    return (os.path.isdir(path) and not os.path.islink(path)
            and not os.path.splitext(os.path.basename(path))[1])


def reveal_in_finder(entry: Entry) -> None:
    """Ouvre le Finder sans jamais exécuter l'élément choisi.

    * dossier ordinaire → `open` affiche son contenu ;
    * tout le reste     → `open -R` (« Reveal ») se contente de le sélectionner
      dans sa fenêtre Finder, sans l'ouvrir ni le lancer.
    """
    path = os.path.abspath(entry.path)
    cmd = ["open", path] if is_plain_folder(path) else ["open", "-R", path]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


#: Variable $TERM_PROGRAM (définie par le terminal) → nom de l'application macOS.
TERMINAL_APPS = {
    "Apple_Terminal": "Terminal",
    "iTerm.app": "iTerm",
    "ghostty": "Ghostty",
    "WarpTerminal": "Warp",
    "WezTerm": "WezTerm",
}


def terminal_app() -> str:
    """Application de terminal à utiliser pour la nouvelle fenêtre.

    Ordre de priorité :
      1. la variable d'environnement SEARCH_TERMINAL (ex. « iTerm ») ;
      2. le terminal dans lequel `search` tourne (via $TERM_PROGRAM) ;
      3. Terminal.app par défaut (ex. depuis le terminal intégré de VS Code).
    """
    return (os.environ.get("SEARCH_TERMINAL")
            or TERMINAL_APPS.get(os.environ.get("TERM_PROGRAM", ""))
            or "Terminal")


def open_terminal(directory: str) -> bool:
    """Ouvre une nouvelle fenêtre de terminal dans `directory`.

    `open -a <App> <dossier>` est compris par Terminal, iTerm, Ghostty, Warp…
    qui ouvrent alors une nouvelle fenêtre positionnée dans ce dossier.
    Retourne False si l'application n'a pas pu être lancée.

    Sécurité : passer un *fichier* à `open -a Terminal` l'exécute (c'est ainsi
    que s'ouvrent les scripts .command). On vérifie donc juste avant que la
    cible est bien un dossier, et on passe son chemin réel absolu.
    """
    directory = os.path.realpath(directory)
    if not os.path.isdir(directory):
        return False
    result = subprocess.run(["open", "-a", terminal_app(), directory],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


# ─────────────────────────────────────────────────────────────────────────────
# Point d'entrée
# ─────────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="search",
        description="Recherche interactive dans Documents, Bureau et Téléchargements.",
    )
    p.add_argument("query", nargs="*", help="texte de recherche initial (optionnel)")
    p.add_argument("--no-finder", action="store_true", help="ne pas ouvrir le Finder")
    p.add_argument("--terminal", action="store_true",
                   help="démarrer avec l'ouverture du terminal activée (Ctrl-T pour basculer)")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    if not os.path.exists("/dev/tty"):
        print("search : aucun terminal interactif disponible.", file=sys.stderr)
        return 2

    env_roots = os.environ.get("SEARCH_ROOTS")
    # abspath : tous les chemins indexés commencent par « / », donc aucun ne peut
    # être confondu avec une option (« -… ») quand on le passe à `open`.
    roots = ([os.path.abspath(os.path.expanduser(r)) for r in env_roots.split(":") if r]
             if env_roots else DEFAULT_ROOTS)

    indexer = Indexer(roots)
    indexer.start()

    with RawTerminal() as term:
        app = App(term, indexer, " ".join(args.query),
                  open_terminal=args.terminal)
        try:
            choice = app.run()
        finally:
            app.clear()

        if choice is None:
            return 1

        directory = target_directory(choice)
        if not args.no_finder:
            reveal_in_finder(choice)
        # L'état final du bouton Ctrl-T décide (désactivé par défaut, --terminal = état initial « on »).
        want_terminal = app.open_terminal
        opened = open_terminal(directory) if want_terminal else False

        # Petit récapitulatif dans le style « ⏺ action / ⎿ détail ».
        label = safe_display(choice.name) + ("/" if choice.is_dir else "")
        done = []
        if not args.no_finder:
            done.append("Finder ouvert")
        if opened:
            done.append(f"nouveau terminal ({terminal_app()})")
        elif want_terminal:
            done.append(f"{ACCENT}impossible d'ouvrir {terminal_app()}{GREY}")
        done.append(safe_display(pretty_path(directory)))
        term.write(f"{ACCENT}⏺{RESET} {BOLD}{label}{RESET}\r\n")
        term.write(f"  {GREY}⎿  {' · '.join(done)}{RESET}\r\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
