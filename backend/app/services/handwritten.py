"""Appréciations écrites à la main : une page A4 manuscrite par copie, jamais plus.

Un élève lit plus volontiers un mot écrit à la main qu'un texte imprimé. Les
paragraphes rédigés par la commande vague (services.appreciation) sont écrits par
l'API d'écriture manuscrite du dossier ~/handwriting (API-IMPRESSION.md), au
stylo bille rouge (settings.handwriting_style) :

- l'API n'écoute que sur le Mac (127.0.0.1) et met 10 à 30 s par page : les blocs
  sont écrits À L'AVANCE (`ecrire`, `render_block`), dans le fil de rédaction,
  puis gardés en cache (data/cache/handwritten). La mise en page (`publish`) ne
  fait qu'assembler : elle n'appelle jamais l'API, et tourne aussi sur le NAS, à
  qui le Mac envoie les blocs écrits (services.vague_distante) ;
- l'API absente, on l'attend (settings.handwriting_wait_s) ; toujours rien, la
  page est imprimée dans une police classique, en rouge aussi ;
- elle n'écrit pas le LaTeX, et mal les chiffres : le texte lui arrive en BLOCS de
  paragraphes sans chiffre. Une formule (une au plus) coupe le bloc : elle est
  rendue à part, dans la typographie mathématique officielle, en rouge, centrée
  sur sa ligne ; le texte reprend en dessous ;
- une page au plus : un bloc qui déborderait perd ses derniers paragraphes, la
  page s'arrête au bas de la feuille.

Rien d'autre sur la page : ni titre, ni date. Seules les feuilles séparées portent
le nom de l'élève en petit, pour la distribution.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import time
import uuid
from pathlib import Path

import httpx
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from ..config import settings
from . import aides, lettres
from .appreciation import formula_latex, is_formula

logger = logging.getLogger(__name__)

PAGE_W, PAGE_H = A4
MARGIN_X = 20 * mm                   # celle de l'API (marge gauche de la lettre)
MARGIN_TOP = 24 * mm
MARGIN_BOTTOM = 15 * mm
INK = HexColor("#b02c38")            # le rouge du style « bic rouge » de l'API
INK_HEX = "#b02c38"
LINE_MM = 7.09                       # interligne de l'API
API_DPI = 300
PX_PT = 72.0 / API_DPI
MATH_FS = 15
PRINT_FONT = "Helvetica"             # repli : police classique, imprimée en rouge
PRINT_SIZES = (12.5, 12, 11.5, 11, 10.5, 10)     # texte imprimé : lisible, réduit s'il le faut
LINE_RATIO = 1.45
PARAGRAPH_GAP = 0.8                  # en lignes
CACHE_VERSION = "v1"
_DIGITS_RE = re.compile(r"\d+")


class HandwritingUnavailable(Exception):
    """L'API manuscrite ne répond pas (ou refuse le texte)."""


def blocks(paragraphs: list[str]) -> list[tuple[str, object]]:
    """[("hand", [paragraphes]), ("math", latex), …] : les paragraphes de texte qui
    se suivent forment UN bloc (une seule écriture par l'API)."""
    out: list[tuple[str, object]] = []
    for para in paragraphs or []:
        if is_formula(para):
            out.append(("math", formula_latex(para)))
        elif out and out[-1][0] == "hand":
            out[-1][1].append(para)
        else:
            out.append(("hand", [para]))
    return out


def safe_text(text: str) -> str:
    """Dernier filet avant le moteur manuscrit : aucun chiffre, caractères sûrs."""
    return aides.normalize(_DIGITS_RE.sub(lambda m: lettres.en_lettres(int(m.group(0))), text))


def seed_for(key: str) -> int:
    """Graine stable d'une copie : même texte, même écriture ; une main un peu
    différente d'un élève à l'autre."""
    return int(hashlib.sha1(key.encode()).hexdigest()[:6], 16)


# ------------------------------------------------------------------ API


def _api_url() -> str:
    return (settings.handwriting_api_url or "").rstrip("/")


