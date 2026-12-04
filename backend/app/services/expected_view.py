"""Réponse attendue d'une zone, au cadrage exact du crop scanné de l'élève.

La correction manuelle montre à gauche la découpe du scan (la zone entière, ou une
seule case d'un tableau) ; à droite, ce module rend la MÊME découpe de la page
réellement imprimée pour cette copie (`generated/subject_batch.pdf`), avec les
réponses attendues écrites à la main en rouge par-dessus (le rendu « réponses » de
l'aperçu de carte, services.card_preview). L'énoncé reste en typo, l'attendu en
écriture manuscrite : un tableau entier montre chaque valeur dans sa case.

Une page absente du PDF (copie régénérée à part) retombe sur une page blanche :
l'attendu reste placé au même endroit."""
from __future__ import annotations

import io

import fitz
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas

from ..models import CopyItem, ResponseZone
from . import card_preview, skeleton
from .pdfgen import PAGE_H, PAGE_W
from .worker_cv import DPI

# marge du crop d'UNE case (pipeline : crop `-c{k}.png` de la relecture manuelle)
CELL_PADDING_PT = 2.5
PEN = HexColor("#C62828")


def cell_rect(zone: ResponseZone, item: CopyItem, cell: int) -> dict | None:
    """Rectangle de la k-ième case non « given » (ordre ligne par ligne), comme
    l'indexe la découpe par case du pipeline."""
    expected = (item.expected_json or {}).get("cells") or []
    k = 0
    for ri, row in enumerate((zone.meta_json or {}).get("cells") or []):
        for ci, rect in enumerate(row):
            if ri < len(expected) and ci < len(expected[ri]) and expected[ri][ci].get("given"):
                continue
            if k == cell:
                return rect or None
            k += 1
    return None


def render(item: CopyItem, zone: ResponseZone, assessment_id: str,
           cell_rect_pt: dict | None = None) -> bytes:
    """PNG : la page imprimée + l'attendu manuscrit, découpée comme le scan de
    l'élève (zone + `padding_pt`, ou une case + CELL_PADDING_PT)."""
    geo = {"x_pt": zone.x_pt, "y_pt": zone.y_pt, "w_pt": zone.w_pt, "h_pt": zone.h_pt}
    expected = item.expected_json or {}
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    with card_preview._LOCK:     # polices et mesures d'écriture partagées avec l'aperçu
        card_preview._answers(c, zone.meta_json or {}, expected, item.response_type, geo,
                              item.grading_json or {}, bool(expected.get("inline")), pen=PEN)
        c.save()
    if cell_rect_pt:
        rect, pad = cell_rect_pt, CELL_PADDING_PT
    else:
        rect, pad = geo, float(zone.padding_pt or 0.0)
    clip = fitz.Rect(rect["x_pt"] - pad, PAGE_H - (rect["y_pt"] + rect["h_pt"] + pad),
                     rect["x_pt"] + rect["w_pt"] + pad, PAGE_H - (rect["y_pt"] - pad))
    page_no = skeleton._page_index(assessment_id).get(zone.page_id)
    with fitz.open() as out, fitz.open(stream=buf.getvalue(), filetype="pdf") as answers:
        page = out.new_page(width=PAGE_W, height=PAGE_H)
        full = fitz.Rect(0, 0, PAGE_W, PAGE_H)
        if page_no is not None:
            try:
                with fitz.open(skeleton._generated(assessment_id) / "subject_batch.pdf") as printed:
                    if page_no < printed.page_count:
                        page.show_pdf_page(full, printed, page_no)
            except (OSError, RuntimeError, ValueError):
                pass                 # sujet introuvable : l'attendu seul, bien placé
        page.show_pdf_page(full, answers, 0)
        return page.get_pixmap(dpi=DPI, clip=clip & full).tobytes("png")
