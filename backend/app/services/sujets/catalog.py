"""Types de sujets, modes de réponse et gabarits d'examen.

Décisions 23 à 40 : cinq types (Flash, Varié, Problème, Remédiation, Examen), trois
modes de réponse cumulables (Computer Vision, OCR simple, OCR multiligne), répartis
comme la banque actuelle (60 / 25 / 15).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

KINDS = ("flash", "varie", "probleme", "remediation", "examen")
KIND_LABELS = {"flash": "Flash", "varie": "Varié", "probleme": "Problème",
               "remediation": "Remédiation", "examen": "Examen"}

# Modes de réponse et formats qu'ils couvrent. Depuis le 04/12, les figures à
# compléter et les tracés libres (`geo_construction`, lus par la CV) comptent dans le
# mode Computer Vision, donc dans sa part de 60 %. Une figure d'énoncé (illustration,
# dessin, figure géométrique) ne change pas le mode : c'est la réponse qui le fixe.
MODES = ("cv", "ocr1", "ocrn")
MODE_LABELS = {"cv": "Computer Vision", "ocr1": "OCR simple", "ocrn": "OCR multiligne"}
DRAW_TYPES = ("geo_construction",)
MODE_TYPES = {
    "cv": ("qcm_single", "qcm_multiple", "checkbox_grid", "matching", "geo_construction"),
    "ocr1": ("short_text", "multi_blank", "table_fill"),
    "ocrn": ("multiline_text",),
}
TYPE_MODE = {t: m for m, types in MODE_TYPES.items() for t in types}
# Part de chaque mode quand les trois sont cochés : celle de la banque actuelle.
MODE_WEIGHTS = {"cv": 60, "ocr1": 25, "ocrn": 15}

# Réglages par défaut de chaque type (décisions 23, 24, 33, 40, 77) : 1 page et
# Contrôle noté partout.
DEFAULTS = {
    "flash": {"modes": ["cv", "ocr1"], "diff": "commun", "guides": True},
    "varie": {"modes": ["cv", "ocr1", "ocrn"], "diff": "commun", "guides": True},
    "probleme": {"modes": ["cv", "ocr1", "ocrn"], "diff": "niveau", "guides": True},
    "remediation": {"modes": ["cv", "ocr1"], "diff": "perso", "guides": True},
    "examen": {"modes": ["cv", "ocr1", "ocrn"], "diff": "commun", "guides": False},
}
PERSO_KINDS = ("flash", "remediation")
FORBIDDEN_MODES = {"flash": {"ocrn"}}
PALIERS = ("Accompagné", "Guidé", "Autonome")
PALIER_LEVELS = ([1, 4], [5, 7], [8, 10])
GUIDE_REACH_DEFAULT = 25


# Compétence où construire est le savoir-faire évalué : ses cartes CV à écrire peuvent
# être des tracés. La leçon le déclare (« Tracés : central | partiel | aucun », comme
# pour la forge, forge.trace_profile) ; faute de déclaration, l'intitulé doit porter un
# verbe de construction ET un objet géométrique : « Construire un tableau » ou
# « Transformer une fraction » ne se tracent pas.
_TRACE_VERB_RE = re.compile(r"\b(construi|trac|transform|reprodui|compl[eéè]t)", re.I)
_GEOMETRY_RE = (
    r"figures?|triangles?|cercles?|disques?|arcs?|angles?|droites?|demi-droites?|segments?|"
    r"polygones?|quadrilat\w*|rectangles?|losanges?|carr[ée]s?|parall[eé]logrammes?|trap[eè]zes?|"
    r"m[ée]diatrices?|bissectrices?|hauteurs?|perpendiculaires?|parall[eè]les?|sym[ée]tri\w*|"
    r"translat\w*|rotations?|homoth[ée]ti\w*|agrandissements?|patrons?|solides?|cubes?|pav[ée]s?|"
    r"prismes?|pyramides?|c[ôo]nes?|cylindres?|sph[eè]res?|vecteurs?|rep[eè]res?|points?|courbes?")
_GEOMETRY_LABEL_RE = re.compile(rf"\b({_GEOMETRY_RE})\b", re.I)
# Compétence où une figure d'énoncé aide presque toujours : géométrie, repères, graphiques.
# Mots entiers seulement : « aire » n'est pas dans « nécessaire », ni « plan » dans « planifier ».
_FIGURE_LABEL_RE = re.compile(
    rf"\b({_GEOMETRY_RE}|coordonn[ée]es?|graphiques?|diagrammes?|histogrammes?|boules?|sections?|"
    r"thal[eè]s|pythagore|trigonom[ée]tri\w*|cosinus|sinus|tangentes?|aires?|p[ée]rim[eè]tres?|"
    r"volumes?|m[ée]dianes?|fonctions?|droites? gradu[ée]es?|abscisses?|ordonn[ée]es?|plans?|"
    r"cartes?|[ée]chelles?)\b", re.I)


def traceable(label: str, declared: str | None = None) -> bool:
    """`declared` : profil déclaré par la leçon (central, partiel, aucun), prioritaire."""
    if declared:
        return declared != "aucun"
    label = label or ""
    return bool(_TRACE_VERB_RE.search(label) and _GEOMETRY_LABEL_RE.search(label))


def declared_traces(db, comp) -> str | None:
    """Profil de tracés que la leçon de la compétence déclare, ou None (pas de leçon,
    pas de ligne « Tracés : », forge absente) : la règle de la forge, sans sa devinette."""
    from ...models import CompetencyFramework
    framework = db.get(CompetencyFramework, comp.framework_id)
    if framework is None:
        return None
    try:
        from .writer import modules
        forge = modules().forge
        lesson = forge.lecon_path(framework.program_id, framework.grade_level, comp.chapter_code,
                                  framework.subject_id)
        profile, origin = forge.trace_profile(lesson, forge.comp_code(comp))
    except Exception:  # noqa: BLE001 - sans forge ni leçon, l'intitulé décide
        return None
    return profile if origin == "leçon" else None


def figure_friendly(label: str) -> bool:
    return bool(_FIGURE_LABEL_RE.search(label or "")) or traceable(label)


def palier_level(palier: int) -> int:
    """Niveau des cartes d'un palier : moyen (guides permis) pour l'accompagné et le
    guidé, difficile pour l'autonome. Le plan et la rédaction le partagent."""
    return 3 if palier == 2 else 2