def style() -> str:
    return settings.handwriting_style or "bic rouge"


def block_key(paragraphs: list[str], seed: int, style_name: str | None = None) -> str:
    text = "\n\n".join(safe_text(p) for p in paragraphs)
    return hashlib.sha1(f"{CACHE_VERSION}|{style_name or style()}|{seed}|{text}".encode()).hexdigest()


def _cache_dir() -> Path:
    return settings.data_dir / "cache" / "handwritten"


def cached(key: str) -> tuple[bytes, dict] | None:
    """(PNG recadré, méta {top_px, kept}) d'un bloc déjà écrit, ou None."""
    png, meta = _cache_dir() / f"{key}.png", _cache_dir() / f"{key}.json"
    if png.exists() and meta.exists():
        try:
            return png.read_bytes(), json.loads(meta.read_text(encoding="utf-8"))
        except ValueError:
            return None
    return None


def store(key: str, png: bytes, meta: dict) -> None:
    _cache_dir().mkdir(parents=True, exist_ok=True)
    (_cache_dir() / f"{key}.png").write_bytes(png)
    (_cache_dir() / f"{key}.json").write_text(json.dumps(meta), encoding="utf-8")


def export_blocks(keys: list[str]) -> dict[str, dict]:
    """Blocs écrits, pour les envoyer au NAS : {clé: {png (base64), meta}}."""
    out = {}
    for key in keys:
        found = cached(key)
        if found:
            out[key] = {"png": base64.b64encode(found[0]).decode(), "meta": found[1]}
    return out


def import_blocks(data: dict) -> int:
    """Range les blocs reçus du Mac dans le cache local (NAS)."""
    n = 0
    for key, value in (data or {}).items():
        if not re.fullmatch(r"[0-9a-f]{40}", str(key)) or not isinstance(value, dict):
            continue
        try:
            store(key, base64.b64decode(value["png"]), dict(value.get("meta") or {}))
            n += 1
        except (KeyError, ValueError, TypeError):
            continue
    return n


def api_ready(timeout: float = 3.0) -> bool:
    url = _api_url()
    if not url or (settings.handwriting_engine or "api") != "api":
        return False
    try:
        r = httpx.get(f"{url}/v1/health", timeout=timeout)
        return r.status_code == 200 and style() in (r.json().get("styles") or [])
    except (httpx.HTTPError, ValueError):
        return False


def wait_for_api(wait_s: float | None = None, log=None, poll_s: float = 15.0) -> bool:
    """Attend que l'API réponde, `wait_s` secondes au plus (settings.handwriting_wait_s)."""
    wait_s = settings.handwriting_wait_s if wait_s is None else wait_s
    deadline = time.monotonic() + max(0.0, wait_s)
    told = False
    while True:
        if api_ready():
            return True
        if time.monotonic() >= deadline:
            return False
        if log and not told:
            log(f"Écriture manuscrite : l'API ne répond pas, attente ({int(wait_s)} s au plus)…")
            told = True
        time.sleep(min(poll_s, max(0.5, deadline - time.monotonic())))


def _crop(png: bytes) -> tuple[bytes, int]:
    """Le PNG A4 transparent rendu par l'API, réduit à ses lignes d'encre (pleine
    largeur : la marge gauche est gardée). Retourne (PNG, ligne du haut en px)."""
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGBA")
        alpha = np.asarray(im.split()[3])
        rows = np.where(alpha.max(axis=1) > 0)[0]
        if not len(rows):
            raise HandwritingUnavailable("page vide")
        pad = 12
        top, bottom = max(0, int(rows.min()) - pad), min(im.height, int(rows.max()) + pad)
        out = io.BytesIO()
        im.crop((0, top, im.width, bottom)).save(out, format="PNG", optimize=True)
        return out.getvalue(), top


RIGHT_LIMIT_PX = int((20 + 177 + 4) / 25.4 * API_DPI)   # marge + largeur d'écriture de l'API


