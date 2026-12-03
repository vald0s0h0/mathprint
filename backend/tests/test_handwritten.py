"""Écriture manuscrite des appréciations : API simulée (aucun réseau), repli en
police rouge, une page au plus, faces libres de la pile, envoi au NAS, aide-mémoires."""
import base64
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_vague import _engine, _isolated, _seed, db  # noqa: F401  (fixtures)

from app.config import settings
from app.models import Copy, ScanBatch
from app.services import aides, appreciation, appreciation_job, handwritten, overlay_queue, vague

QUIET = {"log": lambda *_: None}


def _a4_png(lines: int) -> bytes:
    im = Image.new("RGBA", (2480, 3508), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    for i in range(lines):
        y = 283 + i * 84
        draw.rectangle((236, y, 1800, y + 30), fill=(176, 44, 56, 255))
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


class FakeApi:
    """/v1/health, /v1/check, /v1/render. Plus de `max_paragraphs` paragraphes : deux pages."""

    def __init__(self, max_paragraphs=10, up=True):
        self.max_paragraphs, self.up, self.renders = max_paragraphs, up, []

    class _R:
        def __init__(self, data, status=200):
            self._data, self.status_code, self.text = data, status, json.dumps(data)[:100]

        def json(self):
            return self._data

    def get(self, url, timeout=None):
        import httpx
        if not self.up:
            raise httpx.ConnectError("refusé")
        return self._R({"ok": True, "styles": ["bic bleu", "bic rouge"]})

    def post(self, url, json=None, timeout=None):
        import httpx
        if not self.up:
            raise httpx.ConnectError("refusé")
        if url.endswith("/v1/check"):
            return self._R({"ok": True, "unsupported": [], "uppercaseAccents": []})
        self.renders.append(json)
        n = json["text"].count("\n\n") + 1
        pages = 2 if n > self.max_paragraphs else 1
        png = base64.b64encode(_a4_png(n * 2)).decode()
        return self._R({"pages": [{"page": 1, "png_base64": png}], "page_count": pages})


@pytest.fixture
def api(monkeypatch, tmp_path):
    fake = FakeApi()
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "handwriting_engine", "api")
    monkeypatch.setattr(settings, "handwriting_api_url", "http://api.test")
    monkeypatch.setattr(handwritten, "httpx", _Module(fake))
    return fake


class _Module:
    """Remplace le module httpx dans handwritten : mêmes noms, fausse API."""

    def __init__(self, fake):
        import httpx
        self.get, self.post = fake.get, fake.post
        self.HTTPError = httpx.HTTPError


PARAS = ["Tu as bien posé le calcul.", "$$x = 4$$", "Remplace x par ta solution."]


def _pdf_pages(pages):
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    used = [handwritten.draw_page(c, p, seed=7) for p in pages]
    for _ in pages:
        c.showPage()
    c.save()
    return used


def test_pages_are_written_ahead_then_assembled_from_the_cache(api):
    assert _pdf_pages([PARAS]) == ["police"]            # rien d'écrit : repli imprimé rouge
    out = handwritten.write_paragraph_pages([(PARAS, 7)], wait_s=0)
    assert out == {"ecrits": 1, "deja": 0, "echecs": 0, "api": True}
    assert len(api.renders) == 2                         # deux blocs : la formule coupe le texte
    assert all("$" not in r["text"] for r in api.renders)
    assert {r["style"] for r in api.renders} == {"bic rouge"}
    assert _pdf_pages([PARAS]) == ["manuscrit"]
    handwritten.write_paragraph_pages([(PARAS, 7)], wait_s=0)
    assert len(api.renders) == 2                         # déjà en cache : jamais réécrit


def test_without_the_api_we_wait_then_print_in_red(api):
    api.up = False
    out = handwritten.write_paragraph_pages([(PARAS, 7)], wait_s=0)
    assert out["api"] is False and out["ecrits"] == 0
    assert _pdf_pages([PARAS]) == ["police"]


def test_never_more_than_one_page(api):
    api.max_paragraphs = 2
    paras = ["Un.", "Deux.", "Trois.", "Quatre."]
    key = handwritten.render_block(paras, 3)
    _png, meta = handwritten.cached(key)
    assert meta["kept"] == 2                             # les derniers paragraphes tombent
    pdf = io.BytesIO()
    c = canvas.Canvas(pdf)
    handwritten.draw_page(c, paras, seed=3)
    c.showPage()
    c.save()
    assert len(PdfReader(io.BytesIO(pdf.getvalue())).pages) == 1


def test_digits_never_reach_the_handwriting(api):
    handwritten.render_block(["Tu as eu 12 cartes justes."], 1)
    assert "douze" in api.renders[-1]["text"] and "12" not in api.renders[-1]["text"]


