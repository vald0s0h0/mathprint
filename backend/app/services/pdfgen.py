"""Génération documentaire (§5) : copies A4, QR + fiduciels signés, zones
dropout, overlay.

Design des sujets :
- en-tête compact de la hauteur du QR : Note, Appréciation et identité sont
  alignées sur sa géométrie ; la classe forme un grand filigrane derrière le
  nom, le titre et la date ;
- chaque exercice dans une carte à coins arrondis avec ombre portée, badge
  numéroté coloré par difficulté (1 bleu -> 5 rouge), l'énoncé démarrant sur
  la même ligne que le badge ;
- zones de réponse ÉLÈVE en rouge saumon clair (dropout, supprimé avant OCR) ;
- bande de correction en pointillés gris sous chaque exercice : réservée à
  l'overlay, l'élève n'y écrit pas (distinction visuelle demandée) ;
- QCM compacts : cases en ligne, retour à la ligne automatique ;
- deux colonnes d'exercices, mise en page compacte.

La géométrie des 4 marqueurs est FIGÉE : worker_cv s'y réfère pour
l'homographie. Un seul QR (24 mm, haut droit) porte l'identité de page,
signée HMAC. Les 3 autres coins (TL/BL/BR, 11 mm) portent chacun un fiduciel
AprilTag (famille 16h5) dédié au SEUL placement géométrique (translation,
rotation, échelle) — un type de tag par coin, identique sur toutes les pages.
"""
from contextlib import contextmanager
import io
import itertools
import json
import math
import re
from contextvars import ContextVar
from datetime import date
from pathlib import Path

import cv2
import numpy as np
import qrcode
from reportlab.lib.colors import Color, HexColor, black, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont

from ..config import settings
from . import blocks, construction, datamatrix, exercise_gen, handwriting, scoring
from . import statement as statement_mod
from .runtime_settings import DEFAULT_TEMPLATES
from .security import is_code_page_id, printable_code

_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
_DYSLEXIC_FONTS = {
    "regular": "OpenDyslexic",
    "bold": "OpenDyslexic-Bold",
    "italic": "OpenDyslexic-Italic",
}
for _style, _filename in {
    "regular": "OpenDyslexic-Regular.ttf",
    "bold": "OpenDyslexic-Bold.ttf",
    "italic": "OpenDyslexic-Italic.ttf",
}.items():
    pdfmetrics.registerFont(TTFont(_DYSLEXIC_FONTS[_style], str(_FONT_DIR / _filename)))

# Phrase à trous MANUSCRITE (response_layout.style == "phrase") : la phrase est
# imprimée dans la police des copies simulées (Patrick Hand), en bleu, au corps
# d'une écriture d'élève — un chiffre mesure handwriting.DIGIT_H. Les trous sont
# de longs tirets saumon (couleur de dropout) à bouts ronds, sous la ligne, et non
# des cases : l'élève écrit AU-DESSUS du tiret, comme sur une phrase à compléter.
HAND_FONT = "PatrickHand"
pdfmetrics.registerFont(TTFont(HAND_FONT, str(_FONT_DIR / "PatrickHand-Regular.ttf")))
_HAND_FACE = pdfmetrics.getFont(HAND_FONT).face
HAND_FS = handwriting.DIGIT_H / ((getattr(_HAND_FACE, "capHeight", 0) or 661) / 1000)
HAND_INK = HexColor("#2F5FA7")                  # bleu imprimé de la phrase
HAND_LINE_H = 10 * (72.0 / 25.4)                # interligne : de la place pour écrire
HAND_BLANK_ASC = 6.2 * (72.0 / 25.4)            # zone d'écriture au-dessus de la ligne
HAND_BLANK_DESC = 2.4 * (72.0 / 25.4)
HAND_RULE_DROP = 1.0 * (72.0 / 25.4)            # le tiret passe sous la ligne de base
HAND_RULE_W = 0.75 * (72.0 / 25.4)              # épaisseur du tiret, bouts ronds

_USE_DYSLEXIC: ContextVar[bool] = ContextVar("pdf_use_dyslexic", default=False)
# Les métriques moyennes d'OpenDyslexic sont environ 15 % plus larges que
# celles d'Helvetica. Ce facteur conserve les retours à la ligne et donc la
# géométrie des cartes dans la très grande majorité des énoncés.
DYSLEXIC_FONT_SCALE = 0.85


def _font(style: str = "regular") -> str:
    if _USE_DYSLEXIC.get():
        return _DYSLEXIC_FONTS[style]
    return {"regular": "Helvetica", "bold": "Helvetica-Bold",
            "italic": "Helvetica-Oblique"}[style]


def _subject_font_size(size: float) -> float:
    return size * (DYSLEXIC_FONT_SCALE if _USE_DYSLEXIC.get() else 1.0)

PAGE_W, PAGE_H = A4  # 595.27 x 841.89 pt
MARGIN = 9 * mm
QR_MAIN = 24 * mm
HEADER_H = QR_MAIN
QR_MINI = 11 * mm
COL_GAP = 5 * mm

# fiduciels de placement (§5.4) : un type de tag AprilTag par coin, jamais
# réinterprété comme identité — seul le code de page (DataMatrix, ou QR sur les
# anciennes copies) porte le page_id signé. Les copies imprimées avant l'ajout
# du coin haut-droit n'ont que TL/BL/BR : la vision s'en accommode.
FIDUCIAL_DICT = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_16h5)
FIDUCIAL_IDS = {"TL": 0, "BL": 1, "BR": 2, "TR": 3}

DROPOUT = HexColor(settings.dropout_color)      # rouge saumon clair — élève
CARD_BORDER = HexColor("#C7CDD4")
CARD_SHADOW = Color(0.75, 0.77, 0.80, alpha=0.5)
DOTTED_GRAY = HexColor("#9AA3AC")               # pointillés — réservé overlay
TITLE_RULE = HexColor("#37474F")
DOT_ON = HexColor("#455A64")

# Badge de numéro d'exercice : la difficulté n'est plus affichée en clair
# (pastilles), elle EST la couleur du badge. Trois niveaux (§
# exercise_gen.DIFFICULTY_LEVELS), froid -> chaud, teintes assez foncées pour
# porter un numéro blanc lisible (le jaune franc ne le ferait pas).
DIFFICULTY_COLORS = {
    1: HexColor("#16A34A"),   # facile    — vert
    2: HexColor("#EA580C"),   # moyen     — orange
    3: HexColor("#DC2626"),   # difficile — rouge
}


def _level3(level) -> int:
    """Niveau borné à 1-3. Tolère une échelle 1-5 résiduelle (exercice de banque
    figé sur une copie AVANT la migration) en la repliant par la conversion
    partagée — jamais une seconde table de correspondance ici."""
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        return 2
    return exercise_gen.to_level3(lvl) if lvl > 3 else max(1, lvl)


# Couleur du badge numéroté d'un exercice. La difficulté n'est PLUS affichée
# sur les exercices ordinaires (demande utilisateur) : ils portent tous une
# teinte NEUTRE. Seuls les PROBLÈMES gardent une difficulté, en TROIS niveaux
# (facile / moyen / difficile), lue par CV sur la couleur du titre du manuel
# (cf. indigo_cv.DIFFICULTY_BY_LEVEL).
EXERCISE_BADGE = HexColor("#455A64")            # gris-bleu neutre (= DOT_ON)
PROBLEME_COLORS = {1: HexColor("#16803C"), 2: HexColor("#C75B12"), 3: HexColor("#20252B")}


def _probleme_color(level: int) -> Color:
    """Couleur d'un PROBLÈME selon sa difficulté (facile / moyen / difficile)."""
    return PROBLEME_COLORS[_level3(level)]


def _exercise_badge_color(level3: int, probleme: bool) -> Color:
    """Teinte du badge numéroté + des pastilles de sous-question : neutre pour un
    exercice ordinaire, graduée par difficulté (3 niveaux) pour un problème."""
    return _probleme_color(level3) if probleme else EXERCISE_BADGE

CARD_PAD = 2.6 * mm     # marge HORIZONTALE : fixe la largeur du texte, donc les coupes de lignes
# Marges VERTICALES de la carte. Elles ne touchent ni la largeur du texte ni le
# corps de police : les coupes de lignes de chaque carte restent identiques, seul
# le blanc autour du contenu se resserre (cf. docs/mise-en-page-sujets.md).
CARD_PAD_T = 1.8 * mm   # haut de la carte
CARD_PAD_M = 1.4 * mm   # entre l'énoncé et la zone de réponse (blanc sous un composite)
CARD_PAD_B = 1.6 * mm   # bas de la carte
# Bande de correction (réservée à l'overlay) : sa hauteur n'est plus figée, elle
# est ANTICIPÉE sur le TEXTE du corrigé de la banque (_correction_strip_layout)
# pour que l'overlay puisse l'imprimer en entier, jamais coupé. STRIP_MIN_H est
# le plancher (exercice sans corrigé, ou corrigé tenant sur une ligne courte).
STRIP_MIN_H = 5.5 * mm
STRIP_GAP = 0.3 * mm    # espace blanc visible entre la carte et sa bande de correction (rapproché)
# marge HAUTE fine (le corrigé colle à SA carte) et marge BASSE plus large (nette
# séparation d'avec la carte suivante) : le corrigé ne peut plus se confondre avec
# l'exercice du dessous. La marge basse effective = STRIP_PAD_BOT + GAP inter-carte.
STRIP_PAD_TOP = 0.8 * mm
STRIP_PAD_BOT = 1.6 * mm
STRIP_NOTE_W = 17 * mm  # réserve droite pour la note de barème (imprimée en gros/gras)
CORR_FS_DELTA = 1.0     # le corrigé s'imprime un cran plus petit que l'énoncé
FEEDBACK_MAX_LINES = 4  # une carte ne réserve jamais plus de 4 lignes de micro-correction
FEEDBACK_FIT_SLACK = 0.5 * mm
# Débord toléré d'une formule en ligne au-dessus ou au-dessous du texte, en part du
# corps : moins que l'interligne (2,2 pt), donc sans toucher la ligne voisine.
MATH_OVERHANG = 0.15

# --- modes de guide (§ assistants de création de sujet) ---------------------
# Les guides sont des ENCADRÉS intégrés à l'énoncé (lignes « {{aide}} », cf.
# services.statement.GUIDE_TOKEN) — plus une bande sous la carte, et plus
# jamais imprimés par l'overlay de correction. Deux modes, portés par
# item["guides"] et choisis dans l'assistant :
#   GUIDES_INCLUDE : les encadrés s'impriment là où l'énoncé les place ;
#   GUIDES_NONE    : ils sont retirés de l'énoncé AVANT la mise en page — la
#     carte rétrécit d'autant.
# La bande sous la carte ne porte plus que la note de barème (STRIP_MIN_H),
# que l'overlay imprime. Les anciennes valeurs « overlay » / « print » (sujets
# composés avant ce changement) se lisent « include ».
GUIDES_INCLUDE = "include"
GUIDES_NONE = "none"
RADIUS = 2.2 * mm
GAP = 1.8 * mm          # espace vertical entre deux cartes
COL_W = (PAGE_W - 2 * MARGIN - COL_GAP) / 2

# Deux mises en page cohabitent :
#   v1 — copies déjà imprimées : QR de 24 mm en haut à droite, bande d'en-tête de
#        24 mm (Note | Appréciation | Identité | QR), 3 fiduciels TL/BL/BR ;
#   v3 — copies actuelles (identifiant de page à 12 chiffres) : 4 fiduciels de
#        coin, DataMatrix de 8 rangées en bas à gauche, bande d'en-tête de 11 mm.
# L'overlay de correction rejoue la géométrie de la mise en page de CHAQUE page
# (cf. layout_of_page) : une copie imprimée en v1 se corrige toujours en v1.
LAYOUT_V1 = "v1"
LAYOUT_V3 = "v3"


def layout_of_page(page_id: str | None) -> str:
    """Mise en page d'une page imprimée, déduite de son identifiant."""
    return LAYOUT_V3 if is_code_page_id(page_id) else LAYOUT_V1


# --- v1 : bande de 24 mm réglée sur le QR --------------------------------
# En-tête en 4 zones horizontales, pleine hauteur, séparées par une gouttière
# (jamais contiguës : c'est le chevauchement identité/appréciation qu'on
# corrige) : Note (contrôle seul) | Appréciation (élastique) | Identité+méta
# (largeur FIXE, justifiée droite) | QR/fiduciels (inchangé).
#
# La largeur de la zone méta est fixe et NON déduite du texte : l'overlay de
# correction rejoue header_geometry() sans connaître le nom de l'élève, et
# doit retomber sur exactement les mêmes rects. C'est donc la taille du nom
# qui s'adapte à la zone (_fit_size), pas l'inverse.
NOTE_W = 20 * mm
META_W = 52 * mm
HEADER_GAP = 3 * mm       # gouttière entre deux zones voisines
HEADER_PAD_V = 0 * mm     # toutes les zones suivent exactement le carré QR
HEADER_LABEL_DY = 3.8 * mm  # ligne de base des libellés NOTE/APPRÉCIATION
QR_ZONE_W = QR_MAIN
# clearance du fiduciel TL (haut-gauche) : aucune zone ne doit le recouvrir
HEADER_LEFT = MARGIN + QR_MINI + 4 * mm


def _header_geometry_v1(assessment_type: str) -> dict:
    top = PAGE_H - MARGIN
    bottom = top - HEADER_H
    h = HEADER_H
    show_note = assessment_type == "control"
    qr_x = PAGE_W - MARGIN - QR_ZONE_W
    meta_x = qr_x - HEADER_GAP - META_W
    note_x = HEADER_LEFT
    note_w = NOTE_W if show_note else 0.0
    appreciation_x = note_x + (note_w + HEADER_GAP if show_note else 0.0)
    appreciation_w = meta_x - HEADER_GAP - appreciation_x
    return {
        "note": {"x": note_x, "y": bottom, "w": note_w, "h": h, "visible": show_note},
        "appreciation": {"x": appreciation_x, "y": bottom, "w": appreciation_w, "h": h},
        "meta": {"x": meta_x, "y": bottom, "w": META_W, "h": h},
        "qr": {"x": qr_x, "y": bottom, "w": QR_ZONE_W, "h": h},
    }


# --- v3 : bande de 11 mm, code en bas à gauche ----------------------------
BAND_H = QR_MINI                       # bande d'identité : la hauteur d'un fiduciel
# L'image d'un fiduciel porte une marge blanche (cf. _fiducial_image : 40 px sur 320) ;
# seul son carré NOIR compte à l'œil. Le DataMatrix s'aligne sur ce noir.
FID_INSET = QR_MINI * (40 / 320)       # 1,375 mm de blanc de chaque côté
FID_BLACK = QR_MINI - 2 * FID_INSET    # 8,25 mm : hauteur du carré noir
DM_ROWS = 8                            # 8 carrés sur la hauteur : lisibilité maximale
DM_COLS = 32                           # 20 chiffres (DataMatrix 8×32)
DM_MOD = FID_BLACK / DM_ROWS           # 1,03 mm par module
DM_W = DM_COLS * DM_MOD                # 33 mm
# en bas à GAUCHE, contre le fiduciel BL : loin de la manche d'un élève droitier
DM_X = MARGIN + QR_MINI - FID_INSET + 3 * mm
DM_Y = MARGIN + FID_INSET
TR_X = PAGE_W - MARGIN - QR_MINI       # fiduciel haut-droit
NOTE_W_V3 = 24 * mm
CLASS_W = 22 * mm                      # zone classe : largeur FIXE (l'overlay ne connaît pas le nom)
GOAL_VERDICT_W = 25 * mm               # réserve de l'overlay : « Objectif : pas encore »
GOAL_FS = 6.2                          # corps de la ligne d'objectif
GOAL_MIN_W = 30 * mm                   # en deçà, l'objectif n'est pas imprimé
REVANCHE_FS = 5.6
VANQUISHED_FS = 4.8                    # tient dans l'espace GAP entre deux cartes
FOLLOWUP_COLOR = HexColor("#1F7A74")   # revanche, objectif, erreur vaincue : jamais de rouge
LABEL_W = 56 * mm                      # « Correction — Nom » et « total brut → note »
DATE_RIGHT = TR_X - 3 * mm             # la date : bas de page, à droite, contre le fiduciel BR
# Plage « pipette » : une GRILLE de traits (verticaux + horizontaux) de la couleur de
# masquage, imprimée en bas de CHAQUE page, avec le même toner et la même épaisseur
# que les cadres de réponse. Un aplat n'est pas rendu comme un trait (imprimante,
# compression du scanner) : la grille reproduit ce que deviennent les cadres. À la
# lecture du scan, la vision règle le masque jusqu'à ce que les traits de la grille
# disparaissent complètement ; les cadres, de même nature, disparaissent alors aussi
# (cf. worker_cv.calibrate_dropout).
SWATCH_LINE_W = 0.9                        # pt : même épaisseur que les cadres de réponse
SWATCH_PITCH = 1.5 * mm
SWATCH_RIGHT = DATE_RIGHT - 23 * mm        # laisse la place de la date
SWATCH_W = 22 * mm
SWATCH_X = SWATCH_RIGHT - SWATCH_W
SWATCH_Y = MARGIN + FID_INSET              # même bas et même haut que le noir d'un fiduciel
SWATCH_H = FID_BLACK


def header_geometry(assessment_type: str, layout: str = LAYOUT_V3) -> dict:
    """Rects (x, y, w, h) de l'en-tête, partagés entre le sujet (_draw_header)
    et l'overlay de correction pour rester alignés physiquement (recalage par
    fiduciels). v3 : note | identité | libellé de correction | classe (plus de zone
    d'appréciation : seules les copies imprimées en v1 en ont une)."""
    if layout == LAYOUT_V1:
        return _header_geometry_v1(assessment_type)
    top = PAGE_H - MARGIN
    show_note = assessment_type == "control"
    note_x = HEADER_LEFT
    note_w = NOTE_W_V3 if show_note else 0.0
    id_x = note_x + (note_w + HEADER_GAP if show_note else 0.0)
    id_end = TR_X - 4 * mm
    cls_x = id_end - CLASS_W
    xe = cls_x - HEADER_GAP
    return {
        "note": {"x": note_x, "y": top - BAND_H, "w": note_w, "h": BAND_H, "visible": show_note},
        "meta": {"x": id_x, "y": top - BAND_H, "w": xe - id_x, "h": BAND_H},
        "klass": {"x": cls_x, "y": top - BAND_H, "w": CLASS_W, "h": BAND_H},
        # « Correction — Nom » : sur la ligne du nom, aligné à droite
        "label": {"x": xe - LABEL_W, "baseline": top - 9.4, "w": LABEL_W},
        # « 15 / 30 → 10 / 20 » : juste dessous, sur la ligne du titre
        "raw": {"x": xe - LABEL_W, "baseline": top - 18.6, "w": LABEL_W},
        # pages suivantes : même libellé, à droite de la ligne de rappel
        "label_run": {"x": xe - LABEL_W, "baseline": top - 8.5, "w": LABEL_W},
        # objectif du devoir (sujet individuel) : 3e ligne de la bande d'identité,
        # à droite ; l'overlay écrit son verdict dans la réserve `goal_verdict`
        "goal": {"x0": id_x + 0.5 * mm, "x1": xe - GOAL_VERDICT_W - 1 * mm,
                 "baseline": top - 27.4},
        "goal_verdict": {"x": xe - GOAL_VERDICT_W, "baseline": top - 27.4, "w": GOAL_VERDICT_W},
    }