def _overflows(png: bytes) -> bool:
    """De l'encre au-delà de la largeur d'écriture : une ligne a débordé de la page."""
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(png)) as im:
        alpha = np.asarray(im.convert("RGBA").split()[3])
    cols = np.where(alpha.max(axis=0) > 0)[0]
    return bool(len(cols)) and int(cols.max()) > RIGHT_LIMIT_PX


def render_block(paragraphs: list[str], seed: int, *, timeout: float = 600.0) -> str:
    """Écrit un bloc par l'API et le met en cache. Retourne sa clé. Un bloc de plus
    d'une page perd ses derniers paragraphes (jamais de deuxième page)."""
    key = block_key(paragraphs, seed)
    if cached(key):
        return key
    url = _api_url()
    kept = list(paragraphs)
    while kept:
        text = "\n\n".join(safe_text(p) for p in kept)
        try:
            check = httpx.post(f"{url}/v1/check", json={"text": text}, timeout=30).json()
            if check.get("unsupported") or check.get("uppercaseAccents"):
                raise HandwritingUnavailable(
                    f"caractères refusés : {check.get('unsupported') or check.get('uppercaseAccents')}")
            r = httpx.post(f"{url}/v1/render", timeout=timeout, json={
                "text": text, "style": style(), "format": "json", "background": "transparent",
                "seed": seed, "dpi": API_DPI, "strict": False})
        except httpx.HTTPError as e:
            raise HandwritingUnavailable(f"API injoignable : {e}") from e
        if r.status_code != 200:
            raise HandwritingUnavailable(f"API : code {r.status_code} {r.text[:200]}")
        data = r.json()
        if int(data.get("page_count") or 1) > 1 and len(kept) > 1:
            kept.pop()
            logger.info("Écriture manuscrite : bloc trop long pour une page, dernier paragraphe retiré")
            continue
        page = data["pages"][0]
        png, top = _crop(base64.b64decode(page["png_base64"]))
        if _overflows(png):
            raise HandwritingUnavailable("encre hors de la marge droite (paragraphe trop long ?)")
        store(key, png, {"top_px": top, "kept": len(kept), "pages": data.get("page_count") or 1})
        return key
    raise HandwritingUnavailable("bloc vide")


def page_keys(paragraphs: list[str], seed: int) -> list[str]:
    return [block_key(payload, seed) for kind, payload in blocks(paragraphs) if kind == "hand"]


def page_ready(paragraphs: list[str], seed: int) -> bool:
    return all(cached(k) for k in page_keys(paragraphs, seed))


# ------------------------------------------------------------------ mise en page


def _math(latex: str):
    from . import mathrender
    try:
        png, w, h, _d = mathrender.render_math_png(latex, MATH_FS, color=INK_HEX)
    except Exception:
        return None
    return ImageReader(io.BytesIO(png)), w, h


def _draw_label(c: canvas.Canvas, label: str) -> None:
    if label:
        c.setFillColor(HexColor("#666666"))
        c.setFont("Helvetica", 8)
        c.drawString(MARGIN_X, PAGE_H - 10 * mm, label)


