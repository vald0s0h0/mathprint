"""File d'impression de l'overlay : quelle feuille, dans quel ordre, depuis qui.

Le PDF de correction contient une page par position de l'ADF (invariant de
pipeline.build_overlays) : sa k-ième page correspond donc à la k-ième page non
écartée du lot. La file s'en déduit sans lire le contenu du PDF, ce qui la rend
disponible aussi pour les overlays générés avant son introduction.

Une « feuille » est l'unité physique qu'on reprend après une interruption :
- sujet recto : une page d'overlay = une feuille ;
- sujet recto-verso : les deux faces d'une même feuille sont regroupées par
  (copie, numéro de feuille), même si l'ADF a produit tous les rectos puis tous
  les versos. Une face manquante (verso blanc non scanné) reste une face blanche
  à l'impression : sans elle, la feuille suivante recevrait ce verso.
"""
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Literal

from pypdf import PageObject, PdfReader, PdfWriter, Transformation
from reportlab.lib.units import mm
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Copy, DocumentPage, ScanBatch, ScannedPage, Student

UNIDENTIFIED = "Non identifié"
# Feuilles de la pile sans correction à recevoir (cf. services.late_copies).
PASS_THROUGH = ("late_duplicate", "superseded", "conflict_rejected")


def overlay_file(assessment_id: str, wave: int = 0) -> Path:
    """PDF imprimable d'un enchaînement scanné : un par pile, jamais mélangés."""
    name = "correction_overlay.pdf" if not wave else f"correction_overlay_w{wave}.pdf"
    return settings.data_dir / "assessments" / assessment_id / "overlays" / name


class OverlayQueueError(Exception):
    """La file ne peut pas être établie : message destiné au professeur."""


@dataclass
class Sheet:
    student: str
    identified: bool
    stream_index: int                 # rang de la feuille dans le flux ADF
    pass_through: bool = False        # traverse l'imprimante sans correction
    recto: int | None = None          # index de page dans le PDF d'overlay
    verso: int | None = None
    page_nos: list[int] = field(default_factory=list)
    copy_id: str | None = None        # copie de la feuille (appréciation au verso)
    appreciation: int | None = None   # page du PDF des appréciations, sur la face verso
    verso_blank: bool = False         # verso blanc scanné, sans identité : face libre

    @property
    def pages_label(self) -> str:
        return f"p. {'-'.join(str(n) for n in sorted(self.page_nos))}" if self.page_nos else ""


def overlay_batch(db: Session, assessment_id: str) -> ScanBatch | None:
    """L'unique lot du sujet (scan_intake.get_or_create_batch garde le plus ancien)."""
    return (db.query(ScanBatch).filter_by(assessment_id=assessment_id)
            .order_by(ScanBatch.created_at.asc()).first())


def overlay_sides(db: Session, batch: ScanBatch, pdf_pages: int, wave: int = 0) -> list[dict]:
    """Une entrée par page du PDF d'overlay de cette vague, dans l'ordre du PDF."""
    rows = (db.query(ScannedPage, DocumentPage, Student.name)
            .outerjoin(DocumentPage, func.coalesce(ScannedPage.page_id, ScannedPage.replaces_page_id)
                       == DocumentPage.id)
            .outerjoin(Copy, DocumentPage.copy_id == Copy.id)
            .outerjoin(Student, Copy.student_id == Student.id)
            .filter(ScannedPage.batch_id == batch.id, ScannedPage.dismissed.is_(False),
                    ScannedPage.wave == wave)
            .order_by(ScannedPage.source_index).all())
    if not rows:
        # Anciens lots simulés sans position persistée : pages sans identité.
        return [{"student": f"Page {i + 1}", "identified": False,
                 "copy_id": None, "page_no": None} for i in range(pdf_pages)]
    if len(rows) != pdf_pages:
        raise OverlayQueueError(
            "Le nombre de pages de l'overlay ne correspond plus aux scans : "
            "relancez sa génération depuis Corrections.")
    return [{"student": name or UNIDENTIFIED, "identified": bool(name),
             "copy_id": document_page.copy_id if document_page else None,
             "page_no": document_page.page_no if document_page else None,
             "pass_through": scanned.status in PASS_THROUGH}
            for scanned, document_page, name in rows]


