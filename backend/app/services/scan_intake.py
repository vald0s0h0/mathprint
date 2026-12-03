"""Point d'entrée unique des scans dans la pipeline de correction.

RÈGLE CARDINALE : **un sujet = une correction = un seul ScanBatch**. Tout dépôt
(bac à sable OU dépôt ciblé) converge ici, et les pages scannées s'ACCUMULENT
dans l'unique batch du sujet, jamais un second. Sans ça, déposer plusieurs
images/fichiers d'un même sujet créait autant de « corrections » que de fichiers
(cf. incident bac à sable) — or une correction est toujours issue d'un sujet créé
par le professeur, en une seule ligne.

Chaque page est identifiée individuellement (QR + fiduciels, RM-001 : jamais
devinée). Un redépôt déjà enregistré est rejeté ; en revanche, un doublon ou une
page illisible présent dans la pile courante garde impérativement sa position.
Les pages retenues sont fusionnées dans le PDF accumulé du batch (une image par
page), que le pipeline existant (`process_batch`) reprend sans modification —
idempotent, il ne re-corrige pas une copie déjà notée et note les nouvelles."""
import hashlib
import io
from collections.abc import Iterable
from dataclasses import dataclass

import cv2
import numpy as np
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Copy, DocumentPage, FileObject, ScanBatch, ScannedPage
from . import late_copies, worker_cv
from .security import verify_page_payload


@dataclass
class KeptPage:
    """Page d'un dépôt, à sa place dans l'enchaînement scanné. `kind` : voir
    late_copies.redeposit_kind (None pour une page encore jamais vue)."""
    png: bytes
    page_id: str | None = None
    kind: str | None = None


def as_png(img: "np.ndarray | bytes") -> bytes:
    """Page en PNG (sans perte). Les dépôts gardent leurs pages sous cette forme
    COMPRESSÉE (~1,3 Mo contre ~11 Mo brut à 200 dpi) : une classe entière en
    tableaux bruts (scan + page recalée) saturait la mémoire du NAS au dépôt."""
    if isinstance(img, (bytes, bytearray)):
        return bytes(img)
    ok, png = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("Échec encodage PNG")
    return png.tobytes()


def encode_pages_to_pdf(images: "list[np.ndarray | bytes]") -> bytes:
    """Réencode des pages déjà rastérisées (tableaux BGR ou PNG) en un PDF A4,
    une image par page — format commun réinjecté dans le pipeline de correction
    quelle que soit la provenance (PDF, photo isolée, bac à sable mélangé)."""
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    pw, ph = A4
    for img in images:
        c.drawImage(ImageReader(io.BytesIO(as_png(img))), 0, 0, width=pw, height=ph)
        c.showPage()
    c.save()
    return buf.getvalue()


def page_already_registered(db: Session, page_id: str) -> bool:
    """Page déjà enregistrée par un dépôt précédent (dédup inter-dépôts)."""
    return db.query(ScannedPage).filter(
        ScannedPage.page_id == page_id,
        ScannedPage.status.in_(("registered", "graded", "finalized")),
    ).first() is not None


def page_assessment(db: Session, page_id: str) -> str | None:
    page = db.get(DocumentPage, page_id)
    copy = db.get(Copy, page.copy_id) if page else None
    return copy.assessment_id if copy else None


def detect_assessment(db: Session, images: "Iterable[np.ndarray]") -> str | None:
    """Identifie le sujet depuis le QR signé de la première page reconnue : le
    code de page (DataMatrix, ou QR sur les anciennes copies) suffit, aucun choix manuel d'évaluation n'est nécessaire au dépôt (§5.3)."""
    for img in images:
        for text, _quad in worker_cv._detect_page_codes(img):
            page_id = verify_page_payload(text)
            if not page_id:
                continue
            aid = page_assessment(db, page_id)
            if aid:
                return aid
    return None


