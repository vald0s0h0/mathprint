"""Validation déterministe des exercices + banque.

Les exercices naissent dans Astra (manuels) et dans l'assistant Sujets (agents/forge,
backend/app/services/sujets) ; l'extraction Sésamath et la création Gemini dans l'app
ont été retirées le 04/12 (audit, décision 4), avec leurs prompts.

Ce qui vit ici :
  - VALIDATION DÉTERMINISTE (_validate_exercise/_validate_cell) : LaTeX $...$
    entièrement validé (liste blanche + rendu d'essai), figures rendues à
    blanc, QCM cohérents (distracteurs uniques, bonne réponse présente),
    géométrie sans verbe de construction, réponse de référence acceptée par
    le moteur de correction déterministe, anti-doublon par compétence
    (_dedup_key, pas le seul énoncé — cf. commentaire dédié).
  - BARÈME D'EFFORT (`scoring.item_bareme`) : chaque exercice arrive en banque avec ce qu'il VAUT en points
    professeur (multiples de 0,5), demandé au modèle d'après l'EFFORT qu'il
    exige — le temps de réflexion — et jamais d'après le niveau de l'élève. Le
    barème s'AJOUTE à grading_json (`bareme_points`), il ne remplace pas
    `max_score` qui reste l'échelle interne du moteur de correction : les deux
    échelles et leur conversion sont documentées dans services/scoring.py.
  - MISE EN LIGNE (`statement.normalize`) : l'énoncé arrive en banque déjà découpé en lignes logiques
    (une donnée par ligne, une sous-question par ligne), le `\\n` étant stocké
    tel quel — cf. services/statement.py, qui définit ce format pour la
    génération ET le rendu.

Formats de réponse, choisis dans cet ordre de préférence (le plus automatisable
d'abord — priorité au QCM, intervention humaine minimisée) :
  - qcm_single / qcm_multiple : reconnaissance, propriétés, géométrie ;
  - short_text : résultat numérique, fraction ou expression (OCR Mathpix),
    éventuellement inséré en ligne dans l'énoncé (marqueur {{blank}}) ;
  - table_fill : série de valeurs organisées en tableau (une cellule = un
    short_text) ;
  - multiline_text + rubric : raisonnement rédigé multi-étapes, problèmes,
    nombre de lignes proportionné au nombre d'étapes ;
  - matching : association deux colonnes (dernier recours avant le tracé —
    correction par détection de trait manuscrit, jamais garantie 100% auto) ;
  - manual_drawing : tracé/construction/schéma sur figure — SEUL format où
    l'élève dessine ; toujours envoyé en correction manuelle, jamais noté par
    la pipeline automatique.
"""

import hashlib
import json
import logging
import re

from sqlalchemy.orm import Session

from ..models import (
    Competency, ExerciseCatalog, ExerciseCompetency, GeneratedExercise,
)
from . import figures, grading, mathrender, scoring
# alias : « statement » est le nom de la variable d'énoncé dans presque toutes
# les fonctions de ce module, importer le module tel quel le masquerait.
from . import statement as statement_mod

logger = logging.getLogger(__name__)

# Domaines de géométrie/mesure où tracer est interdit
GEOMETRY_DOMAINS = {"EG", "GM"}

FORBIDDEN_GEOMETRY_VERBS = {
    "trace", "tracer", "tracez", "tracée", "tracés", "tracées",
    "construis", "construire", "construisez", "construit", "construite",
    "construits", "construites",
    "dessine", "dessiner", "dessinez", "dessiné", "dessinée", "dessinés", "dessinées",
    "reporte", "reporter", "reportez",
    "draw", "drawn", "build", "sketch",
}
# « place/placer » n'est interdit que hors droite graduée fournie en figure —
# trop de faux positifs sinon ; on l'interdit aussi, l'élève écrit l'abscisse.
FORBIDDEN_GEOMETRY_VERBS |= {"place", "placer", "placez", "placé", "placée"}

VALID_RESPONSE_TYPES = {"qcm_single", "qcm_multiple", "short_text", "multi_blank",
                        "multiline_text", "table_fill", "matching", "manual_drawing",
                        "checkbox_grid", "composite"}

# Échelle de difficulté des exercices : TROIS niveaux (facile / moyen / difficile),
# et non plus cinq. Un manuel n'en distingue pas davantage (le badge Indigo donne
# flash/exercice/expert, le titre d'un problème donne facile/moyen/difficile), et
# la pipeline QCM produit exactement un trio base + dérivé facile + dérivé
# difficile. Cinq niveaux étalaient la banque sur des paliers que rien ne
# remplissait, obligeant la sélection à chercher « le niveau le plus proche » à
# chaque copie.
DIFFICULTY_LEVELS = (1, 2, 3)
DIFFICULTY_MIN, DIFFICULTY_MAX = 1, 3


def to_level3(value) -> int:
    """Ancien niveau 1-5 -> niveau 1-3 (1,2 -> 1 ; 3 -> 2 ; 4,5 -> 3).

    SOURCE UNIQUE de la conversion : migration de la base (services.db), seed des
    exercices Indigo publiés et tout appelant historique passent ici. Deux tables
    de correspondance écrites séparément finiraient par diverger, et un exercice
    changerait de niveau selon le chemin emprunté."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return 2
    if v <= 2:
        return 1
    if v == 3:
        return 2
    return 3


def student_level_to_difficulty(level_1_10: int) -> int:
    """Niveau élève 1-10 -> niveau d'exercice 1-3 (1-4 -> 1, 5-7 -> 2, 8-10 -> 3)."""
    lvl = max(1, min(10, level_1_10))
    return DIFFICULTY_MIN + (lvl - 1) * 3 // 10


# ================================================================ validation

def _has_raw_latex_outside_math(text: str) -> bool:
    """Une commande LaTeX hors des bornes $...$ = balisage cassé -> refus."""
    return any(not is_math and "\\" in content
               for content, is_math in mathrender.split_math_spans(text))


def _is_geometry_verb(text: str) -> bool:
    text_lower = text.lower()
    return any(re.search(rf"\b{verb}\b", text_lower)
               for verb in FORBIDDEN_GEOMETRY_VERBS)


def _normalize_statement_for_dedup(s: str) -> str:
    s = mathrender.strip_math(s).lower()
    s = re.sub(r"\d+([.,]\d+)?", "#", s)
    return re.sub(r"\s+", " ", s).strip()