def group_sheets(sides: list[dict], *, duplex: bool) -> list[Sheet]:
    """Regroupe les pages d'overlay en feuilles physiques, dans l'ordre du flux."""
    sheets: list[Sheet] = []

    def new_sheet(side: dict) -> Sheet:
        sheet = Sheet(student=side["student"], identified=side["identified"],
                      stream_index=len(sheets), pass_through=bool(side.get("pass_through")),
                      copy_id=side.get("copy_id"))
        sheets.append(sheet)
        return sheet

    if not duplex:
        for index, side in enumerate(sides):
            sheet = new_sheet(side)
            sheet.recto = index
            if side["page_no"]:
                sheet.page_nos.append(side["page_no"])
        return sheets

    by_key: dict[tuple[str, int], Sheet] = {}
    for index, side in enumerate(sides):
        page_no = side["page_no"]
        if side["copy_id"] and page_no:
            face = "recto" if page_no % 2 else "verso"
            key = (side["copy_id"], (page_no + 1) // 2)
            sheet = by_key.get(key)
            # Face déjà prise : doublon dans la pile, donc une autre feuille.
            if sheet is None or getattr(sheet, face) is not None:
                sheet = by_key[key] = new_sheet(side)
            setattr(sheet, face, index)
            sheet.page_nos.append(page_no)
            continue
        # Face sans identité (verso blanc scanné, QR illisible) : elle complète
        # la feuille dont le recto vient juste de passer dans l'ADF.
        previous = sheets[-1] if sheets else None
        if previous and previous.verso is None and previous.recto == index - 1:
            previous.verso = index
            previous.verso_blank = True
        else:
            new_sheet(side).recto = index
    return sheets


def physical_queue(sheets: list[Sheet], *, adf_reversed: bool) -> list[Sheet]:
    """Feuilles dans l'ordre où l'imprimante les prendra dans son bac : l'ordre
    de la pile sortie de l'ADF, seule pile qui compte pour poser les overlays."""
    return list(reversed(sheets)) if adf_reversed else list(sheets)


def last_sheets(sheets: list[Sheet]) -> dict[str, Sheet]:
    """La DERNIÈRE feuille de chaque copie dans la pile (hors feuilles de passage)."""
    last: dict[str, Sheet] = {}
    for sheet in sheets:
        if sheet.copy_id and not sheet.pass_through:
            current = last.get(sheet.copy_id)
            if current is None or max(sheet.page_nos or [0]) >= max(current.page_nos or [0]):
                last[sheet.copy_id] = sheet
    return last


def attach_appreciations(sheets: list[Sheet], index: dict[str, int], *,
                         waves: dict[str, int] | None = None, wave: int = 0) -> None:
    """Pose l'appréciation de chaque copie ({copie: page} de services.handwritten) sur
    la face libre de sa DERNIÈRE feuille : verso absent, ou verso blanc scanné sans
    identité (il ne porte aucune correction). Une copie sans face libre dans la pile
    n'est pas dans l'index : handwritten.publish l'a mise en feuille séparée."""
    for copy_id, sheet in last_sheets(sheets).items():
        # copie scannée en plusieurs piles : l'appréciation suit la seule pile qui
        # porte sa dernière feuille (handwritten._pile)
        if (waves or {}).get(copy_id, wave) != wave:
            continue
        if copy_id in index and (sheet.verso is None or sheet.verso_blank):
            sheet.appreciation = index[copy_id]


NOTICE_TEXT = "Ton appréciation est au verso"


def stamp_appreciation_notice(page: PageObject, offset_mm: tuple[float, float] = (0.0, 0.0)) -> None:
    """Au bas du recto, au centre de la bande des marqueurs (entre le code de page et la
    plage de couleur, à la hauteur des fiduciels du bas), en rouge : l'appréciation est
    au verso. Posée seulement quand une appréciation sera imprimée sur cette feuille."""
    from reportlab.lib.colors import HexColor
    from reportlab.pdfgen import canvas as rl_canvas

    from . import pdfgen
    left = pdfgen.DM_X + pdfgen.DM_W + 3 * mm          # après le code de page
    right = pdfgen.SWATCH_X - 3 * mm                   # avant la plage de couleur
    cx = (left + right) / 2 + offset_mm[0] * mm
    cy = pdfgen.MARGIN + pdfgen.QR_MINI / 2 - 3 + offset_mm[1] * mm
    width, height = float(page.mediabox.width), float(page.mediabox.height)
    buf = BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(width, height))
    c.setFillColor(HexColor("#b02c38"))
    c.setFont("Helvetica-Oblique", 9)
    c.drawCentredString(cx, cy, NOTICE_TEXT + "  \u2192")
    c.save()
    page.merge_page(PdfReader(BytesIO(buf.getvalue())).pages[0])