def classify_page(db: Session, img: np.ndarray
                  ) -> tuple[str | None, str | None, np.ndarray | None]:
    """(page_id, assessment_id, image RECALÉE) si la page est reconnue
    (registered), sinon (None, None, None). Recalage complet (QR + fiduciels +
    homographie) — une page non identifiée n'est jamais devinée (RM-001).

    On renvoie l'image DÉJÀ RECALÉE sur le gabarit A4 canonique (`res.warped`)
    pour qu'elle soit stockée telle quelle : le pipeline la reprend alors sans
    avoir à ré-identifier une photo brute (perspective, cadrage, résolution du
    téléphone) une deuxième fois. C'était la cause du « rien à corriger / overlays
    vides » : la page passait l'identification au dépôt, mais l'image brute
    ré-encodée en A4 (déformée, ré-échantillonnée) échouait au 2e passage du
    worker, et tout le sujet finissait vide en silence."""
    res = worker_cv.analyze_page(img)
    if res.status != "registered" or not res.page_id:
        return None, None, None
    return res.page_id, page_assessment(db, res.page_id), res.warped


def get_or_create_batch(db: Session, assessment_id: str,
                        uploaded_by: str | None) -> ScanBatch:
    """L'unique ScanBatch du sujet : le plus ancien s'il existe (données de dev
    ayant déjà plusieurs batches), sinon un nouveau. JAMAIS un second batch pour
    un sujet — une correction est issue d'un sujet, en une seule ligne."""
    batch = (db.query(ScanBatch).filter_by(assessment_id=assessment_id)
             .order_by(ScanBatch.created_at.asc()).first())
    if batch is None:
        batch = ScanBatch(assessment_id=assessment_id, uploaded_by=uploaded_by)
        db.add(batch)
        db.flush()
    return batch


def append_pages(db: Session, batch: ScanBatch, assessment_id: str,
                 images: "list[np.ndarray | bytes]") -> None:
    """Fusionne de nouvelles pages dans le PDF accumulé du batch (append), met à
    jour le FileObject source. Les pages existantes ne sont pas rerastérisées :
    fusion PDF (pypdf) des pages déjà là + nouvelles."""
    if not images:
        return
    from pypdf import PdfReader, PdfWriter

    d = settings.data_dir / "assessments" / assessment_id / "scans" / "original"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{batch.id}.pdf"

    if batch.source_file_id and not path.exists() and (
            db.query(ScannedPage).filter_by(batch_id=batch.id).first()):
        # Le PDF accumulé a disparu alors que le lot a déjà des pages : repartir
        # d'un PDF neuf décalerait toutes les positions enregistrées (03/12 :
        # 26 pages remplacées par 2). On refuse plutôt que de corrompre le lot.
        raise RuntimeError("Le scan d'origine de cette correction est introuvable : "
                           "effacez la correction puis redéposez toutes ses copies.")
    new_pdf = encode_pages_to_pdf(images)
    if batch.source_file_id and path.exists():
        writer = PdfWriter()
        for p in PdfReader(str(path)).pages:
            writer.add_page(p)
        for p in PdfReader(io.BytesIO(new_pdf)).pages:
            writer.add_page(p)
        out = io.BytesIO()
        writer.write(out)
        combined = out.getvalue()
    else:
        combined = new_pdf
    path.write_bytes(combined)

    fo = db.get(FileObject, batch.source_file_id) if batch.source_file_id else None
    if fo is None:
        fo = FileObject(owner_type="scan_batch", owner_id=batch.id, storage_path=str(path))
        db.add(fo)
        db.flush()
        batch.source_file_id = fo.id
    fo.storage_path = str(path)
    fo.sha256 = hashlib.sha256(combined).hexdigest()
    fo.mime = "application/pdf"
    fo.size = len(combined)


def _write_source_preview(assessment_id: str, index: int, png: bytes) -> None:
    derived = settings.data_dir / "assessments" / assessment_id / "scans" / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    (derived / f"source-{index}.png").write_bytes(png)


