"""Compte rendu de l'évaluation, pour le professeur (option de la fenêtre Appréciations).

Remplace l'ancien bilan de classe manuscrit d'une page : c'est un document imprimé,
en typographie normale, sans limite de taille, qui insère les CARTES des exercices
les plus problématiques (rendues par le moteur d'aperçu, comme le diaporama) pour la
correction en classe.

- `facts` (sans LLM, aucun nom d'élève) : la fiche de la classe (services.appreciation
  .class_facts), la répartition des notes, et les exercices à corriger en classe :
  familles d'exercices les moins réussies, avec leurs réponses fausses fréquentes, les
  micro-corrections imprimées le plus souvent et l'aide-mémoire de leurs erreurs ;
- `SYSTEM` : la consigne du rédacteur (un appel) ; un paragraphe « ## Titre » ouvre une
  section, « [[carte e1]] » insère la carte de l'exercice e1 ;
- `check`, puis `render` : le PDF (titre, sections, cartes, formules).
"""
from __future__ import annotations

import io
import logging
import re
from collections import Counter
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

from . import appreciation

logger = logging.getLogger(__name__)

MAX_EXERCISES = 3
FAILING = 0.6                 # réussite moyenne sous laquelle un exercice est à corriger
CARD_RE = re.compile(r"^\s*\[\[\s*carte\s+(e\d+)\s*\]\]\s*$")
HEADING = "## "

SYSTEM = (
    "Tu rédiges pour le professeur le compte rendu d'une évaluation de mathématiques "
    "corrigée, à partir de la fiche de la classe (aucun nom d'élève). Réponds en JSON strict "
    "{\"paragraphes\":[str]}.\n"
    "Forme : français correct, typographie normale, chiffres permis. Un paragraphe qui "
    "commence par « ## » est un titre de section. Un paragraphe qui vaut exactement "
    "« [[carte e1]] » insère la carte de l'exercice e1 (seulement les identifiants de "
    "exercices_a_corriger, chacun une fois). Une formule indispensable forme un paragraphe "
    "seul entre $$ et $$ ; pas de LaTeX dans le texte. Pas de liste à puces : des "
    "paragraphes courts. Pas de limite de longueur, mais rien d'inutile. Les identifiants "
    "(e1, e2…) ne servent qu'aux marqueurs de carte : ne les écris jamais dans le texte, "
    "désigne un exercice par son sujet (« la toiture »).\n"
    "Plan :\n"
    "## Vue d'ensemble : les notes et leur répartition, ce que la classe maîtrise.\n"
    "## Exercices à corriger en classe : pour chaque exercice de exercices_a_corriger, son "
    "titre, sa carte, ce qui a bloqué (réponses fausses fréquentes, corrections imprimées "
    "le plus souvent), une démarche de correction au tableau en étapes courtes, et une "
    "question à poser à la classe pour faire émerger l'erreur.\n"
    "## Erreurs fréquentes : chacune avec le nombre d'élèves, la règle et l'astuce de aides "
    "à redire ou à afficher.\n"
    "## Pour la suite : groupes de besoin (par effectifs, d'après la répartition), ce qu'il "
    "faut reprendre et quand.\n"
    "Seulement les faits de la fiche, sans jamais la nommer. Ton factuel, concret, utile."
)


def _note_line(notes: list[float]) -> dict:
    if not notes:
        return {}
    fmt = lambda x: f"{x:.1f}".replace(".", ",").replace(",0", "")
    return {"moyenne": f"{fmt(sum(notes) / len(notes))} sur 20",
            "plus_basse": f"{fmt(min(notes))} sur 20", "plus_haute": f"{fmt(max(notes))} sur 20",
            "repartition": (f"moins de 8 : {sum(n < 8 for n in notes)} élèves ; de 8 à 14 : "
                            f"{sum(8 <= n < 14 for n in notes)} ; 14 et plus : {sum(n >= 14 for n in notes)}")}