def _qr_image(payload: str, box_size: int = 8) -> ImageReader:
    img = qrcode.make(payload, box_size=box_size, border=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def _fiducial_image(tag_id: int, side_px: int = 240, quiet_px: int = 40) -> ImageReader:
    """Tag AprilTag 16h5 avec zone blanche de garde (nécessaire au décodage)."""
    marker = cv2.aruco.generateImageMarker(FIDUCIAL_DICT, tag_id, side_px)
    padded = np.full((side_px + 2 * quiet_px, side_px + 2 * quiet_px), 255, dtype=np.uint8)
    padded[quiet_px:quiet_px + side_px, quiet_px:quiet_px + side_px] = marker
    ok, buf = cv2.imencode(".png", padded)
    return ImageReader(io.BytesIO(buf.tobytes()))


def _draw_datamatrix(c: canvas.Canvas, x: float, y: float, digits: str) -> None:
    """DataMatrix vectoriel (modules noirs fusionnés par rangée), coin bas-gauche en (x, y)."""
    matrix = datamatrix.encode_digits(digits)
    rows = len(matrix)
    c.setFillColor(black)
    for r, row in enumerate(matrix):
        y0 = y + (rows - 1 - r) * DM_MOD
        k = 0
        while k < len(row):
            if row[k]:
                j = k
                while j < len(row) and row[j]:
                    j += 1
                # léger recouvrement : aucun filet blanc entre modules voisins à l'écran
                c.rect(x + k * DM_MOD, y0 - 0.03, (j - k) * DM_MOD + 0.03, DM_MOD + 0.06, stroke=0, fill=1)
                k = j
            else:
                k += 1


def _draw_markers_v1(c: canvas.Canvas, page_payload: str):
    """Marqueurs des copies imprimées en v1 : QR principal signé de 24 mm (haut droit)
    + 3 fiduciels TL/BL/BR. Plus utilisé à l'impression ; conservé pour relire
    et tester les copies déjà imprimées."""
    c.drawImage(_qr_image(page_payload), PAGE_W - MARGIN - QR_MAIN, PAGE_H - MARGIN - QR_MAIN,
                QR_MAIN, QR_MAIN)
    for role, (x, y) in {
        "TL": (MARGIN, PAGE_H - MARGIN - QR_MINI),
        "BL": (MARGIN, MARGIN),
        "BR": (PAGE_W - MARGIN - QR_MINI, MARGIN),
    }.items():
        c.drawImage(_fiducial_image(FIDUCIAL_IDS[role]), x, y, QR_MINI, QR_MINI)


def _draw_markers(c: canvas.Canvas, page_payload: str):
    """4 fiduciels AprilTag de coin (placement, un type par coin, §5.4) + code de
    page DataMatrix (identité + clé de contrôle, bas gauche) + plage pipette de la
    couleur de masquage (bas, à droite du code). FIGÉ."""
    for role, (x, y) in {
        "TL": (MARGIN, PAGE_H - MARGIN - QR_MINI),
        "TR": (TR_X, PAGE_H - MARGIN - QR_MINI),
        "BL": (MARGIN, MARGIN),
        "BR": (PAGE_W - MARGIN - QR_MINI, MARGIN),
    }.items():
        c.drawImage(_fiducial_image(FIDUCIAL_IDS[role]), x, y, QR_MINI, QR_MINI)
    _draw_datamatrix(c, DM_X, DM_Y, printable_code(page_payload))
    _draw_swatch_grid(c)


def _draw_swatch_grid(c: canvas.Canvas):
    """Grille de la plage pipette : traits DROPOUT de l'épaisseur des cadres, pas
    SWATCH_PITCH, bords compris (lignes rentrées d'une demi-épaisseur)."""
    half = SWATCH_LINE_W / 2
    c.saveState()
    c.setStrokeColor(DROPOUT)
    c.setLineWidth(SWATCH_LINE_W)
    c.setLineCap(0)
    nx = max(1, round(SWATCH_W / SWATCH_PITCH))
    ny = max(1, round(SWATCH_H / SWATCH_PITCH))
    for i in range(nx + 1):
        x = SWATCH_X + half + i * (SWATCH_W - SWATCH_LINE_W) / nx
        c.line(x, SWATCH_Y, x, SWATCH_Y + SWATCH_H)
    for j in range(ny + 1):
        y = SWATCH_Y + half + j * (SWATCH_H - SWATCH_LINE_W) / ny
        c.line(SWATCH_X, y, SWATCH_X + SWATCH_W, y)
    c.restoreState()


BADGE_GAP = 1.8 * mm    # blanc entre le badge et le début de l'énoncé


def _badge_metrics(font_size: float) -> tuple[float, float, float]:
    """(largeur, hauteur, taille de police) du badge numéroté d'un exercice —
    dimensionné sur le corps de l'énoncé pour rester solidaire de la 1re ligne
    de texte quel que soit le gabarit."""
    badge_fs = max(6, font_size * 0.76)
    return (max(13.0, badge_fs + 4), badge_fs + 2.5, badge_fs)


def _badge_min_asc(font_size: float) -> float:
    """Ascendante minimale de la 1re ligne d'énoncé pour que le badge, centré
    sur la hauteur d'œil du texte, ne déborde pas au-dessus de la carte."""
    _bw, bh, _bfs = _badge_metrics(font_size)
    return font_size * 0.35 + bh / 2


def _draw_badge(c: canvas.Canvas, x: float, y_base: float, font_size: float,
                label: str, color: Color) -> float:
    """Pastille posée à gauche d'une ligne de texte, centrée sur sa hauteur
    d'œil. Retourne sa largeur.

    Deux usages, une seule forme — c'est voulu : le numéro de l'exercice en
    tête d'énoncé, et l'étiquette d'une sous-question (« a », « b »…) en tête
    de sa ligne. Les deux portent la couleur de DIFFICULTÉ de l'exercice, si
    bien qu'un coup d'œil rattache chaque sous-question à sa carte."""
    bw, bh, bfs = _badge_metrics(font_size)
    by = y_base + font_size * 0.35 - bh / 2
    c.setFillColor(Color(color.red, color.green, color.blue, alpha=0.10))
    c.roundRect(x, by, bw, bh, 0.65 * mm, stroke=0, fill=1)
    c.setFillColor(color)
    draw_bfs = _subject_font_size(bfs)
    c.setFont(_font("bold"), draw_bfs)
    c.drawCentredString(x + bw / 2, by + (bh - draw_bfs * 0.72) / 2, str(label))
    c.setFillColor(black)
    return bw


def _dotted(c: canvas.Canvas):
    c.setDash(1.6, 1.8)
    c.setStrokeColor(DOTTED_GRAY)
    c.setLineWidth(0.7)


def _solid(c: canvas.Canvas):
    c.setDash()


# ------------------------------------------------------------------- en-tête

def _fit_size(text: str, font: str, max_w: float, start: float,
              min_size: float) -> float:
    """Plus grande taille <= start telle que `text` tienne dans max_w."""
    size = start
    while size > min_size and stringWidth(text, font, size) > max_w:
        size -= 0.25
    return size


def header_info_line(info: dict | None) -> str:
    """« prof · matière · établissement » (professeur accompagné), sans ville."""
    if not info:
        return ""
    return " · ".join(v for v in (info.get("prof"), info.get("matiere"), info.get("ecole")) if v)


def _draw_header(c: canvas.Canvas, student_name: str, class_name: str, title: str,
                 assessment_type: str, the_date: str, tpl: dict | None = None,
                 info: dict | None = None, goal: str = ""):
    """Bande de 11 mm (la hauteur d'un fiduciel) : case Note vide en pointillés
    (contrôle) | élève, titre, professeur · matière · établissement | classe en
    grand. La date est au bas de la page (cf. _draw_page_date). Le libellé
    « Correction — Nom » et la note ne sont imprimés que par l'overlay, dans les
    zones réservées de header_geometry()."""
    tpl = tpl or DEFAULT_TEMPLATES["header"]
    accent = HexColor(tpl.get("accent", "#37474F"))
    geo = header_geometry(assessment_type)
    top = PAGE_H - MARGIN
    if geo["note"]["visible"]:
        g = geo["note"]
        _dotted(c)
        c.roundRect(g["x"], g["y"], g["w"], g["h"], 2 * mm)
        _solid(c)

    k = geo["klass"]
    cls = _pdf_safe(class_name)
    cfs = _fit_size(cls, _font("bold"), k["w"], _subject_font_size(22), _subject_font_size(11))
    c.setFillColor(HexColor("#37474F"))
    c.setFont(_font("bold"), cfs)
    c.drawRightString(k["x"] + k["w"], k["y"] + (k["h"] - cfs * 0.718) / 2, cls)

    m = geo["meta"]
    x0, x1 = m["x"] + 0.5 * mm, m["x"] + m["w"]
    name = _pdf_safe(student_name)
    nfs = _fit_size(name, _font("bold"), (x1 - x0) - LABEL_W - HEADER_GAP,
                    _subject_font_size(min(13.0, float(tpl.get("name_size", 13)))),
                    _subject_font_size(8.0))
    line = header_info_line(info)
    # Professeur autonome : pas de ligne « prof · matière · établissement ». Le bloc
    # nom + titre descend d'une demi-interligne pour occuper la bande sans blanc en bas.
    drop = 0.0 if line else (27.4 - 18.6) / 2
    c.setFillColor(black)
    c.setFont(_font("bold"), nfs)
    c.drawString(x0, top - 9.4 - drop, name)
    if title:
        t = _pdf_safe(title)
        tfs = _fit_size(t, _font("bold"), x1 - x0,
                        _subject_font_size(min(7.8, float(tpl.get("title_size", 8)))),
                        _subject_font_size(5.5))
        c.setFillColor(accent)
        c.setFont(_font("bold"), tfs)
        c.drawString(x0, top - 18.6 - drop, t)
    left_end = x0
    if line:
        t = _pdf_safe(line)
        ifs = _fit_size(t, _font(), x1 - x0, _subject_font_size(7.2), _subject_font_size(5.0))
        c.setFillColor(HexColor("#263238"))
        c.setFont(_font(), ifs)
        c.drawString(x0, top - 27.4, t)
        left_end = x0 + c.stringWidth(t, _font(), ifs)
    elif title:
        # sans ligne d'information, le titre descend jusqu'au-dessus de la 3e ligne
        left_end = x0 + c.stringWidth(t, _font("bold"), tfs)
    if goal:
        _draw_goal(c, goal, geo["goal"], left_end + 3 * mm)
    c.setFillColor(black)


def goal_fit(text: str, width: float, font: str | None = None) -> str:
    """L'objectif tronqué proprement (au mot, avec « … ») pour tenir dans `width`,
    ou "" s'il n'y a pas la place minimale."""
    font = font or _font()
    fs = _subject_font_size(GOAL_FS)
    if width < GOAL_MIN_W:
        return ""
    text = _pdf_safe(text)
    if stringWidth(text, font, fs) <= width:
        return text
    words = text.rstrip("»").rstrip().split(" ")
    while len(words) > 3:
        words.pop()
        cut = " ".join(words).rstrip(" ,;:«") + "… »"
        if stringWidth(cut, font, fs) <= width:
            return cut
    return ""


def _draw_goal(c: canvas.Canvas, goal: str, geo: dict, start_x: float) -> None:
    """Ligne « Ton objectif : … », alignée à droite sur la 3e ligne de la bande
    d'identité, sans rien déplacer : seule la place restante est utilisée."""
    x0 = max(geo["x0"], start_x)
    text = goal_fit(goal, geo["x1"] - x0)
    if not text:
        return
    c.setFillColor(FOLLOWUP_COLOR)
    c.setFont(_font(), _subject_font_size(GOAL_FS))
    c.drawRightString(geo["x1"], geo["baseline"], text)


def _draw_revanche_tag(c: canvas.Canvas, x: float, y_top: float, w: float) -> None:
    """« Revanche » posé sur le bord haut de la carte, à gauche : la carte garde
    exactement sa hauteur et son contenu, et la mention « Erreur vaincue » de la
    carte précédente (à droite, sous sa bande) ne la croise jamais."""
    label = "Revanche"
    fs = REVANCHE_FS
    tw = stringWidth(label, _font("bold"), fs)
    tx = x + 4 * mm
    c.setFillColor(white)
    c.rect(tx - 1.2, y_top - fs * 0.45, tw + 2.4, fs * 0.9, stroke=0, fill=1)
    c.setFillColor(FOLLOWUP_COLOR)
    c.setFont(_font("bold"), fs)
    c.drawString(tx, y_top - fs * 0.35, label)
    c.setFillColor(black)


def _draw_page_date(c: canvas.Canvas, the_date: str, tpl: dict | None = None) -> None:
    """Date du sujet, bas de page à droite (entre le code et le fiduciel BR)."""
    if not (tpl or DEFAULT_TEMPLATES["header"]).get("show_date", True):
        return
    c.setFont(_font(), _subject_font_size(9))
    c.setFillColor(HexColor("#4E5860"))
    c.drawRightString(DATE_RIGHT, DM_Y + (FID_BLACK - 9 * 0.72) / 2, _pdf_safe(the_date))
    c.setFillColor(black)


def _draw_running_line(c: canvas.Canvas, student_name: str, class_name: str, title: str,
                       page_no: int) -> None:
    """Pages suivantes : une ligne de rappel (élève · classe · titre — page n) dans
    la bande haute, pour qu'une feuille égarée se rattache à sa copie."""
    x = MARGIN + QR_MINI + 4 * mm
    end = header_geometry("control")["label_run"]["x"] - 3 * mm
    text = _pdf_safe(f"{student_name} · {class_name} · {title}  —  page {page_no}")
    fs = _fit_size(text, _font(), end - x, _subject_font_size(7.0), _subject_font_size(5.0))
    c.setFont(_font(), fs)
    c.setFillColor(HexColor("#6A737C"))
    c.drawString(x, PAGE_H - MARGIN - 6.0 * mm, text)
    c.setFillColor(black)


# --------------------------------------------------------------- exercices

def _wrap(text: str, width_pt: float, font_size: int) -> list[str]:
    max_chars = max(10, int(width_pt / (font_size * 0.5)))
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


# ------------------------------------------------------- mise en forme maths
# Contrat exgen-3 : les textes (énoncés, corrections, guides) contiennent des
# spans $...$ en LaTeX validé (mathrender). Chaque span est rasterisé en PNG
# haute résolution (mathtext, cache disque) et posé sur la ligne de base du
# texte — mêmes formules à l'écran (KaTeX) et sur papier.

# « œ » et « Œ » restent : WinAnsi (Helvetica) et OpenDyslexic ont ces glyphes.
_PDF_CHAR_MAP = {
    "\u2192": "->", "\u21d2": "=>", "\u2264": "<=", "\u2265": ">=",
    "\u2260": "!=", "\u2026": "...",
    "\u00a0": " ", "\u202f": " ", "\u2212": "-", "\u2013": "-",
}


def _pdf_safe(s: str) -> str:
    """Texte encodable en WinAnsi (Helvetica) — jamais de glyphe manquant."""
    for k, v in _PDF_CHAR_MAP.items():
        s = s.replace(k, v)
    return s.encode("cp1252", errors="replace").decode("cp1252")


def _math_image(latex: str, fs: float):
    """(ImageReader, w_pt, h_pt, depth_pt) d'un span LaTeX, ou None si invalide."""
    from . import mathrender
    try:
        png, w, h, d = mathrender.render_math_png(latex, fs)
    except Exception:
        return None
    return (ImageReader(io.BytesIO(png)), w, h, d)


_LEGACY_FRAC_RE = re.compile(r"(?<![\w/])(\d+)\s*/\s*(\d+)(?![\w/])")


def _legacy_to_tagged(statement: str) -> str:
    """Compatibilité générateurs builtin : « Calculer : 3/4 + 5/6 = ? » sans
    balisage $ est converti vers le contrat balisé (fractions empilées).

    Réservé aux énoncés d'UNE ligne, qui sont sa seule provenance : le motif
    « consigne : tout le reste » n'a aucun sens sur un énoncé mis en lignes, où
    le « : » est celui d'une énumération et non celui d'un calcul isolé."""
    if "$" in statement or ":" not in statement or "\n" in statement:
        return statement
    head, tail = statement.split(":", 1)
    tail = tail.strip().rstrip("?").rstrip().rstrip("=").rstrip()
    if not tail or not any(ch.isdigit() for ch in tail) or len(tail) > 80:
        return statement
    from . import mathrender
    latex = _LEGACY_FRAC_RE.sub(r"\\dfrac{\1}{\2}", tail).replace("*", r" \times ")
    if mathrender.sanitize_latex(latex) is None:
        return statement
    return f"{head.strip()} : ${latex}$"


BLANK_TOKEN = statement_mod.BLANK_TOKEN
# Case à remplir : 20 x 8 mm, dimension d'écriture manuscrite d'élève de
# collège — c'est une contrainte physique (la main), pas une proportion du
# corps de texte : elle ne suit donc PAS font_size. C'est au contraire le
# texte qui grossit (BLANK_FONT_BOOST) pour rester en rapport avec sa case —
# mais LIGNE PAR LIGNE, jamais tout l'énoncé : le contexte et la consigne
# restent au corps du gabarit (c'est la taille « habituelle », celle que
# l'enseignant a réglée), seules les phrases qui portent réellement une case
# grandissent avec elle.
BLANK_W = 20 * mm
BLANK_H = 8 * mm
# Une fraction manuscrite occupe deux étages (numérateur/dénominateur) : toutes
# les zones qui en attendent une gagnent exactement 3 mm en hauteur.
FRACTION_EXTRA_H = 3 * mm
BLANK_FONT_BOOST = 2.0
# Deux variantes de case, choisies par services.indigo_fields selon la réponse
# attendue (cf. statement.MINI_TOKEN / WIDE_TOKEN) :
# - MINI : 9 x 7 mm, deux chiffres — réservée à un trou d'ÉQUATION À TROUS
#   (case collée à une formule). La case elle-même reste petite (contrainte
#   physique), mais le CORPS DE TEXTE de sa ligne grandit comme pour une case
#   standard (has_answer_field ne distingue plus les tailles) : une même phrase
#   ne mélange jamais deux corps de police selon la case qu'elle porte ;
# - RIGHT : case standard (hauteur BLANK_H) qui s'ÉTIRE jusqu'au bord droit de la
#   colonne pour maximiser la place. Sa largeur n'est pas fixe : elle est calée à
#   la mise en page (_rich_layout) sur l'espace restant de sa ligne, avec un
#   minimum de sécurité MIN_RIGHT_BLANK_W (sinon le repli met une case ridicule).
MINI_BLANK_W = 9 * mm
MINI_BLANK_H = 7 * mm
MIN_RIGHT_BLANK_W = 22 * mm
MINI_TOKEN = statement_mod.MINI_TOKEN
WIDE_TOKEN = statement_mod.WIDE_TOKEN


def _zone_font_size(response_type: str, font_size: float) -> float:
    """Corps de texte de la ZONE de réponse. Seul table_fill s'écarte du
    gabarit : ses libellés de ligne SONT les phrases à trous (« a. 7 × 8 = »),
    ils suivent donc le corps agrandi des cases — exactement comme les phrases
    à trous d'un énoncé, dont ils ne sont que la version en grille."""
    return font_size + BLANK_FONT_BOOST if response_type == "table_fill" else font_size


def _seg_font(seg: tuple) -> str:
    """Police d'un segment de mot : le gras est porté par le segment lui-même
    (cf. _paragraph_segs), pour que la MESURE et le DESSIN emploient la même."""
    if seg[2] == "hand":
        return HAND_FONT
    return _font("bold" if seg[2] else "regular")


def _seg_w(seg: tuple, fs: float) -> float:
    if seg[0] == "word":
        # la taille d'une écriture ne se corrige pas pour la dyslexie
        return stringWidth(seg[1], _seg_font(seg),
                           fs if seg[2] == "hand" else _subject_font_size(fs))
    if seg[0] == "blank":
        return seg[1]
    return seg[2]


def _seg_glue(seg: tuple) -> bool:
    return bool(seg[-1])


_FIELD_SIZE: ContextVar[tuple[float, float] | None] = ContextVar("answer_field_size", default=None)
_FIELD_CENTER: ContextVar[bool] = ContextVar("answer_field_center", default=False)
# Largeur (pt) de chaque trou d'une phrase manuscrite, dans l'ordre de lecture ;
# None = style désactivé. Même contrat que _FIELD_SIZE : posé par _exercise_layout.
_PHRASE_STYLE: ContextVar[list[float] | None] = ContextVar("phrase_style", default=None)


def _blank_seg(kind: str, fs: float, glue: bool, extra_h: float = 0.0) -> tuple:
    """Segment de case selon sa variante (cf. statement tokens). Format :
    ("blank", w, asc, desc, kind, glue). Pour "right", `w` est un MINIMUM que la
    mise en page étirera ensuite jusqu'au bord de colonne."""
    desc = fs * 0.24
    natural = _FIELD_SIZE.get()
    if natural is not None:
        return ("blank", natural[0], natural[1] - desc, desc, "normal", glue)
    if kind == "mini":
        return ("blank", MINI_BLANK_W, MINI_BLANK_H + extra_h - desc,
                desc, "mini", glue)
    if kind == "right":
        return ("blank", MIN_RIGHT_BLANK_W, BLANK_H + extra_h - desc,
                desc, "right", glue)
    return ("blank", BLANK_W, BLANK_H + extra_h - desc, desc, "normal", glue)


# Marques privées de rendu : elles préservent la variante de largeur tout en
# transportant l'information « réponse fractionnaire ». Elles ne sont jamais
# stockées en banque et sont ajoutées après la normalisation de l'énoncé.
_TALL_NORMAL_TOKEN = "{{blank_tall}}"
_TALL_RIGHT_TOKEN = "{{blank_right_tall}}"
_TALL_MINI_TOKEN = "{{mini_tall}}"
_TALL_TOKEN_BY_PUBLIC = {
    BLANK_TOKEN: _TALL_NORMAL_TOKEN,
    WIDE_TOKEN: _TALL_RIGHT_TOKEN,
    MINI_TOKEN: _TALL_MINI_TOKEN,
}
# Marque PRIVÉE de rendu d'un trou de phrase manuscrite : « {{blank_hand_NNN}} »,
# NNN = largeur en dixièmes de mm (cf. _mark_phrase_blanks). Jamais stockée.
_HAND_BLANK_RE = re.compile(r"\{\{blank_hand_(\d+)\}\}")
_ANSWER_SPLIT = re.compile(
    r"(\{\{blank_hand_\d+\}\}|\{\{blank_right_tall\}\}|\{\{blank_tall\}\}|\{\{mini_tall\}\}|"
    r"\{\{blank_right\}\}|\{\{blank\}\}|\{\{mini\}\})")
_PUBLIC_ANSWER_RE = re.compile(
    r"(\{\{blank_right\}\}|\{\{blank\}\}|\{\{mini\}\})")
_ANY_ANSWER_RE = re.compile(
    r"(\{\{blank_right_tall\}\}|\{\{blank_tall\}\}|\{\{mini_tall\}\}|"
    r"\{\{blank_right\}\}|\{\{blank\}\}|\{\{mini\}\})")
_TOKEN_KIND = {
    WIDE_TOKEN: ("right", 0.0), BLANK_TOKEN: ("normal", 0.0),
    MINI_TOKEN: ("mini", 0.0),
    _TALL_RIGHT_TOKEN: ("right", FRACTION_EXTRA_H),
    _TALL_NORMAL_TOKEN: ("normal", FRACTION_EXTRA_H),
    _TALL_MINI_TOKEN: ("mini", FRACTION_EXTRA_H),
}


def _mark_fraction_blanks(text: str, indices: set[int] | None) -> str:
    """Marque uniquement les cases dont la réponse attendue est une fraction.

    Le rang suit l'ordre de lecture des marqueurs dans l'énoncé, comme
    l'appariement OCR des multi_blank.
    """
    if not indices:
        return text
    rank = -1

    def repl(match: re.Match) -> str:
        nonlocal rank
        rank += 1
        token = match.group(0)
        return _TALL_TOKEN_BY_PUBLIC[token] if rank in indices else token

    return _PUBLIC_ANSWER_RE.sub(repl, text)


def _mark_phrase_blanks(text: str) -> str:
    """Phrase manuscrite : chaque trou reçoit sa LARGEUR, celle de sa réponse
    attendue écrite à la main (même règle que les autres cases). Le rang suit
    l'ordre de lecture des marqueurs, comme l'appariement OCR des multi_blank."""
    widths = _PHRASE_STYLE.get()
    if widths is None:
        return text
    rank = -1

    def repl(match: re.Match) -> str:
        nonlocal rank
        rank += 1
        w = widths[rank] if rank < len(widths) else (widths[-1] if widths else BLANK_W)
        return "{{blank_hand_%d}}" % round(w / mm * 10)

    marked = _ANY_ANSWER_RE.sub(repl, text)
    # l'indice « (cueillir) » reste collé à son trou : jamais seul en début de ligne
    return re.sub(r"(\{\{blank_hand_\d+\}\}) \(", "\\1\u00a0(", marked)


def _hand_safe(s: str) -> str:
    """Texte sans glyphe manquant dans Patrick Hand (jamais de carré vide)."""
    for k, v in _PDF_CHAR_MAP.items():
        s = s.replace(k, v)
    s = s.replace("\u202f", "\u00a0")
    cmap = _HAND_FACE.charToGlyph
    return "".join(ch if ord(ch) in cmap else "?" for ch in s)


def _hand_math(content: str) -> str | None:
    """Une formule SIMPLE s'écrit comme l'élève l'écrirait (AC², 3/4, √5) : en
    police manuscrite. Une formule qui demande une vraie composition reste une
    image, rendue à la même taille."""
    text = handwriting.plain(f"${content}$")
    if not text or re.search(r"[\\{}^_]", text) or text.count("/") > 1:
        return None
    return _hand_safe(text)


def _has_render_answer_field(text: str) -> bool:
    return bool(_HAND_BLANK_RE.search(text or "")) or statement_mod.has_answer_field(text) or any(
        token in (text or "") for token in _TOKEN_KIND if token not in statement_mod.ANSWER_TOKENS)


# Espaces qui autorisent une coupure de ligne ; les insécables (NBSP, espace
# fine insécable) n'en font pas partie — cf. services/typography.
_BREAKING = " \t\n"
_NOBREAK = "  "
_BREAK_SPACE = re.compile(r"[ \t\n]+")
_CLOSING_PUNCT = ("?", "!", ";", ":", "»")


def _paragraph_segs(text: str, fs: float, math_fs: float, hand: bool = False) -> list[tuple]:
    """Segments d'UNE ligne logique d'énoncé (elle peut encore se replier sur
    plusieurs lignes de rendu). seg = ("word", texte, gras, glue) |
    ("math", img, w, h, d, glue) | ("blank", w, asc, desc, kind, glue) ; glue =
    collé au segment précédent SANS espace (ponctuation après une formule, etc.).

    Le GRAS (`**...**`, cf. services/blocks) vit au niveau du MOT et pas de la
    ligne : « **Vrai ou faux ?** Coche… » n'a qu'une partie en gras. Il voyage
    donc dans le segment, et la glue reste en DERNIÈRE position (contrat de
    `_seg_glue`, partagé par les trois formes de segment)."""
    from . import mathrender
    segs: list[tuple] = []
    prev_no_space = False  # le flux précédent se termine sans espace

    def _emit_words(part: str, bold: bool) -> None:
        # Seules les espaces ORDINAIRES coupent : une insécable (services/
        # typography — « Combien ? », « 5 cm », « $x$ ; $y$ ») soude ses deux
        # voisins en un seul mot, dessiné avec une espace. Portée en tête du
        # morceau, elle devient l'espace de tête d'un mot COLLÉ au segment
        # précédent (formule, case) : le « ? » ne part jamais seul à la ligne.
        nonlocal prev_no_space
        if hand:
            bold = "hand"       # le « gras » du segment devient sa police (cf. _seg_font)
        words = [(_hand_safe(w) if hand else _pdf_safe(w)) for w in _BREAK_SPACE.split(part) if w]
        leading_ws = part[:1] in _BREAKING
        for j, w in enumerate(words):
            # « ? » seul : espace ordinaire d'un texte non typographié (brouillon,
            # ancien exercice). Il reste soudé à ce qui précède, comme une insécable.
            if w in _CLOSING_PUNCT and segs:
                segs.append(("word", "\u00a0" + w, bold, True))
                continue
            segs.append(("word", w, bold,
                         j == 0 and not leading_ws and prev_no_space and bool(segs)))
        if words:
            prev_no_space = part[-1:] not in _BREAKING
        elif part:
            prev_no_space = False

    # Le gras se résout AVANT les formules : « **Prix : $3$ €** » a ses deux
    # marques de part et d'autre d'un span, et les chercher après le découpage
    # mathématique les laisserait orphelines — donc imprimées telles quelles.
    for part, bold in blocks.split_bold(text or ""):
        for content, is_math in mathrender.split_math_spans(part):
            if is_math:
                # Un angle numérique isolé se compose avec la police du texte :
                # le degré reste solidaire du nombre et de la ponctuation.
                angle = re.fullmatch(r"\s*([+-]?\d+(?:(?:\{,\}|[,.])\d+)?)\s*\^\s*(?:\{\s*\\circ\s*\}|\\circ)\s*", content)
                if angle:
                    _emit_words(angle.group(1).replace("{,}", ",") + "°", bold)
                    prev_no_space = True
                    continue
                if hand and (written := _hand_math(content)) is not None:
                    _emit_words(written, bold)
                    prev_no_space = True
                    continue
                im = _math_image(content, math_fs)
                if im is not None:
                    segs.append(("math", *im, prev_no_space and bool(segs)))
                else:  # repli : texte aplati, jamais de LaTeX brut imprimé
                    for j, w in enumerate(_pdf_safe(mathrender.strip_math(f"${content}$")).split()):
                        segs.append(("word", w, bold,
                                     j == 0 and prev_no_space and bool(segs)))
                prev_no_space = True
            elif _has_render_answer_field(content):
                # découpe en gardant chaque marque de case (blank / blank_right / mini)
                for piece in _ANSWER_SPLIT.split(content):
                    spec = _TOKEN_KIND.get(piece)
                    hand_blank = _HAND_BLANK_RE.fullmatch(piece)
                    if hand_blank:
                        w = int(hand_blank.group(1)) / 10 * mm
                        # « l'{{blank}} » : l'apostrophe colle au trou, sans espace
                        segs.append(("blank", w, HAND_BLANK_ASC, HAND_BLANK_DESC, "phrase",
                                     prev_no_space and bool(segs)))
                        prev_no_space = False
                    elif spec is not None:
                        kind, extra_h = spec
                        segs.append(_blank_seg(kind, fs, False, extra_h))
                        prev_no_space = False
                    elif piece and piece[:1] not in _BREAKING and segs \
                            and segs[-1][0] == "blank":
                        # ponctuation collée à une case (« {{blank}}. ») :
                        # soudée à la case, avec l'espace qui l'en sépare
                        # à l'œil — jamais en tête de la ligne suivante
                        prev_no_space = True
                        _emit_words(piece if (piece[:1] in _NOBREAK or (hand and piece[:1] in ".,)")) else " " + piece, bold)
                    else:
                        _emit_words(piece, bold)
            else:
                _emit_words(content, bold)
    return segs


# ---------------------------------------------- tableaux et séries d'un énoncé
# Deux blocs d'énoncé ne sont pas du texte au fil (cf. services/blocks) et ont
# leur propre géométrie. Elle est mesurée ICI, dans le même passage que le
# texte : ce sont les mêmes hauteurs qui décident du remplissage des pages
# (pages_needed), donc mesurer ailleurs qu'on ne dessine se paierait en cartes
# qui débordent.
_TBL_PAD_X = 1.3 * mm          # marge intérieure gauche/droite d'une cellule
_TBL_PAD_Y = 0.8 * mm          # marge intérieure haut/bas
_TBL_GAP = 1.2 * mm            # air au-dessus et en dessous du tableau
_TBL_MIN_COL = 6.5 * mm        # une colonne ne descend jamais sous cette largeur
_SERIES_GAP_X = 2.4 * mm       # air minimal entre deux valeurs d'une série
_SERIES_GAP_Y = 0.9 * mm       # air entre deux lignes de valeurs
_SERIES_PAD_Y = 0.8 * mm       # air au-dessus et en dessous de la série


# Marge de repli des lignes (pt) : la largeur d'une ligne est une SOMME de
# segments, la largeur naturelle d'un libellé la même somme calculée ailleurs —
# sans tolérance, un libellé posé dans une colonne à sa juste largeur
# (« Marron en A » dans un points-à-relier) passait à la ligne sur un 1e-14.
WRAP_EPS = 0.5


def _natural_w(text: str, fs: float) -> float:
    """Largeur du texte s'il ne se repliait jamais (besoin d'une colonne)."""
    lay = _rich_layout(text, 10_000.0, fs, parse_blocks=False)
    return max((ln["w"] for ln in lay["lines"]), default=0.0)


def _unbreakable_w(text: str, fs: float) -> float:
    """Largeur du plus large élément insécable (mot, formule) : c'est le
    plancher en dessous duquel rétrécir une colonne ne gagne plus rien."""
    return max((_seg_w(seg, fs) for seg in _paragraph_segs(text, fs, fs)),
               default=0.0)


def _fit_widths(nat: list[float], floors: list[float], avail: float) -> list[float]:
    """Largeurs de colonnes ajustées au contenu, bornées par `avail`.

    Tant que le naturel tient, on le garde tel quel — un petit tableau reste
    petit (et sera centré) plutôt qu'étiré sur toute la carte. Sinon chaque
    colonne descend à son plancher insécable, et le reste de la place se répartit
    au prorata de ce qui MANQUE encore à chacune : la colonne d'étiquettes large
    récupère plus que la colonne de nombres, au lieu d'un rabot uniforme."""
    if sum(nat) <= avail:
        return list(nat)
    floors = [min(f, avail / max(1, len(nat))) for f in floors]
    room = avail - sum(floors)
    if room <= 0:                       # planchers déjà trop larges : rabot final
        scale = avail / sum(floors) if sum(floors) else 1.0
        return [f * scale for f in floors]
    need = [max(0.0, n - f) for n, f in zip(nat, floors)]
    total = sum(need)
    if total <= 0:
        return floors
    return [f + room * d / total for f, d in zip(floors, need)]


def _table_entry(block: "blocks.Block", avail: float, fs: float,
                 math_fs: float | None) -> dict:
    """Ligne de layout d'un TABLEAU de données (cf. services/blocks).

    Colonnes ajustées au contenu, cellules centrées horizontalement ET
    verticalement, en-tête en gras sur fond léger. Le tableau ne s'étire jamais
    au-delà de son besoin : plus étroit que la carte, il est centré dedans."""
    # L'en-tête s'imprime en gras, et c'est le MÊME balisage `**` que partout
    # ailleurs qui le porte : mesurer en romain ce qu'on dessine en gras, c'est
    # une colonne trop étroite et un libellé qui déborde sur sa voisine.
    rows = [[f"**{blocks.strip_bold(cell)}**" if (block.header and r == 0 and cell.strip())
             else cell for cell in row]
            for r, row in enumerate(block.rows)]
    ncols = max(len(r) for r in rows)
    pad = 2 * _TBL_PAD_X
    nat = [max(_natural_w(row[j], fs) for row in rows) + pad for j in range(ncols)]
    floors = [max(_unbreakable_w(row[j], fs) for row in rows) + pad
              for j in range(ncols)]
    floors = [max(_TBL_MIN_COL, f) for f in floors]
    # Colonnes de données égales si la place le permet ; la première, qui porte
    # souvent les libellés, garde sa largeur.
    if ncols >= 2:
        data_w = max(nat[1:])
        if nat[0] + data_w * (ncols - 1) <= avail:
            nat = [nat[0]] + [data_w] * (ncols - 1)
    cols = _fit_widths(nat, floors, avail)

    laid: list[dict] = []
    for r, row in enumerate(rows):
        cells = [_rich_layout(row[j], max(1.0, cols[j] - pad), fs,
                              math_fs=math_fs, parse_blocks=False)
                 for j in range(ncols)]
        h = max((cell["height"] for cell in cells), default=0.0) + 2 * _TBL_PAD_Y
        laid.append({"cells": cells, "h": max(h, fs + 2 * _TBL_PAD_Y),
                     "header": block.header and r == 0})
    total_w = sum(cols)
    total_h = sum(r["h"] for r in laid) + 2 * _TBL_GAP
    return {"segs": [], "asc": total_h, "desc": 0.0, "h": total_h, "fs": fs,
            "indent": 0.0, "w": total_w, "badge": None, "badge_x": 0.0,
            "badge_color": None,
            "table": {"cols": cols, "rows": laid, "gap": _TBL_GAP}}


def _series_entry(items: list[str], avail: float, fs: float,
                  math_fs: float | None, indent: float) -> dict:
    """Ligne de layout d'une SÉRIE de valeurs : une grille sans filets.

    Le nombre de colonnes est mesuré, jamais deviné : on prend le plus grand qui
    tienne, puis on le RÉÉQUILIBRE sur le nombre de lignes obtenu — sans quoi
    neuf valeurs sur huit colonnes laisseraient une dernière ligne à une seule
    valeur. Chaque valeur est centrée dans sa colonne, toutes de même largeur :
    les unités s'alignent en colonne et la série se lit d'un coup d'œil."""
    step = max((_natural_w(it, fs) for it in items), default=0.0) + _SERIES_GAP_X
    fit = max(1, int(avail // step)) if step > 0 else 1
    ncols = max(1, min(len(items), fit))
    nrows = max(1, -(-len(items) // ncols))
    ncols = max(1, -(-len(items) // nrows))          # rééquilibrage
    col_w = avail / ncols
    cells = [_rich_layout(it, max(1.0, col_w), fs, math_fs=math_fs,
                          parse_blocks=False) for it in items]
    row_h = max((c["height"] for c in cells), default=fs) + _SERIES_GAP_Y
    total_h = row_h * nrows + 2 * _SERIES_PAD_Y
    return {"segs": [], "asc": total_h, "desc": 0.0, "h": total_h, "fs": fs,
            "indent": indent, "w": avail, "badge": None, "badge_x": 0.0,
            "badge_color": None,
            "series": {"cols": ncols, "col_w": col_w, "row_h": row_h,
                       "cells": cells, "pad": _SERIES_PAD_Y}}


# Encadré GUIDE intégré à l'énoncé (cf. statement.GUIDE_TOKEN) : fond jaune
# clair, liseré ambre, pictogramme « ampoule » à gauche. L'élève doit y lire
# d'un coup d'œil « ceci est une aide », jamais une consigne ni une question.
GUIDE_BOX_BG = Color(1.0, 0.957, 0.761)          # #FFF4C2
GUIDE_BOX_RULE = Color(0.894, 0.706, 0.176)      # ambre
GUIDE_BOX_TEXT = Color(0.30, 0.23, 0.02)
GUIDE_ICON_W = 5.2 * mm
_GUIDE_PAD_X = 1.6 * mm
_GUIDE_PAD_Y = 0.8 * mm
_GUIDE_GAP = 0.5 * mm                            # au-dessus ET en dessous de l'encadré


def _guide_entry(block: "blocks.Block", avail: float, fs: float,
                 math_fs: float | None, indent: float) -> dict:
    """Ligne de layout d'un ENCADRÉ GUIDE : sa hauteur (texte replié + marges)
    est mesurée ici, donc comptée dans la carte comme n'importe quelle ligne —
    le bin-packing des pages reste juste."""
    g_fs = max(6.5, fs - 0.5)
    inner_w = max(1.0, avail - GUIDE_ICON_W - 2 * _GUIDE_PAD_X)
    lay = _rich_layout(block.text, inner_w, g_fs,
                       math_fs=(math_fs - 0.5) if math_fs else None,
                       parse_blocks=False)
    box_h = max(lay["height"], GUIDE_ICON_W * 0.8) + 2 * _GUIDE_PAD_Y
    total_h = box_h + 2 * _GUIDE_GAP
    first_asc = lay["lines"][0]["asc"] if lay["lines"] else g_fs * 0.78
    return {"segs": [], "asc": total_h, "desc": 0.0, "h": total_h, "fs": fs,
            "indent": indent, "w": avail, "badge": None, "badge_x": 0.0,
            "badge_color": None,
            # un énoncé qui s'ouvre sur un encadré : le numéro de la carte
            # s'aligne sur la 1re ligne DU GUIDE, pas sous l'encadré entier
            "badge_asc": _GUIDE_GAP + _GUIDE_PAD_Y + first_asc,
            "guide": {"lay": lay, "w": avail, "box_h": box_h}}


def _draw_bulb(c: canvas.Canvas, cx: float, cy: float, size: float) -> None:
    """Pictogramme « ampoule » vectoriel (aide), centré en (cx, cy)."""
    r = size * 0.30
    c.saveState()
    c.setStrokeColor(GUIDE_BOX_RULE)
    c.setFillColor(Color(1.0, 0.86, 0.35))
    c.setLineWidth(0.6)
    c.circle(cx, cy + r * 0.35, r, stroke=1, fill=1)
    # culot
    c.setFillColor(GUIDE_BOX_RULE)
    c.rect(cx - r * 0.45, cy - r * 1.05, r * 0.9, r * 0.45, stroke=0, fill=1)
    c.rect(cx - r * 0.32, cy - r * 1.3, r * 0.64, r * 0.2, stroke=0, fill=1)
    # rayons
    c.setLineWidth(0.5)
    for dx, dy in ((0, 1), (0.8, 0.6), (-0.8, 0.6), (1, 0.05), (-1, 0.05)):
        x0, y0 = cx + dx * r * 1.35, cy + r * 0.35 + dy * r * 1.35
        x1, y1 = cx + dx * r * 1.75, cy + r * 0.35 + dy * r * 1.75
        c.line(x0, y0, x1, y1)
    c.restoreState()


def _draw_guide_block(c: canvas.Canvas, x: float, y_top: float, line: dict,
                      font: str | None) -> None:
    g = line["guide"]
    top = y_top - _GUIDE_GAP
    w, h = g["w"], g["box_h"]
    c.saveState()
    c.setFillColor(GUIDE_BOX_BG)
    c.setStrokeColor(GUIDE_BOX_RULE)
    c.setLineWidth(0.6)
    c.roundRect(x, top - h, w, h, 1.2 * mm, stroke=1, fill=1)
    c.restoreState()
    _draw_bulb(c, x + _GUIDE_PAD_X + GUIDE_ICON_W / 2 - 0.6 * mm,
               top - _GUIDE_PAD_Y - GUIDE_ICON_W * 0.42, GUIDE_ICON_W * 0.9)
    text_top = top - _GUIDE_PAD_Y - max(0.0, (h - 2 * _GUIDE_PAD_Y - g["lay"]["height"]) / 2)
    _draw_rich(c, x + GUIDE_ICON_W + _GUIDE_PAD_X, text_top, g["lay"],
               color=GUIDE_BOX_TEXT, font=font)


# Fin de phrase qui porte une case : la case, puis au plus une unité et la ponctuation.
_FINAL_BLANK_RE = re.compile(r"^(.*\S)\s*(\{\{[a-z_]+\}\}[^{}$]{0,20})$", re.DOTALL)


def _detach_final_blank(para: str, avail: float, fs: float, blank_fs: float | None,
                        math_fs: float | None) -> tuple[str, str] | None:
    """(phrase, case) si `para` finit par une case après une phrase complète, ou par une
    case dans une phrase qui se replie. Sinon None : une amorce courte (« $x =$ … »)
    garde sa case en bout de ligne, aucun interligne à abîmer."""
    if not _has_render_answer_field(para):
        return None
    match = _FINAL_BLANK_RE.match(para.strip())
    if not match or _has_render_answer_field(match.group(1)):
        return None
    if not _has_render_answer_field(match.group(2).split("}}")[0] + "}}"):
        return None
    if match.group(1).rstrip()[-1:] in "?.!":
        return match.group(1), match.group(2)
    body_fs = blank_fs or fs
    natural = sum(_seg_w(seg, body_fs) for seg in _paragraph_segs(para, body_fs, math_fs or body_fs))
    spaces = len(para.split()) * stringWidth(" ", _font(), _subject_font_size(body_fs))
    if natural + spaces <= avail + WRAP_EPS:
        return None
    return match.group(1), match.group(2)


def _rich_layout(text: str, width: float, fs: float, math_fs: float | None = None,
                 first_indent: float = 0.0, first_min_asc: float = 0.0,
                 blank_fs: float | None = None,
                 sub_badge_color: Color | None = None,
                 parse_blocks: bool = True) -> dict:
    """Met en page un texte balisé $...$ : flot de mots et d'images maths.
    Retourne {lines: [{segs, asc, desc, h, w, indent, fs, badge, badge_x}],
    height} ; seg = ("word", str) ou ("math", ImageReader, w, h, d) ou
    ("blank", w, asc, desc) — case de réponse courte insérée en ligne
    (marqueur BLANK_TOKEN).

    Le texte est d'abord découpé sur ses SAUTS DE LIGNE (§ services/statement) :
    chacun est un saut DUR, jamais rejoué en espace. C'est la ligne logique, et
    non l'énoncé entier, qui est ensuite l'unité de décision — deux réglages en
    dépendent, et c'est pour ça qu'ils vivent ici plutôt que chez l'appelant :

    - `blank_fs` : corps de texte des lignes qui portent réellement une case à
      remplir. Une phrase à trous est écrite à la taille de sa case, le reste de
      l'énoncé garde le corps du gabarit.
    - `sub_badge_color` : couleur des pastilles de sous-question. Une ligne qui
      ouvre une sous-question (« a. », « b) »…) perd son étiquette du flot de
      texte et la reçoit en pastille, le reste de la ligne étant mis en retrait
      pendante sous elle.

    `first_indent` réserve de la place en tête de 1re ligne (badge numéroté de
    la carte exercice) : la ligne est raccourcie d'autant et décalée au dessin.
    `first_min_asc` force une ascendante minimale sur cette 1re ligne pour que
    le badge y tienne en entier.

    `parse_blocks` : le texte est d'abord découpé en BLOCS de présentation (cf.
    services/blocks) — un tableau de données ou une série de valeurs a sa propre
    géométrie et ne se lit pas au fil du texte. Les cellules d'un tableau
    repassent ici avec `parse_blocks=False` : à l'intérieur d'une cellule, il n'y
    a plus que du texte, et une cellule qui contiendrait quatre nombres ne doit
    pas redevenir une grille dans la grille."""
    lines: list[dict] = []
    total_h = 0.0

    parsed = (blocks.parse(text or "") if parse_blocks
              else [blocks.Block(kind="text", text=ln)
                    for ln in statement_mod.lines(text or "")])
    for p_idx, block in enumerate(parsed):
        lead = first_indent if p_idx == 0 else 0.0
        if block.kind == "guide":
            entry = _guide_entry(block, max(1.0, width - lead), fs, math_fs, lead)
            lines.append(entry)
            total_h += entry["h"]
            continue
        if block.kind == "table":
            entry = _table_entry(block, max(1.0, width - lead), fs, math_fs)
            # tableau plus étroit que la carte : centré dedans (§ demande)
            entry["indent"] = lead + max(0.0, (width - lead - entry["w"]) / 2)
            lines.append(entry)
            total_h += entry["h"]
            continue
        if block.kind == "series":
            badge = block.label if sub_badge_color is not None else None
            if block.label and badge is None:
                # pas de pastille disponible ici (guide, bande corrigé) :
                # l'étiquette reste du texte, sur sa ligne, jamais perdue
                head = _rich_layout(f"{block.label}.", max(1.0, width - lead), fs,
                                    math_fs=math_fs, parse_blocks=False)
                for ln in head["lines"]:
                    ln["indent"] += lead
                lines.extend(head["lines"])
                total_h += head["height"]
            badge_w = (_badge_metrics(fs)[0] + BADGE_GAP) if badge else 0.0
            entry = _series_entry(block.items, max(1.0, width - lead - badge_w),
                                  fs, math_fs, lead + badge_w)
            if badge:
                entry["badge"] = badge
                entry["badge_x"] = lead
                entry["badge_color"] = sub_badge_color
                entry["asc"] = max(entry["asc"], _badge_min_asc(fs))
            lines.append(entry)
            total_h += entry["h"]
            continue
        para = block.text
        badge = None
        if sub_badge_color is not None and (lab := statement_mod.subquestion_label(para)):
            badge, para = lab
        # Case en fin d'une phrase qui se replie : elle passe seule à la ligne. Haute
        # comme elle est, elle écarterait sinon l'interligne de la question.
        # phrase manuscrite : le trou reste DANS la phrase, jamais détaché sur sa ligne
        hand = _PHRASE_STYLE.get() is not None and bool(_HAND_BLANK_RE.search(para))
        detached = (None if hand else
                    _detach_final_blank(para, max(1.0, width - lead), fs, blank_fs, math_fs))
        if detached is not None:
            head = _rich_layout(f"{badge}. {detached[0]}" if badge is not None else detached[0],
                                width, fs, math_fs=math_fs, first_indent=lead,
                                first_min_asc=first_min_asc if p_idx == 0 else 0.0,
                                sub_badge_color=sub_badge_color, parse_blocks=False)
            tail = _rich_layout(detached[1], width, fs, math_fs=math_fs, blank_fs=blank_fs,
                                parse_blocks=False)
            for ln in tail["lines"]:
                # seule sur sa ligne : marges égales de part et d'autre
                ln["indent"] = (ln["indent"] + _badge_metrics(fs)[0] + BADGE_GAP if badge is not None
                                else max(0.0, (width - ln["w"]) / 2))
            lines.extend(head["lines"] + tail["lines"])
            total_h += head["height"] + tail["height"]
            continue
        # le corps suit la case quand la ligne en porte une — décidé APRÈS
        # l'étiquette, qui ne change pas la nature de la phrase
        p_fs = HAND_FS if hand else (blank_fs if (blank_fs and _has_render_answer_field(para)) else fs)
        p_math_fs = HAND_FS if hand else (math_fs or p_fs)
        badge_w = (_badge_metrics(p_fs)[0] + BADGE_GAP) if badge is not None else 0.0
        # retrait PENDANT sous une pastille : les lignes suivantes de la
        # sous-question s'alignent sur son texte, pas sous sa pastille
        head_indent = lead + badge_w
        cont_indent = head_indent if badge is not None else 0.0

        segs = _paragraph_segs(para, p_fs, p_math_fs, hand)
        space_w = (stringWidth(" ", HAND_FONT, p_fs) if hand
                   else stringWidth(" ", _font(), _subject_font_size(p_fs)))

        raw_lines: list[list[tuple]] = []
        cur: list[tuple] = []
        cur_w = 0.0
        avail = max(1.0, width - head_indent)
        def _run_w(run: list[tuple]) -> float:
            return sum(_seg_w(s, p_fs) + (space_w if k and not _seg_glue(s) else 0.0)
                       for k, s in enumerate(run))

        for seg in segs:
            w = _seg_w(seg, p_fs)
            add = w if (not cur or _seg_glue(seg)) else w + space_w
            # Une formule, comme un mot, ne se coupe jamais : si elle ne tient
            # pas, elle passe entière à la ligne (seule sur sa ligne si elle est
            # plus longue qu'elle). Tolérance WRAP_EPS : un libellé mis en page
            # à sa largeur naturelle (colonne ajustée au contenu) ne doit pas se
            # replier pour une erreur d'arrondi sur la somme des segments.
            if cur and cur_w + add > avail + WRAP_EPS:
                # Segment COLLÉ (ponctuation après une formule, « ? » insécable,
                # unité après une case) : il emmène avec lui toute sa chaîne
                # soudée — jamais de « ? » ni de « ; » en tête de ligne.
                k = len(cur)
                if _seg_glue(seg):
                    k -= 1
                    while k > 0 and _seg_glue(cur[k]):
                        k -= 1
                carry = cur[k:] if k > 0 else []
                raw_lines.append(cur[:k] if k > 0 else cur)
                cur = [*carry, seg]
                cur_w = _run_w(cur)
                avail = max(1.0, width - cont_indent)
            else:
                cur.append(seg)
                cur_w += add
        if cur:
            raw_lines.append(cur)
        # une ligne logique vide de segments (étiquette seule) garde quand même
        # sa pastille : sans ça, « a. » suivi d'une figure disparaîtrait
        if not raw_lines and badge is not None:
            raw_lines = [[]]

        # CASE DE DROITE ({{blank_right}}) : sa largeur n'est connue qu'ICI, une
        # fois la ligne repliée. Dernière de sa ligne, elle s'étire pour combler
        # tout l'espace restant jusqu'au bord de la colonne (avec un minimum).
        for i, line in enumerate(raw_lines):
            if not line or line[-1][0] != "blank" or line[-1][4] != "right":
                continue
            avail_i = max(1.0, width - (head_indent if i == 0 else cont_indent))
            used = 0.0
            for k, s in enumerate(line):
                if k > 0 and not _seg_glue(s):
                    used += space_w
                if k < len(line) - 1:            # tout sauf la case de droite
                    used += _seg_w(s, p_fs)
            b = line[-1]
            line[-1] = ("blank", max(MIN_RIGHT_BLANK_W, avail_i - used),
                        b[2], b[3], "right", b[5])

        # Une case qui ouvre sa ligne n'a pas d'amorce à suivre : on la centre.
        opens_on_blank = (len(raw_lines) == 1 and badge is None and not lead
                          and bool(raw_lines[0]) and raw_lines[0][0][0] == "blank")
        for i, line in enumerate(raw_lines):
            asc, desc = p_fs * 0.78, p_fs * 0.24
            if p_idx == 0 and i == 0:
                asc = max(asc, first_min_asc)
            if badge is not None and i == 0:
                asc = max(asc, _badge_min_asc(p_fs))
            # Crochets, parenthèses et primes dépassent à peine le texte : ils
            # débordent dans l'interligne sans hausser la ligne, comme en
            # typographie. Seule une formule vraiment haute (fraction) l'agrandit.
            overhang = p_fs * MATH_OVERHANG
            for seg in line:
                if seg[0] == "math":
                    if seg[3] - seg[4] > asc + overhang:
                        asc = seg[3] - seg[4]
                    if seg[4] > desc + overhang:
                        desc = seg[4]
                elif seg[0] == "blank":
                    asc = max(asc, seg[2])
                    desc = max(desc, seg[3])
            if hand:
                # toutes les lignes d'une phrase manuscrite ont la même hauteur,
                # qu'elles portent un trou ou non : interligne régulier
                asc, desc = max(asc, HAND_BLANK_ASC), max(desc, HAND_BLANK_DESC)
            lh = asc + desc + 2.2
            if hand:
                lh = max(lh, HAND_LINE_H)
            n_spaces = sum(1 for j, s in enumerate(line) if j > 0 and not _seg_glue(s))
            line_w = sum(_seg_w(s, p_fs) for s in line) + space_w * n_spaces
            lines.append({
                "segs": line, "asc": asc, "desc": desc, "h": lh, "fs": p_fs,
                "indent": (max(0.0, (width - line_w) / 2) if not hand and (opens_on_blank or (_FIELD_CENTER.get() and any(s[0] == "blank" for s in line)))
                           else head_indent if i == 0 else cont_indent),
                "w": line_w,
                "badge": badge if i == 0 else None,
                "badge_x": lead, "badge_color": sub_badge_color,
                "para_lines": len(raw_lines), "hand": hand,
            })
            total_h += lh
    return {"lines": lines, "height": total_h}


def _centered_top(lay: dict, cy: float) -> float:
    """Haut de dessin d'un libellé centré verticalement sur `cy` (centre d'une
    case, d'une pastille, d'une rangée). Une seule ligne : on centre sa hauteur
    d'œil — centrer la boîte asc+desc+interligne posait le texte ~2 pt trop
    haut, visiblement décalé de la case voisine. Plusieurs lignes : la boîte."""
    lines = lay.get("lines") or []
    if len(lines) == 1 and lines[0].get("segs"):       # ligne de texte (pas un bloc)
        ln = lines[0]
        return cy - ln.get("fs", 9) * 0.35 + ln["asc"]
    return cy + lay["height"] / 2


def _tinted(img: ImageReader, color) -> ImageReader:
    """Copie de l'image d'une formule recolorée à `color`.

    Les formules sont des PNG noirs sur fond transparent : `drawImage` ignore la
    couleur de remplissage, si bien qu'une correction rouge portait des formules
    noires. On garde la forme (canal alpha, ou luminance inversée si le fond est
    opaque) et on remplace seulement la teinte. Aucune mesure ne change."""
    from PIL import Image, ImageOps
    pil = getattr(img, "_image", None)
    if pil is None:
        return img
    try:
        rgba = pil.convert("RGBA")
        alpha = rgba.getchannel("A")
        if alpha.getextrema()[0] == 255:          # fond opaque : l'encre est ce qui est sombre
            alpha = ImageOps.invert(pil.convert("L"))
        tinted = Image.new("RGBA", rgba.size, (round(color.red * 255), round(color.green * 255),
                                              round(color.blue * 255), 0))
        tinted.putalpha(alpha)
        buf = io.BytesIO()
        tinted.save(buf, format="PNG")
        buf.seek(0)
        return ImageReader(buf)
    except Exception:
        return img


def _draw_rich(c: canvas.Canvas, x: float, y_top: float, layout: dict,
               color=black, centered: bool = False, width: float | None = None,
               font: str | None = None, blanks: list | None = None,
               right_aligned: bool = False, tint: bool = False) -> float:
    """Dessine un layout _rich_layout. Retourne le y sous la dernière ligne.
    `blanks`, si fourni, reçoit la géométrie PDF absolue (x_pt/y_pt/w_pt/h_pt)
    de chaque case de réponse courte insérée en ligne (BLANK_TOKEN), dans
    l'ordre de lecture — c'est l'ordre dont dépend l'appariement des cases d'un
    multi_blank avec les réponses attendues.

    Le corps de texte n'est PAS un paramètre : chaque ligne porte le sien
    (line["fs"]), posé par _rich_layout au moment de la mesure. Redonner ici une
    taille, c'était offrir de dessiner à un corps différent de celui qui a servi
    à mesurer — l'écart classique entre « ce qu'on croit faire tenir » et « ce
    qui tient » (cf. pages_needed).

    `tint` : recolore aussi les formules (images) à `color` — pour les retours de
    correction imprimés en rouge ; le sujet, lui, garde ses formules noires."""
    font_forced = font is not None
    tint = tint and (color.red, color.green, color.blue) != (0, 0, 0)
    font = font or _font()
    y = y_top
    for line in layout["lines"]:
        fs = line["fs"]
        hand = bool(line.get("hand")) and not font_forced
        draw_fs = fs if hand else _subject_font_size(fs)
        space_w = stringWidth(" ", HAND_FONT if hand else font, draw_fs)
        y_base = y - line["asc"]
        cx = x + line.get("indent", 0.0)
        if centered and width:
            cx += (width - line["w"]) / 2
        elif right_aligned and width:
            cx += width - line["w"] - line.get("indent", 0.0)
        if line.get("badge"):
            _draw_badge(c, x + line.get("badge_x", 0.0), y_base, fs,
                        line["badge"], line["badge_color"])
        if line.get("table") is not None:
            _draw_table_block(c, cx, y, line, color, font if font_forced else None)
            y -= line["h"]
            continue
        if line.get("series") is not None:
            _draw_series_block(c, cx, y, line, color, font if font_forced else None)
            y -= line["h"]
            continue
        if line.get("guide") is not None:
            _draw_guide_block(c, cx, y, line, font if font_forced else None)
            y -= line["h"]
            continue
        for j, seg in enumerate(line["segs"]):
            if j > 0 and not seg[-1]:
                cx += space_w
            if seg[0] == "word":
                # gras du segment (cf. _paragraph_segs) — sauf quand l'appelant
                # impose déjà une police (bande corrigé, libellés) : elle prime.
                word_font = font if font_forced else _seg_font(seg)
                c.setFont(word_font, draw_fs)
                c.setFillColor(HAND_INK if hand else color)
                c.drawString(cx, y_base, seg[1])
                cx += stringWidth(seg[1], word_font, draw_fs)
            elif seg[0] == "blank":
                _, w, asc, desc, kind, _glue = seg
                c.setStrokeColor(DROPOUT)
                if kind == "phrase":
                    # long tiret plein, bouts ronds, sous la ligne : on écrit au-dessus
                    c.setLineWidth(HAND_RULE_W)
                    c.setLineCap(1)
                    inset = HAND_RULE_W / 2
                    y_rule = y_base - HAND_RULE_DROP
                    c.line(cx + inset, y_rule, cx + w - inset, y_rule)
                    c.setLineCap(0)
                else:
                    c.setLineWidth(0.9)
                    c.roundRect(cx, y_base - desc, w, asc + desc, 0.8 * mm)
                if blanks is not None:
                    blanks.append({"x_pt": cx, "y_pt": y_base - desc,
                                  "w_pt": w, "h_pt": asc + desc, "kind": kind})
                c.setFillColor(color)
                cx += w
            else:
                _, img, w, h, d, _glue = seg
                c.drawImage(_tinted(img, HAND_INK if hand else color) if (tint or hand) else img, cx, y_base - d,
                            width=w, height=h, mask="auto", preserveAspectRatio=True)
                cx += w
        y -= line["h"]
    return y


TABLE_RULE = Color(0.62, 0.65, 0.70)
TABLE_HEAD_BG = Color(0.945, 0.955, 0.97)


def _draw_cell(c: canvas.Canvas, x: float, y_top: float, w: float, h: float,
               lay: dict, color, font: str | None) -> None:
    """Contenu d'une cellule : centré horizontalement dans sa colonne ET
    verticalement dans sa ligne (§ demande). Le centrage vertical se calcule sur
    la hauteur RÉELLE du contenu replié, pas sur une ligne théorique — c'est ce
    qui fait qu'une cellule d'une ligne reste au milieu d'une ligne qui en fait
    trois à cause de sa voisine."""
    inner = max(0.0, h - 2 * _TBL_PAD_Y)
    top = y_top - _TBL_PAD_Y - max(0.0, (inner - lay["height"]) / 2)
    _draw_rich(c, x + _TBL_PAD_X, top, lay, color=color, centered=True,
               width=max(1.0, w - 2 * _TBL_PAD_X), font=font)


def _draw_table_block(c: canvas.Canvas, x: float, y_top: float, line: dict,
                      color, font: str | None) -> None:
    """Tableau de données d'un énoncé : filets fins, en-tête sur fond léger."""
    tbl = line["table"]
    cols, rows = tbl["cols"], tbl["rows"]
    total_w = sum(cols)
    total_h = sum(r["h"] for r in rows)
    y = y_top - tbl["gap"]
    c.setLineWidth(0.5)
    c.setStrokeColor(TABLE_RULE)
    # Cellule d'angle vide : ni fond ni traits extérieurs (cf. _table_frame).
    first = rows[0]["cells"][0] if rows and rows[0]["cells"] else None
    corner = bool(first is not None and len(cols) > 1 and len(rows) > 1
                  and not any(ln.get("segs") for ln in first["lines"]))
    corner_w = cols[0] if corner else 0.0
    for row in rows:
        if row["header"]:
            c.setFillColor(TABLE_HEAD_BG)
            c.rect(x + corner_w, y - row["h"], total_w - corner_w, row["h"], stroke=0, fill=1)
        cx = x
        for j, cell in enumerate(row["cells"]):
            _draw_cell(c, cx, y, cols[j], row["h"], cell, color, font)
            cx += cols[j]
        y -= row["h"]
    # Filets tracés APRÈS le contenu : ils restent nets par-dessus le fond. Le
    # trait est REPOSÉ ici — dessiner une cellule a pu changer la couleur de
    # trait du canvas (une case à remplir la met en DROPOUT).
    c.setLineWidth(0.5)
    c.setStrokeColor(TABLE_RULE)
    y = y_top - tbl["gap"]
    for k, row in enumerate(rows):
        c.line(x + (corner_w if k == 0 else 0.0), y, x + total_w, y)
        y -= row["h"]
    c.line(x, y, x + total_w, y)
    cx = x
    for j, w in enumerate(cols + [0.0]):
        start = y_top - tbl["gap"] - (rows[0]["h"] if corner and j == 0 else 0.0)
        c.line(cx, start, cx, y_top - tbl["gap"] - total_h)
        cx += w


def _draw_series_block(c: canvas.Canvas, x: float, y_top: float, line: dict,
                       color, font: str | None) -> None:
    """Série de valeurs : la même grille qu'un tableau, SANS filets — chaque
    valeur centrée dans sa colonne, les colonnes de largeur égale."""
    ser = line["series"]
    ncols, col_w, row_h = ser["cols"], ser["col_w"], ser["row_h"]
    y = y_top - ser["pad"]
    for i, cell in enumerate(ser["cells"]):
        col, row = i % ncols, i // ncols
        top = y - row * row_h - max(0.0, (row_h - cell["height"]) / 2)
        _draw_rich(c, x + col * col_w, top, cell, color=color, centered=True,
                   width=col_w, font=font)


_FIGURE_DPI = 150  # dpi de rasterisation dans services/figures.py
# Marge verticale (au-dessus ET en dessous) d'une figure insérée AU MARQUEUR
# {{figure}}, au milieu de l'énoncé — cf. _statement_layout.
_FIG_MARKER_GAP = 1.5 * mm


def _figure_image(figure_json: dict | None, max_w: float, max_h: float):
    """(ImageReader, w_pt, h_pt) d'une figure paramétrée, à l'échelle. None si absente."""
    if not figure_json:
        return None
    from . import figures as figmod
    try:
        png = figmod.render_figure(figure_json)
        from PIL import Image
        with Image.open(io.BytesIO(png)) as im:
            wpx, hpx = im.size
            # figures déclaratives (geo/chart) rendues à 300 dpi : la taille
            # physique voulue est portée par les métadonnées du PNG
            dpi = float((im.info.get("dpi") or (_FIGURE_DPI,))[0] or _FIGURE_DPI)
    except Exception:
        return None
    if not 50 <= dpi <= 1200:
        dpi = _FIGURE_DPI
    w_pt, h_pt = wpx * 72.0 / dpi, hpx * 72.0 / dpi
    scale = min(1.0, max_w / w_pt, max_h / h_pt)
    return (ImageReader(io.BytesIO(png)), w_pt * scale, h_pt * scale)


# « consigne : $expr$ » sur UNE ligne -> l'expression passe en display.
_DISPLAY_RE = re.compile(r"^(.*?[:?])\s*\$([^$]+)\$\s*\??\s*$")
# ...ou l'expression occupe à elle seule la DERNIÈRE ligne, la consigne étant
# au-dessus (« Calcule :\n$\dfrac{3}{4}+\dfrac{5}{6}$ »).
_ONLY_MATH_RE = re.compile(r"^\$([^$]+)\$$")


def _display_split(statement: str) -> tuple[str, str | None]:
    """(corps, expression à mettre en valeur | None) — l'expression finale d'un
    énoncé est centrée et agrandie.

    Le motif est cherché sur la seule DERNIÈRE ligne : sur l'énoncé entier, un
    « .*? » gourmand de sauts de ligne finissait par appareiller la consigne
    d'en haut avec la formule d'en bas à travers toute une énumération, et
    arrachait la dernière donnée de sa liste pour la centrer."""
    lines = statement_mod.lines(statement)
    if not lines:
        return statement, None
    head, last = lines[:-1], lines[-1].strip()
    if (m := _DISPLAY_RE.match(last)) and "$" not in m.group(1):
        return "\n".join(head + [m.group(1)]), m.group(2)
    if head and (m := _ONLY_MATH_RE.match(last)):
        return "\n".join(head), m.group(1)
    return statement, None


# Deux familles côte à côte :
# - left/right : seul l'énoncé longe la figure, les réponses restent dessous ;
# - grid_left/grid_right : l'énoncé ET les réponses forment une colonne, la figure
#   l'autre. Les zones gardent leurs coordonnées réelles dans la méta, donc la
#   lecture CV ne dépend pas de leur position sur la carte.
FIGURE_SIDE_LAYOUTS = ("left", "right")
FIGURE_GRID_LAYOUTS = ("grid_left", "grid_right")
FIGURE_LAYOUTS = ("above", "below") + FIGURE_SIDE_LAYOUTS + FIGURE_GRID_LAYOUTS
_GRID_ANSWER_GAP = 1.0 * mm
# L'élève écrit : sa zone garde toute la largeur de la carte, jamais une colonne.
FIGURE_NO_GRID_RESPONSES = ("short_text", "multi_blank", "multiline_text", "table_fill")
# Largeur utile minimale de la colonne de contenu, selon ce que l'élève y fait.
_GRID_MIN_TEXT_W = {"matching": 58 * mm, "multiline_text": 50 * mm, "table_fill": 48 * mm,
                    "checkbox_grid": 48 * mm, "composite": 50 * mm}
_GRID_DEFAULT_MIN_TEXT_W = 36 * mm
_FIG_SIDE_GAP = 2.0 * mm
_FIG_SIDE_MAX_RATIO = 0.55      # la figure laisse au moins 45 % de la largeur au texte
_FIG_SIDE_MIN_TEXT_W = 30 * mm
# Texte beaucoup plus bas que la figure : côte à côte, il laisserait un trou sous lui.
# La figure se centre alors sous le texte, sur toute la largeur.
_FIG_SIDE_MIN_TEXT_RATIO = 0.25


def _scaled_figure(figure_json: dict | None, max_w: float, scale: float = 1.0):
    """Figure dans sa largeur maximale, réduite de `scale` (1 = taille de la spec)."""
    figure = _figure_image(figure_json, max_w, 90 * mm)
    if figure is None or scale >= 1.0:
        return figure
    return (figure[0], figure[1] * scale, figure[2] * scale)


def _side_figure_layout(statement: str, width: float, font_size: float, figure_json: dict,
                        figure_layout: str, first_indent: float, first_min_asc: float,
                        blank_fs: float | None, sub_badge_color: Color | None,
                        figure_scale: float = 1.0,
                        min_text_w: float = _FIG_SIDE_MIN_TEXT_W) -> dict | None:
    """Énoncé à côté de la figure. Seul le texte de l'énoncé y va : les zones de
    réponse restent dessous, sur toute la largeur, pour ne rien changer à leur
    lecture. None si la place manque (repli sur la mise en page ordinaire)."""
    grid = figure_layout in FIGURE_GRID_LAYOUTS
    side = "left" if figure_layout.endswith("left") else "right"
    figure = _scaled_figure(figure_json, width * _FIG_SIDE_MAX_RATIO, figure_scale)
    if figure is None or width - figure[1] - _FIG_SIDE_GAP < min_text_w:
        return None
    text = _legacy_to_tagged(statement_mod.strip_figure_marker(statement))
    # À gauche, le numéro de la carte occupe le coin : la figure passe sous lui
    # et le texte, décalé d'autant par la figure, n'a plus à le contourner.
    fig_drop = 0.0
    if side == "left" and first_indent:
        fig_drop = _badge_metrics(font_size)[1] + 0.5 * mm
        first_indent, first_min_asc = 0.0, 0.0
    # Sans grille, la dernière ligne logique (la question, avec ses éventuelles cases)
    # passe sous la figure, sur toute la largeur : en haut deux colonnes, en bas une.
    text, question = (text, None) if grid else _split_final_line(text)
    intro = _rich_layout(text, width - figure[1] - _FIG_SIDE_GAP, font_size,
                         first_indent=first_indent, first_min_asc=first_min_asc,
                         blank_fs=blank_fs, sub_badge_color=sub_badge_color)
    after = (_rich_layout(question, width, font_size, blank_fs=blank_fs,
                          sub_badge_color=sub_badge_color) if question else None)
    if not grid and intro["height"] < _FIG_SIDE_MIN_TEXT_RATIO * figure[2]:
        return None
    top_h = max(intro["height"], figure[2] + fig_drop) + 1 * mm
    shift = 0.0
    if not grid:
        # figure plus basse que le texte : centrée sur lui, pas de vide d'un seul côté
        fig_drop = max(fig_drop, (intro["height"] - figure[2]) / 2)
        # Texte plus étroit que sa colonne : le blanc se partage de part et d'autre de la
        # figure (à droite) ou du bloc figure + texte (à gauche).
        column = width - figure[1] - _FIG_SIDE_GAP
        used = max((ln.get("indent", 0.0) + ln["w"] for ln in intro["lines"]), default=0.0)
        shift = max(0.0, column - used) / 2
    return {"intro": intro, "intro_after": after, "display": None, "figure": figure,
            "figure_inline": False, "figure_side": side, "figure_drop": fig_drop,
            "figure_grid": grid, "side_top_h": top_h, "figure_shift": shift,
            "column_w": COL_W - figure[1] - _FIG_SIDE_GAP,
            "column_dx": figure[1] + _FIG_SIDE_GAP if side == "left" else 0.0,
            "height": top_h + (after["height"] if after else 0.0)}


def _split_final_line(text: str) -> tuple[str, str | None]:
    """(contexte, question) : la dernière ligne de texte et les guides qui l'entourent,
    sauf si l'énoncé est une suite de sous-questions ou contient un tableau, qui ne se
    coupent pas. Sans contexte, la question reste à côté de la figure, ses guides dessous."""
    parsed = statement_mod.lines(text)
    if len(parsed) < 2 or any(statement_mod.subquestion_label(ln) for ln in parsed):
        return text, None
    if any(block.kind not in ("text", "guide") for block in blocks.parse(text)):
        return text, None
    last = max((i for i, ln in enumerate(parsed) if not statement_mod.is_guide_line(ln)), default=-1)
    if last < 0:
        return text, None
    start = last
    while start > 0 and statement_mod.is_guide_line(parsed[start - 1]):
        start -= 1
    if start == 0:
        tail = parsed[last + 1:]
        return "\n".join(parsed[:last + 1]), ("\n".join(tail) if tail else None)
    return "\n".join(parsed[:start]), "\n".join(parsed[start:])


def _settle_grid(layout: dict, content_h: float) -> None:
    """Hauteur d'une carte en grille : la plus haute des deux colonnes. La figure
    se centre si le contenu la dépasse, pour ne pas laisser un vide d'un seul côté.
    `layout["height"]` reste ce qui s'ajoute au contenu dessous, comme ailleurs."""
    figure_h = layout["figure"][2]
    drop = layout["figure_drop"]
    text_h = layout["intro"]["height"]
    column_h = text_h + content_h
    body = max(column_h, figure_h + drop) + 1 * mm
    layout["figure_drop"] = max(drop, (body - figure_h) / 2)
    layout["height"] = body - content_h


def _statement_layout(statement: str, width: float, font_size: float,
                      math_size: int, figure_json: dict | None = None,
                      first_indent: float = 0.0,
                      first_min_asc: float = 0.0,
                      blank_fs: float | None = None,
                      sub_badge_color: Color | None = None,
                      fraction_blank_indices: set[int] | None = None,
                      figure_layout: str | None = None,
                      figure_scale: float = 1.0,
                      min_text_w: float | None = None) -> dict:
    """Met en page un énoncé : texte riche + éventuelle expression finale mise
    en valeur (motif « consigne : $expr$ » -> centrée, plus grande) + figure.
    `first_indent`/`first_min_asc` réservent la place du badge numéroté en tête
    de 1re ligne ; `blank_fs`/`sub_badge_color` sont passés tels quels à
    _rich_layout (corps des phrases à trous, pastilles a./b./c.).
    Retourne {intro, display, figure, height}."""
    # Normalisation ici AUSSI, alors que la banque ne stocke déjà que du
    # normalisé (exercise_gen._validate_exercise) : les exercices créés AVANT la
    # mise en lignes y dorment toujours, sous-questions recollées, et rien ne les
    # rejoue. C'est la MÊME fonction des deux côtés, pas une seconde règle de
    # mise en lignes — et elle est idempotente, donc un énoncé déjà bien formé la
    # traverse inchangé.
    statement = statement_mod.normalize(statement)
    statement = (_mark_phrase_blanks(statement) if _PHRASE_STYLE.get() is not None
                 else _mark_fraction_blanks(statement, fraction_blank_indices))
    if figure_layout in FIGURE_SIDE_LAYOUTS + FIGURE_GRID_LAYOUTS and figure_json:
        side = _side_figure_layout(statement, width, font_size, figure_json, figure_layout,
                                   first_indent, first_min_asc, blank_fs, sub_badge_color,
                                   figure_scale, min_text_w or _FIG_SIDE_MIN_TEXT_W)
        if side is not None:
            return side
    figure = _scaled_figure(figure_json, min(width, 93 * mm), figure_scale)
    if figure_layout == "above" and figure is not None:
        statement = "{{figure}}\n" + statement_mod.strip_figure_marker(statement)

    # PLACEMENT DE L'IMAGE (§ demande utilisateur) : si l'énoncé porte le
    # marqueur « {{figure}} » ET qu'une image est attachée, on coupe l'énoncé au
    # marqueur et on insère la figure À CET ENDROIT (avant/après). Sans image, le
    # marqueur est retiré pour ne pas s'imprimer. Sans marqueur, comportement
    # historique : la figure est placée à la fin de l'énoncé.
    if statement_mod.has_figure_marker(statement) and figure is not None:
        before, after = statement_mod.split_figure_marker(statement)
        intro = _rich_layout(_legacy_to_tagged(before), width, font_size,
                             first_indent=first_indent, first_min_asc=first_min_asc,
                             blank_fs=blank_fs, sub_badge_color=sub_badge_color)
        display, intro_after = None, None
        after = after or ""
        if after.strip():
            body_after, expr = _display_split(after)
            if expr is not None:
                im = _math_image(expr, font_size)
                if im is not None and im[1] <= width - 4:
                    display = im
                else:
                    body_after = after
            if body_after.strip():
                intro_after = _rich_layout(body_after, width, font_size,
                                           blank_fs=blank_fs, sub_badge_color=sub_badge_color)
        height = intro["height"] + 2 * _FIG_MARKER_GAP + figure[2]
        if intro_after:
            height += intro_after["height"]
        if display:
            height += display[2] + 2.5 * mm
        return {"intro": intro, "intro_after": intro_after, "display": display,
                "figure": figure, "figure_inline": True, "height": height}
    if statement_mod.has_figure_marker(statement):
        statement = statement_mod.strip_figure_marker(statement)

    statement = _legacy_to_tagged(statement)
    display = None
    body, expr = _display_split(statement)
    if expr is not None:
        im = _math_image(expr, font_size)
        if im is not None and im[1] <= width - 4:
            display = im
        else:
            body = statement
    intro = _rich_layout(body, width, font_size, first_indent=first_indent,
                         first_min_asc=first_min_asc, blank_fs=blank_fs,
                         sub_badge_color=sub_badge_color)
    height = intro["height"]
    if display:
        height += display[2] + 2.5 * mm
    if figure:
        height += figure[2] + 2 * mm
    return {"intro": intro, "intro_after": None, "display": display,
            "figure": figure, "figure_inline": False, "height": height}


# Correction QCM en overlay : à gauche de CHAQUE case élève, l'overlay peut
# imprimer une case « correction » (vide ou cochée) disant la bonne réponse —
# seulement si l'élève s'est trompé. Il faut donc réserver dès le sujet, à
# gauche de la case élève, la place de cette case + une marge : les cases élève
# sont décalées à droite d'autant (QCM_CORR_RESERVE), qu'elles soient corrigées
# ou non (la géométrie du sujet ne dépend jamais de la copie).
QCM_BOX = 2.0 * mm
QCM_CORR_GAP = 2.0 * mm
QCM_CORR_RESERVE = QCM_BOX + QCM_CORR_GAP
# Détection : la case imprimée (2 mm) est plus petite que la tolérance de
# recalage ET que le geste de l'élève (la coche déborde souvent). On mesure donc
# l'encre dans une FENÊTRE ÉLARGIE autour de la case (case + marge), posée ici
# dans la méta et relue par worker_cv (mesure des cases). La marge est ASYMÉTRIQUE :
# large à gauche/haut/bas (zone blanche), RÉDUITE à droite pour rester loin du
# label du choix (encre noire, NON retirée par le dropout ; il commence à 1,6 mm
# à droite de la case). Le corps de la coche, capté à gauche, suffit à décider.
QCM_DETECT_MARGIN = 1.0 * mm
QCM_DETECT_MARGIN_R = 0.5 * mm
# Taille des marques d'overlay (coche/croix de ligne sur le bord de la carte).
CELL_MARK_SIZE = 1.9 * mm


def _qcm_ncols_cap(choices: list[str]) -> int:
    """Plafond absolu ; le nombre effectif est choisi par mesure typographique.

    Aucun seuil en nombre de caractères : il serait faux pour les formules et
    dépendrait de la police. `_qcm_layout` mesure les glyphes réellement rendus
    et ne conserve que le nombre de colonnes qui tient sans tronquer les choix.
    """
    return min(4, len(choices))


def _qcm_layout(choices: list[str], width: float,
                font_size: int) -> tuple[list[dict], float, int]:
    """Disposition compacte en 1 à 4 colonnes, remplies de gauche à droite.
    Les labels sont mis en page en riche (formules rendues). Retourne
    (items, hauteur, ncols) ;
    item = {index, dx, dy, lay, lw, box} en relatif (origine haut-gauche).

    Deux passes : la 1re mesure la largeur NATURELLE des labels pour choisir le
    nombre de colonnes, la 2de les remet en page à la largeur réelle de leur
    colonne. Une passe unique à `width` ignorait la place prise par la case à
    cocher et son blanc — le label, dessiné après la case, débordait alors de
    la carte d'autant. Le gutter gauche inclut QCM_CORR_RESERVE (place de la
    case de correction overlay), pour que le label ne déborde pas non plus.

    Amélioration : si un label (surtout une formule) est plus large que l'espace
    disponible dans une colonne, on réduit le nombre de colonnes plutôt que de
    le couper ou de le laisser déborder."""
    box = QCM_BOX
    gutter = box + QCM_CORR_RESERVE               # case correction + marge + case élève
    gap_x, gap_y, pad = 3.0 * mm, 1.6 * mm, 1.6 * mm
    n = len(choices)
    solo_w = max(10 * mm, width - gutter - pad)     # label sur une seule colonne
    # Un choix est un libellé EN LIGNE, jamais un bloc de présentation : « 2, 4,
    # 3, 1 » lu comme une série de valeurs s'étalait sur toute la colonne, loin
    # de sa case (parse_blocks=False, comme les étiquettes de points à relier).
    nat = [max((ln["w"] for ln in _rich_layout(ch, solo_w, font_size,
                                               parse_blocks=False)["lines"]),
               default=0.0) for ch in choices]
    item_w = gutter + pad + (max(nat) if nat else 0.0) + gap_x
    # Le plafond géométrique vient de la largeur du plus grand libellé rendu :
    # une phrase longue reste donc en liste, tandis que Oui/Non, des nombres ou
    # de petites formules utilisent tout l'espace horizontal disponible.
    ncols = max(1, min(_qcm_ncols_cap(choices), n,
                       int(width // item_w) if item_w > 0 else 1))
    nrows = -(-n // ncols)  # ceil

    # Les labels sont mis en page à leur largeur de colonne ; si un élément
    # insécable (mot ou formule) déborde de cette largeur, on réduit le nombre
    # de colonnes et on recommence — jusqu'à ce que tout tienne, ou qu'il ne
    # reste qu'une seule colonne (dernier recours : le libellé garde alors sa
    # taille naturelle, quitte à dépasser légèrement, plutôt que d'être coupé).
    while True:
        col_total = width / ncols
        lab_w = max(10 * mm, col_total - gutter - pad - (gap_x if ncols > 1 else 0.0))
        lays = [_rich_layout(choice, lab_w, font_size, parse_blocks=False)
                for choice in choices]
        max_line_w = max((max((ln["w"] for ln in lay["lines"]), default=0.0)
                          for lay in lays), default=0.0)
        if max_line_w <= lab_w + 0.1 or ncols <= 1:
            break
        ncols -= 1
    nrows = -(-n // ncols)  # ceil (recalculé après un éventuel ajustement de ncols)

    items = []
    # Une hauteur par rangée : une formule haute dans une rangée ne doit pas
    # agrandir toutes les autres. Le calcul est partagé avec le dessin, donc
    # l'estimation des cards et le PDF ne peuvent pas diverger.
    # Dans une rangée, tout s'aligne sur la même ligne de base : les cases sont donc
    # à la même hauteur, qu'un choix soit une fraction ou un simple nombre.
    first_asc = [lay["lines"][0]["asc"] if lay["lines"] else 0.0 for lay in lays]
    row_asc = [max(first_asc[r * ncols:(r + 1) * ncols], default=0.0) for r in range(nrows)]
    row_heights = [6.0 * mm for _ in range(nrows)]
    for i, lay in enumerate(lays):
        row = i // ncols
        row_heights[row] = max(row_heights[row],
                               row_asc[row] + lay["height"] - first_asc[i] + gap_y)
    row_offsets, offset = [], 0.0
    for height in row_heights:
        row_offsets.append(offset)
        offset += height
    for i, lay in enumerate(lays):
        row, col = divmod(i, ncols)
        lw = max((ln["w"] for ln in lay["lines"]), default=0.0)
        items.append({"index": i, "dx": col * col_total, "dy": row_offsets[row],
                      "drop": row_asc[row] - first_asc[i],
                      "lay": lay, "lw": lw, "box": box})
    return items, offset, ncols


# Interligne des zones de rédaction (multiline_text) : les élèves écrivent plus
# gros que le corps imprimé — mesure/dessin doivent lire la MÊME constante.
MULTILINE_ROW_H = 9 * mm

_TABLE_HEAD_H = 6.0 * mm
_TABLE_CELL_PAD = 1.2 * mm
_TABLE_COL_W = BLANK_W + 2 * _TABLE_CELL_PAD     # colonne « confortable » : case pleine taille
_TABLE_MINI_COL_W = MINI_BLANK_W + 2 * _TABLE_CELL_PAD    # colonne étroite : petit entier (0-99)
_TABLE_WIDE_COL_W = _TABLE_COL_W + 14 * mm                # colonne large : expression/décimal/texte
_TABLE_MIN_COL_W = 10.0 * mm                     # plancher quand les colonnes sont nombreuses
_TABLE_ROW_MIN_H = BLANK_H + 2 * _TABLE_CELL_PAD
_TABLE_ROWLAB_MIN_W = 18.0 * mm
_TABLE_LABEL_SLACK_H = 1.5 * mm    # hauteur de tableau qu'on accepte de perdre pour élargir les cases
_TABLE_BANK_GAP = 6.0 * mm         # séparation VISIBLE entre les deux bandes d'un tableau à 2 bandes
_TABLE_TWO_BANK_MIN_ROWS = 6       # au-delà, un tableau fin passe à 2 bandes (2de moitié à côté)
_MATCHING_PASTILLE = 2.2 * mm     # emplacement réservé au point (mise en page, cibles CV)
_MATCHING_DOT = 1.6 * mm           # point noir plein imprimé : départ/arrivée sans ambiguïté,
                                   # repéré puis effacé par la lecture CV (worker_cv)
_MATCHING_COL_GAP = 10.0 * mm
_MATCHING_LANE = 14.0 * mm         # couloir de tracé confortable entre les pastilles
_MATCHING_LANE_MIN = 8.0 * mm      # resserré avant de replier un libellé
_MANUAL_DRAWING_H = 60.0 * mm


def _is_fraction_value(value) -> bool:
    """Réponse structurée qui doit être écrite sous forme de fraction."""
    return isinstance(value, dict) and (
        value.get("type") in ("rational", "fraction") or "fraction" in value)


_TEXT_FRACTION_RE = re.compile(r"\\d?frac\s*\{|(?<!\w)-?\d+\s*/\s*-?\d+(?!\w)")


def _expected_has_fraction(value) -> bool:
    """Détecte une fraction dans une réponse/rubrique structurée.

    Les réponses courtes et cellules portent normalement type=rational. Les
    raisonnements multiligne portent, eux, du texte attendu par étape : on y
    reconnaît aussi les écritures LaTeX et a/b.
    """
    if _is_fraction_value(value):
        return True
    if isinstance(value, dict):
        return any(_expected_has_fraction(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_expected_has_fraction(v) for v in value)
    return isinstance(value, str) and bool(_TEXT_FRACTION_RE.search(value))


def _inline_fraction_indices(response_type: str, expected: dict | None) -> set[int]:
    """Indices des blanks qui attendent une fraction, dans l'ordre de lecture."""
    expected = expected or {}
    if response_type == "short_text":
        return {0} if _is_fraction_value(expected) else set()
    if response_type == "multi_blank":
        cells = expected.get("cells") or []
        values = list(cells[0]) if cells else []
        return {i for i, value in enumerate(values) if _is_fraction_value(value)}
    return set()


def _cell_is_mini(v: dict) -> bool:
    """Petit entier 0-99 : la case peut être étroite (même seuil que
    services.indigo_fields._is_short_numeric, pour un rendu cohérent avec les
    cases à trous en ligne)."""
    if not isinstance(v, dict) or v.get("type") != "integer":
        return False
    try:
        return 0 <= int(v.get("value")) <= 99
    except (TypeError, ValueError):
        return False


def _cell_is_wide(v: dict) -> bool:
    """Réponse longue (expression, fraction, décimal, ou texte de plus de deux
    caractères) : a besoin d'une colonne plus large qu'une case standard."""
    if not isinstance(v, dict):
        return False
    t = v.get("type")
    if t in ("expression", "rational", "decimal"):
        return True
    if t == "text":
        return len(str(v.get("value", "")).strip()) > 2
    return False


def _col_kind(cells: list[list[dict]], j: int) -> str:
    """'mini'/'wide'/'normal' selon les réponses ÉDITABLES de la colonne j (les
    cellules "given", déjà imprimées dans le manuel, ne comptent pas) : étroite
    si TOUTES sont de petits entiers, large si au moins une est longue."""
    editable = [row[j] for row in cells if j < len(row) and not (row[j] or {}).get("given")]
    if not editable:
        return "normal"
    if all(_cell_is_mini(c) for c in editable):
        return "mini"
    if any(_cell_is_wide(c) for c in editable):
        return "wide"
    return "normal"


# Largeur DÉSIRÉE d'une colonne selon la réponse attendue : c'est elle qui
# dimensionne la cellule. La case à remplir, elle, OCCUPE ENSUITE toute sa
# cellule (cf. _draw_table_zone) — il n'y a plus de taille de case plafonnée :
# une cellule large offrait une case étroite entourée de blanc perdu, alors que
# c'est justement la place d'écriture de l'élève qu'il faut maximiser.
_COL_KIND_WIDTH = {"mini": _TABLE_MINI_COL_W, "wide": _TABLE_WIDE_COL_W, "normal": _TABLE_COL_W}


def _column_need(cells: list[list[dict]], col_labels: list | None, j: int, fs: float) -> float:
    """Largeur en dessous de laquelle la colonne ne remplit plus son rôle : l'élève
    doit pouvoir y ÉCRIRE ses réponses (mesure de l'écriture, pas du texte imprimé),
    les valeurs imprimées et les mots du libellé doivent y tenir sans coupure.

    Ce n'est pas une largeur souhaitée. S'en servir comme telle a déjà produit des
    tableaux aberrants : le type de réponse (mini/normal/large) gonflait une colonne
    et écrasait les autres, alors que toutes auraient tenu à largeur égale."""
    width = 14 * mm + 2 * _TABLE_CELL_PAD
    for row in cells:
        cell = row[j] if j < len(row) else None
        if not cell:
            continue
        if cell.get("input") == "single_choice":
            width = max(width, sum(4 * mm + _natural_w(label, fs) + 3 * mm for label in cell["choices"]) + 2 * _TABLE_CELL_PAD)
        elif cell.get("given"):
            width = max(width, _natural_w(_cell_display_text(cell), fs) + 2 * _TABLE_CELL_PAD)
        else:
            width = max(width, handwriting.field_size([cell])[0] + 2 * _TABLE_CELL_PAD)
    if col_labels and j < len(col_labels):
        width = max(width, _unbreakable_w(str(col_labels[j]), fs) + 2 * mm)
    return width


def _fair_widths(needs: list[float], avail: float) -> list[float]:
    """Colonnes égales autant que possible : seules celles qui ont besoin de plus
    que leur part la reçoivent, et le reste se partage à parts égales entre les
    autres. Si les besoins dépassent la place, tous sont réduits d'autant ; le
    contrôle d'écriture de la forge refusera alors la carte."""
    if not needs:
        return []
    total = sum(needs)
    if total >= avail:
        return [n * avail / total for n in needs]
    widths = list(needs)
    free = list(range(len(needs)))
    room = avail
    while free:
        share = room / len(free)
        larger = [j for j in free if needs[j] > share]
        if not larger:
            for j in free:
                widths[j] = share
            break
        for j in larger:
            room -= needs[j]
            free.remove(j)
    return widths


def _shortest_label_column(row_labels: list, cells: list[list[dict]], fs: float,
                           bank_w: float, needs_w: float) -> float:
    """Colonne de libellés la plus étroite qui ne grandit presque pas le tableau.

    Tout ce qu'elle rend va aux cases où l'élève écrit, c'est donc de la place gratuite.
    Un libellé peut se replier tant que sa ligne ne monte pas : deux lignes de texte
    logent dans la hauteur d'une case. On part de la largeur la plus confortable, on
    cherche par dichotomie la plus petite qui garde la même hauteur à
    `_TABLE_LABEL_SLACK_H` près."""
    labels = [str(lbl) for lbl in row_labels]
    floor = max(8 * mm, max((_unbreakable_w(lbl, fs) for lbl in labels), default=0.0)
                + 2 * _TABLE_CELL_PAD)
    natural = max((_natural_w(lbl, fs) for lbl in labels), default=0.0) + 2 * _TABLE_CELL_PAD
    top = max(floor, min(natural, bank_w * 0.55, bank_w - needs_w))
    minimums = [_TABLE_ROW_MIN_H + (FRACTION_EXTRA_H if any(
        _is_fraction_value(cell) and not (cell or {}).get("given")
        for cell in (cells[i] if i < len(cells) else [])) else 0.0) for i in range(len(labels))]

    def height(width: float) -> float:
        inner_w = max(1.0, width - 2 * _TABLE_CELL_PAD)
        return sum(max(low, _rich_layout(lbl, inner_w, fs, parse_blocks=False)["height"]
                       + 2 * _TABLE_CELL_PAD) for lbl, low in zip(labels, minimums))

    allowed = height(top) + _TABLE_LABEL_SLACK_H
    low, high = floor, top
    if height(low) <= allowed:
        return low
    for _ in range(7):
        middle = (low + high) / 2
        if height(middle) <= allowed:
            high = middle
        else:
            low = middle
    return high


def _table_geometry(w: float, col_labels: list | None, row_labels: list | None,
                    cells: list[list[dict]], font_size: int,
                    sub_badge_color: Color | None = None,
                    response_layout: dict | None = None, wrong_answers: list | None = None) -> dict:
    """Géométrie complète d'un tableau à remplir — UNE définition, partagée par
    la mesure (_table_zone_height) et le dessin (_draw_table_zone).

    Le tableau est un vrai mini-tableau à cadre : la 1re colonne porte l'énoncé
    (row_labels[i], sans pastille a./b./c.), les suivantes les cases à remplir.
    Sa largeur naturelle laisse assez de place à l’écriture et aux libellés.
    Il se centre dans la carte ; width=full peut demander toute la largeur. Un tableau
    FIN (≤ 2 colonnes) avec BEAUCOUP de lignes est coupé en DEUX BANDES posées
    côte à côte (la 2de moitié des lignes à droite de la 1re) : moins de
    hauteur, largeur mieux occupée — d'où deux petits tableaux visuellement
    séparés, chacun pleine largeur de sa moitié.

    `sub_badge_color` n'est plus appliqué aux libellés de ligne (les pastilles
    a./b./c. par ligne sont volontairement supprimées, § présentation)."""
    rows = len(cells)
    cols = max((len(r) for r in cells), default=0) or 1
    inner = w - 2 * CARD_PAD
    lab_fs = max(6, font_size - 1)
    has_labels = bool(row_labels)
    needs = [_column_need(cells, col_labels, j, lab_fs) for j in range(cols)]
    for wrong in wrong_answers or []:
        target = wrong.get("cell")
        if wrong.get("value") is None:
            continue
        for j in range(cols):
            if target is None or (len(target) == 2 and target[1] == j):
                needs[j] = max(needs[j], handwriting.field_size([wrong["value"]])[0] + 2 * _TABLE_CELL_PAD)
    thin = cols <= 2

    col_kinds = [_col_kind(cells, j) for j in range(cols)]

    # deux bandes ? tableau fin, assez de lignes, et la place d'y loger deux
    # blocs « libellé + case » côte à côte.
    banks = 2 if (thin and rows >= _TABLE_TWO_BANK_MIN_ROWS
                  and inner >= 2 * (_TABLE_ROWLAB_MIN_W + cols * _TABLE_MIN_COL_W)
                  + _TABLE_BANK_GAP) else 1
    avail = inner if banks == 1 else (inner - _TABLE_BANK_GAP) / 2

    # Largeur naturelle bornée par la carte ; la colonne
    # ÉNONCÉ (rowlab_w) prend ce qu'il lui FAUT — pas plus : sinon elle absorbait
    # tout le blanc et les cases élève finissaient riquiqui (bug « colonne énoncé
    # pleine de blanc, colonne élève étroite »). On la dimensionne sur la largeur
    # NATURELLE du plus long libellé (bornée), et l'espace restant va aux CASES,
    # qui s'ÉLARGISSENT (scale ≥ 1) — priorité à l'espace d'écriture de l'élève.
    response_layout = response_layout or {}
    natural_labels = max((_natural_w(str(x), lab_fs) for x in row_labels or []), default=0) + (2 * _TABLE_CELL_PAD if has_labels else 0)
    if response_layout.get("uniform_fields"):
        needs = [max(needs)] * len(needs)
    bank_w = avail if response_layout.get("width") == "full" else min(avail, max(needs, default=0) * len(needs) + max(natural_labels, _TABLE_ROWLAB_MIN_W if has_labels else 0))
    if has_labels:
        rowlab_w = _shortest_label_column(row_labels, cells, lab_fs, bank_w, sum(needs))
    else:
        rowlab_w = 0.0
    cols_avail = bank_w - rowlab_w
    col_ws = _fair_widths(needs, cols_avail)
    col_offsets = [sum(col_ws[:j]) for j in range(cols)]
    total_w = banks * bank_w + (banks - 1) * _TABLE_BANK_GAP

    # bandeau de tête dimensionné sur les libellés RÉELS (répété dans chaque bande).
    col_lays = [_rich_layout(str(lbl), col_ws[j] - 2 * mm, lab_fs, parse_blocks=False)
                for j, lbl in enumerate(col_labels or [])]
    head_h = (max([_TABLE_HEAD_H]
                  + [lay["height"] + 2 * _TABLE_CELL_PAD for lay in col_lays])
              if col_labels else 0.0)

    # libellés de ligne (énoncé de la case) — centrés, SANS pastille a./b./c.
    row_lays = [_rich_layout(str(lbl), max(8 * mm, rowlab_w - 2 * _TABLE_CELL_PAD), lab_fs,
                             parse_blocks=False)
                for lbl in (row_labels or [])]
    row_hs = []
    for i in range(rows):
        label_h = ((row_lays[i]["height"] + 2 * _TABLE_CELL_PAD)
                   if i < len(row_lays) else 0.0)
        # La même mesure manuscrite fixe la hauteur, y compris les fractions.
        row_cells = cells[i] if i < len(cells) else []
        # une valeur imprimée haute (fraction donnée) ne doit pas toucher les traits
        given_h = max((_rich_layout(_cell_display_text(cell), col_ws[j] - 2 * mm, lab_fs,
                                    parse_blocks=False)["height"] + 2 * _TABLE_CELL_PAD
                       for j, cell in enumerate(row_cells) if (cell or {}).get("given")),
                      default=0.0)
        written_values = [cell for cell in row_cells if cell and not cell.get("given") and cell.get("input") != "single_choice"]
        written_values += [wrong["value"] for wrong in wrong_answers or [] if wrong.get("value") is not None and (wrong.get("cell") is None or wrong["cell"][0] == i)]
        writing_h = handwriting.field_size(written_values)[1] + 2 * _TABLE_CELL_PAD if written_values else _TABLE_ROW_MIN_H
        row_hs.append(max(writing_h, label_h, given_h))
    # Lignes de même hauteur quand l'écart ne vient que d'une fraction à écrire.
    if row_hs and max(row_hs) - min(row_hs) <= FRACTION_EXTRA_H + 0.1:
        row_hs = [max(row_hs)] * len(row_hs)

    # répartition des lignes par bande (indices d'origine conservés — l'ordre
    # row-major de cells_meta doit rester aligné sur expected_json.cells).
    if banks == 2:
        n0 = -(-rows // 2)  # ceil : la 1re bande porte la moitié haute
        bank_rows = [list(range(0, n0)), list(range(n0, rows))]
    else:
        bank_rows = [list(range(rows))]
    body_h = max((head_h + sum(row_hs[i] for i in br)) for br in bank_rows) if bank_rows else head_h

    return {"rows": rows, "cols": cols, "banks": banks, "head_h": head_h,
            "rowlab_w": rowlab_w, "grid_w": cols_avail, "col_ws": col_ws,
            "col_offsets": col_offsets, "col_kinds": col_kinds,
            "bank_w": bank_w, "total_w": total_w, "col_lays": col_lays,
            "row_lays": row_lays, "row_hs": row_hs, "lab_fs": lab_fs,
            "bank_rows": bank_rows, "height": body_h + 2 * mm}


def _table_zone_height(w: float, col_labels: list | None, row_labels: list | None,
                       cells: list[list[dict]], font_size: int,
                       sub_badge_color: Color | None = None, response_layout: dict | None = None,
                       wrong_answers: list | None = None) -> float:
    return _table_geometry(w, col_labels, row_labels, cells, font_size,
                           sub_badge_color, response_layout, wrong_answers)["height"]


def _matching_column_ys(left_h: list[float], right_h: list[float]) -> tuple[list[list[float]], float]:
    """Centre vertical de chaque point depuis le haut de la zone, et hauteur totale.

    À nombre égal, chaque rangée porte ses deux points face à face. Sinon la colonne
    la plus courte (pièges en face) se centre sur l'autre : les deux colonnes partagent
    le même axe horizontal, au lieu de laisser un vide sous la plus courte."""
    def pitch(height: float) -> float:
        return max(6.5 * mm, height + 2 * mm)

    if len(left_h) == len(right_h):
        rows = [max(pitch(a), pitch(b)) for a, b in zip(left_h, right_h)]
        ys, top = [], 0.0
        for row in rows:
            ys.append(top + row / 2)
            top += row
        return [ys, list(ys)], top

    def stack(heights: list[float]) -> tuple[list[float], float]:
        ys, top = [], 0.0
        for height in heights:
            ys.append(top + pitch(height) / 2)
            top += pitch(height)
        return ys, top

    stacks = [stack(left_h), stack(right_h)]
    total = max(stacks[0][1], stacks[1][1])
    return [[y + (total - used) / 2 for y in ys] for ys, used in stacks], total


def _matching_geometry(left: list, right: list, font_size: float, width: float) -> dict:
    """Une seule mesure pour le dessin, la pagination et les cibles CV.

    Colonnes de points fixes ; chaque rangée prend la hauteur du plus grand
    libellé des deux côtés. Le groupe entier est centré, le texte gauche
    aligné à droite. Le couloir de tracé ne contient aucune étiquette.

    Un libellé ne se replie qu'en dernier recours : s'il manque de la place, le
    couloir de tracé se resserre d'abord (jusqu'à _MATCHING_LANE_MIN), puis les
    colonnes se partagent le reste au prorata de ce qui leur manque.
    """
    dot, gap = _MATCHING_PASTILLE, 2.5 * mm
    groups = [left, right]
    natural = [max((_natural_w(str(v), font_size) for v in g), default=0) for g in groups]
    floors = [max((_unbreakable_w(str(v), font_size) for v in g), default=0) for g in groups]
    room = width - 2 * CARD_PAD - 2 * dot - 2 * gap      # labels + couloir
    lane = min(_MATCHING_LANE, max(_MATCHING_LANE_MIN, room - sum(natural)))
    available = room - lane
    widths = natural if sum(natural) <= available else _fit_widths(natural, floors, available)
    layouts = [[_rich_layout(str(v), max(1, widths[i]), font_size, parse_blocks=False)
                for v in g] for i, g in enumerate(groups)]
    ys, body_h = _matching_column_ys([lay["height"] for lay in layouts[0]],
                                     [lay["height"] for lay in layouts[1]])
    total_w = sum(widths) + 2 * dot + 2 * gap + lane
    return {"widths": widths, "layouts": layouts, "ys": ys,
            "width": total_w, "height": body_h + 3 * mm,
            "dot": dot, "gap": gap, "lane": lane}


# Disposition HORIZONTALE (points du haut reliés aux points du bas) : réservée
# aux étiquettes très courtes (nombres, unités, petites expressions), elle
# remplace la disposition en colonnes seulement si elle est nettement plus
# compacte, sans replier aucune étiquette ni serrer les points.
_MATCHING_H_PITCH_MIN = 9.0 * mm   # écart mini entre deux points d'une rangée
_MATCHING_H_PITCH_MAX = 16.0 * mm  # au-delà, traits trop couchés : rangée resserrée
_MATCHING_H_LABEL_PAD = 1.5 * mm   # marge d'une étiquette dans sa case
_MATCHING_H_LABEL_GAP = 1.5 * mm   # étiquette ↔ point
_MATCHING_H_MIN_ITEMS = 3          # à 2 éléments, les colonnes restent la norme
_MATCHING_H_GAIN = 0.85            # horizontal seulement s'il gagne >= 15 % de hauteur


def _matching_horizontal_geometry(left: list, right: list, font_size: float,
                                  width: float) -> dict | None:
    """Géométrie horizontale, ou None si elle n'est pas présentable : trop
    d'éléments pour la largeur, ou une étiquette qui ne tient pas sur une ligne
    dans sa case."""
    n = max(len(left), len(right))
    if n < _MATCHING_H_MIN_ITEMS:
        return None
    pitch = min(_MATCHING_H_PITCH_MAX, (width - 2 * CARD_PAD) / n)
    if pitch < _MATCHING_H_PITCH_MIN:
        return None
    label_w = pitch - _MATCHING_H_LABEL_PAD
    groups = [left, right]
    if any(_natural_w(str(v), font_size) > label_w for g in groups for v in g):
        return None
    layouts = [[_rich_layout(str(v), label_w, font_size, parse_blocks=False) for v in g]
               for g in groups]
    if any(len(lay["lines"]) != 1 for g in layouts for lay in g):
        return None
    bands = [max((lay["height"] for lay in g), default=0.0) for g in layouts]
    dot, lane = _MATCHING_PASTILLE, _MATCHING_LANE
    return {"orientation": "horizontal", "pitch": pitch, "label_w": label_w,
            "layouts": layouts, "bands": bands, "dot": dot, "lane": lane,
            "width": pitch * n,
            "height": (3 * mm + bands[0] + bands[1] + 2 * _MATCHING_H_LABEL_GAP
                       + 2 * dot + lane)}


def _matching_layout(left: list, right: list, font_size: float, width: float) -> dict:
    """Disposition retenue pour un exercice « points à relier » : en colonnes
    (`_matching_geometry`) par défaut, horizontale seulement si elle est
    présentable ET nettement plus compacte. Une seule décision, partagée par
    la mesure de hauteur, le dessin et le choix d'un ordre lisible."""
    vertical = {**_matching_geometry(left, right, font_size, width), "orientation": "vertical"}
    horizontal = _matching_horizontal_geometry(left, right, font_size, width)
    if horizontal and horizontal["height"] <= _MATCHING_H_GAIN * vertical["height"]:
        return horizontal
    return vertical


def _matching_zone_height(left: list, right: list, font_size: int,
                          width: float = COL_W) -> float:
    return _matching_layout(left, right, font_size, width)["height"]


def _matching_positions(geo: dict, order: tuple[int, ...] | None = None,
                        n_left: int = 0, n_right: int = 0) -> tuple[list, list, float]:
    """Positions des points le long de leur rangée (gauche/haut, droite/bas)
    pour l'ordre `order` de la colonne de droite, et l'écart entre les deux
    rangées de points. En colonnes, la hauteur d'une rangée dépend du plus
    haut des deux libellés qu'elle porte, donc de l'ordre."""
    lane = geo["dot"] + geo["lane"]
    if geo.get("orientation") == "horizontal":
        pitch = geo["pitch"]
        width = pitch * max(n_left, n_right)

        def row(k: int) -> list[float]:
            x0 = (width - pitch * k) / 2
            return [x0 + pitch * (i + 0.5) for i in range(k)]
        return row(n_left), row(n_right), lane
    lh = [lay["height"] for lay in geo["layouts"][0]]
    rh = [lay["height"] for lay in geo["layouts"][1]]
    order = order if order is not None else tuple(range(n_right))
    ys, _total = _matching_column_ys(lh[:n_left], [rh[order[i]] for i in range(n_right)])
    return ys[0], ys[1], lane


# Disposition lisible des points à relier : l'ordre de la colonne de droite est
# libre (seules les paires comptent). On écarte les dispositions que la lecture
# CV — et l'œil — tranchent mal : trois droites concourantes, croisements à
# angle fermé ou collés aux points, trait qui frôle un autre point. Un trait
# droit (élément en face de sa réponse) donne la réponse : évité si possible.
_LEGIBLE_MIN_ANGLE = 25.0          # degrés : croisement franc
_LEGIBLE_CROSS_SEP = 2.5 * mm      # deux croisements jamais confondus
_LEGIBLE_END_MARGIN = 3.0 * mm     # croisement loin des rangées de points
_LEGIBLE_DOT_CLEAR = 2.5 * mm      # un trait passe loin des autres points
_LEGIBLE_MAX_ITEMS = 7             # au-delà : ordre d'origine (5040 permutations)


def _matching_flaws(left_pos: list[float], right_pos: list[float], lane: float,
                    links: list[tuple[int, int]]) -> float:
    """Défauts d'une disposition (0 = lisible). `left_pos`/`right_pos` :
    positions des points le long de leur rangée, `lane` : écart entre les deux
    rangées, `links` : (point gauche, place à droite) de chaque trait attendu.
    Repère indifférent à l'orientation : u le long du trait, v le long des rangées."""
    segs = [((0.0, left_pos[a]), (lane, right_pos[b])) for a, b in links]
    flaws = 0.0
    crossings = []
    for (p1, q1), (p2, q2) in itertools.combinations(segs, 2):
        d1 = (q1[0] - p1[0], q1[1] - p1[1])
        d2 = (q2[0] - p2[0], q2[1] - p2[1])
        den = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(den) < 1e-9:
            continue                              # parallèles : jamais confondus
        t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / den
        if not 0.0 < t < 1.0:
            continue
        x, y = p1[0] + t * d1[0], p1[1] + t * d1[1]
        crossings.append((x, y))
        angle = abs(math.degrees(math.atan2(d1[1], d1[0]) - math.atan2(d2[1], d2[0])))
        angle = min(angle, 180.0 - angle)
        flaws += max(0.0, _LEGIBLE_MIN_ANGLE - angle) / _LEGIBLE_MIN_ANGLE
        flaws += max(0.0, _LEGIBLE_END_MARGIN - min(x, lane - x)) / _LEGIBLE_END_MARGIN
    for (x1, y1), (x2, y2) in itertools.combinations(crossings, 2):
        flaws += max(0.0, _LEGIBLE_CROSS_SEP - math.hypot(x2 - x1, y2 - y1)) / _LEGIBLE_CROSS_SEP
    for (a, b), ((x0, y0), (x1, y1)) in zip(links, segs):
        length = math.hypot(x1 - x0, y1 - y0)
        for x, row, own in ((0.0, left_pos, a), (lane, right_pos, b)):
            for r, y in enumerate(row):
                if r == own:
                    continue
                gap = abs((x1 - x0) * (y0 - y) - (x0 - x) * (y1 - y0)) / length
                flaws += max(0.0, _LEGIBLE_DOT_CLEAR - gap) / _LEGIBLE_DOT_CLEAR
    return flaws


def _matching_order_defects(geo: dict, n_left: int, n_right: int,
                            links: list[tuple[int, int]],
                            order: tuple[int, ...]) -> tuple[float, int]:
    """(défauts de tracé, traits droits) de la colonne de droite dans cet ordre.
    Les défauts comptent notamment les droites concourantes en un même point."""
    lpos, rpos, lane = _matching_positions(geo, order, n_left, n_right)
    pos = {old: new for new, old in enumerate(order)}
    placed = [(a, pos[b]) for a, b in links]
    flaws = round(_matching_flaws(lpos, rpos, lane, placed), 6)
    straight = sum(1 for a, b in placed if abs(lpos[a] - rpos[b]) < 0.5 * mm)
    return flaws, straight


def shuffled_legible_order(left: list, right: list, pairs: list, rng, font_size: float = 9,
                           width: float = COL_W, tries: int = 120) -> tuple[int, ...] | None:
    """Ordre de la colonne de droite tiré au hasard, jamais moins lisible que
    l'ordre actuel : mêmes défauts au plus (droites concourantes comprises) et
    pas plus d'un trait droit, sauf si l'ordre actuel en a déjà davantage. None
    si aucun tirage ne convient : l'ordre actuel est alors conservé."""
    n = len(right)
    links = [(int(p[0]), int(p[1])) for p in pairs or []
             if isinstance(p, (list, tuple)) and len(p) == 2]
    if (n < 2 or not links
            or any(not (0 <= a < len(left) and 0 <= b < n) for a, b in links)):
        return None
    geo = _matching_layout(left, right, font_size, width)
    flaws, straight = _matching_order_defects(geo, len(left), n, links, tuple(range(n)))
    order = list(range(n))
    for _ in range(tries):
        rng.shuffle(order)
        got_flaws, got_straight = _matching_order_defects(geo, len(left), n, links, tuple(order))
        if got_flaws <= flaws and got_straight <= max(1, straight):
            return tuple(order)
    return None


def _links_cross(links: list[tuple[int, int]], order: tuple[int, ...]) -> bool:
    """Les traits se croisent-ils dans cet ordre de la colonne de droite ? Des traits
    parallèles (même ordre à gauche et à droite) se devinent à vue."""
    pos = {old: new for new, old in enumerate(order)}
    ends = [pos[b] for _a, b in sorted(links)]
    return any(x > y for x, y in zip(ends, ends[1:]))


def legible_order(left: list, right: list, pairs: list, font_size: float = 9,
                  width: float = COL_W, keep_crossing: bool = False) -> tuple[int, ...] | None:
    """Ordre de la colonne de droite (nouvelle place -> ancien indice) pour une
    lecture sans ambiguïté, dans la disposition retenue (colonnes ou
    horizontale) ; None pour garder l'ordre d'origine — déjà lisible et sans
    plus d'un élément en face de sa réponse. Sinon la permutation la moins
    défectueuse, puis avec le moins de traits droits (réponse en face), puis la
    plus proche de l'original (choix déterministe : le même exercice donne
    toujours la même carte, à l'aperçu comme à l'impression)."""
    n = len(right)
    links = [(int(p[0]), int(p[1])) for p in pairs or []
             if isinstance(p, (list, tuple)) and len(p) == 2]
    if (n < 2 or n > _LEGIBLE_MAX_ITEMS or not links
            or any(not (0 <= a < len(left) and 0 <= b < n) for a, b in links)):
        return None
    geo = _matching_layout(left, right, font_size, width)

    def cost(order: tuple[int, ...]) -> tuple:
        flaws, straight = _matching_order_defects(geo, len(left), n, links, order)
        moved = sum(1 for new, old in enumerate(order) if new != old)
        # Carte dont l'auteur a écrit l'ordre : jamais de traits parallèles, même si
        # c'est l'ordre le plus « propre » ; la lisibilité départage les ordres croisés.
        flat = 0 if not keep_crossing or _links_cross(links, order) else 1
        return flat, flaws, straight, moved

    flat, flaws, straight, _moved = cost(tuple(range(n)))
    if flat == 0 and flaws == 0 and straight <= 1:
        return None
    best = min(itertools.permutations(range(n)), key=cost)
    return None if best == tuple(range(n)) else best


def legible_matching(left: list, right: list, pairs: list, font_size: float = 9,
                     width: float = COL_W) -> tuple[list, list]:
    """`legible_order` appliqué : (colonne de droite, paires renumérotées)."""
    order = legible_order(left, right, pairs, font_size, width)
    if order is None:
        return right, pairs
    pos = {old: new for new, old in enumerate(order)}
    return [right[old] for old in order], [[int(a), pos[int(b)]] for a, b in pairs]


def _zone_height(response_type: str, choices: list[str], width: float,
                 font_size: int, grading: dict | None = None,
                 inline: bool = False,
                 sub_badge_color: Color | None = None,
                 expected: dict | None = None) -> float:
    grading = grading or {}
    if response_type in ("qcm_single", "qcm_multiple"):
        _items, total_h, _ncols = _qcm_layout(choices, width - 2 * CARD_PAD, font_size)
        return total_h + 2.5 * mm
    if response_type == "checkbox_grid":
        return _grid_zone_height(width, grading.get("cols"), grading.get("rows"), font_size)
    if response_type == "short_text":
        return 0.0 if inline else _response_field_size(expected or {}, grading)[1] + 2 * mm
    if response_type == "multi_blank":
        return 0.0  # cases dessinées en ligne dans l'énoncé, jamais de zone dédiée
    if response_type == "multiline_text":
        lines = max(3, min(12, int(grading.get("lines", 5))))
        return lines * MULTILINE_ROW_H + 4 * mm + (
            FRACTION_EXTRA_H if _expected_has_fraction(expected) else 0.0)
    if response_type == "table_fill":
        cells = grading.get("cells") or [[]]
        return _table_zone_height(width, grading.get("col_labels"),
                                  grading.get("row_labels"), cells, font_size,
                                  sub_badge_color, grading.get("response_layout"), (grading.get("feedback") or {}).get("wrong_answers"))
    if response_type == "matching":
        return _matching_zone_height(grading.get("left", []), grading.get("right", []),
                                     font_size, width)
    if response_type == "manual_drawing":
        if grading.get("construction"):
            return construction.zone_height(grading["construction"])
        return _MANUAL_DRAWING_H
    return 13 * mm


def _cell_display_text(cell: dict) -> str:
    """Texte imprimé pour une cellule "given" (déjà donnée dans le manuel)."""
    ctype = cell.get("type")
    if ctype == "rational":
        num, den = cell["value"]
        return f"$\\dfrac{{{num}}}{{{den}}}$"
    if ctype == "decimal":
        return f"{cell['value']:g}"
    return str(cell.get("value", ""))


def _table_frame(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                 corner_w: float, corner_h: float) -> None:
    """Cadre d'un tableau. La cellule d'angle est vide quand il y a un libellé de ligne
    et un libellé de colonne : ses deux traits extérieurs sont omis, pour qu'un élève ne
    la prenne pas pour une case à remplir."""
    if corner_w <= 0 or corner_h <= 0:
        c.rect(x, y, w, h, stroke=1, fill=0)
        return
    top = y + h
    c.line(x + corner_w, top, x + w, top)
    c.line(x + w, top, x + w, y)
    c.line(x + w, y, x, y)
    c.line(x, y, x, top - corner_h)


def _draw_table_zone(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                     col_labels: list | None, row_labels: list | None,
                     cells: list[list[dict]], font_size: int,
                     sub_badge_color: Color | None = None, response_layout: dict | None = None,
                     wrong_answers: list | None = None) -> dict:
    geo = _table_geometry(w, col_labels, row_labels, cells, font_size,
                          sub_badge_color, response_layout, wrong_answers)
    cols = geo["cols"]
    head_h, lab_fs = geo["head_h"], geo["lab_fs"]
    col_ws, col_offsets = geo["col_ws"], geo["col_offsets"]
    rowlab_w, bank_w = geo["rowlab_w"], geo["bank_w"]
    inner = w - 2 * CARD_PAD
    # tableau CENTRÉ dans la carte (jamais justifié à droite)
    x0 = x + CARD_PAD + (max(0.0, (inner - geo["total_w"]) / 2)
                         if (response_layout or {}).get("align", "center") == "center" else 0)
    grid_top = y + h - 1 * mm

    # géométrie par INDICE D'ORIGINE : cells_meta[i][j] doit rester aligné sur
    # expected_json.cells (correction case par case, OCR, overlay).
    cells_meta = [[None] * cols for _ in range(geo["rows"])]

    for b, rows_in_bank in enumerate(geo["bank_rows"]):
        bank_x = x0 + b * (bank_w + _TABLE_BANK_GAP)
        grid_x = bank_x + rowlab_w
        bank_body_h = head_h + sum(geo["row_hs"][i] for i in rows_in_bank)
        grid_bottom = grid_top - bank_body_h

        # cadre saumon de TOUTE la bande (colonne énoncé + colonnes cases)
        c.setStrokeColor(DROPOUT)
        c.setLineWidth(0.7)
        _table_frame(c, bank_x, grid_bottom, bank_w, bank_body_h,
                     rowlab_w if col_labels else 0.0, head_h)
        c.setLineWidth(0.5)
        if col_labels:
            c.setFillColor(black)
            for j, lay in enumerate(geo["col_lays"]):
                _draw_rich(c, grid_x + col_offsets[j] + 1 * mm,
                           grid_top - (head_h - lay["height"]) / 2, lay,
                           centered=True, width=col_ws[j] - 2 * mm)
            c.setStrokeColor(DROPOUT)
            c.line(bank_x, grid_top - head_h, bank_x + bank_w, grid_top - head_h)
        # séparateurs verticaux (toute la hauteur) : colonne énoncé | cases, puis
        # entre colonnes de cases.
        c.setStrokeColor(DROPOUT)
        if rowlab_w > 0:
            c.line(grid_x, grid_bottom, grid_x, grid_top)
        for j in range(1, cols):
            cx_sep = grid_x + col_offsets[j]
            c.line(cx_sep, grid_bottom, cx_sep, grid_top)

        ry_top = grid_top - head_h
        for local_i, i in enumerate(rows_in_bank):
            row_h = geo["row_hs"][i]
            if local_i > 0:
                c.setStrokeColor(DROPOUT)
                c.setLineWidth(0.5)
                c.line(bank_x, ry_top, bank_x + bank_w, ry_top)
            # énoncé de la ligne : centré (H et V) dans la colonne énoncé
            if rowlab_w > 0 and i < len(geo["row_lays"]):
                lay = geo["row_lays"][i]
                _draw_rich(c, bank_x + _TABLE_CELL_PAD, ry_top - (row_h - lay["height"]) / 2,
                           lay, centered=True, width=rowlab_w - 2 * _TABLE_CELL_PAD)
            for j in range(cols):
                col_w = col_ws[j]
                cx = grid_x + col_offsets[j]
                # La case REMPLIT sa cellule (un simple retrait pour ne pas
                # toucher les traits du tableau) : c'est la cellule qui est
                # dimensionnée sur la réponse attendue (cf. _col_kind /
                # _COL_KIND_WIDTH), la case n'a aucune raison d'être plus petite
                # qu'elle. Avant, une case plafonnée à 20x8 mm laissait le reste
                # de la cellule en blanc perdu, et l'élève écrivait à l'étroit.
                bw = max(4 * mm, col_w - 2 * _TABLE_CELL_PAD)
                bh = max(4 * mm, row_h - 2 * _TABLE_CELL_PAD)
                bx = cx + (col_w - bw) / 2
                by = ry_top - row_h + (row_h - bh) / 2
                cell = cells[i][j] if i < len(cells) and j < len(cells[i]) else None
                boxes = []
                if cell and cell.get("input") == "single_choice" and not cell.get("given"):
                    labels = cell["choices"]
                    box_size = 3 * mm
                    sizes = [box_size + 1 * mm + _natural_w(label, lab_fs) + 2 * mm for label in labels]
                    cursor = cx + max(0.0, (col_w - sum(sizes)) / 2)
                    for index, (label, size) in enumerate(zip(labels, sizes)):
                        box_y = ry_top - row_h / 2 - box_size / 2
                        c.setStrokeColor(DROPOUT)
                        c.rect(cursor, box_y, box_size, box_size)
                        c.setFillColor(black)
                        c.setFont(_font(), lab_fs)
                        c.drawString(cursor + box_size + mm, box_y + 0.5 * mm, label)
                        boxes.append({"index": index, "value": label, "x_pt": cursor, "y_pt": box_y, "w_pt": box_size, "h_pt": box_size})
                        cursor += size
                elif cell and cell.get("given"):
                    c.setFillColor(black)
                    lay = _rich_layout(_cell_display_text(cell), col_w - 2 * mm, lab_fs,
                                       parse_blocks=False)
                    _draw_rich(c, cx + 1 * mm, ry_top - (row_h - lay["height"]) / 2, lay,
                               centered=True, width=col_w - 2 * mm)
                else:
                    c.setStrokeColor(DROPOUT)
                    c.setLineWidth(0.7)
                    c.roundRect(bx, by, bw, bh, 0.8 * mm)
                cells_meta[i][j] = {"x_pt": bx, "y_pt": by, "w_pt": bw, "h_pt": bh, **({"input": "single_choice", "boxes": boxes} if boxes else {})}
            ry_top -= row_h
    c.setStrokeColor(black)
    c.setFillColor(black)
    return {"cells": cells_meta}


def _draw_matching_horizontal(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                              geo: dict) -> dict:
    """Rangée du haut (éléments, étiquettes au-dessus des points) reliée à la
    rangée du bas (réponses, étiquettes en dessous) ; chaque rangée centrée."""
    p, pitch, label_w = geo["dot"], geo["pitch"], geo["label_w"]
    top = y + h - 1.5 * mm
    band_top, band_bottom = geo["bands"]
    centers = [top - band_top - _MATCHING_H_LABEL_GAP - p / 2]
    centers.append(centers[0] - p - geo["lane"])
    label_mid = [centers[0] + p / 2 + _MATCHING_H_LABEL_GAP + band_top / 2,
                 centers[1] - p / 2 - _MATCHING_H_LABEL_GAP - band_bottom / 2]
    points = [[], []]
    for side in (0, 1):
        lays = geo["layouts"][side]
        x0 = x + (w - pitch * len(lays)) / 2
        for i, lay in enumerate(lays):
            cx = x0 + pitch * (i + 0.5)
            _draw_rich(c, cx - label_w / 2, _centered_top(lay, label_mid[side]), lay,
                       centered=True, width=label_w)
            c.setFillColor(black)
            c.circle(cx, centers[side], _MATCHING_DOT / 2, stroke=0, fill=1)
            points[side].append({"index": i, "x_pt": cx - p / 2, "y_pt": centers[side] - p / 2,
                                 "w_pt": p, "h_pt": p})
    c.setFillColor(black)
    c.setStrokeColor(black)
    return {"left_points": points[0], "right_points": points[1], "orientation": "horizontal"}


def _draw_matching_zone(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                        left: list[str], right: list[str], font_size: int) -> dict:
    geo = _matching_layout(left, right, font_size, w)
    if geo["orientation"] == "horizontal":
        return _draw_matching_horizontal(c, x, y, w, h, geo)
    p, gap = geo["dot"], geo["gap"]
    lx = x + (w - geo["width"]) / 2
    ldot = lx + geo["widths"][0] + gap
    rdot = ldot + p + geo["lane"]
    top = y + h - 1.5 * mm
    points = [[], []]
    for side, px in enumerate((ldot, rdot)):
        tx = lx if side == 0 else px + p + gap
        for i, (lay, offset) in enumerate(zip(geo["layouts"][side], geo["ys"][side])):
            cy = top - offset
            _draw_rich(c, tx, _centered_top(lay, cy), lay,
                       width=geo["widths"][side], right_aligned=side == 0)
            c.setFillColor(black)
            c.circle(px + p / 2, cy, _MATCHING_DOT / 2, stroke=0, fill=1)
            points[side].append({"index": i, "x_pt": px, "y_pt": cy - p / 2,
                                 "w_pt": p, "h_pt": p})
    c.setFillColor(black)
    c.setStrokeColor(black)
    return {"left_points": points[0], "right_points": points[1]}


# ---- grille cochée (checkbox_grid) : une case cochée par ligne, lue par CV ----
# Mêmes cases + fenêtre de détection que le QCM (worker_cv.qcm_densities/select) :
# la grille est un QCM à choix unique PAR LIGNE. La 1re colonne porte l'énoncé de
# la sous-question, les suivantes une case cochable par option (Vrai/Faux…).
_GRID_HEAD_MIN_H = 5.5 * mm
_GRID_CELL_PAD = 1.4 * mm
_GRID_BOX = 3.2 * mm                  # case cochable imprimée (confort > QCM 2 mm)
_GRID_OPT_MIN_W = 13.0 * mm           # largeur mini d'une colonne d'option
_GRID_ROWLAB_MIN_W = 24.0 * mm
_GRID_ROWLAB_COMPACT_W = 14.0 * mm    # plancher d'une colonne de libellés très courts
_GRID_ROW_MIN_H = max(_GRID_BOX + 2 * _GRID_CELL_PAD, 7.0 * mm)
_GRID_DETECT_MARGIN = 1.0 * mm


def _grid_geometry(w: float, cols: list[str], rows: list[dict], font_size: int) -> dict:
    ncols = max(1, len(cols))
    inner = w - 2 * CARD_PAD
    lab_fs = max(6, font_size - 1)
    # colonne d'option = assez large pour son libellé de tête + la case
    head_nat = max((max((ln["w"] for ln in _rich_layout(str(cl), 30 * mm, lab_fs,
                                                       parse_blocks=False)["lines"]),
                        default=0.0) for cl in cols), default=0.0)
    opt_w = max(_GRID_OPT_MIN_W, head_nat + 2 * _GRID_CELL_PAD)
    rowlab_w = inner - ncols * opt_w
    if rowlab_w < _GRID_ROWLAB_MIN_W:      # colonne énoncé trop étroite : on rogne les options
        opt_w = max(_GRID_BOX + 2 * _GRID_CELL_PAD, (inner - _GRID_ROWLAB_MIN_W) / ncols)
        rowlab_w = inner - ncols * opt_w
    # Pas de blanc inutile dans les libellés : la grille se réduit à son contenu, puis
    # le dessin la centre dans la carte.
    natural = max((_natural_w(str(r.get("label", "")), lab_fs) for r in rows), default=0.0)
    rowlab_w = min(rowlab_w, max(natural + 2 * _GRID_CELL_PAD, _GRID_ROWLAB_COMPACT_W))
    head_lays = [_rich_layout(str(cl), opt_w - 2 * mm, lab_fs, parse_blocks=False)
                 for cl in cols]
    head_h = max([_GRID_HEAD_MIN_H] + [lay["height"] + 2 * _GRID_CELL_PAD for lay in head_lays])
    row_lays = [_rich_layout(str(r.get("label", "")),
                             max(8 * mm, rowlab_w - 2 * _GRID_CELL_PAD), lab_fs,
                             parse_blocks=False) for r in rows]
    row_hs = [max(_GRID_ROW_MIN_H, lay["height"] + 2 * _GRID_CELL_PAD) for lay in row_lays]
    body_h = head_h + sum(row_hs)
    return {"ncols": ncols, "opt_w": opt_w, "rowlab_w": rowlab_w, "head_h": head_h,
            "head_lays": head_lays, "row_lays": row_lays, "row_hs": row_hs,
            "lab_fs": lab_fs, "height": body_h + 2 * mm}


def _grid_zone_height(w: float, cols: list, rows: list, font_size: int) -> float:
    return _grid_geometry(w, cols or [], rows or [], font_size)["height"]


def _draw_grid_zone(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                    cols: list[str], rows: list[dict], font_size: int) -> dict:
    geo = _grid_geometry(w, cols, rows, font_size)
    ncols, opt_w, rowlab_w, head_h = geo["ncols"], geo["opt_w"], geo["rowlab_w"], geo["head_h"]
    inner = w - 2 * CARD_PAD
    grid_w = rowlab_w + ncols * opt_w
    x0 = x + CARD_PAD + max(0.0, (inner - grid_w) / 2)       # grille centrée
    grid_top = y + h - 1 * mm
    body_h = head_h + sum(geo["row_hs"])
    grid_bottom = grid_top - body_h
    grid_x = x0 + rowlab_w                                    # début des colonnes d'option

    c.setStrokeColor(DROPOUT)
    c.setLineWidth(0.7)
    _table_frame(c, x0, grid_bottom, grid_w, body_h, rowlab_w, head_h)
    c.setLineWidth(0.5)
    c.setFillColor(black)
    for j, lay in enumerate(geo["head_lays"]):               # libellés de colonnes
        _draw_rich(c, grid_x + j * opt_w + 1 * mm, _centered_top(lay, grid_top - head_h / 2),
                   lay, centered=True, width=opt_w - 2 * mm)
    c.setStrokeColor(DROPOUT)
    c.line(x0, grid_top - head_h, x0 + grid_w, grid_top - head_h)
    c.line(grid_x, grid_bottom, grid_x, grid_top)            # séparateur énoncé | options
    for j in range(1, ncols):
        cx = grid_x + j * opt_w
        c.line(cx, grid_bottom, cx, grid_top)

    boxes = []
    ry_top = grid_top - head_h
    for i, r in enumerate(rows):
        row_h = geo["row_hs"][i]
        if i > 0:
            c.setStrokeColor(DROPOUT)
            c.setLineWidth(0.5)
            c.line(x0, ry_top, x0 + grid_w, ry_top)
        lay = geo["row_lays"][i]                              # énoncé de la sous-question
        c.setFillColor(black)
        # centré dans sa cellule, sur les deux axes, comme dans un tableau à remplir
        _draw_rich(c, x0 + _GRID_CELL_PAD, _centered_top(lay, ry_top - row_h / 2), lay,
                   centered=True, width=rowlab_w - 2 * _GRID_CELL_PAD)
        for j in range(ncols):
            cx = grid_x + j * opt_w
            bw = bh = _GRID_BOX
            bx = cx + (opt_w - bw) / 2
            by = ry_top - row_h + (row_h - bh) / 2
            c.setStrokeColor(DROPOUT)
            c.setLineWidth(0.8)
            c.rect(bx, by, bw, bh, stroke=1, fill=0)
            dm = _GRID_DETECT_MARGIN
            boxes.append({"row": i, "col": j, "index": i * ncols + j,
                          "x_pt": bx, "y_pt": by, "w_pt": bw, "h_pt": bh,
                          "detect": {"x_pt": bx - dm, "y_pt": by - dm,
                                     "w_pt": bw + 2 * dm, "h_pt": bh + 2 * dm}})
        ry_top -= row_h
    c.setStrokeColor(black)
    c.setFillColor(black)
    return {"boxes": boxes, "ncols": ncols}


QCM_LABEL_GAP = 1.6 * mm     # blanc entre la case élève et son libellé


def _qcm_label_geo(bx: float, box: float, row_top: float, lay: dict) -> dict:
    lw = max((ln["w"] for ln in lay["lines"]), default=0.0)
    return {"x_pt": bx + box + QCM_LABEL_GAP, "y_pt": row_top - lay["height"],
            "w_pt": lw, "h_pt": lay["height"]}


def _infer_qcm_labels(choices: list[str], zone: dict, boxes: list[dict]) -> dict:
    """Libellés QCM d'une copie imprimée AVANT l'enregistrement de leur
    géométrie : on rejoue `_qcm_layout` (même code que l'impression) et on
    retient le corps de texte qui replace EXACTEMENT les cases enregistrées."""
    by_index = {b.get("index"): b for b in boxes}
    top = zone["y_pt"] + zone["h_pt"] - 2 * mm
    best, best_err = None, None
    for fs10 in range(60, 145, 5):
        fs = fs10 / 10
        try:
            items, _h, _n = _qcm_layout(choices, zone["w_pt"] - 2 * CARD_PAD, fs)
        except Exception:  # noqa: BLE001 — une police introuvable ne doit rien casser
            continue
        err, geo = 0.0, {}
        for it in items:
            b = by_index.get(it["index"])
            if b is None:
                continue
            bx = zone["x_pt"] + CARD_PAD + it["dx"] + QCM_CORR_RESERVE
            row_top = top - it["dy"]
            first_asc = it["lay"]["lines"][0]["asc"] if it["lay"]["lines"] else fs * 0.78
            by = row_top - first_asc + fs * 0.35 - it["box"] / 2
            err += abs(bx - b["x_pt"]) + abs(by - b["y_pt"])
            geo[it["index"]] = _qcm_label_geo(bx, it["box"], row_top, it["lay"])
        if geo and (best_err is None or err < best_err):
            best, best_err = geo, err
    # au-delà d'1 pt d'écart moyen par case, la disposition n'est pas retrouvée
    if best is None or best_err > 1.0 * max(1, len(best)):
        return {}
    return best


def qcm_answer_rects(choices: list[str], zone: dict, boxes: list[dict]) -> dict:
    """Rectangle englobant case + libellé de chaque choix QCM (index -> rect),
    pour ENTOURER une bonne réponse ou BARRER une réponse fausse à l'overlay.
    Libellé enregistré à la génération, sinon retrouvé (`_infer_qcm_labels`),
    sinon la case seule."""
    inferred = (_infer_qcm_labels(choices, zone, boxes)
                if choices and any(not b.get("label") for b in boxes) else {})
    rects = {}
    for b in boxes:
        x0, y0 = b["x_pt"], b["y_pt"]
        x1, y1 = x0 + b["w_pt"], y0 + b["h_pt"]
        lab = b.get("label") or inferred.get(b.get("index"))
        if lab:
            x1 = max(x1, lab["x_pt"] + lab["w_pt"])
            y0 = min(y0, lab["y_pt"])
            y1 = max(y1, lab["y_pt"] + lab["h_pt"])
        rects[b.get("index")] = {"x_pt": x0, "y_pt": y0, "w_pt": x1 - x0, "h_pt": y1 - y0}
    return rects


def _draw_answer_zone(c: canvas.Canvas, x: float, y: float, w: float, h: float,
                      response_type: str, choices: list[str], font_size: int,
                      grading: dict | None = None,
                      sub_badge_color: Color | None = None) -> dict:
    """Zone de réponse ÉLÈVE en saumon (dropout). Retourne la méta (positions
    des cases QCM, cellules de tableau, pastilles de points à relier…)."""
    grading = grading or {}
    meta = {}
    c.setStrokeColor(DROPOUT)
    c.setLineWidth(0.9)
    if response_type in ("qcm_single", "qcm_multiple"):
        items, _total_h, _ncols = _qcm_layout(choices, w - 2 * CARD_PAD, font_size)
        boxes = []
        top = y + h - 2 * mm
        for it in items:
            # case ÉLÈVE décalée à droite de QCM_CORR_RESERVE : la place à sa
            # gauche est réservée à la case de correction que l'overlay imprime
            # systématiquement (vide si non attendue, pleine si attendue).
            bx = x + CARD_PAD + it["dx"] + QCM_CORR_RESERVE
            row_top = top - it["dy"] - it.get("drop", 0.0)
            # La case se cale sur le TEXTE (centre de case sur la hauteur d'œil
            # de la 1re ligne du label), et non l'inverse : la poser à partir du
            # haut de la ligne la laissait flotter sous le texte.
            first_asc = it["lay"]["lines"][0]["asc"] if it["lay"]["lines"] else font_size * 0.78
            y_base = row_top - first_asc
            by = y_base + font_size * 0.35 - it["box"] / 2
            c.setStrokeColor(DROPOUT)
            c.rect(bx, by, it["box"], it["box"])
            _draw_rich(c, bx + it["box"] + QCM_LABEL_GAP, row_top, it["lay"])
            c.setStrokeColor(DROPOUT)
            box = it["box"]
            corr_x = bx - QCM_CORR_GAP - box   # case correction (overlay), à gauche
            dm, dmr = QCM_DETECT_MARGIN, QCM_DETECT_MARGIN_R
            boxes.append({"index": it["index"],
                          # géométrie de la case ÉLÈVE réellement imprimée : sert
                          # au marquage d'overlay (coche/croix centrée sur la case)
                          "x_pt": bx, "y_pt": by, "w_pt": box, "h_pt": box,
                          # fenêtre de DÉTECTION élargie (robuste au recalage et à
                          # la coche qui déborde), marge droite réduite (label) —
                          # lue par worker_cv (mesure des cases)
                          "detect": {"x_pt": bx - dm, "y_pt": by - dm,
                                     "w_pt": box + dm + dmr, "h_pt": box + 2 * dm},
                          "correction_box": {"x_pt": corr_x, "y_pt": by,
                                             "w_pt": box, "h_pt": box},
                          # libellé du choix : l'overlay ENTOURE case + libellé
                          # de la bonne réponse (cf. qcm_answer_rects)
                          "label": _qcm_label_geo(bx, box, row_top, it["lay"])})
        meta["boxes"] = boxes
    elif response_type == "checkbox_grid":
        meta = _draw_grid_zone(c, x, y, w, h, grading.get("cols") or [],
                               grading.get("rows") or [], font_size)
    elif response_type == "table_fill":
        meta = _draw_table_zone(c, x, y, w, h, grading.get("col_labels"),
                                grading.get("row_labels"), grading.get("cells") or [],
                                font_size, sub_badge_color, grading.get("response_layout"), (grading.get("feedback") or {}).get("wrong_answers"))
    elif response_type == "matching":
        meta = _draw_matching_zone(c, x, y, w, h, grading.get("left", []),
                                   grading.get("right", []), font_size)
    elif response_type == "manual_drawing" and grading.get("construction"):
        # géométrie à tracer : quadrillage saumon, figure de départ en noir
        meta = construction.draw_zone(c, x + CARD_PAD, y, w - 2 * CARD_PAD, h,
                                      grading["construction"], DROPOUT)
    elif response_type == "manual_drawing":
        c.roundRect(x + CARD_PAD, y + 1 * mm, w - 2 * CARD_PAD, h - 2 * mm, 1.5 * mm)
    else:
        c.roundRect(x + CARD_PAD, y + 1 * mm, w - 2 * CARD_PAD, h - 2 * mm, 1.5 * mm)
        if response_type == "multiline_text":
            c.setLineWidth(0.35)
            line_gap = MULTILINE_ROW_H
            ly = y + h - 1 * mm - line_gap
            while ly > y + 3 * mm:
                c.line(x + CARD_PAD + 1.5 * mm, ly, x + w - CARD_PAD - 1.5 * mm, ly)
                ly -= line_gap
    c.setFillColor(black)
    return meta


def _feedback_reserve_h(lines: int, fs: float) -> float:
    """Hauteur réservée à `lines` lignes de micro-correction. Elle ne dépend que
    du corps, jamais de la police : un sujet dyslexie garde les mêmes zones."""
    return lines * (fs * 1.02 + 2.2) if lines > 0 else 0.0


def reserved_feedback_lines(item: dict) -> int:
    """Lignes de micro-correction à réserver sous une carte, lues dans son
    contrat (grading.feedback.lines ; somme plafonnée pour un composite). Sans
    contrat `feedback`, zéro : les cartes historiques ne changent pas."""
    grading = item.get("grading") or {}
    parts = grading.get("parts")
    if parts:
        total = sum(int(((p.get("grading") or {}).get("feedback") or {}).get("lines") or 0)
                    for p in parts)
        return min(FEEDBACK_MAX_LINES, total)
    return int((grading.get("feedback") or {}).get("lines") or 0)


def _correction_strip_layout(correction: str, w: float, statement_fs: float,
                             guides: str = GUIDES_INCLUDE, *, feedback: str = "",
                             reserve_lines: int = 0) -> dict:
    """Bande de note, avec retour personnalisé optionnel mesuré avant placement.

    Le corrigé de banque `correction` reste ignoré. La place du texte vient de
    `feedback` (message connu au placement) ou de `reserve_lines` (message
    choisi seulement à la correction : la géométrie du sujet est figée avant).
    Les guides vivent dans l'énoncé (encadrés « {{aide}} »).
    Retourne {height, fs, text_w, lay, guides}.
    """
    fs = max(6.0, statement_fs - CORR_FS_DELTA)
    text_w = max(10 * mm, w - 2 * CARD_PAD - STRIP_NOTE_W)
    # Retour personnalisé optionnel, distinct du corrigé de banque : les
    # appelants historiques conservent exactement leur géométrie.
    lay = _rich_layout(feedback, text_w, fs)
    text_h = max(lay["height"], _feedback_reserve_h(reserve_lines, fs))
    return {"height": max(STRIP_MIN_H, text_h + STRIP_PAD_TOP + STRIP_PAD_BOT),
            "fs": fs, "text_w": text_w, "lay": lay, "guides": guides}


def feedback_fits(message: str, lines: int, statement_fs: float = 9.0, *,
                  dyslexic: bool = False) -> bool:
    """Le message tient-il dans la bande réservée, typographie comprise ? Une
    formule haute peut dépasser la réserve : seul le vrai calcul le dit."""
    token = _USE_DYSLEXIC.set(dyslexic)
    try:
        fs = max(6.0, statement_fs - CORR_FS_DELTA)
        if dyslexic:
            fs *= DYSLEXIC_FONT_SCALE
        width = COL_W - 2 * CARD_PAD - STRIP_NOTE_W
        # Une formule en ligne hausse un peu sa ligne : elle peut mordre sur la
        # marge basse de la bande, sans jamais toucher la carte suivante.
        return _rich_layout(message, width, fs)["height"] <= _feedback_reserve_h(
            lines, max(6.0, statement_fs - CORR_FS_DELTA)) + FEEDBACK_FIT_SLACK
    finally:
        _USE_DYSLEXIC.reset(token)


def item_guides_mode(item: dict) -> str:
    """Mode de guide d'une carte, normalisé. Toute valeur autre que « none »
    (dont les anciennes « overlay » / « print ») vaut GUIDES_INCLUDE."""
    return GUIDES_NONE if item.get("guides") == GUIDES_NONE else GUIDES_INCLUDE


def _apply_guides(text: str, mode: str) -> str:
    """Énoncé tel qu'il s'imprime selon le mode de guide de la carte."""
    return statement_mod.strip_guides(text) if mode == GUIDES_NONE else (text or "")


def _exercise_card_h(layout: dict, zone_h: float, strip_h: float,
                     tpl: dict) -> float:
    """Hauteur totale de l'unité (carte + espace + bande de correction),
    toujours placée d'un bloc (jamais coupée par saut de colonne/page).

    Plus de ligne de titre : le badge numéroté vit DANS la 1re ligne de
    l'énoncé (layout["intro"], dimensionnée par _badge_min_asc), et la hauteur
    d'en-tête qu'elle coûtait est rendue au contenu. `strip_h` est la hauteur de
    la bande corrigé, anticipée sur son texte (_correction_strip_layout)."""
    return layout["height"] + zone_h + strip_h + STRIP_GAP + (CARD_PAD_T + CARD_PAD_M + CARD_PAD_B)




def _draw_side_figure(c, x, ty, w, layout, inline_blanks=None):
    """Énoncé et figure côte à côte ; renvoie le y sous le plus haut des deux."""
    fimg, fw, fh = layout["figure"]
    text_x = x + CARD_PAD
    shift = layout.get("figure_shift", 0.0)
    fig_x = x + w - CARD_PAD - fw - shift
    if layout["figure_side"] == "left":
        fig_x = x + CARD_PAD + shift
        text_x = fig_x + fw + _FIG_SIDE_GAP
    fig_top = ty - layout.get("figure_drop", 0.0)
    c.drawImage(fimg, fig_x, fig_top - fh, width=fw, height=fh, mask="auto",
                preserveAspectRatio=True)
    _draw_rich(c, text_x, ty, layout["intro"], blanks=inline_blanks)
    if layout.get("intro_after"):
        _draw_rich(c, x + CARD_PAD, ty - layout["side_top_h"], layout["intro_after"],
                   blanks=inline_blanks)
    return ty - layout["height"]


def _draw_statement_content(c, x, ty, w, layout, inline_blanks=None):
    if layout.get("figure_side"):
        return _draw_side_figure(c, x, ty, w, layout, inline_blanks)
    line_y = _draw_rich(c, x + CARD_PAD, ty, layout["intro"], blanks=inline_blanks)
    # figure INSÉRÉE au marqueur {{figure}} : image entre l'avant et l'après de
    # l'énoncé (§ demande utilisateur — image placée au bon endroit, pas en fin).
    if layout.get("figure_inline") and layout["figure"]:
        fimg, fw, fh = layout["figure"]
        c.drawImage(fimg, x + (w - fw) / 2, line_y - _FIG_MARKER_GAP - fh, width=fw,
                    height=fh, mask="auto", preserveAspectRatio=True)
        line_y -= 2 * _FIG_MARKER_GAP + fh
        if layout.get("intro_after"):
            line_y = _draw_rich(c, x + CARD_PAD, line_y, layout["intro_after"],
                                blanks=inline_blanks)
        if layout["display"]:
            img, dw, dh, _dd = layout["display"]
            c.drawImage(img, x + (w - dw) / 2, line_y - dh - 1 * mm, width=dw,
                        height=dh, mask="auto", preserveAspectRatio=True)
            line_y -= dh + 2.5 * mm
    else:
        if layout["display"]:
            img, dw, dh, _dd = layout["display"]
            c.drawImage(img, x + (w - dw) / 2, line_y - dh - 1 * mm, width=dw,
                        height=dh, mask="auto", preserveAspectRatio=True)
            line_y -= dh + 2.5 * mm
        if layout["figure"]:
            fimg, fw, fh = layout["figure"]
            c.drawImage(fimg, x + (w - fw) / 2, line_y - fh - 0.5 * mm, width=fw,
                        height=fh, mask="auto", preserveAspectRatio=True)
    return ty - layout["height"]


def _draw_exercise_card(c: canvas.Canvas, x: float, y_top: float, w: float,
                        seq: int, layout: dict, zone_h: float, strip: dict,
                        level3: int, response_type: str, choices: list[str],
                        tpl: dict, font_size: float, zone_fs: float,
                        grading: dict | None = None,
                        probleme: bool = False) -> tuple[float, dict, dict]:
    """Carte exercice + bande de correction hors carte (§ correction).
    Retourne (hauteur totale, geo zone réponse, meta).

    `font_size` est le corps du gabarit — celui sur lequel _exercise_layout a
    dimensionné le badge numéroté et son retrait ; `zone_fs` celui qui a servi à
    mesurer `zone_h` ; `strip` la bande corrigé (_correction_strip_layout, sa
    hauteur anticipée sur le texte du corrigé). Tous viennent de
    _exercise_layout et ne se redérivent pas ici : les redériver, c'est les
    désaccorder de la mesure. Le corps de l'énoncé, lui, n'est plus une affaire
    de carte du tout — chaque ligne porte le sien (cf. _rich_layout)."""
    border = HexColor(tpl.get("border", "#C7CDD4"))
    radius = max(0.0, float(tpl.get("radius", 2.2))) * mm
    strip_h = strip["height"]
    card_h = _exercise_card_h(layout, zone_h, strip_h, tpl)
    y = y_top - card_h                              # bas de l'unité entière (carte + strip)
    card_bottom = y + strip_h + STRIP_GAP            # bas de la carte seule (strip exclue)
    card_h_body = card_h - strip_h - STRIP_GAP

    # ombre puis carte (la bordure s'arrête avant la bande de correction)
    if tpl.get("shadow", True):
        c.setFillColor(CARD_SHADOW)
        c.roundRect(x + 1.1, card_bottom - 1.3, w, card_h_body, radius, stroke=0, fill=1)
    c.setFillColor(white)
    c.setStrokeColor(border)
    c.setLineWidth(0.9)
    c.roundRect(x, card_bottom, w, card_h_body, radius, stroke=1, fill=1)

    # énoncé riche (texte + formules PNG), expression finale mise en valeur,
    # figure paramétrée éventuelle ; `blanks` récupère la géométrie d'une
    # éventuelle case de réponse courte insérée en ligne (short_text inline).
    # Le badge numéroté occupe le retrait réservé en tête de 1re ligne.
    ty = card_bottom + card_h_body - CARD_PAD_T
    inline_blanks: list = []
    badge_color = _exercise_badge_color(level3, probleme)
    first = layout["intro"]["lines"][0] if layout["intro"]["lines"] else None
    _draw_badge(c, x + CARD_PAD, ty - (first.get("badge_asc", first["asc"]) if first else font_size * 0.78),
                font_size, str(seq), badge_color)
    _draw_statement_content(c, x, ty, w, layout, inline_blanks)
    c.setFillColor(black)

    # zone réponse élève (saumon) — sauf short_text/multi_blank inline : la ou
    # les case(s) font déjà partie de l'énoncé (inline_blanks), pas de zone
    # dédiée sous le texte
    guide_lay = layout.get("guides") or {"height": 0, "lines": []}
    if layout.get("guides_before_answer"):
        zone_y = card_bottom + CARD_PAD_B
        _draw_rich(c, x + CARD_PAD, zone_y + zone_h + guide_lay["height"], guide_lay)
    else:
        zone_y = card_bottom + CARD_PAD_B + guide_lay["height"]
        _draw_rich(c, x + CARD_PAD, zone_y, guide_lay)
    if response_type == "short_text" and inline_blanks:
        b = inline_blanks[0]
        zone_geo = {"x_pt": b["x_pt"], "y_pt": b["y_pt"], "w_pt": b["w_pt"], "h_pt": b["h_pt"]}
        meta = {}
    elif response_type == "multi_blank" and inline_blanks:
        # une case par occurrence de {{blank}}, stockées comme une unique
        # "ligne" de cellules — même forme que table_fill (meta["cells"]),
        # réutilisée telle quelle par la correction (services.pipeline).
        xs0 = min(b["x_pt"] for b in inline_blanks)
        ys0 = min(b["y_pt"] for b in inline_blanks)
        xs1 = max(b["x_pt"] + b["w_pt"] for b in inline_blanks)
        ys1 = max(b["y_pt"] + b["h_pt"] for b in inline_blanks)
        zone_geo = {"x_pt": xs0, "y_pt": ys0, "w_pt": xs1 - xs0, "h_pt": ys1 - ys0}
        meta = {"cells": [[{"x_pt": b["x_pt"], "y_pt": b["y_pt"],
                            "w_pt": b["w_pt"], "h_pt": b["h_pt"]} for b in inline_blanks]]}
    else:
        zone_x, zone_w = x, w
        if layout.get("figure_grid"):
            # sous l'énoncé, dans la colonne de contenu : le vide éventuel reste en bas
            zone_x, zone_w = x + layout["column_dx"], layout["column_w"]
            zone_y = ty - layout["intro"]["height"] - zone_h
        if response_type == "short_text" and layout.get("response_field_size"):
            field_w = layout["response_field_size"][0] + 2 * CARD_PAD
            zone_x += (zone_w - field_w) / 2
            zone_w = field_w
        meta = _draw_answer_zone(c, zone_x, zone_y, zone_w, zone_h, response_type, choices,
                                 zone_fs, grading, badge_color)
        zone_geo = {"x_pt": zone_x, "y_pt": zone_y, "w_pt": zone_w, "h_pt": zone_h}

    # bande de correction : HORS carte, collée (espace blanc visible, jamais
    # coupée par saut de colonne/page), cadre invisible sur le sujet imprimé —
    # la géométrie reste réservée pour l'overlay de correction.
    meta["correction_strip"] = _strip_meta(c, x, y, w, strip)
    c.setFillColor(black)
    return card_h, zone_geo, meta


def _strip_meta(c: canvas.Canvas, x: float, y: float, w: float,
                strip: dict) -> dict:
    """Géométrie de la bande sous la carte stockée dans la méta de zone (relue
    par l'overlay, cf. services.pipeline, qui y imprime la note). `y` est le
    BAS de l'unité carte+bande."""
    strip_h = strip["height"]
    return {"x_pt": x + CARD_PAD, "y_pt": y + STRIP_PAD_BOT,
            "w_pt": w - 2 * CARD_PAD, "h_pt": strip_h - STRIP_PAD_TOP - STRIP_PAD_BOT,
            "fs": strip["fs"], "guides": strip.get("guides", GUIDES_INCLUDE)}


# ------------------------------------------------------------- copie entière

# Géométrie verticale d'une colonne — UNE seule définition, partagée par le
# placement réel (render_copy) et sa simulation (pages_needed) : deux règles
# distinctes dériveraient, et c'est précisément l'écart entre « ce qu'on croit
# faire tenir » et « ce qui tient » qui fait déborder une copie.
_BOTTOM_LIMIT = MARGIN + QR_MINI + 3 * mm


def _top_of_page(page_idx: int) -> float:
    """Ordonnée de départ des DEUX colonnes (même niveau, toutes les pages) : la
    bande haute fait la hauteur d'un fiduciel — identité sur la 1re page, ligne de
    rappel sur les suivantes — puis 2,5 mm de blanc."""
    return PAGE_H - MARGIN - BAND_H - 2.5 * mm


def pages_needed(heights: list[float]) -> int:
    """Nombre de pages qu'occuperaient des cartes de ces hauteurs (dans cet
    ordre), en appliquant EXACTEMENT la règle de placement de `render_copy` :
    on remplit la colonne de gauche, puis celle de droite, puis on change de
    page — et une carte ne se coupe JAMAIS en deux.

    C'est ce qui remplace l'ancienne `estimate_capacity` : comparer la SOMME
    des hauteurs à la hauteur totale disponible ignorait le bas de colonne
    perdu dès qu'une carte n'y rentre plus. Une copie remplie au plus près de
    la capacité théorique (99 %) débordait donc systématiquement d'une page —
    d'autant plus visible depuis que la banque offre assez d'exercices
    distincts pour vraiment remplir (cf. suppression du plafond de 3)."""
    page_idx, col = 0, 0
    y = _top_of_page(0)
    for h in heights:
        if y - h < _BOTTOM_LIMIT:
            if col == 0:
                col = 1
                y = _top_of_page(page_idx)
                if y - h < _BOTTOM_LIMIT:   # carte plus haute qu'une colonne
                    page_idx, col, y = page_idx + 1, 0, _top_of_page(page_idx + 1)
            else:
                page_idx, col, y = page_idx + 1, 0, _top_of_page(page_idx + 1)
        y -= h
    return page_idx + 1


def column_metrics(pages: int) -> dict:
    """Géométrie des colonnes d'un sujet de `pages` pages, en points PDF —
    servie telle quelle à le mode manuel de l'assistant « Créer un sujet », qui dessine ses
    pages à l'échelle et doit connaître EXACTEMENT la place disponible (la 1re
    page perd la hauteur de l'en-tête élève). Une seule définition, ici : une
    capacité recalculée côté navigateur dériverait du rendu réel."""
    return {
        "page_w": PAGE_W, "page_h": PAGE_H, "col_w": COL_W, "col_gap": COL_GAP,
        "margin": MARGIN, "gap": GAP, "cols_per_page": 2,
        "column_h": [_top_of_page(p) - _BOTTOM_LIMIT for p in range(max(1, pages))],
        # hauteur de toute colonne après la 1re page : le moteur de composition
        # du navigateur en a besoin même pour un sujet d'une seule page
        "column_h_rest": _top_of_page(1) - _BOTTOM_LIMIT,
    }


def pack_reading_order(heights: list[float],
                       tiers: list[int] | None = None) -> list[int]:
    """Ordonne des cartes (hauteurs dans l'ordre d'origine) pour un remplissage
    en colonnes SANS bas de colonne perdu, et retourne leurs index d'origine
    dans l'ordre de LECTURE (haut→bas, colonne gauche puis droite, page par
    page).

    Le placement de `render_copy` est glouton en colonnes : il remplit la
    colonne de gauche jusqu'en bas, passe à droite, puis change de page. Pris
    dans l'ordre où le LLM les a produites, les cartes laissent alors un grand
    vide en bas d'une colonne dès qu'une carte haute n'y rentre plus. On applique
    donc un First-Fit-Decreasing : les cartes, DE LA PLUS HAUTE À LA PLUS BASSE,
    sont affectées à la PREMIÈRE colonne (ordre de lecture) où elles tiennent —
    les petites viennent ainsi combler les trous laissés par les grandes.

    Sans `tiers`, rendu tel quel au placement glouton de `render_copy`, cet
    ordre reproduit EXACTEMENT l'affectation : un FFD ne laisse jamais dans une
    colonne un trou qu'une carte d'une colonne ultérieure aurait pu combler
    (sinon le premier ajustement l'y aurait mise), donc poser les cartes
    séquentiellement retombe sur les mêmes colonnes. Avec `tiers` (ordre
    pédagogique, cf. `pack_columns`), cette garantie tombe : l'appelant passe
    alors le placement explicite de `pack_placement` à `render_copy`.
    Les hauteurs de colonne diffèrent (la 1re page porte l'en-tête élève, cf.
    `_top_of_page`), d'où une capacité par page."""
    return [i for col in pack_columns(heights, tiers) for i in col]


def column_capacity(col_index: int) -> float:
    """Hauteur utile d'une colonne, dans l'ordre de lecture (2 par page)."""
    return _top_of_page(col_index // 2) - _BOTTOM_LIMIT


def reading_tier(level3: int, probleme: bool) -> int:
    """Palier de LECTURE d'une carte : du plus simple au plus difficile, les
    problèmes toujours après tous les exercices, quelle que soit leur
    difficulté. Un seul entier comparable, pour `pack_columns`."""
    return (10 if probleme else 0) + max(1, min(3, int(level3 or 2)))


def pack_columns(heights: list[float],
                 tiers: list[int] | None = None) -> list[list[int]]:
    """Affectation First-Fit-Decreasing des cartes aux colonnes : une liste
    d'index d'origine PAR COLONNE, dans l'ordre de lecture.

    Définition unique du placement : `pack_reading_order` l'aplatit, et
    `free_space` en déduit ce qu'il reste à remplir. Deux parcours FFD écrits
    séparément finiraient par diverger, et le remplissage viserait alors des
    trous que le rendu ne laisse pas.

    `tiers` (un entier par carte, cf. `reading_tier`) impose l'ordre de
    lecture : une carte n'est JAMAIS lue avant une carte de palier inférieur —
    un sujet se lit du plus simple au plus difficile, problèmes en dernier. Le
    FFD tourne alors palier par palier, chacun ne disposant que des colonnes à
    partir de la dernière occupée par le palier précédent (il peut en combler
    le bas, jamais remonter plus haut). Sans `tiers`, un seul palier : FFD pur,
    comportement historique."""
    n = len(heights)
    tiers = list(tiers) if tiers is not None else [0] * n
    cols: list[list[int]] = []      # index d'origine, par colonne (ordre de lecture)
    used: list[float] = []          # hauteur déjà occupée dans chaque colonne
    frontier = 0                    # 1re colonne ouverte au palier courant
    for tier in sorted(set(tiers)):
        members = sorted((i for i in range(n) if tiers[i] == tier),
                         key=lambda i: heights[i], reverse=True)
        last = frontier
        for i in members:
            h = heights[i]
            for b in range(frontier, len(cols)):
                if used[b] + h <= column_capacity(b):
                    cols[b].append(i)
                    used[b] += h
                    last = max(last, b)
                    break
            else:
                # aucune colonne existante : on en ouvre une. Une carte plus
                # haute que la colonne suivante (1re page, amputée de l'en-tête)
                # la saute, exactement comme `render_copy` la ferait glisser.
                while h > column_capacity(len(cols)) and h <= column_capacity(2):
                    cols.append([])
                    used.append(0.0)
                cols.append([i])
                used.append(h)
                last = max(last, len(cols) - 1)
        frontier = last
    # dans une colonne, la lecture suit le palier (tri stable : l'ordre FFD
    # est conservé à palier égal)
    return [sorted(col, key=lambda i: tiers[i]) for col in cols]


def pack_placement(heights: list[float], tiers: list[int] | None = None
                   ) -> tuple[list[int], list[tuple[int, int]], int]:
    """(ordre de lecture, (page, colonne) de chaque carte DANS cet ordre,
    nombre de pages) — le placement de `pack_columns`, prêt pour
    `render_copy(placement=…)`. Passer le placement explicite garantit que la
    feuille imprimée est celle qui a été simulée, paliers compris."""
    order: list[int] = []
    slots: list[tuple[int, int]] = []
    cols = pack_columns(heights, tiers)
    for b, col in enumerate(cols):
        for i in col:
            order.append(i)
            slots.append((b // 2, b % 2))
    return order, slots, max(1, (len(cols) + 1) // 2)


def free_space(heights: list[float], pages: int,
               tiers: list[int] | None = None) -> list[float]:
    """Place encore libre dans chaque colonne d'un sujet de `pages` pages, une
    fois ces cartes placées (ordre décroissant, la plus grande d'abord).

    C'est ce que le remplissage doit viser : ajouter une carte PLUS HAUTE que le
    plus grand de ces trous ne peut que déborder. Mesurer avant de choisir
    remplace l'ancien tâtonnement (créer la carte, mesurer, la supprimer), qui
    abandonnait sans avoir essayé la petite carte qui tenait."""
    cols = pack_columns(heights, tiers)
    used = [sum(heights[i] for i in col) for col in cols]
    return [column_capacity(b) - (used[b] if b < len(used) else 0.0)
            for b in range(2 * max(1, pages))]


def _guides_placed(item: dict) -> bool:
    return bool((item.get("grading") or {}).get("guides_placed"))


def _response_field_size(expected: dict, grading: dict) -> tuple[float, float]:
    values = ([cell for row in expected.get("cells", []) for cell in row if not cell.get("given")]
              if expected.get("cells") else [expected])
    values += [w.get("value") for w in (grading.get("feedback") or {}).get("wrong_answers") or []]
    return handwriting.field_size(values)


def _phrase_widths(item: dict, grading: dict) -> list[float] | None:
    """Largeur de chaque trou d'une phrase à trous MANUSCRITE, ou None si l'exercice
    n'a pas ce style (`grading.response_layout.style == "phrase"`).

    Chaque trou est dimensionné d'après SA réponse attendue écrite à la main
    (`handwriting.field_size`, la même règle que les autres champs), élargie des
    mauvaises réponses prévues pour ce trou : une phrase mêle « 36 » et
    « hypoténuse », un seul gabarit pour tous écraserait l'un ou gâcherait l'autre."""
    if (grading.get("response_layout") or {}).get("style") != "phrase":
        return None
    if item.get("response_type") not in ("short_text", "multi_blank"):
        return None
    expected = item.get("expected") or {}
    cells = expected.get("cells") or []
    values = list(cells[0]) if (cells and item.get("response_type") == "multi_blank") else [expected]
    wrong = (grading.get("feedback") or {}).get("wrong_answers") or []
    widths = []
    for rank, value in enumerate(values):
        mine = [w.get("value") for w in wrong
                if not w.get("cell") or (isinstance(w["cell"], (list, tuple)) and w["cell"][-1] == rank)]
        widths.append(handwriting.field_size([value, *mine])[0])
    return widths


def _exercise_layout(item: dict, font_size: int, math_fs: int):
    grading, expected = item.get("grading") or {}, item.get("expected") or {}
    size = _response_field_size(expected, grading) if item.get("response_type") in ("short_text", "multi_blank") else None
    token = _FIELD_SIZE.set(size)
    center_token = _FIELD_CENTER.set((grading.get("response_layout") or {}).get("align", "center") == "center")
    phrase_token = _PHRASE_STYLE.set(_phrase_widths(item, grading))
    try:
        result = _exercise_layout_impl(item, font_size, math_fs)
        if size:
            result[0]["response_field_size"] = size
        return result
    finally:
        _FIELD_SIZE.reset(token)
        _FIELD_CENTER.reset(center_token)
        _PHRASE_STYLE.reset(phrase_token)


def _exercise_layout_impl(item: dict, font_size: int,
                     math_fs: int) -> tuple[dict, float, float, dict]:
    """(layout de l'énoncé, corps de la zone de réponse, hauteur de zone, bande
    corrigé) d'un exercice — UNE définition, appelée à l'identique par la mesure
    (estimate_item_height) et par le dessin (render_copy). Deux constructions
    parallèles dériveraient, et c'est cet écart que test_page_fill traque.

    L'énoncé est mis en page au corps du GABARIT : c'est _rich_layout qui
    agrandit, ligne par ligne, les seules phrases portant une case à remplir
    (blank_fs). La zone de réponse a son propre corps (_zone_font_size). La
    bande corrigé est dimensionnée sur le texte du corrigé (banque) pour que
    l'overlay l'imprime en entier — d'où les valeurs distinctes."""
    rtype = item["response_type"]
    badge_w, _bh, _bfs = _badge_metrics(font_size)
    sub_color = _exercise_badge_color(item.get("level3", 3), item.get("is_probleme", False))
    # Guides placés par l'auteur (forge) : ils restent à leur place dans l'énoncé.
    # Sinon ils suivent la zone de réponse.
    text = _apply_guides(item["statement"], item_guides_mode(item))
    if _guides_placed(item):
        body, guides = text, ""
    else:
        body, guides = statement_mod.split_guides(text)
    figure_layout = item.get("figure_layout")
    if figure_layout in FIGURE_GRID_LAYOUTS and statement_mod.has_guides(text):
        figure_layout = None        # un encadré guide demande toute la largeur
    if figure_layout in FIGURE_GRID_LAYOUTS and rtype in FIGURE_NO_GRID_RESPONSES:
        figure_layout = figure_layout.removeprefix("grid_")
    layout = _statement_layout(body,
                               COL_W - 2 * CARD_PAD, font_size,
                               math_fs, item.get("figure"),
                               first_indent=badge_w + BADGE_GAP,
                               first_min_asc=_badge_min_asc(font_size),
                               blank_fs=font_size + BLANK_FONT_BOOST,
                               sub_badge_color=sub_color,
                               fraction_blank_indices=_inline_fraction_indices(
                                   rtype, item.get("expected")),
                               figure_layout=figure_layout,
                               figure_scale=item.get("figure_scale") or 1.0,
                               min_text_w=(_GRID_MIN_TEXT_W.get(rtype, _GRID_DEFAULT_MIN_TEXT_W)
                                           if figure_layout in FIGURE_GRID_LAYOUTS else None))
    constraints = (item.get("grading") or {}).get("figure_constraints") or {}
    if constraints and layout.get("figure"):
        natural = _figure_image(item.get("figure"), 10000, 10000)
        minimum = max(float(constraints.get("min_width_mm", 0)) * mm,
                      float(constraints.get("min_scale", 0)) * (natural[1] if natural else 0))
        if layout["figure"][1] < minimum - 0.1:
            # Une colonne étroite ne peut pas contourner l'échelle demandée.
            layout = _statement_layout(body, COL_W - 2 * CARD_PAD, font_size, math_fs,
                                       item.get("figure"), first_indent=badge_w + BADGE_GAP,
                                       first_min_asc=_badge_min_asc(font_size),
                                       blank_fs=font_size + BLANK_FONT_BOOST,
                                       sub_badge_color=sub_color, figure_scale=1.0)
            if not layout.get("figure") or layout["figure"][1] < minimum - 0.1:
                raise ValueError("Figure trop petite : contraintes de taille impossibles dans la colonne")
    layout["guides"] = _rich_layout(guides, COL_W - 2 * CARD_PAD, font_size)
    layout["guides_before_answer"] = item.get("guides_position") == "before_answer"
    layout["height"] += layout["guides"]["height"]
    zone_fs = _zone_font_size(rtype, font_size)
    grid = layout.get("figure_grid", False)
    zone_h = _zone_height(rtype, item.get("choices", []),
                          layout["column_w"] if grid else COL_W, zone_fs,
                          item.get("grading"), item.get("inline", False),
                          sub_color, item.get("expected"))
    if grid:
        _settle_grid(layout, zone_h)
    strip = _correction_strip_layout(item.get("correction", ""), COL_W, font_size,
                                     item_guides_mode(item), feedback=item.get("feedback", ""),
                                     reserve_lines=reserved_feedback_lines(item))
    return layout, zone_fs, zone_h, strip


# ------------------------------------------------------------- exercice composite
# Un composite = un CONTEXTE commun + N sous-questions, chacune de SON format,
# dans UNE seule carte unifiée. La distribution (services.generation) a créé une
# CopyItem PAR PARTIE (chacune un type feuille normal) : _draw_composite_card
# renvoie donc une zone PAR PARTIE, reliée à son item_id, et la correction traite
# chaque partie comme un exercice autonome (pipeline inchangée).
_COMPOSITE_PART_GAP = 2.4 * mm     # blanc avant chaque sous-question
_COMPOSITE_FRAG_GAP = 1.0 * mm     # blanc entre une sous-question et sa zone


def _composite_parts(item: dict) -> list[dict]:
    """Parties d'un composite : {response_type, statement, choices, grading,
    item_id}. Contrats lus dans item['grading']['parts'] (posés par la
    distribution), item_ids dans item['part_item_ids']."""
    parts = (item.get("grading") or {}).get("parts") or []
    ids = item.get("part_item_ids") or []
    out = []
    for k, p in enumerate(parts):
        pg = p.get("grading") or {}
        out.append({"response_type": p.get("response_type", "short_text"),
                    "statement": p.get("statement", ""),
                    "choices": pg.get("choices") or [], "grading": pg,
                    "expected": p.get("expected") or {}, "figure": p.get("figure"),
                    "item_id": ids[k] if k < len(ids) else None})
    return out


def _composite_layout(item: dict, font_size: int, math_fs: int) -> dict:
    badge_w, _bh, _bfs = _badge_metrics(font_size)
    sub_color = _exercise_badge_color(item.get("level3", 3), item.get("is_probleme", False))
    mode = item_guides_mode(item)
    placed = _guides_placed(item)
    text = _apply_guides(item.get("statement", ""), mode)
    body, guides = (text, "") if placed else statement_mod.split_guides(text)
    figure_layout = item.get("figure_layout")
    has_guides = statement_mod.has_guides(text) or any(
        statement_mod.has_guides(_apply_guides(p["statement"], mode))
        for p in _composite_parts(item))
    if figure_layout in FIGURE_GRID_LAYOUTS and (has_guides or not body.strip() or any(
            p.get("figure") for p in _composite_parts(item))):
        figure_layout = None    # guide, figure de partie ou contexte vide : pleine largeur
    stmt = _statement_layout(body, COL_W - 2 * CARD_PAD, font_size,
                             font_size, item.get("figure"),
                             first_indent=badge_w + BADGE_GAP,
                             first_min_asc=_badge_min_asc(font_size), sub_badge_color=sub_color,
                             figure_layout=figure_layout,
                             figure_scale=item.get("figure_scale") or 1.0,
                             min_text_w=(_GRID_MIN_TEXT_W["composite"]
                                         if figure_layout in FIGURE_GRID_LAYOUTS else None))
    grid = stmt.get("figure_grid", False)
    column_w = stmt["column_w"] if grid else COL_W
    # Un contexte VIDE (ni phrase, ni figure) est valide : la carte commence
    # directement par « a. », sans numéro d'exercice isolé sur sa propre ligne.
    numbered = bool(stmt["height"])
    tail = _rich_layout(guides, column_w - 2 * CARD_PAD, font_size)
    # sans contexte, le blanc d'avant la 1re sous-question ferait double emploi
    # avec la marge haute de la carte
    text_h = stmt["intro"]["height"] if grid else stmt["height"]
    laid, body_h = [], text_h - (0 if numbered else _COMPOSITE_PART_GAP)
    for k, p in enumerate(_composite_parts(item)):
        prt = p["response_type"]
        part_text = _apply_guides(statement_mod.normalize(p["statement"]), mode)
        leading = ""
        if placed:
            # Guide de tête : avant la lettre. Les autres suivent la question, avant la zone.
            leading, body = statement_mod.split_leading_guides(part_text)
            guides = ""
        else:
            body, guides = statement_mod.split_guides(part_text)
        before, after = statement_mod.split_figure_marker(body)
        # Figure propre à la question : avant elle par défaut ; marqueur explicite sinon.
        fig = _figure_image(p.get("figure"), column_w - 2 * CARD_PAD, 90 * mm)
        before_text = "\n".join(t for t in (leading, before if after is not None else "") if t)
        before_lay = _rich_layout(before_text, column_w - 2 * CARD_PAD, font_size)
        question = after if after is not None else body
        frag = _rich_layout(f"{chr(97 + k)}. " + question, column_w - 2 * CARD_PAD,
                            font_size, sub_badge_color=sub_color)
        aid = _rich_layout(guides, column_w - 2 * CARD_PAD, font_size)
        figure_h = fig[2] + 2 * _FIG_MARKER_GAP if fig else 0
        zone_fs = _zone_font_size(prt, font_size)
        zone_h = _zone_height(prt, p["choices"], column_w, zone_fs, p["grading"],
                              False, sub_color, p["expected"])
        laid.append({**p, "frag": frag, "before": before_lay, "figure_image": fig,
                     "guides": aid, "zone_fs": zone_fs, "zone_h": zone_h})
        body_h += (_COMPOSITE_PART_GAP + before_lay["height"] + figure_h + frag["height"]
                   + _COMPOSITE_FRAG_GAP + zone_h + aid["height"])
    body_h += tail["height"]
    if grid:
        _settle_grid(stmt, body_h - stmt["intro"]["height"])
        body_h = stmt["height"] + (body_h - stmt["intro"]["height"])
    strip = _correction_strip_layout(item.get("correction", ""), COL_W, font_size, mode,
                                     feedback=item.get("feedback", ""),
                                     reserve_lines=reserved_feedback_lines(item))
    return {"stmt": stmt, "parts": laid, "tail": tail, "body_h": body_h, "strip": strip,
            "guides_before_answer": item.get("guides_position") == "before_answer",
            "badge_color": sub_color, "numbered": numbered}


def _composite_card_h(cl: dict) -> float:
    return cl["body_h"] + cl["strip"]["height"] + STRIP_GAP + (CARD_PAD_T + CARD_PAD_M + CARD_PAD_B)


def _draw_composite_card(c: canvas.Canvas, x: float, y_top: float, w: float, seq: int,
                         cl: dict, item: dict, tpl: dict, font_size: float) -> tuple[float, list]:
    """Dessine la carte unifiée d'un exercice composite. Retourne (hauteur, zones)
    — une zone PAR PARTIE : {item_id, response_type, zone_geo, meta}."""
    border = HexColor(tpl.get("border", "#C7CDD4"))
    radius = max(0.0, float(tpl.get("radius", 2.2))) * mm
    strip_h = cl["strip"]["height"]
    card_h = _composite_card_h(cl)
    y = y_top - card_h
    card_bottom = y + strip_h + STRIP_GAP
    card_h_body = card_h - strip_h - STRIP_GAP
    if tpl.get("shadow", True):
        c.setFillColor(CARD_SHADOW)
        c.roundRect(x + 1.1, card_bottom - 1.3, w, card_h_body, radius, stroke=0, fill=1)
    c.setFillColor(white)
    c.setStrokeColor(border)
    c.setLineWidth(0.9)
    c.roundRect(x, card_bottom, w, card_h_body, radius, stroke=1, fill=1)

    stmt = cl["stmt"]
    badge_color = cl["badge_color"]
    ty = card_bottom + card_h_body - CARD_PAD_T
    first = stmt["intro"]["lines"][0] if stmt["intro"]["lines"] else None
    numbered = cl.get("numbered", True)
    if numbered:
        _draw_badge(c, x + CARD_PAD,
                    ty - (first.get("badge_asc", first["asc"]) if first else font_size * 0.78),
                    font_size, str(seq), badge_color)
    _draw_statement_content(c, x, ty, w, stmt)
    c.setFillColor(black)

    grid = stmt.get("figure_grid", False)
    # Dans une grille, les parties suivent l'énoncé dans leur colonne.
    px, pw = (x + stmt["column_dx"], stmt["column_w"]) if grid else (x, w)
    line_y = ty - (stmt["intro"]["height"] if grid else stmt["height"])
    guides_before = cl.get("guides_before_answer", False)
    if guides_before:
        line_y = _draw_rich(c, px + CARD_PAD, line_y, cl["tail"])
    part_zones = []
    for k, p in enumerate(cl["parts"]):
        if numbered or k:
            line_y -= _COMPOSITE_PART_GAP
        line_y = _draw_rich(c, px + CARD_PAD, line_y, p["before"])
        if p["figure_image"]:
            fimg, fw, fh = p["figure_image"]
            line_y -= _FIG_MARKER_GAP
            c.drawImage(fimg, px + (pw - fw) / 2, line_y - fh, width=fw, height=fh, mask="auto")
            line_y -= fh + _FIG_MARKER_GAP
        line_y = _draw_rich(c, px + CARD_PAD, line_y, p["frag"])
        if guides_before:
            line_y = _draw_rich(c, px + CARD_PAD, line_y, p["guides"])
        line_y -= _COMPOSITE_FRAG_GAP
        zone_y = line_y - p["zone_h"]
        answer_x, answer_w = px, pw
        if p["response_type"] == "short_text":
            answer_w = _response_field_size(p["expected"], p["grading"])[0] + 2 * CARD_PAD
            answer_x += (pw - answer_w) / 2
        meta = _draw_answer_zone(c, answer_x, zone_y, answer_w, p["zone_h"], p["response_type"],
                                 p["choices"], p["zone_fs"], p["grading"], badge_color)
        part_zones.append({"item_id": p["item_id"], "response_type": p["response_type"],
                           "zone_geo": {"x_pt": answer_x, "y_pt": zone_y, "w_pt": answer_w, "h_pt": p["zone_h"]},
                           "meta": meta})
        line_y = zone_y if guides_before else _draw_rich(c, px + CARD_PAD, zone_y, p["guides"])
    if not guides_before:
        _draw_rich(c, px + CARD_PAD, line_y, cl["tail"])
    if part_zones:
        part_zones[0]["meta"]["group_correction_strip"] = _strip_meta(c, x, y, w, cl["strip"])
    c.setFillColor(black)
    return card_h, part_zones


def broken_leading(layout: dict) -> int:
    """Lignes dont une case écarte l'interligne : phrase repliée qui porte une case."""
    count = 0
    for part in (layout.get("intro"), layout.get("intro_after")):
        for line in (part or {}).get("lines", []):
            # une phrase manuscrite a un interligne régulier : se replier ne l'abîme pas
            if (line.get("para_lines", 1) > 1 and not line.get("hand")
                    and any(s[0] == "blank" for s in line.get("segs", []))):
                count += 1
    return count


@contextmanager
def dyslexic_measures(dyslexic: bool):
    """Mesure comme `render_copy(dyslexic=…)` dessinera : la police adaptée agrandit
    certaines cartes."""
    token = _USE_DYSLEXIC.set(dyslexic)
    try:
        yield
    finally:
        _USE_DYSLEXIC.reset(token)


def answer_zone_width(item: dict, font_size: int, math_fs: int) -> float:
    """Largeur réelle de la zone de réponse d'une carte : plus étroite que la
    colonne quand une figure occupe l'autre moitié de la carte."""
    if item.get("response_type") == "composite":
        stmt = _composite_layout(item, font_size, math_fs)["stmt"]
        return stmt["column_w"] if stmt.get("figure_grid") else COL_W
    layout = _exercise_layout(item, font_size, math_fs)[0]
    return layout["column_w"] if layout.get("figure_grid") else COL_W


def answer_zone_height(response_type: str, grading: dict, expected: dict, width: float,
                       font_size: int, inline: bool = False) -> float:
    """Hauteur de la zone de réponse d'une carte ou d'une partie de composite,
    pour comparer deux ordres de ses champs sans remesurer tout l'énoncé."""
    return _zone_height(response_type, grading.get("choices") or [], width,
                        _zone_font_size(response_type, font_size), grading, inline,
                        None, expected)


def estimate_item_height(item: dict, font_size: int, math_fs: int,
                         ex_tpl: dict) -> float:
    """Hauteur (pt) qu'occuperait `item` (placement inclus), sans dessiner —
    mesure pure réutilisée par le remplissage automatique de page."""
    if item.get("response_type") == "composite":
        natural = _composite_card_h(_composite_layout(item, font_size, math_fs)) + GAP
    else:
        layout, _fs, zone_h, strip = _exercise_layout(item, font_size, math_fs)
        natural = _exercise_card_h(layout, zone_h, strip["height"], ex_tpl) + GAP
    return max(natural, item.get("packing_height_pt", 0))


def render_copy(pdf_canvas: canvas.Canvas, *, student_name: str, class_name: str,
                title: str, assessment_type: str, items: list[dict],
                pages_meta: list[dict], font_size: int = 9,
                tpl: dict | None = None,
                placement: list[tuple[int, int]] | None = None,
                min_pages: int = 0, dyslexic: bool = False,
                header_info: dict | None = None, goal: str = "") -> list[dict]:
    """Point d'entrée isolant la police par rendu, y compris si plusieurs
    requêtes PDF sont traitées simultanément.

    `header_info` : {"prof", "matiere", "ecole"} d'un professeur accompagné,
    imprimé dans la bande d'identité (l'établissement sans sa ville)."""
    token = _USE_DYSLEXIC.set(dyslexic)
    try:
        return _render_copy(
            pdf_canvas, student_name=student_name, class_name=class_name,
            title=title, assessment_type=assessment_type, items=items,
            pages_meta=pages_meta, font_size=font_size, tpl=tpl,
            placement=placement, min_pages=min_pages, header_info=header_info, goal=goal)
    finally:
        _USE_DYSLEXIC.reset(token)


def _render_copy(pdf_canvas: canvas.Canvas, *, student_name: str, class_name: str,
                 title: str, assessment_type: str, items: list[dict],
                 pages_meta: list[dict], font_size: int = 9,
                 tpl: dict | None = None,
                 placement: list[tuple[int, int]] | None = None,
                 min_pages: int = 0, header_info: dict | None = None,
                 goal: str = "") -> list[dict]:
    """Dessine une copie complète. `items` contient les exercices à imprimer.
    `tpl` porte les templates éditables (runtime_settings).
    Retourne les zones pour le manifeste.

    `placement` (assistant « Créer un sujet » (mode manuel)) : une paire (page, colonne) PAR
    item, dans l'ordre de `items` — qui doit alors être trié par (page, colonne,
    rang), le canvas reportlab étant strictement séquentiel (on ne revient
    jamais sur une page déjà close). Sans lui, le placement reste glouton :
    colonne gauche puis droite puis page suivante, comme `pages_needed` le
    simule. Une carte qui ne tient pas dans la colonne demandée bascule dans la
    suivante (le débordement est signalé par l'appelant via les page_index
    retournés), jamais dessinée à cheval.

    `min_pages` : nombre de pages à émettre même si les dernières sont vides —
    une page laissée volontairement blanche par le professeur reste une page du
    sujet (elle porte son QR signé et sera scannée comme les autres)."""
    tpl = tpl or DEFAULT_TEMPLATES
    ex_tpl = tpl["exercise"]
    font_size = float(ex_tpl.get("font_size", font_size))
    math_fs = int(ex_tpl.get("math_size", 9))
    zones = []
    col_w = COL_W
    today = date.today().strftime("%d/%m/%Y")

    page_idx = 0
    col = 0
    y_cursor = _top_of_page(0)
    bottom_limit = _BOTTOM_LIMIT
    gap = GAP

    def top_of_page() -> float:
        return _top_of_page(page_idx)

    def new_page():
        nonlocal page_idx, col, y_cursor
        pdf_canvas.showPage()
        page_idx += 1
        if page_idx >= len(pages_meta):
            pages_meta.append({"page_id": f"overflow-{page_idx}", "payload": "MP1|overflow|0"})
        _draw_markers(pdf_canvas, pages_meta[page_idx]["payload"])
        _draw_page_date(pdf_canvas, today, tpl["header"])
        _draw_running_line(pdf_canvas, student_name, class_name, title, page_idx + 1)
        col = 0
        y_cursor = top_of_page()

    def place(height: float):
        nonlocal col, y_cursor
        if height > column_capacity(2) + 0.1:
            raise ValueError(f"Carte {seq} trop haute ({height / mm:.1f} mm) : "
                             "répartis ou raccourcis le contenu avant d'imprimer")
        if y_cursor - height < bottom_limit:
            if col == 0:
                col = 1
                y_cursor = top_of_page()
                if y_cursor - height < bottom_limit:
                    new_page()
            else:
                new_page()

    def goto(slot: tuple[int, int], height: float):
        """Placement imposé : on avance jusqu'à (page, colonne) demandée, puis
        on retombe sur `place` — qui gère le seul cas restant, une colonne trop
        pleine pour la carte."""
        nonlocal col, y_cursor
        want_page, want_col = slot
        while page_idx < want_page:
            new_page()
        if want_col > col:
            col = want_col
            y_cursor = top_of_page()
        place(height)

    _draw_markers(pdf_canvas, pages_meta[0]["payload"])
    _draw_page_date(pdf_canvas, today, tpl["header"])
    _draw_header(pdf_canvas, student_name, class_name, title, assessment_type, today,
                 tpl["header"], header_info, goal)

    seq = 0
    for idx, item in enumerate(items):
        slot = placement[idx] if placement and idx < len(placement) else None
        x = MARGIN + col * (col_w + COL_GAP)
        seq += 1
        if item["response_type"] == "composite":
            cl = _composite_layout(item, font_size, math_fs)
            h = _composite_card_h(cl) + gap
            goto(slot, h) if slot else place(h)
            x = MARGIN + col * (col_w + COL_GAP)
            card_h, part_zones = _draw_composite_card(
                pdf_canvas, x, y_cursor, col_w, seq, cl, item, ex_tpl, font_size)
            if item.get("revanche"):
                _draw_revanche_tag(pdf_canvas, x, y_cursor, col_w)
            for pz in part_zones:
                zones.append({
                    "item_id": pz["item_id"], "page_index": page_idx,
                    "page_id": pages_meta[page_idx]["page_id"],
                    "type": pz["response_type"], **pz["zone_geo"], "meta": pz["meta"],
                })
            y_cursor -= card_h + gap
            continue

        choices = item.get("choices", [])
        layout, zone_fs, zone_h, strip = _exercise_layout(item, font_size, math_fs)
        card_h = _exercise_card_h(layout, zone_h, strip["height"], ex_tpl)
        goto(slot, card_h + gap) if slot else place(card_h + gap)
        x = MARGIN + col * (col_w + COL_GAP)

        _, zone_geo, meta = _draw_exercise_card(
            pdf_canvas, x, y_cursor, col_w, seq, layout, zone_h, strip,
            item.get("level3", 3), item["response_type"], choices, ex_tpl,
            font_size, zone_fs, item.get("grading"),
            probleme=item.get("is_probleme", False))
        if item.get("revanche"):
            _draw_revanche_tag(pdf_canvas, x, y_cursor, col_w)
        zones.append({
            "item_id": item["item_id"], "page_index": page_idx,
            "page_id": pages_meta[page_idx]["page_id"],
            "type": item["response_type"], **zone_geo, "meta": meta,
        })
        y_cursor -= card_h + gap

    # pages volontairement laissées vides à la fin (placement manuel) : elles
    # doivent exister dans le PDF, avec leurs fiduciels et leur QR signé.
    while page_idx < min_pages - 1:
        new_page()
    pdf_canvas.showPage()
    return zones


# ------------------------------------------------------------------ overlay

EDGE_MARK_SIZE = CELL_MARK_SIZE   # même taille que les marques de tableau
CHECK_LW = 0.6                     # coche : trait FIN
CROSS_LW = 1.6                     # croix : trait ÉPAIS (les erreurs sautent aux yeux)
CIRCLE_PAD = 0.9 * mm              # marge du rectangle qui entoure une bonne réponse
CIRCLE_RADIUS = 1.4 * mm


def _edge_mark(c: canvas.Canvas, xc: float, yc: float, ok: bool,
               size: float = EDGE_MARK_SIZE):
    """Coche (fine) ou croix (épaisse) CENTRÉE en (xc, yc) — posée sur le bord
    droit du cadre de la carte, face à la ligne de réponse."""
    x, y = xc - size / 2, yc - size / 2
    c.saveState()
    c.setLineCap(1)
    if ok:
        c.setLineWidth(CHECK_LW)
        c.line(x, y + size * 0.45, x + size * 0.38, y + size * 0.08)
        c.line(x + size * 0.38, y + size * 0.08, x + size, y + size * 0.95)
    else:
        c.setLineWidth(CROSS_LW)
        c.line(x, y, x + size, y + size)
        c.line(x, y + size, x + size, y)
    c.restoreState()


HAND_ANSWER_PAD = 1.2 * mm
# Corps d'une réponse écrite par le professeur dans une case vide : un peu plus petit
# qu'une écriture d'élève, pour ne pas dominer la page.
HAND_ANSWER_FS = HAND_FS * 0.85


# ---------------------------------------------------------------- gestes au stylo
# L'overlay imite le stylo du professeur : un trait est un polygone plein dont
# l'épaisseur varie (attaque, plein, levée), à peine courbé. Tout est DÉTERMINISTE
# (graine tirée de la position) : une copie réimprimée porte exactement les mêmes traits.

PEN_LW = 1.15                    # plein d'un trait de correction
STRIKE_LW = 1.35                 # oblique qui barre une réponse fausse
LOOP_LW = 1.05                   # boucle qui entoure la réponse attendue
LOOP_SMALL = (40.0, 16.0)        # au-delà (largeur ou hauteur), boucle souple et non ellipse
STRIKE_MIN = (12.0, 13.0)        # une oblique reste un geste franc, même sur un seul chiffre
CROSS_MIN = 7.0                  # croix lisible même dans une case de 2 mm


def _seed(*vals: float) -> int:
    return int(sum(round(v * 7.0) * (k + 3) for k, v in enumerate(vals))) & 0xFFFF


def _rand(seed: int):
    import random
    return random.Random(seed)


def _pen_path(c: canvas.Canvas, pts: list, w: float, start: float = 0.12, end: float = 0.22,
              floor: float = 0.35) -> None:
    import math
    if len(pts) < 2:
        return
    seg = [math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    total = sum(seg) or 1.0
    acc, ts = 0.0, [0.0]
    for d in seg:
        acc += d
        ts.append(acc / total)
    left, right = [], []
    for i, (x, y) in enumerate(pts):
        a, b = pts[max(0, i - 1)], pts[min(len(pts) - 1, i + 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / n, dx / n
        k = min(1.0, ts[i] / start, (1 - ts[i]) / end)
        half = w * (floor + (1 - floor) * max(0.0, k) ** 0.7) / 2
        left.append((x + nx * half, y + ny * half))
        right.append((x - nx * half, y - ny * half))
    p = c.beginPath()
    p.moveTo(*left[0])
    for q in left[1:] + right[::-1]:
        p.lineTo(*q)
    p.close()
    c.drawPath(p, fill=1, stroke=0)


def _pen_line(c: canvas.Canvas, x0, y0, x1, y1, w: float, bow: float, seed: int) -> None:
    """Trait droit tiré à la main : très légère courbure, attaque appuyée, fin effilée."""
    import math
    L = math.hypot(x1 - x0, y1 - y0) or 1.0
    nx, ny = -(y1 - y0) / L, (x1 - x0) / L
    b = bow * (0.6 + 0.8 * _rand(seed).random())
    mx, my = (x0 + x1) / 2 + nx * b, (y0 + y1) / 2 + ny * b
    pts = [((1 - t) ** 2 * x0 + 2 * (1 - t) * t * mx + t * t * x1,
            (1 - t) ** 2 * y0 + 2 * (1 - t) * t * my + t * t * y1)
           for t in (i / 24 for i in range(25))]
    _pen_path(c, pts, w, start=0.08, end=0.3)


def _draw_strike(c: canvas.Canvas, r: dict) -> None:
    """Barrer : UNE oblique, du bas gauche au haut droit, qui dépasse un peu."""
    x, y, w, h = r["x_pt"], r["y_pt"], r["w_pt"], r["h_pt"]
    if w < STRIKE_MIN[0]:
        x, w = x - (STRIKE_MIN[0] - w) / 2, STRIKE_MIN[0]
    if h < STRIKE_MIN[1]:
        y, h = y - (STRIKE_MIN[1] - h) / 2, STRIKE_MIN[1]
    if w > 1.6 * h:
        # réponse large : l'oblique reste dans la bande médiane, elle traverse CHAQUE
        # caractère au lieu de frôler le premier par en bas et le dernier par en haut
        y, h = y + 0.1 * h, 0.8 * h
        _pen_line(c, x - 2.5, y, x + w + 2.5, y + h, STRIKE_LW, 1.2, _seed(x, y, w))
        return
    _pen_line(c, x - 2.5, y - 1.5, x + w + 2.5, y + h + 1.5, STRIKE_LW, 1.4, _seed(x, y, w))


def _draw_loop(c: canvas.Canvas, r: dict) -> None:
    """Entourer : boucle au stylo qui se referme en chevauchant son départ. Ellipse
    autour d'une réponse courte ; boucle souple, qui épouse le texte, au-delà."""
    import math
    x, y, w, h = r["x_pt"], r["y_pt"], r["w_pt"], r["h_pt"]
    small = w <= LOOP_SMALL[0] and h <= LOOP_SMALL[1]
    shape = 2.0 if small else 4.0
    rnd = _rand(_seed(x, y, w, h))
    k = 2 ** (1 / shape)
    pad_x, pad_y = 4.6, 3.6
    a = w / 2 * k + pad_x
    if small:
        a = w / 2 * min(k, 1.0 + 3.2 * h / max(w, 1.0)) + pad_x + 1.5
    b = h / 2 * k + pad_y
    cx, cy = x + w / 2, y + h / 2
    ph1, ph2 = rnd.uniform(0, 6.28), rnd.uniform(0, 6.28)
    th0 = math.radians(150 + rnd.uniform(-15, 15))
    tilt = math.radians(-2.5)
    pts = []
    for i in range(141):
        t = i / 140
        th = th0 + 2 * math.pi * 1.08 * t
        cs, sn = math.cos(th), math.sin(th)
        ex = math.copysign(abs(cs) ** (2 / shape), cs)
        ey = math.copysign(abs(sn) ** (2 / shape), sn)
        rr = (1 + 0.035 * math.sin(2 * th + ph1) + 0.0175 * math.sin(3 * th + ph2)) * (1.07 - 0.07 * t)
        px, py = a * ex * rr, b * ey * rr
        pts.append((cx + px * math.cos(tilt) - py * math.sin(tilt),
                    cy + px * math.sin(tilt) + py * math.cos(tilt)))
    _pen_path(c, pts, LOOP_LW, start=0.06, end=0.14)


def _draw_cross(c: canvas.Canvas, r: dict) -> None:
    """Croix au stylo dans une case (la réponse attendue, cochée comme il fallait)."""
    s = max(CROSS_MIN, min(r["w_pt"], r["h_pt"]))
    cx, cy = r["x_pt"] + r["w_pt"] / 2, r["y_pt"] + r["h_pt"] / 2
    seed = _seed(cx, cy)
    rnd = _rand(seed)
    j = lambda: rnd.uniform(-0.3, 0.3)  # noqa: E731
    h = s / 2
    _pen_line(c, cx - h + j(), cy + h + j(), cx + h + j(), cy - h + j(), PEN_LW, 0.5, seed)
    _pen_line(c, cx - h + j(), cy - h + j(), cx + h + j(), cy + h + j(), PEN_LW, 0.5, seed + 1)


def _draw_hand_dashes(c: canvas.Canvas, x0, y0, x1, y1) -> None:
    """Liaison attendue : pointillés tracés au stylo."""
    import math
    L = math.hypot(x1 - x0, y1 - y0)
    if L <= 0:
        return
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    pos = 0.0
    while pos < L:
        e = min(L, pos + 4.5)
        _pen_path(c, [(x0 + ux * pos, y0 + uy * pos), (x0 + ux * e, y0 + uy * e)], 1.2, 0.2, 0.3, 0.55)
        pos = e + 2.4


def _draw_hand_answer(c: canvas.Canvas, h: dict) -> None:
    """Réponse attendue écrite À LA MAIN (Patrick Hand, couleur courante = encre de
    correction) dans une case que l'élève a laissée vide : centrée, au corps d'une
    écriture d'élève, réduite seulement si la case est trop étroite."""
    text = _hand_safe(str(h.get("text") or ""))
    if not text.strip():
        return
    if h.get("fs"):                       # place calculée sur le scan (overlay_layout.place_text)
        c.setFont(HAND_FONT, float(h["fs"]))
        c.drawString(float(h["x_pt"]), float(h["y_pt"]), text)
        return
    w, hgt = float(h["w_pt"]), float(h["h_pt"])
    fs = HAND_ANSWER_FS
    width = pdfmetrics.stringWidth(text, HAND_FONT, fs)
    room = max(4.0, w - 2 * HAND_ANSWER_PAD)
    if width > room:
        fs *= room / width
    cap = ((getattr(_HAND_FACE, "capHeight", 0) or 661) / 1000) * fs
    fs = min(fs, max(4.0, (hgt - 2) / max(cap / fs, 1e-6)))
    cap = ((getattr(_HAND_FACE, "capHeight", 0) or 661) / 1000) * fs
    c.setFont(HAND_FONT, fs)
    c.drawCentredString(float(h["x_pt"]) + w / 2, float(h["y_pt"]) + (hgt - cap) / 2, text)


def _draw_zone_marks(c: canvas.Canvas, z: dict, col):
    """Marques d'une réponse selon `z["marks"]` (services.pipeline._zone_marks) :
    marques de ligne sur le bord droit de la carte, bonnes réponses QCM
    entourées, réponses fausses barrées (QCM multiple), bonne case remplie
    (grille), liaisons attendues en pointillés (points à relier). Dessin partagé
    par l'overlay (fond blanc) et l'aperçu copie + overlay (fond scanné)."""
    marks = z.get("marks")
    if not marks:
        return
    c.saveState()
    c.setStrokeColor(col)
    c.setFillColor(col)
    c.setLineWidth(1.0)
    for r in marks.get("circles", []):
        c.roundRect(r["x_pt"] - CIRCLE_PAD, r["y_pt"] - CIRCLE_PAD,
                    r["w_pt"] + 2 * CIRCLE_PAD, r["h_pt"] + 2 * CIRCLE_PAD,
                    CIRCLE_RADIUS, stroke=1, fill=0)
    for b in marks.get("fills", []):
        c.rect(b["x_pt"], b["y_pt"], b["w_pt"], b["h_pt"], stroke=1, fill=1)
    # gestes au stylo : barrer le faux, entourer et cocher l'attendu
    for r in marks.get("strikes", []):
        _draw_strike(c, r)
    for r in marks.get("loops", []):
        _draw_loop(c, r)
    for r in marks.get("crosses", []):
        _draw_cross(c, r)
    for p in marks.get("link_crosses", []):
        _draw_cross(c, {"x_pt": p["x"] - 4, "y_pt": p["y"] - 4, "w_pt": 8, "h_pt": 8})
    for ln in marks.get("links", []):
        _draw_hand_dashes(c, ln["x1"], ln["y1"], ln["x2"], ln["y2"])
    # Primitives vectorielles ciblées : seules les parties erronées sont
    # fournies par l'appelant, sans redessiner les côtés déjà corrects.
    c.setLineWidth(1.2)
    for ln in marks.get("segments", []):
        c.line(ln["x1"], ln["y1"], ln["x2"], ln["y2"])
    for label in marks.get("labels", []):
        c.setFont("Helvetica-Bold", 7)
        c.drawString(label["x"], label["y"], _pdf_safe(label["text"]))
    for h in marks.get("hand", []):
        _draw_hand_answer(c, h)
    edge_x = marks.get("edge_x")
    if edge_x is not None:
        for e in marks.get("edge", []):
            _edge_mark(c, e.get("x", edge_x), e["y"], e["ok"])
    c.restoreState()


def _draw_strip_text(c: canvas.Canvas, text: str, strip: dict, col, dyslexic: bool = False) -> None:
    """Texte sous la carte, à gauche de la note. Il a déjà été contrôlé : s'il
    dépasse quand même, c'est un défaut de contenu, à signaler plutôt qu'à masquer."""
    token = _USE_DYSLEXIC.set(bool(dyslexic))
    try:
        fs = strip.get("fs", 8) * (DYSLEXIC_FONT_SCALE if dyslexic else 1.0)
        lay = _rich_layout(text, strip["w_pt"] - STRIP_NOTE_W, fs)
        if lay["height"] > strip["h_pt"] + FEEDBACK_FIT_SLACK:
            raise ValueError("Retour personnalisé trop haut pour la bande de correction")
        _draw_rich(c, strip["x_pt"], strip["y_pt"] + strip["h_pt"], lay, color=col, tint=True)
    finally:
        _USE_DYSLEXIC.reset(token)


def _draw_group_feedback(c: canvas.Canvas, z: dict, col) -> None:
    _draw_strip_text(c, z["group_feedback"], z["group_strip"], col, z.get("dyslexic", False))


def _draw_correction_strip(c: canvas.Canvas, z: dict, col):
    """Note à droite et, si réservé au placement, retour personnalisé à gauche.

    Les sous-questions peuvent partager une seule bande via suppress_score.
    Les guides pédagogiques restent imprimés dans l'énoncé.
    """
    if z.get("group_feedback"):
        _draw_group_feedback(c, z, col)
    if z.get("suppress_score"):
        return
    strip = z.get("strip")
    score_txt = (f"{scoring.format_points(z['score'])}/"
                 f"{scoring.format_points(z['max_score'])}")
    if not strip and z.get("score_at"):
        # sous-question d'un composite : sous sa coche, sur le bord droit de la carte
        at = z["score_at"]
        c.setFillColor(col)
        c.setFont("Helvetica-Bold", 9)
        c.drawCentredString(at["x"], at["baseline"], score_txt)
        return
    if not strip:
        # copie antérieure à la bande dimensionnée : repli minimal (note seule)
        c.setFillColor(col)
        c.setFont("Helvetica-Bold", 9)
        c.drawRightString(z["x_pt"] + z["w_pt"], z["y_pt"] + z["h_pt"] + 1.5 * mm,
                          score_txt)
        return
    sx, sy, sw, sh = strip["x_pt"], strip["y_pt"], strip["w_pt"], strip["h_pt"]
    if z.get("feedback"):
        _draw_strip_text(c, z["feedback"], strip, col, z.get("dyslexic", False))
    c.setFillColor(col)
    c.setFont("Helvetica-Bold", 11)
    c.drawRightString(sx + sw, sy + sh / 2 - 11 * 0.34, score_txt)
    if z.get("vanquished"):
        # « Erreur vaincue » juste sous la bande, à droite, dans l'espace entre deux
        # cartes (GAP) : une ligne, sans rouge, sans toucher au retour personnalisé
        # ni à la carte suivante (son étiquette « Revanche » est à gauche).
        c.setFillColor(FOLLOWUP_COLOR)
        c.setFont("Helvetica-Bold", VANQUISHED_FS)
        c.drawRightString(sx + sw, sy - VANQUISHED_FS * 0.8, "Erreur vaincue")
        c.setFillColor(col)


PROGRESS_GREEN = HexColor("#2E7D32")
PROGRESS_TRACK = HexColor("#DCE7DC")


def _draw_appreciation_content(c: canvas.Canvas, geo: dict, progress: list[dict],
                               synthesis: str, *, font_size: float | None = None):
    """Barres de progrès (vert uniquement, jamais de rouge) + synthèse Haiku,
    dessinées dans le rect Appréciation de header_geometry(). Les progrès sont
    répartis horizontalement : trois compétences ne rallongent donc jamais la
    bande réglée sur les 24 mm du QR."""
    ax, ay, aw, ah = geo["appreciation"]["x"], geo["appreciation"]["y"], \
        geo["appreciation"]["w"], geo["appreciation"]["h"]
    inner_x = ax + 3.5 * mm
    inner_w = aw - 7 * mm
    visible = progress[:3]
    if visible:
        col_gap = 2 * mm
        col_w = (inner_w - col_gap * (len(visible) - 1)) / len(visible)
        label_y = ay + ah - HEADER_LABEL_DY - 4.0 * mm
        bar_y = label_y - 3.0 * mm
        bar_h = 1.7 * mm
        for i, p in enumerate(visible):
            x = inner_x + i * (col_w + col_gap)
            pct = round(p["pct_acquired"] * 100)
            # libellé en texte simple : « x² = a », jamais « $x^2 = a$ »
            full_name = _pdf_safe(handwriting.plain(p["competency_name"]))
            name = full_name
            suffix = f"  {pct}%"
            # Coupe déterministe, mesurée dans la vraie police PDF : jamais de
            # collision entre deux colonnes, quel que soit le libellé H2/H3.
            while name and stringWidth(name + suffix, "Helvetica", 5.3) > col_w:
                name = name[:-1]
            label = (name.rstrip(" ·-") + ("…" if name != full_name else "")
                     + suffix)
            c.setFont("Helvetica", 5.3)
            c.setFillColor(black)
            c.drawString(x, label_y, label)
            c.setFillColor(PROGRESS_TRACK)
            c.roundRect(x, bar_y - bar_h, col_w, bar_h, bar_h / 2, stroke=0, fill=1)
            c.setFillColor(PROGRESS_GREEN)
            fill_w = max(bar_h, col_w * min(1.0, p["pct_acquired"]))
            c.roundRect(x, bar_y - bar_h, fill_w, bar_h, bar_h / 2, stroke=0, fill=1)
    if synthesis:
        c.setFillColor(HexColor("#37474F"))
        if font_size is not None and not visible:
            # Mode lisible : mesure du texte complet dans la place disponible,
            # sans troncature. Les rendus historiques restent inchangés.
            top = ay + ah - HEADER_LABEL_DY - 4 * mm
            available = top - (ay + 2 * mm)
            fs = max(7.5, min(10.0, float(font_size)))
            lay = _rich_layout(synthesis, inner_w, fs)
            while lay["height"] > available and fs > 7.5:
                fs = max(7.5, fs - 0.25)
                lay = _rich_layout(synthesis, inner_w, fs)
            if lay["height"] > available:
                raise ValueError("Appréciation trop longue : raccourcir la synthèse")
            _draw_rich(c, inner_x, top, lay, color=HexColor("#37474F"))
            c.setFillColor(black)
            return
        c.setFont("Helvetica-Oblique", 5.8)
        y = ay + (5.8 * mm if visible else 13.0 * mm)
        max_lines = 2 if visible else 3
        for line in _wrap(synthesis, inner_w, 5.8)[:max_lines]:
            c.drawString(inner_x, y, line)
            y -= 2.7 * mm
    c.setFillColor(black)


def _draw_header_marks_v1(c: canvas.Canvas, page: dict, geo: dict, col) -> bool:
    """En-tête de correction des copies imprimées en v1 (QR, bande de 24 mm).
    Retourne True si la page n'est pas identifiée (rien d'autre à dessiner)."""
    # nom de l'élève sous le QR : l'élève vérifie que la correction est la sienne.
    # Une feuille restée dans le flux mais inexploitable porte une mention courte
    # au MÊME endroit : jamais de suppression de page, donc jamais de décalage.
    if page.get("unidentified"):
        c.setFont("Helvetica-Bold", 7)
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - MARGIN - QR_MAIN - 4 * mm,
                          page.get("student") or "Non identifié")
        return True
    c.setFont("Helvetica-Bold", 8.5)
    c.drawRightString(PAGE_W - MARGIN, PAGE_H - MARGIN - QR_MAIN - 4 * mm,
                      f"Correction — {page.get('student', '')}")
    if page.get("note") is not None and geo["note"]["visible"]:
        nx, ny, nw, nh = geo["note"]["x"], geo["note"]["y"], geo["note"]["w"], geo["note"]["h"]
        # centrée dans le cadre imprimé, sous son libellé « NOTE »
        band_bottom, band_h = ny + HEADER_PAD_V, nh - 2 * HEADER_PAD_V
        # points de barème bruts (peuvent différer d'un élève à l'autre selon
        # le sujet), petits, en haut de la case — pour que la règle de trois
        # vers la note finale (grosse, en dessous) soit lisible d'un coup d'œil.
        if page.get("note_raw"):
            c.setFont("Helvetica", 6)
            c.drawCentredString(nx + nw / 2, band_bottom + band_h - HEADER_LABEL_DY - 3.0 * mm,
                                page["note_raw"])
        c.setFont("Helvetica-Bold", 15)
        c.drawCentredString(nx + nw / 2, band_bottom + (band_h - 6 * mm) / 2 - 8,
                            str(page["note"]))
    if page.get("progress") or page.get("synthesis"):
        _draw_appreciation_content(c, geo, page.get("progress") or [],
                                   page.get("synthesis") or "",
                                   font_size=page.get("appreciation_font_size"))
    elif page.get("comment"):
        ax, ay, aw, ah = geo["appreciation"]["x"], geo["appreciation"]["y"], \
            geo["appreciation"]["w"], geo["appreciation"]["h"]
        c.setFont("Helvetica", 8)
        for i, line in enumerate(_wrap(page["comment"], aw - 7 * mm, 8)[:2]):
            c.drawString(ax + 3.5 * mm, ay + ah - (i + 1) * 5 * mm - 3 * mm, line)
    return False


def _lighter(col, k: float = 0.45) -> Color:
    """Teinte éclaircie de l'encre de correction (barème « /20 » à côté de la note)."""
    return Color(col.red + (1 - col.red) * k, col.green + (1 - col.green) * k,
                 col.blue + (1 - col.blue) * k)


def _is_head_page(page: dict) -> bool:
    """Page qui porte la bande d'identité (la 1re de la copie)."""
    n = page.get("_page_no")
    return (n == 1) if n else ("note" in page)


def _draw_note_box(c: canvas.Canvas, geo: dict, note: str, col) -> None:
    """Note finale : points obtenus en gros gras, barème (« /20 », « /5 », « /10 »)
    deux fois plus petit, le groupe centré dans la case — horizontalement et sur la
    hauteur des chiffres."""
    n = geo["note"]
    got, _, total = str(note).partition("/")
    big = 20.0
    small = big * 0.5
    w1 = stringWidth(got, "Helvetica-Bold", big)
    w2 = stringWidth("/" + total, "Helvetica-Bold", small)
    avail = n["w"] - 3 * mm
    if w1 + w2 > avail:                      # note exceptionnellement longue : on réduit les deux
        k = avail / (w1 + w2)
        big, small = big * k, small * k
        w1, w2 = w1 * k, w2 * k
    x = n["x"] + (n["w"] - (w1 + w2)) / 2
    base = n["y"] + (n["h"] - big * 0.72) / 2
    c.setFillColor(col)
    c.setFont("Helvetica-Bold", big)
    c.drawString(x, base, got)
    c.setFillColor(_lighter(col))
    c.setFont("Helvetica-Bold", small)
    c.drawString(x + w1, base, "/" + total)
    c.setFillColor(col)


def _draw_raw_to_note(c: canvas.Canvas, geo: dict, note_raw: str, note: str, col) -> None:
    """« 15 / 30  ⟶  10 / 20 » : total brut de la copie, puis la note ramenée au
    barème (règle de trois), juste sous « Correction — Nom »."""
    R = geo["raw"]
    fs = 8.5
    left = str(note_raw).replace("/", " / ")
    right = str(note).replace("/", " / ")
    wl = stringWidth(left, "Helvetica-Bold", fs)
    wr = stringWidth(right, "Helvetica-Bold", fs)
    wa = 7.5 * mm
    x = R["x"] + R["w"] - (wl + wa + wr + 3 * mm)
    y = R["baseline"]
    c.setFillColor(col)
    c.setStrokeColor(col)
    c.setFont("Helvetica-Bold", fs)
    c.drawString(x, y, left)
    ax0 = x + wl + 1.5 * mm
    ax1 = ax0 + wa
    ay = y + fs * 0.34
    c.setLineWidth(0.8)
    c.line(ax0, ay, ax1, ay)
    c.line(ax1 - 1.3 * mm, ay + 0.9 * mm, ax1, ay)
    c.line(ax1 - 1.3 * mm, ay - 0.9 * mm, ax1, ay)
    c.drawString(ax1 + 1.5 * mm, y, right)


def _draw_header_marks_v3(c: canvas.Canvas, page: dict, geo: dict, col) -> bool:
    """En-tête de correction des copies actuelles : « Correction — Nom » près du
    nom (ou de la ligne de rappel), note en gros dans la case, total brut → note
    juste dessous. Plus d'appréciation imprimée sur ces pages. Retourne True si la page
    n'est pas identifiée."""
    head = _is_head_page(page)
    pos = geo["label"] if head else geo["label_run"]
    c.setFillColor(col)
    if page.get("unidentified"):
        c.setFont("Helvetica-Bold", 7)
        c.drawRightString(pos["x"] + pos["w"], pos["baseline"], page.get("student") or "Non identifié")
        return True
    c.setFont("Helvetica-Bold", 8.5)
    c.drawRightString(pos["x"] + pos["w"], pos["baseline"], f"Correction — {page.get('student', '')}")
    if not head:
        return False
    if page.get("note") is not None and geo["note"]["visible"]:
        _draw_note_box(c, geo, page["note"], col)
        if page.get("note_raw") and page["note_raw"] != page["note"]:
            _draw_raw_to_note(c, geo, page["note_raw"], page["note"], col)
    if page.get("goal_reached") is not None:
        g = geo["goal_verdict"]
        c.setFillColor(FOLLOWUP_COLOR if page["goal_reached"] else HexColor("#4E5860"))
        c.setFont("Helvetica-Bold", GOAL_FS)
        c.drawRightString(g["x"] + g["w"], g["baseline"],
                          "Objectif atteint" if page["goal_reached"] else "Objectif : pas encore")
        c.setFillColor(col)
    return False


def _draw_correction_marks(c: canvas.Canvas, page: dict, col):
    """Dessine les marques de correction d'une page (nom, note, appréciation,
    scores par exercice) dans la couleur d'encre `col`. Partagé par l'overlay
    (fond blanc) et l'aperçu « copie + overlay » (fond = scan recalé). L'en-tête suit
    la mise en page imprimée de la page (v1 ou v3, cf. layout_of_page) ; les bandes
    de correction viennent, elles, de la géométrie mémorisée par zone."""
    if page.get("blank"):
        return   # feuille qui traverse l'imprimante sans recevoir de correction
    layout = page.get("layout") or layout_of_page(page.get("page_id"))
    geo = header_geometry(page.get("assessment_type", "control"), layout)
    c.setFillColor(col)
    c.setStrokeColor(col)
    done = (_draw_header_marks_v1 if layout == LAYOUT_V1 else _draw_header_marks_v3)(c, page, geo, col)
    if done:
        return   # une feuille inexploitable porte une mention courte, jamais de suppression de page
    # points de BARÈME (cf. services.pipeline.build_overlays), en demis :
    # « 1,5/2 » à la française, jamais « 1.5/2.0 » — lu par un élève de 5e sur
    # sa copie. Marques par champ d'abord (coches/croix, cases correction,
    # traits de liaison), puis la bande corrigé + note sous la carte.
    for z in page.get("page_zones", []):
        _draw_zone_marks(c, z, col)
        _draw_correction_strip(c, z, col)
        c.setFillColor(col)
        c.setStrokeColor(col)


def render_overlay(path: str, *, copies_annotations: list[dict],
                   color: str | None = None):
    """Overlay de correction (§5.6) : pages blanches, annotations seules,
    calées sur les zones de l'en-tête (case Note, zone Appréciation) et les
    bandes de correction sous chaque exercice — même géométrie que le sujet
    (header_geometry) pour un recalage physique via les fiduciels."""
    col = HexColor(color or settings.correction_color)
    c = canvas.Canvas(path, pagesize=A4)
    for page in copies_annotations:
        _draw_correction_marks(c, page, col)
        c.showPage()
    c.save()


def _review_background_jpeg(background: str | None) -> bytes | None:
    """Scan recalé ré-encodé en JPEG pour l'aperçu écran (le PNG d'origine
    pèse ~3 Mo par page). None si absent ou illisible."""
    if not background or not Path(background).exists():
        return None
    image = cv2.imread(background, cv2.IMREAD_COLOR)
    if image is None:
        return None
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return encoded.tobytes() if ok else None


def render_copy_review(path: str, *, review_pages: list[dict],
                       color: str | None = None):
    """Aperçu « copie + overlay » : chaque page porte en FOND l'image scannée
    recalée de l'élève (canonique A4, mêmes coordonnées que l'overlay) puis les
    marques de correction par-dessus — pour vérifier d'un coup d'œil ce qui a
    été identifié et corrigé. Repli page blanche si pas de scan (lot simulé).

    Les marques sont dessinées par reportlab (même dessin que l'overlay), puis
    PyMuPDF les pose en vectoriel sur le scan embarqué tel quel en JPEG :
    reportlab ré-encodait chaque scan en Python pur (~2 s et ~6 Mo par page),
    ce qui rendait chaque régénération d'une classe entière interminable."""
    import fitz  # PyMuPDF

    col = HexColor(color or settings.correction_color)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for page in review_pages:
        _draw_correction_marks(c, page, col)
        c.showPage()
    c.save()
    with fitz.open(stream=buf.getvalue(), filetype="pdf") as marks, fitz.open() as out:
        for i, page in enumerate(review_pages):
            target = out.new_page(width=PAGE_W, height=PAGE_H)
            jpeg = _review_background_jpeg(page.get("background"))
            if jpeg:
                try:
                    target.insert_image(target.rect, stream=jpeg, keep_proportion=False)
                except Exception:
                    pass
            target.show_pdf_page(target.rect, marks, i)
        if not review_pages:
            out.new_page(width=PAGE_W, height=PAGE_H)
        out.save(path, garbage=3, deflate=True)


def render_page_marks(page: dict, color: str | None = None) -> bytes:
    """UNE page d'overlay (marques seules, fond transparent) en PDF mémoire —
    rastérisée puis posée sur le scan par l'aperçu « Affiner la correction »
    (services.refine). Même dessin que render_overlay : l'écran montre ce qui
    sera imprimé."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _draw_correction_marks(c, page, HexColor(color or settings.correction_color))
    c.showPage()
    c.save()
    return buf.getvalue()


def write_manifest(path: str, manifest: dict):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