def _draw_handwritten(c: canvas.Canvas, items, seed: int) -> list[str]:
    """La page écrite par l'API. Retourne ce qui n'a pas tenu (journal)."""
    line = LINE_MM * mm
    y_top = None             # haut du prochain élément, en pt depuis le haut
    dropped = []
    bottom = PAGE_H - MARGIN_BOTTOM
    for kind, payload in items:
        if kind == "hand":
            png, meta = cached(block_key(payload, seed))
            reader = ImageReader(io.BytesIO(png))
            w_px, h_px = reader.getSize()
            h = h_px * PX_PT
            top = meta.get("top_px", 0) * PX_PT if y_top is None else y_top
            if top + h > bottom:
                dropped.append("bloc de texte")
                break
            c.drawImage(reader, 0, PAGE_H - top - h, width=w_px * PX_PT, height=h, mask="auto")
            y_top = top + h + line * 0.5
        else:
            img = _math(str(payload))
            if img is None:
                continue
            reader, w, h = img
            top = (MARGIN_TOP if y_top is None else y_top) + line * 0.3
            if top + h > bottom:
                dropped.append("formule")
                break
            c.drawImage(reader, (PAGE_W - w) / 2, PAGE_H - top - h, width=w, height=h, mask="auto")
            y_top = top + h + line * 0.8
    return dropped


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Coupe aux seules espaces ordinaires : une espace insécable (typo_fr) lie ses voisins."""
    lines, current = [], ""
    for word in [w for w in re.split(r"[ \t\n]+", text) if w]:
        trial = f"{current} {word}".strip()
        if current and stringWidth(trial, font, size) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


PRINT_ROOM = PAGE_H - MARGIN_TOP - MARGIN_BOTTOM


def _printed_layouts(items, *, raw: bool):
    """(taille, mise en page, hauteur) du texte imprimé, de la plus grande taille à la
    plus petite."""
    width = PAGE_W - 2 * MARGIN_X
    maths = {i: _math(str(p)) for i, (k, p) in enumerate(items) if k == "math"}
    for size in PRINT_SIZES:
        line_h = size * LINE_RATIO
        out, total = [], 0.0
        for i, (kind, payload) in enumerate(items):
            if kind == "math":
                img = maths.get(i)
                if img:
                    out.append(("math", img, img[2] + line_h))
                    total += img[2] + line_h
                continue
            paras = [_wrap(p if raw else aides.normalize(p), PRINT_FONT, size, width) for p in payload]
            h = sum(len(lines) for lines in paras) * line_h + len(paras) * line_h * PARAGRAPH_GAP
            out.append(("text", paras, h))
            total += h
        yield size, out, total


def printed_fits(paragraphs: list[str]) -> bool:
    """Le texte imprimé (option sans écriture manuscrite) tient-il sur la page, au
    pire à la plus petite taille ?"""
    *_, (_size, _laid, total) = _printed_layouts(blocks(paragraphs), raw=True)
    return total <= PRINT_ROOM


def _draw_printed(c: canvas.Canvas, items, *, raw: bool = False) -> None:
    """Texte imprimé : police classique, en rouge, à la plus grande taille qui tient.
    `raw` : texte rédigé pour l'impression (typographie libre), sinon texte rédigé
    pour le moteur manuscrit (repli), déjà dans ses caractères."""
    width = PAGE_W - 2 * MARGIN_X
    size, laid = PRINT_SIZES[-1], []
    for size, laid, total in _printed_layouts(items, raw=raw):
        if total <= PRINT_ROOM:
            break
    line_h = size * LINE_RATIO
    y = PAGE_H - MARGIN_TOP
    for kind, payload, _h in laid:
        if kind == "text":
            c.setFillColor(INK)
            c.setFont(PRINT_FONT, size)
            for lines in payload:
                for text_line in lines:
                    y -= line_h
                    if y < MARGIN_BOTTOM:
                        return
                    c.drawString(MARGIN_X, y, text_line)
                y -= line_h * PARAGRAPH_GAP
        else:
            reader, w, h = payload
            y -= h + line_h * 0.3
            if y < MARGIN_BOTTOM:
                return
            c.drawImage(reader, MARGIN_X + (width - w) / 2, y, width=w, height=h, mask="auto")
            y -= line_h * 0.7


def draw_page(c: canvas.Canvas, paragraphs: list[str], *, label: str = "", seed: int = 0,
              manuscrit: bool = True, fiche_data: dict | None = None) -> str:
    """Une page. Retourne le moteur utilisé : « manuscrit » (blocs de l'API, déjà
    écrits) ou « police » (texte imprimé : la fiche en cartes de l'option sans
    écriture manuscrite, services.fiche, ou le repli en rouge quand l'API n'a pas
    répondu)."""
    if fiche_data:
        from . import fiche
        fiche.draw_page(c, fiche_data, label=label)
        return "police"
    items = blocks(paragraphs)
    _draw_label(c, label)
    if manuscrit and (settings.handwriting_engine or "api") == "api" and page_ready(paragraphs, seed):
        dropped = _draw_handwritten(c, items, seed)
        if dropped:
            logger.warning("Appréciation : %s hors de la page, retiré", ", ".join(dropped))
        return "manuscrit"
    _draw_printed(c, items, raw=not manuscrit)
    return "police"


def render_pages(path: Path | str, pages: list[dict]) -> dict:
    """PDF d'appréciations : `pages` = [{"paragraphs", "label", "seed"}].
    Retourne le compte des moteurs utilisés."""
    c = canvas.Canvas(str(path), pagesize=A4)
    used = {"manuscrit": 0, "police": 0}
    for page in pages:
        used[draw_page(c, page.get("paragraphs") or [], label=page.get("label") or "",
                       seed=int(page.get("seed") or 0),
                       manuscrit=page.get("manuscrit", True) is not False,
                       fiche_data=page.get("fiche"))] += 1
        c.showPage()
    c.save()
    return used


PREVIEW_MIN_PX, PREVIEW_MAX_PX = 300, 2000


def page_png(detail: dict, seed: int, width_px: int) -> bytes:
    """Aperçu d'une page d'appréciation, telle qu'elle s'imprime (fiche en cartes, ou
    lettre : blocs manuscrits déjà écrits, sinon la police de repli), en PNG de
    `width_px` de large (Affiner)."""
    import fitz  # PyMuPDF

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    draw_page(c, detail.get("paragraphs") or [], seed=seed,
              manuscrit=detail.get("manuscrit", True) is not False,
              fiche_data=detail.get("fiche") if detail.get("format") == "fiche" else None)
    c.showPage()
    c.save()
    width_px = max(PREVIEW_MIN_PX, min(PREVIEW_MAX_PX, int(width_px)))
    with fitz.open(stream=buf.getvalue(), filetype="pdf") as doc:
        page = doc[0]
        zoom = width_px / page.rect.width
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")


# ------------------------------------------------------------------ écrire à l'avance


def _pages_to_write(db, assessment) -> list[tuple[list[str], int]]:
    from ..models import Copy
    out = []
    for copy in db.query(Copy).filter_by(assessment_id=assessment.id, status="finalized").all():
        detail = (copy.appreciation_json or {}).get("detail") or {}
        if detail.get("paragraphs") and detail.get("manuscrit", True) is not False:
            out.append((detail["paragraphs"], seed_for(copy.id)))
    return out          # le compte rendu du professeur est imprimé, jamais manuscrit


def write_paragraph_pages(pages: list[tuple[list[str], int]], *, log=None,
                          wait_s: float | None = None) -> dict:
    """Écrit par l'API les blocs pas encore en cache. Sans base : sert aussi au Mac
    qui relève la file du NAS. {"ecrits", "deja", "echecs", "api": bool}."""
    todo = [(p, s) for p, s in pages if not page_ready(p, s)]
    out = {"ecrits": 0, "deja": len(pages) - len(todo), "echecs": 0, "api": True}
    if not todo:
        return out
    if (settings.handwriting_engine or "api") != "api" or not wait_for_api(wait_s, log):
        out["api"] = False
        if log:
            log("Écriture manuscrite indisponible : repli sur la police, en rouge.")
        return out
    for n, (paragraphs, seed) in enumerate(todo, 1):
        try:
            for kind, payload in blocks(paragraphs):
                if kind == "hand":
                    render_block(payload, seed)
            out["ecrits"] += 1
        except HandwritingUnavailable as e:
            out["echecs"] += 1
            if log:
                log(f"  page {n} non écrite ({e})")
            if not api_ready():
                if not wait_for_api(wait_s, log):
                    out["api"] = False
                    break
        if log:
            log(f"Écriture {out['deja'] + out['ecrits']} sur {len(pages)}")
    return out


def ecrire(db, assessment, *, log=None, wait_s: float | None = None) -> dict:
    """Écrit à l'avance toutes les pages d'appréciation du devoir (Mac seulement)."""
    return write_paragraph_pages(_pages_to_write(db, assessment), log=log, wait_s=wait_s)


# ------------------------------------------------------------------ fichiers du lot

VERSO_FILE = "appreciations.pdf"            # versos des copies qui ont une face libre, sans nom
INDEX_FILE = "appreciations.json"           # {"sha256", "pages": {copy_id: page}, "waves": {copy_id: pile}}
SHEETS_FILE = "appreciations_feuilles.pdf"  # copies SANS face libre, nom en petit
BILAN_FILE = "bilan_classe.pdf"             # le compte rendu du professeur (plusieurs pages)


def _tmp(path: Path) -> Path:
    """Fichier temporaire propre à cette écriture : appreciations.pdf et .json ne
    partagent pas le même, et deux publications simultanées non plus."""
    return path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")


def _write(path: Path, pages: list[dict]) -> dict:
    tmp = _tmp(path)
    used = render_pages(tmp, pages)
    tmp.replace(path)
    return used


def _write_json(path: Path, data) -> None:
    tmp = _tmp(path)
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def free_verso(db, assessment, copy) -> bool:
    """D'après le sujet seul : la copie a-t-elle une face libre ? Sujet recto seul :
    toujours (verso de la dernière feuille). Sujet recto-verso : seulement avec un
    nombre impair de faces. La pile réelle décide ensuite (free_in_pile)."""
    if not assessment.duplex:
        return True
    from ..models import DocumentPage
    return db.query(DocumentPage).filter_by(copy_id=copy.id).count() % 2 == 1


def free_in_pile(db, assessment) -> dict[str, bool] | None:
    """D'après la pile scannée, telle que l'impression la regroupera
    (overlay_queue.group_sheets) : la dernière feuille de chaque copie a-t-elle une
    face verso libre ? None tant qu'aucun overlay n'existe.

    Sujet recto seul : tout verso est blanc. Sujet recto-verso : seulement si le
    sujet n'a AUCUNE page à cet endroit (nombre impair de faces) et que la dernière
    feuille de la pile porte bien la dernière page. Un verso absent de la pile peut
    être une page écrite par l'élève et mal scannée : on n'imprime jamais dessus."""
    from pypdf import PdfReader
    from sqlalchemy import func

    from ..models import DocumentPage
    from . import overlay_queue
    pile = _pile(db, assessment)
    return None if pile is None else {c: free for c, (free, _wave) in pile.items()}


def _pile(db, assessment) -> dict[str, tuple[bool, int]] | None:
    """free_in_pile, avec la pile (0, puis copies tardives) qui porte la dernière
    feuille de chaque copie : une copie scannée en deux fois n'a qu'une dernière
    feuille, et donc une seule appréciation au verso."""
    from pypdf import PdfReader
    from sqlalchemy import func

    from ..models import DocumentPage
    from . import overlay_queue
    batch = overlay_queue.overlay_batch(db, assessment.id)
    if batch is None:
        return None
    best: dict[str, tuple[object, int]] = {}
    found = False
    for wave in range(0, (batch.overlay_wave or 0) + 1):
        path = overlay_queue.overlay_file(assessment.id, wave)
        if not path.exists():
            continue
        try:
            sides = overlay_queue.overlay_sides(db, batch, len(PdfReader(str(path)).pages), wave)
        except Exception:
            continue
        found = True
        sheets = overlay_queue.group_sheets(sides, duplex=bool(assessment.duplex))
        for copy_id, sheet in overlay_queue.last_sheets(sheets).items():
            held = best.get(copy_id)
            # page égale : la pile la plus récente (copie rescannée) l'emporte
            if held is None or max(sheet.page_nos or [0]) >= max(held[0].page_nos or [0]):
                best[copy_id] = (sheet, wave)
    if not found:
        return None
    counts = dict(db.query(DocumentPage.copy_id, func.count(DocumentPage.id))
                  .filter(DocumentPage.copy_id.in_(list(best))).group_by(DocumentPage.copy_id)
                  .all()) if assessment.duplex and best else {}
    out: dict[str, tuple[bool, int]] = {}
    for copy_id, (sheet, wave) in best.items():
        if not assessment.duplex:
            out[copy_id] = (True, wave)
            continue
        n = counts.get(copy_id, 0)
        out[copy_id] = (n % 2 == 1 and max(sheet.page_nos or [0]) == n
                        and (sheet.verso is None or sheet.verso_blank), wave)
    return out


def separate_only(assessment) -> bool:
    """Appréciations demandées après l'impression d'un overlay recto seul : le lot
    ne bascule plus en recto-verso, tout part en feuilles séparées."""
    return bool((assessment.class_appreciation_json or {}).get("feuilles_seules"))


def two_sided(db, assessment) -> bool:
    """L'overlay s'imprime-t-il en recto-verso ? Le sujet l'est, ou des appréciations
    sont demandées alors qu'au moins une copie a une face libre : le lot bascule
    alors en recto-verso (affiché comme tel, même chemin de feuilles)."""
    if assessment.duplex:
        return True
    return bool((assessment.class_appreciation_json or {}).get("verso")) and not separate_only(assessment)


def publish(db, assessment, copies) -> int:
    """Écrit les PDF d'appréciations du lot (cf. pipeline.build_overlays), dans
    l'ordre de la pile. Retourne le nombre de copies au verso. Une copie dont la
    dernière feuille n'a pas de face libre DANS LA PILE part en feuille séparée :
    aucune appréciation ne se perd. Sans aucune appréciation ni bilan, les anciens
    fichiers sont retirés."""
    from ..models import Student

    out_dir = settings.data_dir / "assessments" / assessment.id / "overlays"
    out_dir.mkdir(parents=True, exist_ok=True)
    pile = _pile(db, assessment)
    versos, sheets, index, waves = [], [], {}, {}
    for copy in copies:
        detail = (copy.appreciation_json or {}).get("detail") or {}
        paragraphs = detail.get("paragraphs")
        if not paragraphs:
            continue
        seed = seed_for(copy.id)
        manuscrit = detail.get("manuscrit", True) is not False
        sheet = detail.get("fiche") if detail.get("format") == "fiche" else None
        free, wave = ((free_verso(db, assessment, copy), 0) if pile is None
                      else pile.get(copy.id, (False, 0)))
        if free and two_sided(db, assessment):
            index[copy.id] = len(versos)
            waves[copy.id] = wave
            versos.append({"paragraphs": paragraphs, "seed": seed, "manuscrit": manuscrit, "fiche": sheet})
            continue
        student = db.get(Student, copy.student_id)
        sheets.append({"paragraphs": paragraphs, "seed": seed, "manuscrit": manuscrit, "fiche": sheet,
                       "label": student.name if student else ""})
    used = {"manuscrit": 0, "police": 0}

    def tally(u):
        for k in used:
            used[k] += u.get(k, 0)

    state = assessment.class_appreciation_json or {}
    bilan = state.get("paragraphs") if (state.get("options") or {}).get("compte_rendu", True) else None
    if bilan and state.get("kind") == "bilan_fiche" and state.get("bilan"):
        # bilan du professeur : chiffres, erreurs du lot, exercices à reprendre (bilan_prof)
        from . import bilan_prof
        tmp = _tmp(out_dir / BILAN_FILE)
        bilan_prof.render(tmp, db, title=assessment.title or "", state=state["bilan"],
                          lot=state["bilan"].get("lot") or state.get("erreurs_lot") or [])
        tmp.replace(out_dir / BILAN_FILE)
    elif bilan:
        # ancien compte rendu (rédigé avant le bilan en fiche) : paragraphes et cartes
        from . import compte_rendu
        tmp = _tmp(out_dir / BILAN_FILE)
        compte_rendu.render(tmp, db, title=assessment.title, paragraphs=bilan,
                            cartes=state.get("cartes") or {})
        tmp.replace(out_dir / BILAN_FILE)
    else:
        (out_dir / BILAN_FILE).unlink(missing_ok=True)
    if versos:
        tally(_write(out_dir / VERSO_FILE, versos))
        # l'index nomme le PDF qu'il décrit : l'impression vérifie qu'elle lit la paire
        # d'une même publication (verso_snapshot)
        digest = hashlib.sha256((out_dir / VERSO_FILE).read_bytes()).hexdigest()
        _write_json(out_dir / INDEX_FILE, {"sha256": digest, "pages": index, "waves": waves})
    else:
        (out_dir / VERSO_FILE).unlink(missing_ok=True)
        (out_dir / INDEX_FILE).unlink(missing_ok=True)
    if sheets:
        tally(_write(out_dir / SHEETS_FILE, sheets))
    else:
        (out_dir / SHEETS_FILE).unlink(missing_ok=True)
    _write_json(out_dir / "appreciations_rendu.json",
                {**used, "feuilles": len(sheets), "versos": len(versos)})
    return len(versos)


def files_of(assessment_id: str) -> dict:
    """Ce qui est prêt pour ce devoir : chemins (ou None), index des versos, rendu."""
    out_dir = settings.data_dir / "assessments" / assessment_id / "overlays"

    def read(name):
        path = out_dir / name
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except ValueError:
            return {}

    return {"verso": out_dir / VERSO_FILE if (out_dir / VERSO_FILE).exists() else None,
            "index": _index_parts(read(INDEX_FILE))[0],
            "rendu": read("appreciations_rendu.json"),
            "sheets": out_dir / SHEETS_FILE if (out_dir / SHEETS_FILE).exists() else None,
            "bilan": out_dir / BILAN_FILE if (out_dir / BILAN_FILE).exists() else None}


def _index_parts(raw: dict) -> tuple[dict, dict, str | None]:
    """(pages, piles, empreinte) d'un index ; l'ancien format est {copie: page}."""
    if isinstance(raw, dict) and isinstance(raw.get("pages"), dict):
        return raw["pages"], raw.get("waves") or {}, raw.get("sha256")
    return (raw if isinstance(raw, dict) else {}), {}, None


def verso_index(assessment_id: str) -> tuple[dict, dict]:
    """(pages, piles) de l'index des versos, sans le PDF (aperçu de la file)."""
    pages, waves, _digest = _index_parts(files_of_raw(assessment_id))
    return pages, waves