def _family(item) -> str:
    g = item.grading_json or {}
    return str(g.get("family_id") or item.generated_exercise_id or item.catalog_id or item.id)


def _problem_exercises(db: Session, copies, subject: str) -> tuple[list[dict], dict]:
    """Les familles d'exercices les moins réussies : (faits, {e1: generated_exercise_id})."""
    from ..models import GradingDecision, StudentResponse
    from . import microcorrection, need_groups
    from .pipeline import effective_reading
    groups: dict[str, list] = {}
    for copy in copies:
        for item, res in appreciation._copy_rows(db, copy):
            groups.setdefault(_family(item), []).append((item, res))
    ranked = sorted(((sum(r.success_ratio for _i, r in rows) / len(rows), key, rows)
                     for key, rows in groups.items() if rows), key=lambda x: x[0])
    out, cards = [], {}
    for mean, _key, rows in ranked:
        if mean >= FAILING or len(out) >= MAX_EXERCISES:
            break
        ident = f"e{len(out) + 1}"
        item0 = next((i for i, _r in rows if i.generated_exercise_id), rows[0][0])
        wrong, printed, codes = Counter(), Counter(), Counter()
        failed = 0
        for item, res in rows:
            if res.success_ratio >= 1:
                continue
            failed += 1
            answer = str(res.answer_text or "").strip()
            if answer and item.response_type not in appreciation.QCM_TYPES + ("checkbox_grid",):
                wrong[appreciation._cut_cells(answer, appreciation.ANSWER_CHARS)] += 1
            resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
            decision = (db.query(GradingDecision).filter_by(response_id=resp.id)
                        .order_by(GradingDecision.created_at.desc()).first()) if resp else None
            if decision is None:
                continue
            reading = effective_reading(db, resp.zone_id) if resp.zone_id else None
            try:
                sel = microcorrection.select(item, decision, resp, reading)
            except Exception:
                sel = None
            if sel and sel.text:
                printed[sel.text] += 1
            for code, _o in (sel.errors if sel else []):
                if code and not code.startswith("comptage."):
                    codes[code] += 1
        entry = {"id": ident, "enonce": appreciation._plain(item0.statement, 300),
                 "reussite": f"{round(100 * mean)} % de réussite moyenne, {failed} élèves sur "
                             f"{len(rows)} en échec",
                 "attendu": appreciation._cut_cells(
                     " | ".join(appreciation._expected_cells(item0.expected_json or {})), 60)}
        if wrong:
            entry["reponses_fausses_frequentes"] = [f"{a} ({n} élèves)" for a, n in wrong.most_common(3)]
        if printed:
            entry["corrections_imprimees"] = [f"{t} ({n} élèves)" for t, n in printed.most_common(3)]
        if codes:
            entry["erreurs"] = [need_groups.error_label(c, subject) for c, _n in codes.most_common(2)]
        out.append(entry)
        if item0.generated_exercise_id:
            cards[ident] = item0.generated_exercise_id
    return out, cards


def facts(db: Session, assessment, copies) -> tuple[dict, dict]:
    """(fiche de la classe pour le compte rendu, cartes {e1: generated_exercise_id})."""
    from ..models import CopyResult
    subject = getattr(assessment, "subject_id", None) or "math"
    base = appreciation.class_facts(db, assessment, copies)
    notes = [n for c in copies
             if (n := appreciation._note20(db.query(CopyResult).filter_by(copy_id=c.id).first()))
             is not None]
    exercises, cards = _problem_exercises(db, copies, subject)
    return {"devoir": assessment.title, "notes": _note_line(notes), **base,
            "exercices_a_corriger": exercises}, cards


