"""Aide-mémoires de l'élève, rangés avec la taxonomie fermée des erreurs.

Chaque erreur type (`backend/app/data/misconceptions/<matière>.json`) peut porter
un aide-mémoire dans `misconceptions/aides/<matière>.json`, au même code :

    {"regle": …, "astuce": …, "verifier": …}

- `regle` : la règle de la leçon, en une phrase ;
- `astuce` : un moyen de la retenir (image, mnémotechnique, geste) ;
- `verifier` : le geste qui permet à l'élève de se corriger seul.

Ils sont rangés à part pour ne pas alourdir la taxonomie, que l'agent d'exercices de
la forge lit en entier. Les habitudes de réponse (`comptage.*`), communes à toutes
les matières, sont dans `aides/commun.json`.

Ils sont lus par le rédacteur des appréciations manuscrites (services.appreciation) :
un petit modèle, d'où un style concis. Ils sont écrits d'emblée avec les seuls
caractères que le moteur manuscrit sait écrire (HAND_CHARS) : le rédacteur peut les
reprendre presque mot pour mot. `forge lecon` complète ceux des codes qu'une
nouvelle leçon cite (agents/forge/CONSIGNE-LECON.md, contrôle `lecon.aide_problems`).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

AIDES_DIR = Path(__file__).resolve().parents[1] / "data" / "misconceptions" / "aides"
FIELDS = ("regle", "astuce", "verifier")
MAX_FIELD_CHARS = 160

# Ce que le moteur manuscrit (~/handwriting, API-IMPRESSION.md) sait écrire :
# lettres, accents en minuscule, chiffres, . , ! ' " ( ) - et l'espace. Le point
# d'interrogation ressemble à un 2, les deux-points et le point-virgule ne sont pas
# écrits, une majuscule accentuée non plus.
_HAND_ALLOWED = re.compile(r"[a-zA-Zàâäçéèêëîïôöùûüÿæ0-9 .,!'\"()\-\n]")
_UPPER_ACCENTS = "ÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸ"
# Substitutions sûres, faites avant le contrôle : même sens, caractère permis.
_SAFE = {"\u00ab\u00a0": '"', "\u00a0\u00bb": '"', "\u00ab ": '"', " \u00bb": '"', "\u2019": "'", "\u2018": "'", "\u00ab": '"', "\u00bb": '"', "\u201c": '"', "\u201d": '"',
         "\u0153": "oe", "\u0152": "Oe", "\u2013": "-", "\u2014": "-", "\u00a0": " ",
         "\u202f": " ", "\u2026": ".",
         # le moteur n'écrit ni deux-points ni point-virgule : une virgule les remplace
         " :": ",", ":": ",", " ;": ",", ";": ","}


# Majuscules accentuées : à la main, en français, on les écrit souvent sans accent.
_UPPER_PLAIN = str.maketrans("ÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸ", "AAACEEEEIIOOUUUY")
# Un entier isolé (ni décimal, ni dans un mot) s'écrit en lettres ; un décimal reste refusé.
_INTEGER = re.compile(r"(?<![\d,.\w])\d{1,6}(?![\d\w]|[,.]\d)")


def normalize(text: str) -> str:
    """Les substitutions sûres (’ → ', « » → ", œ → oe, : → ,, É → E, entier → lettres…)
    et les espaces resserrés."""
    from . import lettres
    for a, b in _SAFE.items():
        text = text.replace(a, b)
    text = text.translate(_UPPER_PLAIN)
    text = _INTEGER.sub(lambda m: lettres.en_lettres(int(m.group(0))), text)
    return re.sub(r",\s*,", ",", re.sub(r"[ \t]+", " ", text)).strip()


def hand_problems(text: str, *, digits: bool = False) -> list[str]:
    """Caractères que le moteur manuscrit n'écrirait pas (ou mal). `digits` :
    les chiffres sont-ils permis ? Non par défaut : ils s'écrivent en lettres."""
    bad = []
    for ch in text:
        if ch in _UPPER_ACCENTS:
            bad.append(f"majuscule accentuée {ch!r}")
        elif ch.isdigit() and not digits:
            bad.append("chiffre")
        elif not _HAND_ALLOWED.match(ch):
            bad.append(repr(ch))
    return list(dict.fromkeys(bad))


@lru_cache(maxsize=8)
def _load(subject: str) -> dict[str, dict]:
    path = AIDES_DIR / f"{subject}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("aides") or {}


def aide(code: str | None, subject: str = "math") -> dict | None:
    """L'aide-mémoire d'une erreur type, ou None."""
    if not code:
        return None
    common = code.startswith(("comptage.", "indice."))
    found = _load("commun").get(code) if common else _load(subject).get(code)
    if not found:
        return None
    return {k: found[k] for k in FIELDS if found.get(k)}


def label(code: str) -> str:
    """Le libellé propre d'une habitude commune (comptage.*, indice.*), ou ""."""
    return str((_load("commun").get(code) or {}).get("libelle") or "")


def codes_with_aide(subject: str = "math") -> set[str]:
    return set(_load(subject))


def aide_problems(code: str, entry) -> list[str]:
    """Problèmes d'une entrée du fichier d'aides ; liste vide si elle est conforme."""
    if not isinstance(entry, dict):
        return [f"{code} : l'aide doit être un objet {{regle, astuce, verifier}}"]
    problems = []
    missing = [f for f in FIELDS if not str(entry.get(f) or "").strip()]
    if missing:
        problems.append(f"{code} : champ(s) manquant(s) : {', '.join(missing)}")
    for f in FIELDS:
        value = str(entry.get(f) or "")
        if len(value) > MAX_FIELD_CHARS:
            problems.append(f"{code}.{f} : {len(value)} caractères pour {MAX_FIELD_CHARS} au plus")
        bad = hand_problems(value)
        if bad:
            problems.append(f"{code}.{f} : {', '.join(bad)} (écris les nombres en lettres, "
                            "sans ? ; : ni symbole ni majuscule accentuée)")
    return problems


def file_problems(subject: str = "math", known: set[str] | None = None) -> list[str]:
    """Contrôle du fichier d'aides d'une matière (tests, `run.py lecon`)."""
    _load.cache_clear()
    problems = []
    for code, entry in _load(subject).items():
        if known is not None and code not in known:
            problems.append(f"{code} : code absent de la taxonomie")
        problems += aide_problems(code, entry)
    return problems