def add_pages(db: Session, batch: ScanBatch, assessment_id: str,
              pages: "list[KeptPage]") -> int:
    """Ajoute un enchaînement scanné au lot et retourne sa vague.

    Avant la validation, les dépôts forment une seule pile (vague courante). Après,
    chaque dépôt est un nouveau job. S'il n'apporte rien de neuf, il est ignoré ;
    sinon ses feuilles déjà corrigées GARDENT leur place dans la pile, car l'ordre
    scanné reste l'ordre d'impression (cf. services.late_copies)."""
    late = late_copies.is_late(db, assessment_id)
    if not any(page.kind != "same" for page in pages):
        return batch.overlay_wave or 0
    if not late:
        pages = [page for page in pages if page.kind != "same"]
    source = settings.data_dir / "assessments" / assessment_id / "scans" / "original" / f"{batch.id}.pdf"
    base = worker_cv.count_pages(str(source)) if batch.source_file_id and source.exists() else 0
    wave = late_copies.open_wave(batch) if late else (batch.overlay_wave or 0)
    append_pages(db, batch, assessment_id, [page.png for page in pages])
    rows = {"same": "late_duplicate", "conflict": "conflict"}
    for offset, page in enumerate(pages):
        if page.kind == "replace":
            late_copies.release_page(db, batch, page.page_id, actor_id=batch.uploaded_by)
        if wave or page.kind:
            db.add(ScannedPage(
                batch_id=batch.id, source_index=base + offset, wave=wave,
                status=rows.get(page.kind, "pending"),
                replaces_page_id=page.page_id if page.kind else None))
        if page.kind == "conflict":
            _write_source_preview(assessment_id, base + offset, page.png)
    if late:
        late_copies.rewind_progress(batch)
    db.flush()
    return wave


def attach_scan(db: Session, assessment_id: str, images: "Iterable[np.ndarray]",
                uploaded_by: str | None) -> dict:
    """Attache des pages scannées (un seul fichier, un sujet connu) à l'unique
    batch du sujet. Une page illisible reste dans le PDF à sa position : elle
    deviendra un overlay « Non identifié », car la retirer décalerait toutes les
    copies physiques suivantes. Seules les pages déjà enregistrées lors d'un
    dépôt ANTÉRIEUR restent rejetées comme redépôts. Retourne un résumé
    {batch_id, pages_added, duplicates_rejected, blocked_pages, late_pages, conflicts}."""
    batch = get_or_create_batch(db, assessment_id, uploaded_by)
    late = late_copies.is_late(db, assessment_id)
    # pages lues UNE À UNE (itérable) et gardées en PNG compressé
    kept: list[KeptPage] = []
    seen: set[str] = set()
    n_dup = n_blocked = 0
    for img in images:
        page_id, aid, warped = classify_page(db, img)
        if not page_id or aid != assessment_id:
            # Le sujet est connu par le dépôt ciblé / les autres pages du PDF :
            # on conserve physiquement cette place sans lui attribuer d'élève.
            n_blocked += 1
            kept.append(KeptPage(as_png(img)))
            continue
        straight = warped if warped is not None else img
        if page_id in seen:
            # Doublon DANS le lot physique courant : il doit occuper une place
            # dans le PDF de sortie, sinon toutes les feuilles après lui glissent.
            n_dup += 1
            kept.append(KeptPage(as_png(straight), page_id))
            continue
        kind = late_copies.redeposit_kind(db, page_id, straight)
        if kind == "same":
            n_dup += 1
            kept.append(KeptPage(as_png(straight), page_id, "same"))
            continue
        seen.add(page_id)
        # on stocke l'image RECALÉE (canonique), pas la photo brute : le pipeline
        # la reprend fidèlement, sans risque d'échec de ré-identification.
        kept.append(KeptPage(as_png(straight), page_id, kind))
    add_pages(db, batch, assessment_id, kept)
    new_pages = [page for page in kept if page.kind != "same"]
    return {"batch_id": batch.id, "pages_added": len(new_pages),
            "duplicates_rejected": n_dup, "blocked_pages": n_blocked,
            "late_pages": sum(bool(page.page_id) for page in new_pages) if late else 0,
            "conflicts": sum(page.kind == "conflict" for page in kept)}
