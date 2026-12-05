"""Placement des gestes de correction sur le scan (services.overlay_layout)."""
import cv2
import numpy as np

from app.services.overlay_layout import PageInk
from app.services.pdfgen import PAGE_H, PAGE_W

DPI = 200
S = DPI / 72


def _page(tmp_path, draw):
    img = np.full((round(PAGE_H * S), round(PAGE_W * S), 3), 255, np.uint8)
    draw(img)
    path = tmp_path / "page.png"
    cv2.imwrite(str(path), img)
    return PageInk(path)


def _px(x, y):          # point PDF (origine bas) -> pixel
    return round(x * S), round((PAGE_H - y) * S)


def _cell(x, y, w, h):
    return {"x_pt": x, "y_pt": y, "w_pt": w, "h_pt": h}


def test_ink_follows_the_student_beyond_a_dropout_box(tmp_path):
    # case saumon (effacée au recalage) : l'écriture qui en déborde est suivie
    page = _page(tmp_path, lambda img: cv2.line(img, _px(112, 405), _px(166, 414), (190, 190, 190), 3))
    ink = page.ink_bbox(_cell(100, 400, 60, 20))
    assert 108 < ink["x_pt"] < 114 and ink["x_pt"] + ink["w_pt"] > 163


def test_ink_ignores_printed_table_borders(tmp_path):
    def draw(img):
        cv2.rectangle(img, _px(40, 420), _px(220, 400), (0, 0, 0), 2)
        cv2.line(img, _px(100, 420), _px(100, 400), (0, 0, 0), 2)
        cv2.line(img, _px(160, 420), _px(160, 400), (0, 0, 0), 2)
        cv2.line(img, _px(112, 405), _px(158, 414), (190, 190, 190), 3)   # touche la bordure
    ink = _page(tmp_path, draw).ink_bbox(_cell(100, 400, 60, 20))
    assert 108 < ink["x_pt"] < 114 and 150 < ink["x_pt"] + ink["w_pt"] < 162
    assert ink["h_pt"] < 14                       # ni la bordure ni le tableau entier


def test_empty_cell_has_no_ink(tmp_path):
    page = _page(tmp_path, lambda img: cv2.rectangle(img, _px(40, 420), _px(220, 400), (0, 0, 0), 2))
    assert page.ink_bbox(_cell(100, 400, 60, 20)) is None


def test_correction_goes_beside_the_answer_never_on_ink_nor_in_a_guide(tmp_path):
    def draw(img):
        # réponse de l'élève à gauche de la case, énoncé imprimé juste à droite de la case
        cv2.line(img, _px(104, 405), _px(118, 414), (60, 60, 160), 3)
        cv2.putText(img, "= 6,2", _px(164, 404), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
    page = _page(tmp_path, draw)
    box = _cell(100, 400, 60, 20)
    anchor = page.ink_bbox(box)
    spot = page.place_text(lambda fs: fs * 1.6, 12, anchor, box)
    assert spot is not None
    # dans la case, à droite de l'encre barrée (l'oblique dépasse de 2,5 pt)
    assert spot["x_pt"] >= anchor["x_pt"] + anchor["w_pt"] + 2.5
    assert spot["x_pt"] + spot["w_pt"] <= 160


def test_a_full_cell_sends_the_correction_above_unless_a_guide_is_there(tmp_path):
    def full(img, guide):
        cv2.rectangle(img, _px(101, 419), _px(159, 401), (150, 150, 150), -1)   # case pleine d'encre
        if guide:                                                               # aide jaune au-dessus
            cv2.rectangle(img, _px(60, 450), _px(200, 421), (190, 245, 255), -1)
    box = _cell(100, 400, 60, 20)
    page = _page(tmp_path, lambda img: full(img, False))
    spot = page.place_text(lambda fs: fs * 1.6, 12, page.ink_bbox(box) or box, box)
    assert spot["y_pt"] >= 420                     # au-dessus de la case
    page = _page(tmp_path, lambda img: full(img, True))
    spot = page.place_text(lambda fs: fs * 1.6, 12, page.ink_bbox(box) or box, box)
    assert spot is not None and not (spot["y_pt"] >= 420 and 60 <= spot["x_pt"] <= 200
                                     and spot["y_pt"] <= 450)


def test_without_scan_everything_is_free_and_nothing_is_seen():
    page = PageInk(None)
    box = _cell(100, 400, 60, 20)
    assert page.ink_bbox(box) is None
    assert page.place_text(lambda fs: fs, 12, box, box) is not None
