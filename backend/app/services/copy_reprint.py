"""Réimpression d'UNE copie corrigée (feuille abîmée par l'imprimante).

Deux façons de refaire la feuille d'un élève :
- `overlay` : seules les marques de correction, à reposer sur la feuille d'origine
  (ou sur une copie vierge du sujet imprimée à part) ;
- `scan` : la copie de l'élève elle-même, scan recalé + blanchi, avec les marques
  par-dessus — une feuille complète, lisible, sur papier blanc.

Pour `scan`, le fond n'est PAS la page recalée gardée pour la lecture (`derived/
page-*.png`) : celle-ci a perdu son saumon, qui sert à l'OCR mais ne ressemble plus à
la copie. On recale donc à nouveau la page d'origine du lot, avec les mêmes
traitements (recalage sur les fiduciels, blanchiment du fond) SAUF le retrait du
saumon. Le PDF produit a le même nombre de pages que l'overlay, une page par face :
`overlay_queue.overlay_document` le découpe donc comme l'overlay (recto-verso,
appréciation au verso, avis d'appréciation).
"""
from pathlib import Path

import cv2
import fitz  # PyMuPDF
from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy.orm import Session

from ..models import Copy, DocumentPage, FileObject, ScanBatch, ScannedPage
from . import overlay_queue, worker_cv
from .pdfgen import PAGE_H, PAGE_W

SCAN_JPEG_QUALITY = 92


def wave_of_copy(db: Session, batch: ScanBatch, assessment_id: str, copy_id: str) -> int:
    """Vague scannée où la copie a été corrigée en dernier (0 = premier dépôt)."""
    copy = db.get(Copy, copy_id)
    if not copy or copy.assessment_id != assessment_id:
        raise HTTPException(404, "Copie inconnue pour ce sujet")
    waves = [wave for (wave,) in
             db.query(ScannedPage.wave)
             .join(DocumentPage, ScannedPage.page_id == DocumentPage.id)
             .filter(ScannedPage.batch_id == batch.id, ScannedPage.dismissed.is_(False),
                     ScannedPage.status == "registered", DocumentPage.copy_id == copy_id).all()]
    if not waves:
        raise HTTPException(404, "Cette copie n'a pas été scannée : rien à réimprimer")
    return max(w or 0 for w in waves)


def _jpeg(img) -> bytes | None:
    ok, encoded = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, SCAN_JPEG_QUALITY])
    return encoded.tobytes() if ok else None


def _scan_face(source: str, row: ScannedPage, derived_dir: Path) -> bytes | None:
    """JPEG de la page scannée, recalée et blanchie, saumon conservé. Repli sur la
    page recalée de la lecture (sans saumon) si le recalage ne se refait pas."""
    raw = worker_cv.raster_page(source, row.source_index)
    if raw is not None:
        res = worker_cv.analyze_page(raw, forced_page_id=row.page_id, keep_salmon=True)
        if res.warped is not None:
            return _jpeg(res.warped)
    fallback = cv2.imread(str(derived_dir / f"page-{row.page_id}.png"), cv2.IMREAD_COLOR)
    return _jpeg(fallback) if fallback is not None else None


def scan_with_overlay(db: Session, batch: ScanBatch, overlay_path: Path, wave: int,
                      sheets: list[overlay_queue.Sheet], derived_dir: Path) -> bytes:
    """PDF de même pagination que l'overlay, où chaque face des `sheets` est le scan
    de l'élève sous ses marques ; les autres pages restent blanches."""
    page_count = len(PdfReader(str(overlay_path)).pages)
    rows = (db.query(ScannedPage)
            .filter(ScannedPage.batch_id == batch.id, ScannedPage.dismissed.is_(False),
                    ScannedPage.wave == wave)
            .order_by(ScannedPage.source_index).all())
    if len(rows) != page_count:
        raise HTTPException(409, "Le nombre de pages de l'overlay ne correspond plus aux scans : "
                                 "relancez sa génération depuis Corrections.")
    src = db.get(FileObject, batch.source_file_id) if batch.source_file_id else None
    if not src or not Path(src.storage_path).exists():
        raise HTTPException(404, "Scan d'origine introuvable : la copie ne peut pas être refaite")
    wanted = {face for sheet in sheets for face in (sheet.recto, sheet.verso) if face is not None}
    with fitz.open(str(overlay_path)) as overlay, fitz.open() as out:
        for index in range(page_count):
            page = out.new_page(width=PAGE_W, height=PAGE_H)
            if index not in wanted:
                continue
            row = rows[index]
            if row.status == "registered" and row.page_id:
                jpeg = _scan_face(src.storage_path, row, derived_dir)
                if jpeg is None:
                    raise HTTPException(409, "Le scan de cette copie est illisible : "
                                             "impossible de la refaire")
                page.insert_image(page.rect, stream=jpeg, keep_proportion=False)
            page.show_pdf_page(page.rect, overlay, index)
        return out.tobytes(garbage=3, deflate=True)