def files_of_raw(assessment_id: str) -> dict:
    path = settings.data_dir / "assessments" / assessment_id / "overlays" / INDEX_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


class VersoChanging(RuntimeError):
    """Les appréciations sont en train d'être republiées."""


def verso_snapshot(assessment_id: str, *, tries: int = 5) -> dict:
    """Le PDF des versos (octets) et son index, lus comme une seule paire : `publish`
    remplace l'un puis l'autre, une impression lue entre les deux poserait
    l'appréciation d'un élève sur la copie d'un autre. {"pdf": None, …} sans versos."""
    out_dir = settings.data_dir / "assessments" / assessment_id / "overlays"
    for attempt in range(tries):
        try:
            raw = json.loads((out_dir / INDEX_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        pages, waves, digest = _index_parts(raw)
        try:
            pdf = (out_dir / VERSO_FILE).read_bytes()
        except OSError:
            pdf = None
        if pdf is None and not pages:
            return {"pdf": None, "pages": {}, "waves": {}}
        if pdf is not None and pages and (digest is None or hashlib.sha256(pdf).hexdigest() == digest):
            return {"pdf": pdf, "pages": pages, "waves": waves}
        if attempt + 1 < tries:
            time.sleep(0.2 * (attempt + 1))
    raise VersoChanging("Les appréciations sont en cours de mise à jour : relancez l'impression "
                        "dans un instant (ou régénérez l'overlay si cela persiste).")
