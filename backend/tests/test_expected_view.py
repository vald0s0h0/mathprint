import io

from PIL import Image

from app.models import CopyItem, ResponseZone
from app.services import expected_view
from app.services.worker_cv import SCALE


def _table():
    cells = [[{"x_pt": 100 + 60 * j, "y_pt": 500 - 30 * i, "w_pt": 50, "h_pt": 25} for j in range(2)]
             for i in range(2)]
    item = CopyItem(response_type="table_fill", grading_json={},
                    expected_json={"cells": [[{"given": True, "value": "x"}, {"type": "integer", "value": 4}],
                                             [{"type": "integer", "value": 7}, {"type": "integer", "value": 9}]]})
    zone = ResponseZone(page_id="absent", x_pt=95, y_pt=465, w_pt=130, h_pt=65, padding_pt=3.0,
                        meta_json={"cells": cells})
    return item, zone, cells


def test_cell_index_skips_given_cells_like_the_scan_crops():
    item, zone, cells = _table()
    assert expected_view.cell_rect(zone, item, 0) == cells[0][1]
    assert expected_view.cell_rect(zone, item, 2) == cells[1][1]
    assert expected_view.cell_rect(zone, item, 3) is None


def test_expected_crop_has_the_scan_crop_framing(tmp_path, monkeypatch):
    item, zone, cells = _table()
    whole = Image.open(io.BytesIO(expected_view.render(item, zone, "no-assessment")))
    assert abs(whole.width - (130 + 6) * SCALE) <= 2 and abs(whole.height - (65 + 6) * SCALE) <= 2
    one = Image.open(io.BytesIO(expected_view.render(item, zone, "no-assessment", cells[0][1])))
    assert abs(one.width - (50 + 5) * SCALE) <= 2
    # l'attendu est écrit (encre rouge) même sans sujet imprimé
    red = sum(1 for r, g, b in one.convert("RGB").getdata() if r > 150 and g < 90 and b < 90)
    assert red > 20