def _dedup_key(statement: str, expected: dict | None, choices: list | None = None) -> str:
    """Identité anti-doublon d'un exercice. Le SEUL énoncé normalisé ne
    suffit pas pour table_fill/multi_blank : "statement" n'y porte que la
    consigne commune, souvent générique ("Calcule."), IDENTIQUE pour des
    exercices dont les cellules/nombres sont totalement différents — deux
    exercices réels distincts finissaient donc pris pour des doublons, et le
    second silencieusement rejeté (pool réel bien plus petit que ce qui a été
    extrait). On ajoute donc le contenu qui distingue réellement deux
    exercices (cellules, choix, paires, valeur) au hash d'identité.

    Un QCM est distingué par ses CHOIX (texte), pas seulement l'INDICE de la
    bonne réponse (expected["correct"]) : deux QCM différents ont ~1 chance
    sur 2-4 de partager le même indice correct, ce qui les ferait passer à
    tort pour des doublons.

    "manual_drawing" (et tout type sans réponse structurée) n'a AUCUN contenu
    distinctif dans `expected` : replier sur le SEUL énoncé normalisé (base,
    chiffres effacés) confondait alors deux exercices bien réels dont
    l'énoncé a juste la même trame de phrase (ex. « Trace le triangle ABC de
    côté 5 cm » / « … de côté 9 cm ») — cause identifiée d'un pool réduit à
    un seul exercice survivant. Le repli utilise donc l'énoncé COMPLET (pas
    la base sans chiffres), jamais juste la trame."""
    base = _normalize_statement_for_dedup(statement)
    if not expected:
        return f"{base}|{hashlib.sha256(statement.encode('utf-8')).hexdigest()[:16]}"
    etype = expected.get("type")
    if etype == "table":  # table_fill ET multi_blank (même forme interne)
        extra = expected.get("cells")
    elif etype == "choice":
        extra = (choices, expected.get("correct"))
    elif etype == "matching":
        extra = expected.get("pairs")
    elif etype == "rubric":
        extra = [s.get("expected_text") for s in (expected.get("steps") or [])]
    else:
        extra = expected.get("value")
    if extra is None:
        return f"{base}|{hashlib.sha256(statement.encode('utf-8')).hexdigest()[:16]}"
    digest = hashlib.sha256(
        json.dumps(extra, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return f"{base}|{digest}"


_LEAKED_MARKER_RE = re.compile(r"\{\{(?:line\d+|check|dot)\}\}")


def _leaked_marker(text: str) -> str | None:
    """Marqueur d'extraction Sésamaths (cf. services.sesamaths) resté non
    transformé par l'adaptateur : {{lineN}}/{{check}}/{{dot}} doivent
    toujours être convertis en response_type/answer app (multiline_text,
    qcm, matching) et retirés du texte final — seul {{blank}} peut y
    subsister. Le rendu PDF ne connaît que {{blank}} ; un marqueur oublié
    s'afficherait comme texte parasite sur la copie imprimée."""
    m = _LEAKED_MARKER_RE.search(text)
    return m.group(0) if m else None


def _check_text(text: str, min_len: int = 1, max_len: int = 1200) -> bool:
    """Texte balisé valide : longueur, LaTeX des spans, pas de LaTeX hors spans."""
    if not min_len <= len(text) <= max_len:
        return False
    if _has_raw_latex_outside_math(text):
        return False
    if _leaked_marker(text):
        return False
    return mathrender.has_valid_math(text)


def _text_reject_reason(text: str, min_len: int, max_len: int) -> str | None:
    """Pourquoi _check_text refuse ce texte (None = accepté). Diagnostic
    uniquement : _check_text reste la source de vérité."""
    if not min_len <= len(text) <= max_len:
        return f"longueur {len(text)} hors [{min_len}, {max_len}]"
    bad = [c for c, is_math in mathrender.split_math_spans(text)
           if not is_math and "\\" in c]
    if bad:
        return f"commande LaTeX hors $...$ : {bad[0][:60]!r}"
    if (leaked := _leaked_marker(text)):
        return f"marqueur d'extraction non transformé par l'adaptateur : {leaked!r}"
    for content, is_math in mathrender.split_math_spans(text):
        if is_math and mathrender.sanitize_latex(content) is None:
            return f"span LaTeX refusé : ${content[:60]}$"
    return None


def diagnose_rejection(raw: dict, competency: Competency, *,
                       require_correction: bool = True) -> str:
    """Explique en clair pourquoi _validate_exercise a refusé `raw`.

    Rejoue les mêmes contrôles dans le même ordre et renvoie le PREMIER qui
    échoue. Appelé uniquement sur le chemin d'échec (jamais en régime normal),
    pour que les logs disent « pourquoi » au lieu d'un simple compte de rejets.
    Ne remplace pas la validation : si tout passe ici, le refus vient d'un
    contrôle spécifique au type de réponse (auto-vérification, doublon…)."""
    if not isinstance(raw, dict):
        return f"pas un objet JSON ({type(raw).__name__})"
    rtype = raw.get("response_type", "short_text")
    statement = statement_mod.normalize(str(raw.get("statement", "")))
    correction = str(raw.get("correction", "")).strip()
    # table_fill / checkbox_grid : le détail vit dans les libellés de lignes,
    # "statement" ne porte que la consigne commune (souvent très courte).
    statement_min = 0 if rtype == "composite" else (3 if rtype in ("table_fill", "checkbox_grid") else 15)
    if (r := _text_reject_reason(statement, statement_min, 1200)):
        return f"énoncé invalide : {r}"
    if (require_correction or correction) and (r := _text_reject_reason(correction, 5, 1500)):
        return f"correction invalide : {r}"
    if rtype not in VALID_RESPONSE_TYPES:
        return f"response_type inconnu : {rtype!r}"
    if (competency.domain_code in GEOMETRY_DOMAINS and rtype != "manual_drawing"
            and _is_geometry_verb(statement)):
        return "verbe de construction géométrique hors manual_drawing"
    if raw.get("figure") is not None and figures.validate_figure(raw.get("figure")) is None:
        return f"figure invalide : {str(raw.get('figure'))[:80]}"
    answer = raw.get("answer") or {}
    if not answer:
        return "champ 'answer' absent ou vide"
    if not answer.get("type"):
        return f"answer.type absent : {str(answer)[:80]}"
    if rtype == "table_fill":
        return _diagnose_table_fill(answer)
    if rtype == "multi_blank":
        return _diagnose_multi_blank(statement, answer)
    if rtype == "composite":
        return _diagnose_composite(raw, competency)
    if rtype in ("qcm_single", "qcm_multiple"):
        return _diagnose_qcm(raw, answer, rtype)
    if rtype == "checkbox_grid":
        return _diagnose_grid(answer)
    if rtype == "matching":
        return _diagnose_matching(answer)
    if rtype in ("short_text", "multiline_text"):
        return _diagnose_short_text(answer)
    return (f"contrôle spécifique à '{rtype}' (answer.type={answer.get('type')!r}) — "
            f"auto-vérification, doublon ou incohérence réponse/énoncé")


def _diagnose_short_text(answer: dict) -> str:
    atype = answer.get("type")
    if atype == "integer":
        try:
            int(answer["value"])
        except (KeyError, TypeError, ValueError):
            return "short_text : answer.value absent ou non entier"
    elif atype in ("decimal", "number"):
        try:
            float(str(answer["value"]).replace(",", "."))
        except (KeyError, TypeError, ValueError):
            return "short_text : answer.value absent ou non décimal"
    elif atype == "rational":
        v = answer.get("value")
        if not (isinstance(v, (list, tuple)) and len(v) == 2):
            return "short_text : answer.value doit être [num, den]"
        try:
            num, den = int(v[0]), int(v[1])
        except (TypeError, ValueError):
            return "short_text : num/den non entiers"
        if den == 0:
            return "short_text : dénominateur nul"
    elif atype == "expression":
        val = str(answer.get("value", "")).strip()
        if not val or len(val) > 120:
            return f"short_text : expression vide ou trop longue ({len(val)} car., max 120)"
    elif atype == "text":
        val = str(answer.get("value", "")).strip()
        if not val or len(val) > 80:
            return f"short_text : texte vide ou trop long ({len(val)} car., max 80)"
    elif atype == "rubric":
        steps = answer.get("steps", [])
        if not isinstance(steps, list) or not (2 <= len(steps) <= 6):
            got = len(steps) if isinstance(steps, list) else 0
            return f"rubric : {got} étape(s) hors bornes [2,6]"
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                return f"rubric : étape #{i} n'est pas un objet"
            desc = str(step.get("description", "")).strip()
            expected_text = str(step.get("expected_text", "")).strip()
            if not desc or not expected_text:
                return f"rubric : étape #{i} description/expected_text manquant"
            if (r := _text_reject_reason(expected_text, 1, 400)):
                return f"rubric : étape #{i} expected_text invalide : {r}"
    else:
        return f"short_text : answer.type inconnu {atype!r}"
    return ("short_text : auto-vérification échouée (incohérence réponse/énoncé — "
            "vérifier la notation LaTeX de answer.value, ex. \\dfrac ou {,} décimal)")


def _diagnose_qcm(raw: dict, answer: dict, rtype: str) -> str:
    choices = [str(c).strip() for c in (raw.get("choices") or [])]
    if not (2 <= len(choices) <= 8):
        return f"qcm : {len(choices)} choix hors bornes [2,8]"
    if len({mathrender.strip_math(c).lower() for c in choices}) != len(choices):
        return "qcm : distracteurs dupliqués (identiques une fois le LaTeX normalisé)"
    for c in choices:
        if not _check_text(c, 1, 120):
            return f"qcm : choix invalide : {c[:60]!r}"
    correct = answer.get("correct", [])
    if not (isinstance(correct, list) and correct
            and all(isinstance(i, int) and 0 <= i < len(choices) for i in correct)):
        return f"qcm : answer.correct invalide (attendu une liste d'indices 0-{len(choices) - 1})"
    correct = sorted(set(correct))
    if rtype == "qcm_single" and len(correct) != 1:
        return "qcm_single : answer.correct doit contenir exactement un indice"
    if len(correct) >= len(choices):
        return "qcm : tous les choix sont corrects, n'évalue rien"
    return "qcm : auto-vérification échouée (incohérence réponse attendue)"


def _diagnose_composite(raw: dict, competency: Competency) -> str:
    answer = raw.get("answer") or {}
    parts = answer.get("parts") if isinstance(answer, dict) else None
    if parts is None:
        parts = raw.get("parts")
    if not (isinstance(parts, list) and 2 <= len(parts) <= 8):
        got = len(parts) if isinstance(parts, list) else 0
        return f"composite : {got} partie(s) hors bornes [2,8]"
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            return f"composite : partie #{i} n'est pas un objet"
        prt = p.get("response_type")
        if prt in ("composite", "multi_blank", "manual_drawing"):
            return f"composite : partie #{i} type interdit ({prt})"
        if prt not in VALID_RESPONSE_TYPES:
            return f"composite : partie #{i} response_type inconnu ({prt!r})"
        # diagnostic best-effort de la partie (l'énoncé y est plus court qu'un
        # exercice autonome, d'où d'éventuels faux positifs sur la longueur)
        sub = diagnose_rejection(p, competency)
        if not sub.endswith("auto-vérification échouée") and "incohérence" not in sub:
            return f"composite : partie #{i} ({prt}) — {sub}"
    return "composite : une partie n'a pas passé la validation (réponse/format)"


def _diagnose_grid(answer: dict) -> str:
    if answer.get("type") != "grid":
        return f"checkbox_grid : answer.type={answer.get('type')!r} (attendu 'grid')"
    cols = [str(c).strip() for c in (answer.get("cols") or [])]
    if not (2 <= len(cols) <= 4):
        return f"checkbox_grid : {len(cols)} colonne(s) hors bornes [2,4]"
    if len({c.lower() for c in cols}) != len(cols):
        return "checkbox_grid : colonnes dupliquées"
    rows = answer.get("rows")
    if not (isinstance(rows, list) and 2 <= len(rows) <= 12):
        got = len(rows) if isinstance(rows, list) else 0
        return f"checkbox_grid : {got} ligne(s) hors bornes [2,12]"
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            return f"checkbox_grid : ligne #{i} n'est pas un objet"
        if (rr := _text_reject_reason(str(r.get("label", "")).strip(), 1, 200)):
            return f"checkbox_grid : ligne #{i} label invalide : {rr}"
        try:
            k = int(r.get("correct"))
        except (TypeError, ValueError):
            return f"checkbox_grid : ligne #{i} 'correct' non entier"
        if not 0 <= k < len(cols):
            return f"checkbox_grid : ligne #{i} 'correct'={k} hors [0,{len(cols) - 1}]"
    return "checkbox_grid : auto-vérification échouée (incohérence réponse attendue)"


def _diagnose_matching(answer: dict) -> str:
    left = [str(c).strip() for c in (answer.get("left") or [])]
    right = [str(c).strip() for c in (answer.get("right") or [])]
    if not (2 <= len(left) <= 6 and 2 <= len(right) <= 6):
        return f"matching : left={len(left)}/right={len(right)} hors bornes [2,6]"
    for c in left + right:
        if not _check_text(c, 1, 80):
            return f"matching : élément invalide : {c[:60]!r}"
    pairs = answer.get("pairs")
    if not (isinstance(pairs, list) and pairs
            and all(isinstance(p, (list, tuple)) and len(p) == 2
                   and isinstance(p[0], int) and isinstance(p[1], int)
                   and 0 <= p[0] < len(left) and 0 <= p[1] < len(right)
                   for p in pairs)):
        return "matching : answer.pairs invalide (indices hors bornes ou mal formés)"
    if (len({int(p[0]) for p in pairs}) != len(pairs)
            or len({int(p[1]) for p in pairs}) != len(pairs)):
        return "matching : un élément est utilisé dans plusieurs paires"
    return "matching : auto-vérification échouée (incohérence réponse attendue)"


def _diagnose_table_fill(answer: dict) -> str:
    """Diagnostic détaillé pour table_fill : rejoue chaque sous-contrôle de
    _validate_exercise pour dire PRÉCISÉMENT lequel échoue."""
    atype = answer.get("type")
    if atype != "table":
        return f"table_fill : answer.type={atype!r} (attendu 'table')"
    try:
        rows, cols = int(answer.get("rows")), int(answer.get("cols"))
    except (TypeError, ValueError):
        return "table_fill : rows/cols manquant ou non entier"
    if not (2 <= rows <= 12 and 1 <= cols <= 6):
        return f"table_fill : rows={rows}/cols={cols} hors bornes [2,12]x[1,6]"
    cells = answer.get("cells")
    if not (isinstance(cells, list) and len(cells) == rows
            and all(isinstance(r, list) and len(r) == cols for r in cells)):
        got_rows = len(cells) if isinstance(cells, list) else None
        return f"table_fill : cells mal formé (attendu {rows}x{cols}, reçu {got_rows} ligne(s))"
    col_labels = answer.get("col_labels")
    row_labels = answer.get("row_labels")
    if col_labels is not None and (not isinstance(col_labels, list) or len(col_labels) != cols):
        return f"table_fill : col_labels de longueur incohérente (attendu {cols})"
    if row_labels is not None and (not isinstance(row_labels, list) or len(row_labels) != rows):
        return f"table_fill : row_labels de longueur incohérente (attendu {rows})"
    for ri, row in enumerate(cells):
        for ci, cell in enumerate(row):
            if not isinstance(cell, dict) or _validate_cell(cell) is None:
                return f"table_fill : cellule [{ri}][{ci}] invalide : {str(cell)[:60]}"
    fillable = [c for r in cells for c in r if not c.get("given")]
    if not fillable:
        return "table_fill : tableau entièrement 'given', rien à noter"
    return "table_fill : auto-vérification échouée (incohérence réponse attendue)"


def _diagnose_multi_blank(statement: str, answer: dict) -> str:
    atype = answer.get("type")
    if atype != "blanks":
        return f"multi_blank : answer.type={atype!r} (attendu 'blanks')"
    values = answer.get("values")
    n_blanks = statement.count("{{blank}}")
    if not isinstance(values, list):
        return "multi_blank : answer.values doit être une liste"
    if len(values) != n_blanks:
        return (f"multi_blank : {len(values)} valeur(s) pour {n_blanks} "
                "occurrence(s) de {{blank}} dans le statement")
    if len(values) < 2:
        return "multi_blank : au moins 2 cases attendues (sinon utiliser short_text)"
    for i, v in enumerate(values):
        if not isinstance(v, dict) or _validate_cell(v) is None:
            return f"multi_blank : case #{i} invalide : {str(v)[:60]}"
    return "multi_blank : auto-vérification échouée (incohérence réponse attendue)"


def _validate_exercise(raw: dict, competency: Competency, db: Session,
                       existing_norms: set[str], *,
                       allow_geometry_text: bool = False,
                       part_mode: bool = False,
                       require_correction: bool = True) -> dict | None:
    """Valide un exercice candidat. Retourne le contrat interne ou None.

    `allow_geometry_text` : lève le rejet des verbes de construction en domaine
    géométrique. La pipeline Indigo l'active car elle conserve la figure du
    manuel comme IMAGE à côté de l'énoncé — l'élève LIT la figure et répond en
    QCM/texte, il n'y trace rien, donc un énoncé de géométrie reste corrigeable
    (cf. services.indigo_gemini).

    `part_mode` : valide UNE sous-partie d'un exercice `composite` (cf. la branche
    composite plus bas). Une partie porte un ÉNONCÉ court (la sous-question) et
    PAS de correction propre (le composite en a une seule) — on abaisse donc le
    plancher de longueur d'énoncé et on n'exige pas de champ `correction`.

    `require_correction=False` : la pipeline porte ses guides DANS l'énoncé
    (encadrés « {{aide}} », cf. statement.GUIDE_TOKEN) et n'a plus de guide de
    bas de carte — un `correction` vide est alors accepté (Astra)."""
    if not isinstance(raw, dict):
        return None
    rtype = raw.get("response_type", "short_text")
    if rtype not in VALID_RESPONSE_TYPES:
        return None
    # Mise en lignes canonique AVANT tout le reste : c'est cette forme-là qui
    # part en banque, donc c'est elle qu'il faut valider et dédoublonner (un
    # énoncé mesuré puis normalisé pourrait franchir la longueur maximale, et
    # deux énoncés identiques au saut de ligne près sont un doublon).
    statement = statement_mod.normalize(str(raw.get("statement", "")))
    # même corruption \times->tabulation possible dans le corrigé (LaTeX aussi)
    correction = statement_mod.repair_latex_control_chars(str(raw.get("correction", "")).strip())
    # table_fill / checkbox_grid : le détail vit dans les libellés de lignes,
    # "statement" ne porte que la consigne commune (souvent très courte). Une
    # sous-partie de composite (part_mode) porte une sous-question courte.
    statement_min = 0 if rtype == "composite" else (3 if rtype in ("table_fill", "checkbox_grid") else 15)
    if part_mode:
        # Une GRILLE en sous-question n'a même pas de consigne commune à porter :
        # ses colonnes disent quoi cocher et ses lignes ce qu'il faut juger. Lui
        # imposer une phrase, c'est réclamer le « Vrai ou faux ? » qu'on cherche
        # justement à supprimer (§ indigo_multipass, passe de mise en page).
        statement_min = 0 if rtype == "checkbox_grid" else 1
    if not _check_text(statement, statement_min, 1200):
        return None
    if not part_mode and (require_correction or correction) \
            and not _check_text(correction, 5, 1500):
        return None

    is_geometry = competency.domain_code in GEOMETRY_DOMAINS
    # seul manual_drawing autorise les verbes de construction (l'élève y
    # dessine réellement) ; tout autre format géométrique doit s'en passer —
    # sauf pour Indigo, qui garde la figure en image et n'attend que du texte
    # coché/écrit (allow_geometry_text).
    if (is_geometry and not allow_geometry_text and rtype != "manual_drawing"
            and _is_geometry_verb(statement)):
        return None

    kind = raw.get("kind") if raw.get("kind") in ("application", "probleme") else "application"

    # figure optionnelle : validée par rendu à blanc, sinon abandonnée
    figure_json = figures.validate_figure(raw.get("figure"))

    answer = raw.get("answer") or {}
    atype = answer.get("type")

    def _contract(expected, gpolicy, rtype, choices=None):
        # anti-doublon (le set est maintenu par l'appelant pour couvrir le lot
        # en cours) : calculé ICI, une fois `expected` connu, pas sur le seul
        # statement — cf. _dedup_key.
        key = _dedup_key(statement, expected, choices)
        if key in existing_norms:
            return None
        existing_norms.add(key)
        # Barème (§ barème) AJOUTÉ à gpolicy, jamais à la place de `max_score` :
        # ce dernier est l'échelle interne du moteur de correction (1 par
        # cellule de tableau, 1 par case de QCM…) et le validateur s'en sert
        # juste en dessous pour vérifier que la réponse de référence obtient
        # bien le maximum. Un barème hors normes ou absent est REMPLACÉ par le
        # repli déterministe, jamais motif de rejet : l'exercice est bon, seul
        # son étiquetage est douteux (cf. services.scoring).
        gpolicy = dict(gpolicy)
        gpolicy["bareme_points"] = scoring.item_bareme(
            {**gpolicy, "bareme_points": raw.get("bareme_points")}, rtype)
        return {"statement": statement, "correction": correction,
                "response_type": rtype, "expected": expected, "grading": gpolicy,
                "figure_json": figure_json, "kind": kind}

    # ---------------- exercice composite (types mixtes par sous-question) ----------------
    # Un composite = un CONTEXTE commun (statement) + une liste ORDONNÉE de parties,
    # chaque partie étant une FEUILLE autonome (QCM, grille, case courte, tableau,
    # raisonnement). Chaque partie est validée par CE MÊME validateur (part_mode) —
    # elle porte donc son propre response_type/expected/grading, ce qui permet à la
    # distribution de la déplier en un CopyItem normal (correction inchangée).
    if rtype == "composite":
        parts_in = answer.get("parts") if isinstance(answer, dict) else None
        if parts_in is None:
            parts_in = raw.get("parts")
        if not (isinstance(parts_in, list) and 2 <= len(parts_in) <= 8):
            return None
        validated_parts, total = [], 0.0
        for p in parts_in:
            if not isinstance(p, dict):
                return None
            # pas d'imbrication, pas de case inline ni de tracé comme sous-partie :
            # chaque partie a SA propre zone de réponse sous sa sous-question.
            if p.get("response_type") in ("composite", "multi_blank", "manual_drawing"):
                return None
            pv = _validate_exercise(p, competency, db, set(),
                                    allow_geometry_text=allow_geometry_text, part_mode=True,
                                    require_correction=require_correction)
            if pv is None:
                return None
            pstmt = pv["statement"].replace("{{blank}}", "").strip()
            # « a. » / « 1. » en tête de sous-question : RETIRÉ. C'est le rendu
            # qui numérote les parties (pdfgen._composite_layout préfixe chaque
            # partie par sa lettre) — une étiquette laissée ici s'imprimait en
            # double (« a. a. Donne la décomposition… »), de façon intermittente
            # selon que le modèle la mettait ou non. Un encadré guide de TÊTE
            # précède la question : l'étiquette se cherche après lui.
            lead_guides, pstmt = statement_mod.split_leading_guides(pstmt)
            pstmt = statement_mod.strip_subquestion_label(pstmt)
            if lead_guides:
                pstmt = f"{lead_guides}\n{pstmt}" if pstmt else lead_guides
            pexp = dict(pv["expected"] or {})
            pexp.pop("inline", None)
            validated_parts.append({"statement": pstmt, "response_type": pv["response_type"],
                                    "expected": pexp, "grading": pv["grading"],
                                    **({"figure": pv["figure_json"]} if pv.get("figure_json") else {})})
            total += float(pv["grading"].get("max_score", 1))
        if total <= 0:
            return None
        expected = {"type": "composite", "parts": validated_parts}
        gpolicy = {"max_score": total, "comparator": "composite", "parts": validated_parts}
        out = _contract(expected, gpolicy, rtype)
        if out is not None:
            # Un composite est DÉPLIÉ en un CopyItem par sous-question : ce que
            # l'élève peut gagner est la SOMME des barèmes de ses parties. Un
            # barème donné à part pour l'exercice entier ne serait jamais lu (il
            # l'était, et divergeait : « 4 » annoncé pour 3 parties valant 3).
            # Pas de plafond ici — BAREME_MAX borne le poids d'UN exercice, un
            # composite en porte plusieurs.
            total_bareme = sum(float((p["grading"] or {}).get("bareme_points") or 0)
                               for p in validated_parts)
            out["grading"]["bareme_points"] = round(
                total_bareme / scoring.BAREME_STEP) * scoring.BAREME_STEP
        return out

    # ---------------- QCM ----------------
    if rtype in ("qcm_single", "qcm_multiple"):
        choices = [str(c).strip() for c in (raw.get("choices") or [])]
        correct = answer.get("correct", [])
        # 2 choix minimum : couvre les questions Vrai/Faux, très fréquentes
        # dans les manuels, auparavant rejetées d'office (seuil historique 3).
        if not (2 <= len(choices) <= 8):
            return None
        if len({mathrender.strip_math(c).lower() for c in choices}) != len(choices):
            return None  # distracteurs dupliqués
        if not all(_check_text(c, 1, 120) for c in choices):
            return None
        if not (isinstance(correct, list) and correct
                and all(isinstance(i, int) and 0 <= i < len(choices) for i in correct)):
            return None
        correct = sorted(set(correct))
        if rtype == "qcm_single" and len(correct) != 1:
            return None
        if len(correct) >= len(choices):
            return None  # « tout est juste » n'évalue rien
        expected = {"type": "choice", "correct": correct}
        # max_score = une unité par CASE (comme une cellule de tableau) : chaque
        # case est une décision de l'élève, et chaque décision juste — cocher ce
        # qu'il fallait cocher COMME laisser vide ce qu'il fallait laisser vide —
        # rapporte sa part du barème (cf. grading.qcm_credit). `exclusive` marque
        # le choix UNIQUE : seule la bonne case rapporte, pour une part
        # inversement proportionnelle au nombre de cases cochées.
        gpolicy = {"max_score": len(choices), "comparator": "qcm", "negative": 0,
                   "choices": choices, "exclusive": rtype == "qcm_single"}
        return _contract(expected, gpolicy, rtype, choices=choices)

    # ---------------- grille cochée (Vrai/Faux, Oui/Non) — corrigée par CV ----------------
    if rtype == "checkbox_grid":
        if atype != "grid":
            return None
        cols = [str(c).strip() for c in (answer.get("cols") or [])]
        rows_in = answer.get("rows")
        # 2 à 4 colonnes (typiquement Vrai/Faux, Oui/Non), distinctes, courtes ;
        # 2 à 12 lignes = 2 à 12 sous-questions (une case cochée par ligne).
        if not (2 <= len(cols) <= 4):
            return None
        if len({c.lower() for c in cols}) != len(cols):
            return None
        if not all(_check_text(c, 1, 24) for c in cols):
            return None
        if not (isinstance(rows_in, list) and 2 <= len(rows_in) <= 12):
            return None
        rows = []
        for r in rows_in:
            if not isinstance(r, dict):
                return None
            label = str(r.get("label", "")).strip()
            if not _check_text(label, 1, 200):
                return None
            try:
                correct = int(r.get("correct"))
            except (TypeError, ValueError):
                return None
            if not 0 <= correct < len(cols):
                return None
            rows.append({"label": label, "correct": correct})
        expected = {"type": "grid", "cols": cols, "rows": rows}
        gpolicy = {"max_score": len(rows), "comparator": "grid", "cols": cols, "rows": rows}
        # la sélection de référence (chaque ligne = sa bonne colonne) doit obtenir
        # le maximum via le moteur de correction déterministe
        verdict = grading.grade(expected, gpolicy, "", 0.99,
                                selected_choices=[r["correct"] for r in rows])
        if verdict["score"] < gpolicy["max_score"]:
            return None
        return _contract(expected, gpolicy, rtype)

    # ---------------- tableau à remplir ----------------
    if rtype == "table_fill":
        if atype != "table":
            return None
        try:
            rows, cols = int(answer.get("rows")), int(answer.get("cols"))
        except (TypeError, ValueError):
            return None
        # jusqu'à 12 lignes : un exercice de manuel a couramment 10 sous-questions
        # (a. à j.) qui doivent rester UN seul exercice, une ligne par question.
        # cols=1 est autorisé : une phrase à trou par ligne (row_label = la
        # phrase, cellule = le trou), pour les séries de sous-questions a./b./c.
        if not (2 <= rows <= 12 and 1 <= cols <= 6):
            return None
        cells = answer.get("cells")
        if not (isinstance(cells, list) and len(cells) == rows
                and all(isinstance(r, list) and len(r) == cols for r in cells)):
            return None
        col_labels = answer.get("col_labels")
        row_labels = answer.get("row_labels")
        if col_labels is not None and (not isinstance(col_labels, list) or len(col_labels) != cols):
            return None
        if row_labels is not None and (not isinstance(row_labels, list) or len(row_labels) != rows):
            return None
        validated_cells = []
        for row in cells:
            vrow = []
            for cell in row:
                if not isinstance(cell, dict):
                    return None
                cval = _validate_cell(cell)
                if cval is None:
                    return None
                vrow.append(cval)
            validated_cells.append(vrow)
        # "given" : cellule déjà imprimée dans le manuel (calcul donné), pas à
        # noter — seules les cellules à compléter par l'élève comptent.
        fillable = [c for r in validated_cells for c in r if not c.get("given")]
        if not fillable:
            return None  # un tableau entièrement "given" n'a rien à faire remplir
        # LISTE de résultats (les diviseurs de 24, les solutions d'une équation) :
        # l'ordre des cases n'a aucun sens, la correction les APPARIE (cf.
        # grading.table_credits). Refusé dès qu'une cellule est « given » : une
        # valeur déjà imprimée fixe la place des autres, l'ordre redevient
        # signifiant. Le drapeau est retiré, jamais motif de rejet.
        unordered = bool(answer.get("unordered")) and len(fillable) == len(
            [c for r in validated_cells for c in r])
        expected = {"type": "table", "rows": rows, "cols": cols,
                    "cells": validated_cells, "unordered": unordered}
        gpolicy = {"max_score": len(fillable), "comparator": "table_cells",
                  "cells": validated_cells, "unordered": unordered,
                  "col_labels": [str(c) for c in col_labels] if col_labels else None,
                  "row_labels": [str(r) for r in row_labels] if row_labels else None}
        # grade(table_cells) attend un cell_texts À PLAT, une entrée par cellule
        # NON "given", dans l'ordre ligne par ligne — cf. grading._grade table_cells
        reference = [_cell_reference_text(c) for r in validated_cells for c in r
                     if not c.get("given")]
        verdict = grading.grade(expected, gpolicy, "", 0.99, cell_texts=reference)
        if verdict["score"] < gpolicy["max_score"]:
            return None
        return _contract(expected, gpolicy, rtype)

    # ---------------- plusieurs cases indépendantes hors tableau ----------------
    if rtype == "multi_blank":
        if atype != "blanks":
            return None
        values = answer.get("values")
        n_blanks = statement.count("{{blank}}")
        # au moins 2 cases (sinon c'est un short_text) ; une valeur par
        # occurrence de {{blank}}, dans l'ordre d'apparition dans le statement
        if not (isinstance(values, list) and 2 <= len(values) == n_blanks):
            return None
        validated_values = []
        for v in values:
            if not isinstance(v, dict):
                return None
            vval = _validate_cell(v)
            if vval is None:
                return None
            vval.pop("given", None)  # non pertinent : une case inline est toujours à remplir
            validated_values.append(vval)
        expected = {"type": "table", "rows": 1, "cols": len(validated_values),
                   "cells": [validated_values]}
        gpolicy = {"max_score": len(validated_values), "comparator": "table_cells",
                  "cells": [validated_values], "col_labels": None, "row_labels": None}
        reference = [_cell_reference_text(c) for c in validated_values]
        verdict = grading.grade(expected, gpolicy, "", 0.99, cell_texts=reference)
        if verdict["score"] < gpolicy["max_score"]:
            return None
        return _contract(expected, gpolicy, rtype)

    # ---------------- points à relier ----------------
    if rtype == "matching":
        if atype != "matching":
            return None
        left = [str(c).strip() for c in (answer.get("left") or [])]
        right = [str(c).strip() for c in (answer.get("right") or [])]
        pairs = answer.get("pairs")
        # 2 paires minimum (seuil historique 3, rejetait les petites séries
        # d'association à 2 éléments)
        if not (2 <= len(left) <= 6 and 2 <= len(right) <= 6):
            return None
        if not all(_check_text(c, 1, 80) for c in left + right):
            return None
        if not (isinstance(pairs, list) and pairs
                and all(isinstance(p, (list, tuple)) and len(p) == 2
                       and isinstance(p[0], int) and isinstance(p[1], int)
                       and 0 <= p[0] < len(left) and 0 <= p[1] < len(right)
                       for p in pairs)):
            return None
        pairs = [[int(p[0]), int(p[1])] for p in pairs]
        if len({p[0] for p in pairs}) != len(pairs) or len({p[1] for p in pairs}) != len(pairs):
            return None  # chaque item utilisé une seule fois
        expected = {"type": "matching", "left": left, "right": right, "pairs": pairs}
        gpolicy = {"max_score": len(pairs), "comparator": "matching",
                  "left": left, "right": right, "pairs": pairs}
        verdict = grading.grade(expected, gpolicy, "", 0.99, selected_pairs=pairs)
        if verdict["score"] < gpolicy["max_score"]:
            return None
        return _contract(expected, gpolicy, rtype)

    # ---------------- tracé / dessin (toujours correction manuelle) ----------------
    if rtype == "manual_drawing":
        expected = {"type": "manual"}
        gpolicy = {"max_score": 1, "comparator": "manual"}
        return _contract(expected, gpolicy, rtype)

    # ---------------- réponses construites ----------------
    if rtype == "short_text" and statement.count("{{blank}}") > 1:
        return None  # au plus un trou en ligne par énoncé
    if atype == "integer":
        try:
            expected = {"type": "integer", "value": int(answer["value"])}
        except (KeyError, TypeError, ValueError):
            return None
        gpolicy = {"max_score": 1, "comparator": "numeric", "tolerance": 0}
    elif atype in ("decimal", "number"):
        try:
            expected = {"type": "decimal",
                        "value": float(str(answer["value"]).replace(",", "."))}
        except (KeyError, TypeError, ValueError):
            return None
        gpolicy = {"max_score": 1, "comparator": "numeric", "tolerance": 0}
    elif atype == "rational":
        v = answer.get("value")
        if not (isinstance(v, (list, tuple)) and len(v) == 2):
            return None
        try:
            expected = {"type": "rational", "value": [int(v[0]), int(v[1])]}
        except (TypeError, ValueError):
            return None
        if expected["value"][1] == 0:
            return None
        gpolicy = {"max_score": 2, "comparator": "rational_equiv"}
    elif atype == "expression":
        val = str(answer.get("value", "")).strip()
        if not val or len(val) > 120:
            return None
        expected = {"type": "expression", "value": val,
                    "variable": answer.get("variable", "x")}
        gpolicy = {"max_score": 2, "comparator": "symbolic_equiv"}
    elif atype == "text":
        val = str(answer.get("value", "")).strip()
        if not val or len(val) > 80:
            return None
        expected = {"type": "text", "value": val}
        gpolicy = {"max_score": 1, "comparator": "text_equal"}
    elif atype == "rubric":
        steps = answer.get("steps", [])
        if not isinstance(steps, list) or not (2 <= len(steps) <= 6):
            return None
        validated_steps = []
        for step in steps:
            if not isinstance(step, dict):
                return None
            desc = str(step.get("description", "")).strip()
            expected_text = str(step.get("expected_text", "")).strip()
            try:
                points = max(1, min(3, int(step.get("points", 1))))
            except (TypeError, ValueError):
                return None
            if not desc or not expected_text:
                return None
            if not _check_text(expected_text, 1, 400):
                return None
            validated_steps.append({"description": desc,
                                    "expected_text": expected_text, "points": points})
        total = sum(s["points"] for s in validated_steps)
        try:
            lines = int(answer.get("lines", 0))
        except (TypeError, ValueError):
            lines = 0
        lines = max(3, min(12, lines or len(validated_steps) * 2))
        expected = {"type": "rubric", "steps": validated_steps}
        gpolicy = {"max_score": total, "comparator": "rubric", "steps": validated_steps,
                   "rubric": validated_steps, "lines": lines}
        return _contract(expected, gpolicy, "multiline_text")
    else:
        return None

    if rtype == "short_text" and "{{blank}}" in statement:
        expected["inline"] = True

    # la réponse de référence doit passer le moteur de correction déterministe
    verdict = grading.grade(expected, gpolicy, _reference_text(expected), 0.99)
    if verdict["score"] < gpolicy["max_score"]:
        return None

    return _contract(expected, gpolicy, rtype)


def _validate_cell(cell: dict) -> dict | None:
    """Valide une cellule de table_fill/multi_blank : {"type": "integer"|
    "decimal"|"rational"|"expression"|"text", "value": ..., "given": bool?}.
    "given"=true : valeur déjà imprimée dans le manuel (non éditable, non
    notée), toute autre cellule est à remplir."""
    ctype = cell.get("type")
    if ctype == "integer":
        try:
            v = {"type": "integer", "value": int(cell["value"])}
        except (KeyError, TypeError, ValueError):
            return None
    elif ctype in ("decimal", "number"):
        try:
            v = {"type": "decimal",
                 "value": float(str(cell["value"]).replace(",", "."))}
        except (KeyError, TypeError, ValueError):
            return None
    elif ctype == "rational":
        val = cell.get("value")
        if not (isinstance(val, (list, tuple)) and len(val) == 2):
            return None
        try:
            num, den = int(val[0]), int(val[1])
        except (TypeError, ValueError):
            return None
        if den == 0:
            return None
        v = {"type": "rational", "value": [num, den]}
    elif ctype == "expression":
        val = str(cell.get("value", "")).strip()
        if not val or len(val) > 120:
            return None
        v = {"type": "expression", "value": val}
    elif ctype == "text":
        val = str(cell.get("value", "")).strip()
        if not val or len(val) > 40:
            return None
        v = {"type": "text", "value": val}
    else:
        return None
    if cell.get("input") == "single_choice":
        choices = cell.get("choices")
        if ctype != "text" or not isinstance(choices, list) or not 2 <= len(choices) <= 4 or any(not isinstance(x, str) or not x.strip() or len(x) > 20 for x in choices) or len(set(choices)) != len(choices) or cell.get("value") not in choices:
            return None
        v.update(input="single_choice", choices=choices)
    elif cell.get("input") not in (None, "text"):
        return None
    if "answer_form" in cell:
        from .forge_contract import ANSWER_FORMS
        if cell["answer_form"] not in ANSWER_FORMS:
            return None
        v["answer_form"] = cell["answer_form"]
    if "precision" in cell:
        if cell["precision"] != "exact_value":
            return None
        v["precision"] = cell["precision"]
    if cell.get("given"):
        v["given"] = True
    return v


def _cell_reference_text(cell: dict) -> str:
    if cell["type"] == "rational":
        return f"{cell['value'][0]}/{cell['value'][1]}"
    return str(cell["value"])


def _reference_text(expected: dict) -> str:
    t = expected["type"]
    if t == "rational":
        return f"{expected['value'][0]}/{expected['value'][1]}"
    if t in ("expression", "text"):
        return str(expected["value"])
    return str(expected["value"])


# ================================================================ banque

# Source des sujets de l'assistant « Créer un sujet » : la banque telle qu'elle
# est, toutes provenances confondues (cf. ensure_bank).
BANK_SOURCE = "bank"


# Cartes de remplissage (petites : un calcul, un QCM court) de l'ancienne création
# Gemini, retirée le 04/12 : celles qui restent en banque sont exclues de la sélection
# normale et ne servent qu'à combler un bas de page (cf. filler_bank_rows).
FILLER_KIND = "filler"


def ensure_bank(db: Session, competency: Competency, level: int,
                source: str = BANK_SOURCE) -> list[GeneratedExercise]:
    """Exercices actifs en banque pour (compétence, niveau), sans jamais rien générer.

    - `source="bank"` (assistant « Créer un sujet ») : TOUT ce qui est en banque,
      quelle que soit sa provenance, hors cartes de remplissage ;
    - `source="indigo"` : le pool publié (cf. services.indigo).

    Les sources « sesamaths » et « gemini » (extraction et création dans l'app) ont
    été retirées le 04/12 ; un ancien sujet qui les nomme encore retombe, comme
    « auto », sur la banque entière (cf. bank_rows_near_level)."""
    if source == "indigo":
        from . import indigo
        return indigo.published_rows(db, competency, level)
    if source == BANK_SOURCE:
        return (db.query(GeneratedExercise)
                .filter(GeneratedExercise.competency_id == competency.id,
                        GeneratedExercise.difficulty_level == level,
                        GeneratedExercise.status == "active",
                        GeneratedExercise.kind != FILLER_KIND).all())
    raise NotImplementedError(f"Source d'exercices {source!r} retirée : seules "
                              "« bank » et « indigo » sont actives.")


def _source_pool(source: str) -> tuple[str, ...] | None:
    """Valeurs de GeneratedExercise.source appartenant à `source` — None si la
    source n'a pas de pool dédié (ne jamais filtrer au hasard)."""
    if source == "indigo":
        from .indigo import PUBLISHED_SOURCES
        return PUBLISHED_SOURCES
    return None


def bank_rows_near_level(db: Session, competency: Competency, level: int,
                         source: str = BANK_SOURCE,
                         exclude_kinds: tuple[str, ...] = ()
                         ) -> tuple[list[GeneratedExercise], int]:
    """Toute la banque du niveau le plus proche disponible (pour une sélection en
    aval équilibrée par type de réponse, cf. services.distribution). `source` : voir
    ensure_bank ; une source retirée lit la banque entière.

    `exclude_kinds` (ex. « probleme ») est appliqué AVANT de juger un niveau
    vide : un niveau qui ne contient que des problèmes doit laisser la main au
    niveau voisin, pas renvoyer une banque vide après filtrage."""
    pool = _source_pool(source)
    for candidate in sorted(DIFFICULTY_LEVELS, key=lambda l: abs(l - level)):
        try:
            rows = ensure_bank(db, competency, candidate, source=source)
        except Exception:
            # source retirée (NotImplementedError) ou pool illisible : la banque
            # elle-même, filtrée sur le pool de la source s'il existe
            q = db.query(GeneratedExercise).filter_by(
                competency_id=competency.id, difficulty_level=candidate, status="active")
            if pool is not None:
                q = q.filter(GeneratedExercise.source.in_(pool))
            rows = q.all()
        if exclude_kinds:
            rows = [r for r in rows if r.kind not in exclude_kinds]
        if rows:
            return rows, candidate
    raise ValueError(f"Aucun exercice disponible pour {competency.code}")


def filler_bank_rows(db: Session, competency: Competency, level: int,
                     source: str = BANK_SOURCE) -> list[GeneratedExercise]:
    """Cartes de remplissage déjà en banque (créées par l'ancienne pipeline Gemini), au
    niveau le plus proche, pour combler les bas de page (cf. services.generation). Ne
    génère rien ; [] pour une source à pool fini (Indigo, Sésamath)."""
    if source in ("sesamaths", "indigo"):
        return []
    for candidate in sorted(DIFFICULTY_LEVELS, key=lambda l: abs(l - level)):
        rows = (db.query(GeneratedExercise)
                .filter(GeneratedExercise.competency_id == competency.id,
                        GeneratedExercise.difficulty_level == candidate,
                        GeneratedExercise.status == "active",
                        GeneratedExercise.source == "gemini",
                        GeneratedExercise.kind == FILLER_KIND).all())
        if rows:
            return rows
    return []


def ensure_catalog_ref(db: Session, competency: Competency) -> ExerciseCatalog:
    """Get-or-create l'entrée catalogue « exercice IA » d'une compétence —
    seul lien encore nécessaire vers exercise_catalog/copy_items, les
    exercices concrets restant en banque generated_exercises (compétence ×
    niveau)."""
    ref = f"deepseek:{competency.id}"
    row = db.query(ExerciseCatalog).filter_by(provider="deepseek", provider_ref=ref).first()
    if row:
        return row
    from ..models import CompetencyFramework
    fw = db.get(CompetencyFramework, competency.framework_id)
    row = ExerciseCatalog(
        provider="deepseek", provider_ref=ref,
        title=f"[IA] {competency.label}", grade_level=fw.grade_level if fw else "5e",
        difficulty=5, response_type="short_text", automation_tier="auto")
    db.add(row)
    db.flush()
    db.add(ExerciseCompetency(exercise_id=row.id, competency_id=competency.id,
                              weight=1.0, evidence_strength=1.0))
    return row