def test_blocks_travel_from_the_mac_to_the_nas(api, tmp_path, monkeypatch):
    from app.services import vague_distante
    paquet = {"type": "apprecier_detail", "copies": {"c1": "copie-1"},
              "faits": {"c1": "{}"}}
    raw = {"appreciations": [{"id": "c1", "paragraphes": ["Tu as bien travaillé la règle."]}]}
    blocks = vague_distante.ecrire_sur_le_mac(paquet, raw, lambda *_: None)
    assert len(blocks) == 1
    # le NAS : autre dossier de données, pas d'API
    nas = tmp_path / "nas"
    monkeypatch.setattr(settings, "data_dir", nas)
    monkeypatch.setattr(settings, "handwriting_api_url", "")
    assert handwritten.import_blocks(blocks) == 1
    assert handwritten.import_blocks({"../x": {"png": ""}}) == 0          # clé refusée
    seed = handwritten.seed_for("copie-1")
    assert handwritten.page_ready(["Tu as bien travaillé la règle."], seed)


# ------------------------------------------------------------------ pile et impression

def _sheet(student, index, recto, page_nos, verso=None, blank=False):
    return overlay_queue.Sheet(student=student, identified=True, stream_index=index, recto=recto,
                               verso=verso, page_nos=page_nos, copy_id=student, verso_blank=blank)


def test_a_scanned_blank_verso_is_a_free_face():
    sides = [{"student": "A", "identified": True, "copy_id": "A", "page_no": 1},
             {"student": "?", "identified": False, "copy_id": None, "page_no": None}]
    sheets = overlay_queue.group_sheets(sides, duplex=True)
    assert len(sheets) == 1 and sheets[0].verso == 1 and sheets[0].verso_blank
    overlay_queue.attach_appreciations(sheets, {"A": 0})
    assert sheets[0].appreciation == 0                   # elle remplace le verso blanc


def test_a_written_verso_is_never_overprinted():
    sheets = [_sheet("B", 0, 0, [1, 2], verso=1)]
    overlay_queue.attach_appreciations(sheets, {"B": 0})
    assert sheets[0].appreciation is None


def test_a_late_request_after_a_one_sided_print_uses_separate_sheets(db):
    a, batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    batch = db.get(ScanBatch, batch.id)
    batch.overlay_print_json = {"status": "submitted", "pass_side": "all"}
    db.commit()
    appreciation_job.request(db, a)
    db.refresh(a)
    assert handwritten.separate_only(a) and not handwritten.two_sided(db, a)


# ------------------------------------------------------------------ aide-mémoires

def test_aide_files_are_written_for_the_handwriting():
    known = {e["code"] for e in json.loads(
        (aides.AIDES_DIR.parent / "math.json").read_text(encoding="utf-8"))["errors"]}
    assert aides.file_problems("math", known) == []
    assert aides.file_problems("commun") == []
    assert aides.aide("math.eq.transposition")["astuce"]
    assert aides.aide("comptage.non_reponse") and aides.aide("indice.grandeur")


def test_the_aide_grows_with_the_repetition():
    aide = aides.aide("math.eq.transposition")
    assert set(appreciation._graded_aide(aide, 1)) == {"verifier"}
    assert set(appreciation._graded_aide(aide, 2)) == {"regle", "verifier"}
    assert set(appreciation._graded_aide(aide, 4)) == {"regle", "astuce", "verifier"}


def test_hand_problems_follow_the_engine_prompt():
    assert aides.hand_problems("Bravo, c'est juste (enfin) !") == []
    assert aides.hand_problems("Écris") and aides.hand_problems("oui ?")
    assert aides.hand_problems("12") == ["chiffre"] and aides.hand_problems("12", digits=True) == []


def test_the_writer_prompt_carries_the_engine_form():
    for text in (appreciation.SYSTEM_DETAIL, appreciation.SYSTEM_CLASS):
        assert "Caractères permis uniquement" in text and "$$" in text


def test_expected_cells_are_cut_between_cells():
    cut = appreciation._cut_cells("15/17 | 8/17 | 8/17 | 15/17 | 15/8 | 8/15", 40)
    assert cut == "15/17 | 8/17 | 8/17 | 15/17 | 15/8 | …"      # jamais « 8/1 »
    assert appreciation._cut_cells("12", 40) == "12"


def test_long_paragraphs_are_cut_at_a_sentence_end():
    long = " ".join(["Une phrase assez longue pour remplir la ligne du moteur manuscrit."] * 9)
    ok, _ = appreciation.check_paragraphs([long], facts_text="")
    assert len(ok) > 1 and all(len(p) <= appreciation.PARAGRAPH_MAX_CHARS for p in ok)
    assert " ".join(ok) == long


def test_an_appreciation_never_fills_more_than_two_thirds_of_the_page():
    sentence = "Une phrase courte et utile pour l'élève."
    ok, _ = appreciation.check_paragraphs([" ".join([sentence] * 5)] * 3, facts_text="")
    assert ok and appreciation.hand_lines(ok) <= appreciation.MAX_LINES
    refused, why = appreciation.check_paragraphs([" ".join([sentence] * 7)] * 4, facts_text="")
    assert refused is None and "deux tiers" in why


# ------------------------------------------------------------------ options, ton, compte rendu