def check(raw, *, cartes: dict) -> tuple[list[str] | None, str]:
    """(paragraphes, "") ou (None, motif). Aucune limite de taille."""
    from .mathrender import sanitize_latex
    if not isinstance(raw, list) or not raw:
        return None, "aucun paragraphe"
    out, seen = [], set()
    for para in raw:
        if not isinstance(para, str) or not para.strip():
            continue
        para = para.strip()
        m = CARD_RE.match(para)
        if m:
            if m.group(1) in seen:
                continue
            if m.group(1) not in cartes:
                continue            # carte inconnue : simplement omise
            seen.add(m.group(1))
            out.append(f"[[carte {m.group(1)}]]")
            continue
        if appreciation.is_formula(para):
            if sanitize_latex(appreciation.formula_latex(para)) is None:
                return None, "formule illisible"
            out.append(para)
            continue
        text = " ".join(para.split())
        if "$" in text:
            return None, "LaTeX dans le texte"
        out.append(appreciation.typo_fr(text))
    return (out, "") if out else (None, "aucun paragraphe")


# ------------------------------------------------------------------ rendu

PAGE_W, PAGE_H = A4
MARGIN = 20 * mm
BODY = ("Helvetica", 10.5)
HEAD = ("Helvetica-Bold", 13)
INK = HexColor("#1a1a1a")
LEAD = 1.4


def _card_image(db: Session, exercise_id: str):
    from ..models import GeneratedExercise
    from . import card_preview, card_warm
    row = db.get(GeneratedExercise, exercise_id)
    if row is None:
        return None
    try:
        ex = card_preview.resolve_card(card_warm.card_for_catalog(row), db)
        return ImageReader(io.BytesIO(card_preview.render(ex, True, False)))
    except Exception as e:      # une carte en échec n'empêche pas le compte rendu
        logger.warning("compte rendu : carte %s non rendue : %s", exercise_id, e)
        return None


def render(path: Path | str, db: Session, *, title: str, paragraphs: list[str],
           cartes: dict) -> int:
    """Le PDF du compte rendu. Retourne son nombre de pages."""
    from .handwritten import _math, _wrap
    c = canvas.Canvas(str(path), pagesize=A4)
    width = PAGE_W - 2 * MARGIN
    y = PAGE_H - MARGIN
    pages = 1

    def need(h):
        nonlocal y, pages
        if y - h < MARGIN:
            c.showPage()
            pages += 1
            y = PAGE_H - MARGIN

    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(MARGIN, y - 15, f"Compte rendu · {title}")
    y -= 15 + 10
    for para in paragraphs:
        card = CARD_RE.match(para)
        if card:
            img = _card_image(db, cartes.get(card.group(1), ""))
            if img is None:
                continue
            w_px, h_px = img.getSize()
            w = min(width, 125 * mm)
            h = w * h_px / w_px
            if h > PAGE_H - 2 * MARGIN:
                h = PAGE_H - 2 * MARGIN
                w = h * w_px / h_px
            need(h + 8)
            c.drawImage(img, MARGIN + (width - w) / 2, y - h, width=w, height=h, mask="auto")
            c.setStrokeColor(HexColor("#bbbbbb"))
            c.rect(MARGIN + (width - w) / 2, y - h, w, h, stroke=1, fill=0)
            y -= h + 10
            continue
        if appreciation.is_formula(para):
            img = _math(appreciation.formula_latex(para))
            if img:
                reader, w, h = img
                need(h + 10)
                c.drawImage(reader, MARGIN + (width - w) / 2, y - h - 4, width=w, height=h, mask="auto")
                y -= h + 12
            continue
        heading = para.startswith(HEADING)
        font, size = HEAD if heading else BODY
        text = para[len(HEADING):] if heading else para
        lines = _wrap(text, font, size, width)
        line_h = size * LEAD
        if heading:
            need(line_h * (len(lines) + 3))       # un titre ne reste pas seul en bas de page
            y -= 6
        c.setFillColor(INK)
        c.setFont(font, size)
        for line in lines:
            need(line_h)
            y -= line_h
            c.drawString(MARGIN, y, line)
        y -= line_h * (0.4 if heading else 0.6)
    c.save()
    return pages


