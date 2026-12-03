"""Nombres et durées en toutes lettres, pour les textes rendus en écriture manuscrite.

Le moteur manuscrit écrit mal les chiffres : tout ce qui part vers lui (fiches des
appréciations, cf. services.appreciation) donne donc ses nombres en lettres, que
le rédacteur reprend tels quels. Orthographe de 1990 (traits d'union partout).
"""
from __future__ import annotations

_UNITS = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf",
          "dix", "onze", "douze", "treize", "quatorze", "quinze", "seize", "dix-sept",
          "dix-huit", "dix-neuf"]
_TENS = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}


def _below_100(n: int) -> str:
    if n < 20:
        return _UNITS[n]
    tens, unit = divmod(n, 10)
    if tens in (7, 9):                      # soixante-dix, quatre-vingt-dix
        base = "soixante" if tens == 7 else "quatre-vingt"
        if tens == 7 and unit == 1:
            return "soixante-et-onze"
        return f"{base}-{_UNITS[10 + unit]}"
    if tens == 8:
        return "quatre-vingts" if unit == 0 else f"quatre-vingt-{_UNITS[unit]}"
    word = _TENS[tens]
    if unit == 0:
        return word
    return f"{word}-et-un" if unit == 1 else f"{word}-{_UNITS[unit]}"


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    if not hundreds:
        return _below_100(rest)
    head = "cent" if hundreds == 1 else f"{_UNITS[hundreds]}-cent{'s' if rest == 0 else ''}"
    return head if rest == 0 else f"{head}-{_below_100(rest)}"


def en_lettres(n: int) -> str:
    """Entier en lettres (jusqu'au million exclu ; au-delà, les chiffres)."""
    if n < 0:
        return f"moins {en_lettres(-n)}"
    if n >= 1_000_000:
        return str(n)
    thousands, rest = divmod(n, 1000)
    if not thousands:
        return _below_1000(rest)
    lead = _below_1000(thousands)
    if lead.endswith(("cents", "vingts")):      # deux-cent-mille, quatre-vingt-mille
        lead = lead[:-1]
    head = "mille" if thousands == 1 else f"{lead}-mille"
    return head if rest == 0 else f"{head}-{_below_1000(rest)}"


def ordinal(n: int, feminine: bool = True) -> str:
    """1 → première (premier), 2 → deuxième, 3 → troisième…"""
    if n == 1:
        return "première" if feminine else "premier"
    word = en_lettres(n)
    if word.endswith("cinq"):
        return word + "uième"
    if word.endswith("neuf"):
        return word[:-1] + "vième"
    if word.endswith(("e", "s")) and not word.endswith("trois"):
        word = word.rstrip("s")
        word = word[:-1] if word.endswith("e") else word
    return word + "ième"


def duree(days: float | None) -> str | None:
    """Une durée lisible : « dix jours », « cinq semaines », « trois mois ».
    None en dessous d'une semaine : trop court pour mériter d'être dit."""
    if days is None or days < 7:
        return None
    days = int(days)
    if days < 14:
        return f"{en_lettres(days)} jours"
    if days < 61:
        weeks = round(days / 7)
        return f"{en_lettres(weeks)} semaine{'s' if weeks > 1 else ''}"
    months = round(days / 30)
    return f"{en_lettres(months)} mois"