def defaults(kind: str) -> dict:
    base = DEFAULTS[kind]
    return {"pages": 1, "note": "control", "base": 20, "modes": list(base["modes"]),
            "diff": base["diff"], "n_levels": 3, "guides": base["guides"], "guides_all": False,
            "reach": GUIDE_REACH_DEFAULT, "anticheat": True}


def allowed_modes(kind: str, modes: list[str]) -> list[str]:
    """Modes cochés et permis pour ce type, dans l'ordre canonique."""
    banned = FORBIDDEN_MODES.get(kind, set())
    return [m for m in MODES if m in (modes or []) and m not in banned]


def shares(modes: list[str]) -> dict[str, float]:
    """Part de chaque mode coché, ramenée à 1 (décision 35)."""
    total = sum(MODE_WEIGHTS[m] for m in modes) or 1
    return {m: MODE_WEIGHTS[m] / total for m in modes}


def response_modes(response_type: str, grading: dict | None = None,
                   expected: dict | None = None) -> set[str]:
    """Modes qu'un exercice demande : ceux de ses parties pour un composite. Un tracé
    (`geo_construction`) est lu par la CV et compte donc en mode `cv` ; un format
    inconnu ne rentre dans aucun mode (ensemble avec None)."""
    if response_type == "composite":
        parts = (expected or {}).get("parts") or (grading or {}).get("parts") or []
        found: set = set()
        for part in parts:
            found |= response_modes(part.get("response_type") or "short_text",
                                    part.get("grading"), part.get("expected"))
        return found or {None}
    return {TYPE_MODE.get(response_type)}


def fits_modes(response_type: str, grading: dict | None, expected: dict | None,
               modes: list[str]) -> bool:
    return response_modes(response_type, grading, expected) <= set(modes)


def level_bands(n: int) -> list[list[int]]:
    """Bandes égales sur l'échelle 1 à 10 (décision 41)."""
    n = max(1, min(5, int(n)))
    # bornes hautes arrondies au demi supérieur, bornes basses juste après : les
    # bandes se suivent sans trou ni chevauchement (4 niveaux : 1-3, 4-5, 6-8, 9-10)
    tops = [int((i + 1) * 10 / n + 0.5) for i in range(n)]
    return [[(tops[i - 1] + 1) if i else 1, tops[i]] for i in range(n)]


def tiers(kind: str, diff: str, n_levels: int) -> list[dict]:
    """Versions du sujet : une seule (commun ou personnalisé), des niveaux, ou les
    trois paliers d'un problème."""
    if kind == "probleme" and diff == "niveau":
        return [{"key": f"p{i}", "label": label, "levels": PALIER_LEVELS[i], "palier": i}
                for i, label in enumerate(PALIERS)]
    if diff == "niveau":
        return [{"key": f"n{i + 1}", "label": f"Niveau {i + 1}", "levels": band}
                for i, band in enumerate(level_bands(n_levels))]
    return [{"key": "commun", "label": "Sujet commun", "levels": [1, 10]}]


# ------------------------------------------------------------------ gabarits
_GABARITS = Path(__file__).resolve().parents[2] / "data" / "gabarits"


@lru_cache(maxsize=1)
def _all_gabarits() -> list[dict]:
    out = []
    if _GABARITS.is_dir():
        for path in sorted(_GABARITS.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            data.setdefault("id", path.stem)
            out.append(data)
    return out


def exam_gabarit(program_id: str, grade_level: str, series: str | None = None) -> dict | None:
    """Gabarit d'examen de ce pays et de ce niveau (décision 28) : l'option Examen
    n'apparaît que s'il existe."""
    for gab in _all_gabarits():
        if gab.get("kind") != "examen":
            continue
        if gab.get("program") != program_id or gab.get("grade") != grade_level:
            continue
        wanted = gab.get("series")
        if wanted and series and series not in wanted:
            continue
        return gab
    return None


def available_kinds(program_id: str, grade_level: str, series: str | None = None) -> list[dict]:
    out = []
    for kind in KINDS:
        gab = exam_gabarit(program_id, grade_level, series) if kind == "examen" else None
        if kind == "examen" and gab is None:
            continue
        out.append({"kind": kind, "label": KIND_LABELS[kind], "exam": gab.get("label") if gab else None,
                    "defaults": defaults(kind)})
    return out