def overlay_document(source: "Path | bytes", sheets: list[Sheet],
                     side: Literal["all", "recto", "verso"], *, duplex: bool,
                     offset_mm: tuple[float, float] = (0.0, 0.0),
                     appreciations: "Path | bytes | None" = None,
                     bilan: Path | None = None) -> bytes:
    """PDF des seules feuilles demandées, dans l'ordre du flux ADF.

    `offset_mm` déplace les marques sur chaque face imprimée ; le format de la
    page ne change pas. L'appelant applique ensuite la compensation d'ordre,
    comme pour tout document.

    `appreciations` : le PDF des versos manuscrits ; une feuille dont
    `appreciation` est posée (attach_appreciations) le reçoit sur sa face verso,
    sans décalage : il ne se cale sur rien. `bilan` : une feuille blanche de plus à
    la fin de la pile, pour le professeur (imprimée au recto, verso blanc).
    """
    reader = PdfReader(BytesIO(source) if isinstance(source, bytes) else str(source))
    writer = PdfWriter()
    verso_reader = (PdfReader(BytesIO(appreciations) if isinstance(appreciations, bytes)
                              else str(appreciations)) if appreciations else None)

    def add(index: int | None):
        if index is not None:
            # La page doit appartenir au writer avant d'être transformée
            # (pypdf 7 refuse la transformation d'une page orpheline).
            page = writer.add_page(reader.pages[index])
            if any(offset_mm):
                page.add_transformation(
                    Transformation().translate(offset_mm[0] * mm, offset_mm[1] * mm))
        else:
            first = reader.pages[0]
            writer.add_page(PageObject.create_blank_page(
                width=first.mediabox.width, height=first.mediabox.height))

    def add_verso(sheet: Sheet):
        if (verso_reader is not None and sheet.appreciation is not None
                and sheet.appreciation < len(verso_reader.pages)):
            writer.add_page(verso_reader.pages[sheet.appreciation])
        else:
            add(sheet.verso)

    def add_recto(sheet: Sheet):
        add(sheet.recto)
        if (verso_reader is not None and sheet.appreciation is not None
                and sheet.appreciation < len(verso_reader.pages) and sheet.recto is not None):
            # l'élève doit savoir qu'il y a une appréciation au dos de cette feuille
            stamp_appreciation_notice(writer.pages[-1], offset_mm)

    for sheet in sorted(sheets, key=lambda value: value.stream_index):
        if side == "recto":
            add_recto(sheet)
        elif side == "verso":
            add_verso(sheet)
        else:
            add_recto(sheet)
            if duplex:
                add_verso(sheet)
    if bilan is not None:
        # le compte rendu du professeur : une feuille par page, recto seul
        pages = PdfReader(str(bilan)).pages
        for page in pages:
            if side in ("all", "recto"):
                writer.add_page(page)
            if side == "verso" or (side == "all" and duplex):
                add(None)   # chaque feuille du compte rendu garde sa place dans la passe verso
    out = BytesIO()
    writer.write(out)
    return out.getvalue()
