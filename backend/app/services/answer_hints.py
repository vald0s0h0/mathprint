"""Indices sur une réponse fausse, tirés de la seule réponse et de l'énoncé, sans LLM.

Hors de la liste fermée des erreurs types, beaucoup de conseils utiles se voient
au premier coup d'œil : une réponse cent fois trop grande (virgule ou unité), un
signe inversé, la bonne valeur mal arrondie, un nombre de l'énoncé recopié, une
somme à la place d'un produit, une probabilité supérieure à un. Ce module les
repère et les donne au rédacteur des appréciations (services.appreciation)
comme des PISTES, jamais comme des verdicts : c'est lui qui décide d'en parler.

Les libellés sont écrits sans chiffres : ils partent vers un texte manuscrit.
"""
from __future__ import annotations

import itertools
import math
import re

# Familles d'indices : la clé sert à repérer une habitude (même famille sur
# plusieurs cartes), le libellé est ce que lit le rédacteur.
ECHELLE = "echelle"
SIGNE = "signe"
INVERSE = "inverse"
ARRONDI = "arrondi"
RECOPIE = "recopie"
OPERATION = "operation"
IMPOSSIBLE = "impossible"
GRANDEUR = "grandeur"
UNITE = "unite"

HABIT_LABELS = {
    ECHELLE: "se trompe de puissance de dix (virgule ou conversion d'unité)",
    SIGNE: "inverse le signe du résultat",
    ARRONDI: "arrondit mal (dixièmes, centièmes)",
    RECOPIE: "recopie un nombre de l'énoncé au lieu de calculer",
    OPERATION: "choisit la mauvaise opération",
    IMPOSSIBLE: "donne des valeurs impossibles sans s'en apercevoir",
    GRANDEUR: "ne vérifie pas l'ordre de grandeur de son résultat",
    UNITE: "se trompe d'unité",
}

_FRAC_RE = re.compile(r"\\[dt]?frac\s*\{\s*(-?[\d.,\s]+)\}\s*\{\s*(-?[\d.,\s]+)\}")
_NUM_RE = re.compile(r"(?<![\w.,])-?\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?(?![\d])|(?<![\w.,])-?\d+(?:[.,]\d+)?")
_SIMPLE_FRAC_RE = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)\s*$")
_UNITS = ("km", "hm", "dam", "dm", "cm", "mm", "m", "kg", "hg", "dag", "dg", "cg", "mg", "g",
          "kl", "hl", "dal", "dl", "cl", "ml", "l", "h", "min", "s", "€", "°")
_UNIT_RE = re.compile(r"(?<![a-zA-Zé])(" + "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
                      + r")(²|³|2|3)?(?![a-zA-Zé])")
_ASKED_UNIT_RE = re.compile(r"\ben\s+(" + "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
                            + r")(²|³)?(?![a-zA-Zé])")
_POSITIVE_WORDS = re.compile(r"longueur|distance|aire|périmètre|perimetre|volume|masse|prix|durée|"
                             r"duree|hauteur|largeur|rayon|diamètre|diametre|côté|cote|vitesse", re.I)
_PROBA_RE = re.compile(r"probabilit", re.I)
_TRIANGLE_ANGLE_RE = re.compile(r"angle", re.I)
_OPS = (("somme", lambda a, b: a + b), ("différence", lambda a, b: a - b),
        ("produit", lambda a, b: a * b), ("quotient", lambda a, b: a / b if b else None))
_WORDS_POW10 = {1: "dix", 2: "cent", 3: "mille"}
MAX_STATEMENT_NUMBERS = 8


def _clean(text: str) -> str:
    text = str(text or "")
    text = re.sub(r"\\[()\[\]]", " ", text)
    text = text.replace("−", "-").replace("\\,", "").replace("{,}", ",")
    return text.replace("$", " ").strip()


