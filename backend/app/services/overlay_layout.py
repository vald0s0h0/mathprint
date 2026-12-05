"""Où poser les gestes de correction sur la copie scannée.

L'overlay de correction imite le stylo du professeur : il BARRE ce que l'élève a écrit
ou coché de faux, ENTOURE la réponse attendue et ÉCRIT la bonne valeur à côté. Pour
cela il faut savoir, sur la page scannée recalée :

- où est l'encre de l'élève dans une case (`PageInk.ink_bbox`) : une réponse déborde
  souvent de sa case, une coche dépasse sa case de 2 mm ; on barre ce qui a été écrit,
  pas la case vide ;
- où il reste du blanc pour écrire la correction (`PageInk.place_text`) : à droite de
  l'encre dans la case, sinon au-dessus, à gauche, au-dessous… en réduisant l'écriture
  s'il le faut. Une place n'est retenue que si le scan y est blanc : jamais d'écriture
  par-dessus l'énoncé ou la réponse de l'élève.

Sans scan (copie non scannée, test) : `PageInk(None)` répond « rien vu » et « tout est
libre » ; les marques retombent alors sur la géométrie imprimée.

Coordonnées : points PDF, origine en BAS à gauche (celles des zones et de l'overlay).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .pdfgen import PAGE_H, PAGE_W

# Encre : plus sombre que ce seuil (niveaux de gris 0-255). Le fond (cases saumon effacées
# au recalage, jaune des encadrés, bords de carte) reste au-dessus ; le crayon le plus clair
# d'un élève (160-210 sur les scans du NAS), le stylo et l'énoncé imprimé, en dessous.
INK_LEVEL = 212
# Pour SUIVRE l'écriture d'un élève (ce qu'on barre), seuil plus tolérant : le crayon le
# plus clair perd sinon un chiffre entier. Les bordures pâles sont effacées à part.
TRACE_LEVEL = 228
# Fond d'encadré d'aide (jaune) : rouge au-dessus du bleu d'au moins ceci.
GUIDE_TINT = 18
# Une place est libre si moins de cette part de ses pixels est de l'encre.
FREE_RATIO = 0.006
# Taches minuscules (poussière du scanner) ignorées : surface en pt² (indépendante du dpi).
MIN_COMPONENT_PT2 = 1.4


class PageInk:
    """Page scannée recalée (niveaux de gris), interrogée en points PDF."""

    def __init__(self, path: str | Path | None):
        self.img = None
        self.busy = None
        if path:
            import cv2
            color = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if color is not None:
                self.img = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
                b, r = color[..., 0].astype(np.int16), color[..., 2].astype(np.int16)
                # occupé = encre OU fond coloré d'un encadré d'aide (jaune) : on n'écrit
                # jamais une correction dans l'aide, elle se lirait comme une partie de l'énoncé
                self.busy = (self.img < INK_LEVEL) | ((r - b >= GUIDE_TINT) & (r > 200))
        if self.img is not None:
            h, w = self.img.shape
            self.sx, self.sy = w / PAGE_W, h / PAGE_H

    @property
    def available(self) -> bool:
        return self.img is not None

    # ------------------------------------------------------------ conversions
    def _px(self, x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
        """Rectangle pt (origine bas) -> pixels (x0, y0, x1, y1), origine haut, borné."""
        H, W = self.img.shape
        x0 = int(max(0, min(W, round(x * self.sx))))
        x1 = int(max(0, min(W, round((x + w) * self.sx))))
        y0 = int(max(0, min(H, round((PAGE_H - (y + h)) * self.sy))))
        y1 = int(max(0, min(H, round((PAGE_H - y) * self.sy))))
        return x0, y0, x1, y1

    def _pt(self, x0: int, y0: int, x1: int, y1: int) -> dict:
        return {"x_pt": x0 / self.sx, "y_pt": PAGE_H - y1 / self.sy,
                "w_pt": (x1 - x0) / self.sx, "h_pt": (y1 - y0) / self.sy}

    # ------------------------------------------------------------ lecture
    def dark_ratio(self, r: dict) -> float:
        if not self.available:
            return 0.0
        x0, y0, x1, y1 = self._px(r["x_pt"], r["y_pt"], r["w_pt"], r["h_pt"])
        if x1 <= x0 or y1 <= y0:
            return 1.0
        return float(self.busy[y0:y1, x0:x1].mean())

    def ink_bbox(self, r: dict, *, reach: float = 10.0, inset: float = 1.5) -> dict | None:
        """Encre de l'élève DANS le rectangle r (une case, une zone de réponse), suivie
        jusqu'à `reach` pt au-delà quand elle déborde. On garde les traits qui touchent
        l'intérieur de r (rétréci de `inset` pour ignorer ses bords imprimés) ; un trait
        qui traverse tout (bordure de tableau, règle) est écarté."""
        if not self.available:
            return None
        import cv2
        X0, Y0, X1, Y1 = self._px(r["x_pt"] - reach, r["y_pt"] - reach,
                                  r["w_pt"] + 2 * reach, r["h_pt"] + 2 * reach)
        if X1 - X0 < 3 or Y1 - Y0 < 3:
            return None
        crop = (self.img[Y0:Y1, X0:X1] < TRACE_LEVEL).astype(np.uint8)
        # bordures et règles imprimées : longues lignes droites, effacées avant tout (sinon
        # un trait d'élève qui les touche se souderait au tableau entier)
        hl = max(3, int(max(r["w_pt"] * 0.9, 14.0) * self.sx))
        vl = max(3, int(max(r["h_pt"] * 0.9, 14.0) * self.sy))
        lines = (cv2.morphologyEx(crop, cv2.MORPH_OPEN, np.ones((1, hl), np.uint8))
                 | cv2.morphologyEx(crop, cv2.MORPH_OPEN, np.ones((vl, 1), np.uint8)))
        crop = crop & (1 - cv2.dilate(lines, np.ones((3, 3), np.uint8)))
        joined = cv2.dilate(crop, np.ones((3, 3), np.uint8))     # un chiffre = un seul tracé
        n, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
        ix0, iy0, ix1, iy1 = self._px(r["x_pt"] + inset, r["y_pt"] + inset,
                                      max(0.0, r["w_pt"] - 2 * inset), max(0.0, r["h_pt"] - 2 * inset))
        ix0, ix1, iy0, iy1 = ix0 - X0, ix1 - X0, iy0 - Y0, iy1 - Y0
        cw, ch = ix1 - ix0, iy1 - iy0
        box = None
        for k in range(1, n):
            x, y, w, h, area = stats[k]
            if area < MIN_COMPONENT_PT2 * self.sx * self.sy:
                continue
            if x + w <= ix0 or x >= ix1 or y + h <= iy0 or y >= iy1:
                continue                                    # ne touche pas l'intérieur
            if (w >= cw + 4 and h < max(6, 0.35 * ch)) or (h >= ch + 4 and w < max(6, 0.35 * cw)):
                continue                                    # bordure imprimée
            if w > 2.5 * cw + 40 or h > 2.5 * ch + 40:
                continue                                    # tableau entier relié par ses bords
            b = (x, y, x + w, y + h)
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]),
                                         max(box[2], b[2]), max(box[3], b[3]))
        if box is None:
            return None
        return self._pt(box[0] + X0, box[1] + Y0, box[2] + X0, box[3] + Y0)

    # ------------------------------------------------------------ placement
    def is_free(self, r: dict, forbidden: list[dict] = ()) -> bool:
        if r["x_pt"] < 12 or r["y_pt"] < 12 or r["x_pt"] + r["w_pt"] > PAGE_W - 12 \
                or r["y_pt"] + r["h_pt"] > PAGE_H - 12:
            return False
        if any(_overlap(r, f) for f in forbidden):
            return False
        return self.dark_ratio(r) <= FREE_RATIO

    def place_text(self, width_at, size: float, anchor: dict, box: dict,
                   forbidden: list[dict] = (), min_scale: float = 0.62) -> dict | None:
        """Place d'une correction manuscrite près de `anchor` (l'encre barrée, ou la
        case vide) dans/autour de `box` (la case ou la zone de réponse).

        `width_at(size)` donne la largeur du texte au corps `size`. Ordre logique,
        comme le ferait un professeur : à droite de la réponse dans la case, au-dessus
        de la réponse dans la case, à gauche, puis juste au-dessus de la case, à droite
        de la case, au-dessous ; à chaque étape l'écriture peut rétrécir jusqu'à
        `min_scale`. Retourne {x_pt, y_pt (ligne de base), w_pt, h_pt, fs} ou None."""
        gap = 4.0                                           # l'oblique dépasse de 2,5 pt
        scales = [1.0, 0.86, 0.74, min_scale]
        for s in scales:
            fs = size * s
            w, h = width_at(fs), fs * 0.78                  # hauteur d'un chiffre manuscrit
            ax0, ay0 = anchor["x_pt"], anchor["y_pt"]
            ax1, ay1 = ax0 + anchor["w_pt"], ay0 + anchor["h_pt"]
            bx0, by0 = box["x_pt"], box["y_pt"]
            bx1, by1 = bx0 + box["w_pt"], by0 + box["h_pt"]
            amid = (ay0 + ay1) / 2
            cands = [
                (ax1 + gap, amid - h / 2, True),                       # à droite, dans la case
                (ax1 + gap - w * 0.25, ay1 + 0.6, True),               # en exposant, dans la case
                (ax0 - gap - w, amid - h / 2, True),                   # à gauche, dans la case
                ((ax0 + ax1 - w) / 2, by1 + gap, False),               # juste au-dessus de la case
                ((ax0 + ax1 - w) / 2, by1 - h * 0.45, None),           # à cheval sur le bord haut
                (bx1 + gap + 1, amid - h / 2, False),                  # à droite de la case
                ((ax0 + ax1 - w) / 2, by0 - gap - h, False),           # juste au-dessous
                ((ax0 + ax1 - w) / 2, ay0 - gap * 0.6 - h, True),      # sous l'encre, dans la case
                (bx1 + gap + 1, by1 + gap, False),                     # en haut à droite, dehors
            ]
            for x, y, inside in cands:
                r = {"x_pt": x, "y_pt": y, "w_pt": w, "h_pt": h}
                if inside and (x < bx0 + 0.8 or x + w > bx1 - 0.8 or y < by0 + 0.8 or y + h > by1 - 0.8):
                    continue
                if inside is False and _overlap(r, box):
                    continue
                probe = {"x_pt": x - 0.8, "y_pt": y - 1.2, "w_pt": w + 1.6, "h_pt": h + 2.4}
                if self.is_free(probe, forbidden):
                    return {"x_pt": x, "y_pt": y, "w_pt": w, "h_pt": h, "fs": fs}
        return None


def _overlap(a: dict, b: dict) -> bool:
    return not (a["x_pt"] + a["w_pt"] <= b["x_pt"] or b["x_pt"] + b["w_pt"] <= a["x_pt"]
                or a["y_pt"] + a["h_pt"] <= b["y_pt"] or b["y_pt"] + b["h_pt"] <= a["y_pt"])


def union(*rects: dict | None) -> dict | None:
    rs = [r for r in rects if r]
    if not rs:
        return None
    x0 = min(r["x_pt"] for r in rs)
    y0 = min(r["y_pt"] for r in rs)
    x1 = max(r["x_pt"] + r["w_pt"] for r in rs)
    y1 = max(r["y_pt"] + r["h_pt"] for r in rs)
    return {"x_pt": x0, "y_pt": y0, "w_pt": x1 - x0, "h_pt": y1 - y0}


def grow(r: dict, dx: float, dy: float | None = None) -> dict:
    dy = dx if dy is None else dy
    return {"x_pt": r["x_pt"] - dx, "y_pt": r["y_pt"] - dy,
            "w_pt": r["w_pt"] + 2 * dx, "h_pt": r["h_pt"] + 2 * dy}