def test_no_praise_below_the_average():
    weak = json.dumps({"profil": {"registre": "simple", "felicitations": False}})
    strong = json.dumps({"profil": {"registre": "precis", "felicitations": True}})
    text = ["Bravo, tu as réussi un exercice sur huit."]
    assert appreciation.check_paragraphs(text, facts_text=weak)[1] == "félicitations sous la moyenne"
    assert appreciation.check_paragraphs(text, facts_text=strong)[0]
    assert "felicitations" in appreciation.system_detail(False)


def test_printed_appreciations_keep_a_normal_typography():
    ok, _ = appreciation.check_paragraphs(["Tu as écrit 40 m : relis l'unité ?"], facts_text="",
                                          manuscrit=False)
    assert ok == ["Tu as écrit 40\u00a0m\u00a0: relis l'unité\u00a0?"]
    assert appreciation.check_paragraphs(["Calcule $x$."], facts_text="", manuscrit=False)[0] is None
    assert "Caractères permis uniquement" not in appreciation.system_detail(False)


def test_without_handwriting_nothing_is_sent_to_the_api(db, api):
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    appreciation_job.request(db, a, options={"manuscrit": False, "compte_rendu": False})
    from test_fiche import redacteur
    vague.apprecier(db, ask=redacteur, **QUIET)          # la fiche imprimée (services.fiche)
    copy = db.query(Copy).first()
    assert copy.appreciation_json["detail"]["manuscrit"] is False
    assert copy.appreciation_json["detail"]["format"] == "fiche"
    assert vague.exporter_bilan_classe(db) == []          # aucun compte rendu demandé
    assert handwritten.write_paragraph_pages(handwritten._pages_to_write(db, a), wait_s=0)["ecrits"] == 0
    assert api.renders == []


def test_compte_rendu_cards_and_headings():
    from app.services import compte_rendu
    ok, _ = compte_rendu.check(["## Vue d'ensemble", "La moyenne est 11 sur 20.", "[[carte e1]]",
                                "[[carte e9]]", "[[carte e1]]", "$$a^2+b^2=c^2$$"],
                               cartes={"e1": "x"})
    assert ok == ["## Vue d'ensemble", "La moyenne est 11 sur 20.", "[[carte e1]]", "$$a^2+b^2=c^2$$"]
    assert compte_rendu.check(["Voir $x$."], cartes={})[0] is None


def test_the_recto_says_the_appreciation_is_on_the_back(tmp_path):
    overlay, versos = tmp_path / "o.pdf", tmp_path / "v.pdf"
    for path, texts in ((overlay, ["recto A", "recto B"]), (versos, ["verso B"])):
        c = canvas.Canvas(str(path))
        for t in texts:
            c.drawString(100, 700, t)
            c.showPage()
        c.save()
    sheets = [_sheet("A", 0, 0, [1]), _sheet("B", 1, 1, [1])]
    overlay_queue.attach_appreciations(sheets, {"B": 0})
    doc = overlay_queue.overlay_document(overlay, sheets, "recto", duplex=False, appreciations=versos)
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(doc)).pages]
    assert overlay_queue.NOTICE_TEXT not in pages[0] and overlay_queue.NOTICE_TEXT in pages[1]


def test_an_impossible_answer_trains_critical_thinking():
    written = appreciation._clean_answer("A F = 4 0 m")
    assert written == "AF = 40 m"
    assert appreciation._clean_answer("1 9 , 1 8") == "19,18"
    facts = appreciation._plausibility("A F = 4 0 m", written, "4.27")
    assert facts["invraisemblable"].startswith("40 m est beaucoup trop grand")
    assert "reste faux" in facts["virgule_oubliee"]
    assert appreciation._clean_answer("0,4 \\mathrm{~cm}") == "0,4 cm"
    assert appreciation._clean_answer("9 c m") == "9 cm"
    assert appreciation._plausibility("12", "12", "15") == {}


def test_french_non_breaking_spaces_keep_words_together():
    nb = " "
    text = appreciation.typo_fr("Tu as écrit AF = 40 m : impossible ! « faux » 4 500 m ?")
    assert f"AF{nb}={nb}40{nb}m{nb}:" in text and f"impossible{nb}!" in text
    assert f"«{nb}faux{nb}»" in text and f"4{nb}500{nb}m{nb}?" in text
    lines = handwritten._wrap(text, "Helvetica", 12, 90)
    assert not any(line.startswith((":", "!", "?", "»", "m ")) for line in lines)
    ok, _ = appreciation.check_paragraphs(["Tu as écrit 40 m : impossible."], facts_text="",
                                          manuscrit=False)
    assert f"40{nb}m{nb}:" in ok[0]


def test_a_single_answer_box_never_blames_missing_steps():
    motif = "Écrit AF = 40 m alors que l'attendu est 4,27 m ; aucune démarche visible."
    assert "démarche" not in appreciation._NO_STEPS.sub("", motif)
    assert "réponse seule" in appreciation.system_detail(False)