def to_number(text) -> float | None:
    """La valeur d'une réponse courte : « 2,5 », « 1 000 », « 3/4 », « \\frac{3}{4} »,
    « -12 cm ». None si ce n'est pas UN nombre."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    s = _clean(text)
    if not s:
        return None
    m = _FRAC_RE.fullmatch(s)
    if m:
        num, den = _num(m.group(1)), _num(m.group(2))
        return num / den if num is not None and den else None
    s = _UNIT_RE.sub(" ", s).strip()
    m = _SIMPLE_FRAC_RE.fullmatch(s)
    if m:
        num, den = _num(m.group(1)), _num(m.group(2))
        return num / den if num is not None and den else None
    found = _NUM_RE.findall(s)
    if len(found) != 1 or _NUM_RE.sub("", s).strip(" =≈"):
        return None
    return _num(found[0])


def _num(raw: str) -> float | None:
    try:
        return float(re.sub(r"[  ]", "", raw).replace(",", "."))
    except ValueError:
        return None


def statement_numbers(statement: str) -> list[float]:
    """Les nombres de l'énoncé, dans l'ordre, sans doublon."""
    out: list[float] = []
    for raw in _NUM_RE.findall(_clean(statement)):
        value = _num(raw)
        if value is not None and value not in out:
            out.append(value)
    return out[:MAX_STATEMENT_NUMBERS]


def _close(a: float, b: float, rel: float = 1e-6) -> bool:
    return math.isclose(a, b, rel_tol=rel, abs_tol=1e-9)


def _decimals(text: str) -> int:
    m = re.search(r"[.,](\d+)", _clean(text))
    return len(m.group(1)) if m else 0


def hints(statement: str, answer: str, expected: str) -> list[tuple[str, str]]:
    """[(famille, libellé)] pour UNE réponse fausse comparée à UNE valeur attendue.
    Vide si la réponse n'est pas un nombre, ou si rien ne se voit."""
    a, e = to_number(answer), to_number(expected)
    if a is None or e is None:
        return []
    statement = str(statement or "")
    out: list[tuple[str, str]] = []
    asked = _ASKED_UNIT_RE.search(statement)
    given = _UNIT_RE.search(_clean(answer))
    if asked and given and (asked.group(1), _sq(asked.group(2))) != (given.group(1), _sq(given.group(2))):
        out.append((UNITE, "une autre unité que celle demandée"))
    if _close(a, e):
        return out

    # valeurs impossibles d'après le contexte de l'énoncé
    if _PROBA_RE.search(statement) and 0 <= e <= 1 and not 0 <= a <= 1:
        out.append((IMPOSSIBLE, "une probabilité est toujours entre zéro et un"))
    elif a < 0 <= e and _POSITIVE_WORDS.search(statement):
        out.append((IMPOSSIBLE, "une grandeur négative est impossible ici"))
    elif (_TRIANGLE_ANGLE_RE.search(statement) and "triangle" in statement.lower()
          and 0 < e < 180 <= a):
        out.append((IMPOSSIBLE, "un angle de triangle dépasse cent-quatre-vingts degrés"))

    if e != 0:
        ratio = a / e
        for k, word in _WORDS_POW10.items():
            if _close(abs(ratio), 10 ** k, 1e-4):
                out.append((ECHELLE, f"{word} fois trop grand : virgule ou conversion d'unité ?"))
            elif _close(abs(ratio), 10 ** -k, 1e-4):
                out.append((ECHELLE, f"{word} fois trop petit : virgule ou conversion d'unité ?"))
        if _close(a, -e):
            out.append((SIGNE, "la bonne valeur, mais avec le signe opposé"))
        elif abs(e) != 1 and _close(a * e, 1, 1e-4):
            out.append((INVERSE, "l'inverse du résultat attendu"))
        elif not any(f in (ECHELLE,) for f, _ in out):
            d = max(_decimals(expected), 1)
            if abs(a - e) < 10 ** -(d - 1) and _decimals(answer) != _decimals(expected) \
                    or (abs(a - e) <= 10 ** -d and _decimals(answer) == d):
                place = {1: "dixième", 2: "centième", 3: "millième"}.get(d, "décimale")
                out.append((ARRONDI, f"la bonne valeur approchée, mais mal arrondie au {place}"))

    numbers = statement_numbers(statement)
    if any(_close(a, n) for n in numbers) and not any(_close(e, n) for n in numbers):
        out.append((RECOPIE, "un nombre de l'énoncé recopié, sans calcul"))
    elif not out:
        for x, y in itertools.permutations(numbers, 2):
            found = None
            for name, op in _OPS:
                value = op(x, y)
                if value is not None and _close(a, value) and not _close(e, value):
                    found = name
                    break
            if found:
                out.append((OPERATION, f"la {found} de deux nombres de l'énoncé : mauvaise opération ?"))
                break

    if not out and e != 0 and (abs(a / e) >= 10 or abs(a / e) <= 0.1):
        out.append((GRANDEUR, "très loin de l'ordre de grandeur attendu : résultat vraisemblable ?"))
    return out


def _sq(power: str | None) -> str:
    return {"2": "²", "3": "³"}.get(power or "", power or "")


def table_hints(statement: str, answers: list[str], expected: list[str]) -> list[tuple[str, str]]:
    """Indices d'un tableau, cellule par cellule, sans doublon."""
    out: list[tuple[str, str]] = []
    for answer, wanted in zip(answers, expected):
        for hint in hints(statement, answer, wanted):
            if hint not in out:
                out.append(hint)
    return out
