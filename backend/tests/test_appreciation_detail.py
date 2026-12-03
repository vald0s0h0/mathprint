"""Appréciations manuscrites (verso) : nombres en lettres, indices de réponse,
validation de ce que rend le rédacteur, vague de bout en bout, versos à l'impression.

Aucun appel réseau : le moteur est une fonction.
"""
import json
import sys
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_fiche import redacteur
from test_vague import _engine, _isolated, _seed, db  # noqa: F401  (fixtures)

from app.models import Copy, ScanBatch
from app.services import (
    answer_hints, appreciation, appreciation_job, handwritten, lettres, overlay_queue, pipeline,
    vague,
)

QUIET = {"log": lambda *_: None}
LETTRE = {"manuscrit": True}      # la lettre en paragraphes (écriture manuscrite)


# ------------------------------------------------------------------ lettres

def test_numbers_and_durations_in_words():
    assert lettres.en_lettres(71) == "soixante-et-onze"
    assert lettres.en_lettres(80) == "quatre-vingts"
    assert lettres.en_lettres(3021) == "trois-mille-vingt-et-un"
    assert lettres.ordinal(3) == "troisième" and lettres.ordinal(1) == "première"
    assert lettres.duree(3) is None
    assert lettres.duree(35) == "cinq semaines"
    assert lettres.duree(90) == "trois mois"


# ------------------------------------------------------------------ indices

def _families(statement, answer, expected):
    return [f for f, _label in answer_hints.hints(statement, answer, expected)]


def test_hints_from_the_answer_and_the_statement():
    assert _families("Aire en m² ?", "100", "1") == ["echelle"]
    assert _families("Calcule", "-2", "2") == ["signe"]
    assert _families("Arrondi au centième", "3,15", "3,14") == ["arrondi"]
    assert _families("12 billes par sac, 3 sacs. Combien ?", "15", "36") == ["operation"]
    assert _families("12 billes par sac, 3 sacs. Combien ?", "12", "36") == ["recopie"]
    assert "impossible" in _families("Quelle est la probabilité ?", "3", "0,3")
    assert _families("Longueur en cm ?", "12 m", "12") == ["unite"]
    assert _families("Calcule", "3/4", "4/3") == ["inverse"]
    assert _families("Calcule", "28", "28") == []
    assert _families("Calcule", "x + 3", "5") == []          # pas un nombre : rien à dire


def test_every_hint_label_is_written_without_digits():
    labels = list(answer_hints.HABIT_LABELS.values())
    for case in (("Aire en m² ?", "100", "1"), ("Proba", "3", "0,3"), ("Arrondi", "3,15", "3,14")):
        labels += [label for _f, label in answer_hints.hints(*case)]
    assert not any(ch.isdigit() for label in labels for ch in label)


# ------------------------------------------------------------------ validation

FACTS = json.dumps({"erreurs": [{"lu": "-3^2=9", "attendu": "-9"}]})


def test_paragraphs_are_checked_before_handwriting():
    ok, _ = appreciation.check_paragraphs(
        ["Tu lis bien un graphique.", "$$-3^2 = -9$$", "Mets des parenthèses, moins trois au carré."],
        facts_text=FACTS)
    assert ok and appreciation.is_formula(ok[1])
    # les caractères du moteur manuscrit seulement (prompt de ~/handwriting)
    # deux-points et point-virgule deviennent des virgules (le moteur ne les écrit pas)
    assert appreciation.check_paragraphs(["Attention : ici ; là."], facts_text=FACTS)[0] == [
        "Attention, ici, là."]
    assert appreciation.check_paragraphs(["As-tu vérifié ?"], facts_text=FACTS)[0] is None
    assert appreciation.check_paragraphs(["À toi de jouer."], facts_text=FACTS)[0] == ["A toi de jouer."]
    assert appreciation.check_paragraphs(["Bravo."] * 2 + ["x" * 1300], facts_text="")[0] is None
    # substitutions sûres : apostrophe courbe, guillemets
    ok, _ = appreciation.check_paragraphs(["C’est « juste »."], facts_text="")
    assert ok == ["C'est \"juste\"."]
    # un entier isolé s'écrit en lettres ; un décimal ne passe pas
    assert appreciation.check_paragraphs(["Tu as trouvé 9."], facts_text=FACTS)[0] == ["Tu as trouvé neuf."]
    assert appreciation.check_paragraphs(["Tu as trouvé 2,5."], facts_text=FACTS)[0] is None
    assert appreciation.check_paragraphs(["Écris $x$ ici."], facts_text=FACTS)[0] is None
    assert appreciation.check_paragraphs(["Texte.", "$$-3^2 = -17$$"], facts_text=FACTS)[0] is None
    assert appreciation.check_paragraphs(["$$3$$", "$$9$$"], facts_text=FACTS)[0] is None
    assert appreciation.check_paragraphs(["Bravo Awa."], facts_text="", names=["Awa"])[0] is None
    assert appreciation.check_paragraphs([], facts_text="")[0] is None


def test_blocks_group_text_and_isolate_formulas():
    out = handwritten.blocks(["Un.", "Deux.", "$$a^2$$", "Trois."])
    assert out == [("hand", ["Un.", "Deux."]), ("math", "a^2"), ("hand", ["Trois."])]
    assert handwritten.safe_text("page 12") == "page douze"


# ------------------------------------------------------------------ vague

def _writer(sent):
    def ask(system, text):
        payload = json.loads(text)
        sent.append(payload)
        if "copies" in payload:
            return {"appreciations": [
                {"id": c["id"], "paragraphes": ["Tu as posé le calcul du prix total.",
                                                "Reprends la soustraction finale, vérifie-la "
                                                "en refaisant l'addition."]}
                for c in payload["copies"]]}
        return redacteur(system, text)
    return ask


def test_appreciations_wait_for_the_request_then_are_written_once(db):
    a, batch = _seed(db, n=2)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    assert vague.exporter_detail(db) == []           # rien sans la demande du professeur

    assert appreciation_job.request(db, a, options=LETTRE) == 2
    paquets = vague.exporter_detail(db)
    assert len(paquets) == 1 and "Awa" not in paquets[0]["text"]
    assert vague.exporter_bilan_classe(db) == []     # attend que les copies soient écrites
    assert len(vague.exporter_erreurs_lot(db)) == 1  # le bilan du professeur attend aussi la liste

    sent = []
    rev = db.get(ScanBatch, batch.id).refine_rev or 0
    bilan = vague.apprecier(db, ask=_writer(sent), **QUIET)
    assert bilan.appreciations == 2 and bilan.bilans == 1 and bilan.refusees == 0
    db.expire_all()
    assert (db.get(ScanBatch, batch.id).refine_rev or 0) == rev   # l'overlay ne change pas
    ready = handwritten.files_of(a.id)                            # PDF rendus dès l'import
    assert ready["verso"] and len(ready["index"]) == 2 and ready["bilan"]
    assert ready["sheets"] is None              # versos libres : aucune feuille séparée
    for copy in db.query(Copy).filter_by(assessment_id=a.id):
        assert copy.appreciation_json["detail"]["paragraphs"][0].startswith("Tu as posé")
        assert "detail_pending" not in copy.appreciation_json
    db.refresh(a)
    assert a.class_appreciation_json["kind"] == "bilan_fiche"

    status = appreciation_job.status(db, a)
    assert status["done"] == 2 and status["pending"] == 0 and status["bilan"]
    sent.clear()
    vague.apprecier(db, ask=_writer(sent), **QUIET)
    assert sent == []                                # déjà écrites : jamais refaites

    pipeline.build_overlays(db, batch)
    ready = handwritten.files_of(a.id)
    assert ready["verso"] and len(ready["index"]) == 2 and ready["bilan"]
    assert ready["sheets"] is None              # le compte rendu est un fichier à part


def test_a_refused_appreciation_stays_pending(db):
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    appreciation_job.request(db, a, options=LETTRE)

    def digits(system, text):
        payload = json.loads(text)
        if "copies" in payload:
            return {"appreciations": [{"id": c["id"], "paragraphes": ["Tu as eu 12,5 points."]}
                                      for c in payload["copies"]]}
        return redacteur(system, text)
    bilan = vague.apprecier(db, ask=digits, **QUIET)
    assert bilan.appreciations == 0 and bilan.refusees == 1 and bilan.bilans == 0
    assert vague.detail_waiting(db)


def test_a_copy_refused_twice_goes_to_the_rescue_engine(db, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "appreciation_engine", "haiku")
    monkeypatch.setattr(settings, "appreciation_secours_engine", "sonnet")
    monkeypatch.setattr(settings, "appreciation_secours_after", 2)
    a, _batch = _seed(db, n=2)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    appreciation_job.request(db, a, options=LETTRE)

    def first_only(system, text):          # le rédacteur oublie toujours la dernière fiche
        payload = json.loads(text)
        if "copies" in payload:
            return {"appreciations": [{"id": c["id"].upper(),        # « C1 » vaut « c1 »
                                       "paragraphes": ["Tu as posé le calcul du prix total."]}
                                      for c in payload["copies"][:-1]]}
        return redacteur(system, text)
    for _ in range(2):
        bilan = vague.apprecier(db, ask=first_only, **QUIET)
        assert bilan.refusees == 1
    left = vague.detail_waiting(db)
    assert len(left) == 1
    assert left[0].appreciation_json["detail_refus"] == 2
    assert left[0].appreciation_json["detail_motif"] == "fiche oubliée par le rédacteur"

    paquets = vague.exporter_detail(db)
    assert [p["secours"] for p in paquets] == [True]
    assert vague.redacteur(paquets[0]) == "sonnet"
    assert vague.redacteur({**paquets[0], "secours": False}) == "haiku"
    vague.apprecier(db, ask=_writer([]), **QUIET)
    db.expire_all()
    assert not vague.detail_waiting(db)
    assert all("detail_refus" not in c.appreciation_json
               for c in db.query(Copy).filter_by(assessment_id=a.id))

    appreciation_job.request(db, a, redo=True)    # nouvelle demande : compteurs remis à zéro
    assert [p["secours"] for p in vague.exporter_detail(db)] == [False]


def test_a_row_with_another_key_is_kept(db):
    a, _batch = _seed(db, n=2)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    appreciation_job.request(db, a, options=LETTRE)

    def variants(system, text):
        payload = json.loads(text)
        if "copies" in payload:
            c1, c2 = payload["copies"]
            return {"appreciations": [
                {"id": c1["id"], "paragraphs": ["Tu as posé le calcul du prix total."]},
                {"id": c2["id"], "texte": "Tu as posé le calcul.\nReprends la soustraction finale."}]}
        return redacteur(system, text)
    bilan = vague.apprecier(db, ask=variants, **QUIET)
    assert bilan.appreciations == 2 and bilan.refusees == 0


def test_a_printed_text_too_long_for_the_page_is_refused():
    paras = ["Reprends ce calcul avec soin."] * 30 + ["$$AF^2 = AM^2 + MF^2$$"] * 3
    got, why = appreciation.check_paragraphs(paras, facts_text="{}", manuscrit=False)
    assert got is None
    assert why == "trop long pour la page imprimée"
    assert handwritten.printed_fits(paras[:14])


def test_progress_messages_are_readable():
    h = appreciation_job.human_message
    assert h("[1/5] 8 copie(s), devoir 7b65e455-6731 : écrit") == "Préparation des fiches : 1 paquet sur 5 fait"
    assert h("[3/7] 6 appréciation(s), devoir 7b65 : écrit") == "Rédaction des appréciations : 3 paquets sur 7 faits"
    assert h("40 appréciation(s) détaillée(s) en attente, 7 paquet(s).") == "Rédaction des appréciations…"
    assert h("1 bilan(s) de classe à rédiger.") == "Rédaction du compte rendu…"
    assert h("Écriture 12 sur 40") == "Écriture manuscrite : 12 pages sur 40"
    assert h("  c2 refusée (trop long), reste en attente") == ""


def test_the_lot_row_shows_appreciations_in_progress(db, monkeypatch):
    a, _batch = _seed(db, n=2)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    assert appreciation_job.progress(db, a) is None
    appreciation_job.request(db, a, options=LETTRE)
    monkeypatch.setitem(appreciation_job._STATE, a.id, {"running": True, "message": "Rédaction…"})
    p = appreciation_job.progress(db, a)
    assert p["running"] and p["copies"] == 2 and p["done"] == 0
    monkeypatch.setitem(appreciation_job._STATE, a.id, {"running": False})
    monkeypatch.setattr(appreciation_job, "runs_here", lambda: False)   # NAS : la relève du Mac
    assert appreciation_job.progress(db, a)["waiting"]
    monkeypatch.setattr(appreciation_job, "runs_here", lambda: True)
    assert appreciation_job.progress(db, a) is None    # Mac, rien ne tourne : rien à montrer


def test_an_interrupted_request_resumes_at_startup(db, monkeypatch):
    import importlib
    job = importlib.reload(appreciation_job)       # la vraie reprise, sans le garde-fou des tests
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    started = []
    monkeypatch.setattr(job, "start", lambda i, **_: started.append(i) or True)
    monkeypatch.setattr(job, "runs_here", lambda: True)
    assert job.resume_interrupted(db) == [] and started == []
    job.request(db, a)
    assert job.resume_interrupted(db) == [a.id] and started == [a.id]
    monkeypatch.setattr(job, "runs_here", lambda: False)      # NAS : la relève du Mac s'en charge
    assert job.resume_interrupted(db) == []


# ------------------------------------------------------------------ impression

def _pdf(path, pages):
    c = canvas.Canvas(str(path))
    for text in pages:
        c.drawString(100, 700, text)
        c.showPage()
    c.save()


def _sheet(student, index, recto, page_nos, verso=None, copy_id=None):
    return overlay_queue.Sheet(student=student, identified=True, stream_index=index, recto=recto,
                               verso=verso, page_nos=page_nos, copy_id=copy_id or student)


def test_the_appreciation_takes_the_free_face_of_the_last_sheet():
    # A : une face ; B : trois faces (2 feuilles, la seconde sans verso) ; C : deux faces
    sheets = [_sheet("A", 0, 0, [1]), _sheet("B", 1, 1, [1, 2], verso=2),
              _sheet("B", 2, 3, [3]), _sheet("C", 3, 4, [1, 2], verso=5)]
    overlay_queue.attach_appreciations(sheets, {"A": 0, "B": 1})
    assert [s.appreciation for s in sheets] == [0, None, 1, None]


def test_versos_and_class_page_in_the_overlay_print(tmp_path):
    overlay, versos, bilan = tmp_path / "o.pdf", tmp_path / "v.pdf", tmp_path / "b.pdf"
    _pdf(overlay, ["recto A", "recto B"])
    _pdf(versos, ["verso B"])
    _pdf(bilan, ["bilan"])
    sheets = [_sheet("A", 0, 0, [1]), _sheet("B", 1, 1, [1])]
    overlay_queue.attach_appreciations(sheets, {"B": 0})

    def texts(side, duplex):
        doc = overlay_queue.overlay_document(overlay, sheets, side, duplex=duplex,
                                             appreciations=versos, bilan=bilan)
        return [p.extract_text().strip() for p in PdfReader(BytesIO(doc)).pages]
    notice = "recto B\n" + overlay_queue.NOTICE_TEXT
    got = texts("all", True)
    assert got[:2] == ["recto A", ""] and got[2].startswith(notice) and got[3:] == ["verso B", "bilan", ""]
    # imprimante sans recto-verso automatique : deux passes, même chemin de feuilles
    got = texts("recto", False)
    assert got[0] == "recto A" and got[1].startswith(notice) and got[2] == "bilan"
    assert texts("verso", False) == ["", "verso B", ""]
    simple = overlay_queue.overlay_document(overlay, sheets, "all", duplex=False)
    assert len(PdfReader(BytesIO(simple)).pages) == 2   # sans appréciation : inchangé


def test_the_lot_turns_two_sided_when_appreciations_are_requested(db):
    a, batch = _seed(db, n=2)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    assert not handwritten.two_sided(db, a)
    appreciation_job.request(db, a, options=LETTRE)
    assert handwritten.two_sided(db, a)                   # sujet d'une face : verso libre
    vague.apprecier(db, ask=_writer([]), **QUIET)
    db.refresh(a)
    assert handwritten.two_sided(db, a)                   # le bilan écrit ne l'efface pas
    ready = handwritten.files_of(a.id)
    assert len(ready["index"]) == 2
    assert ready["sheets"] is None and ready["bilan"]


def test_a_two_sided_copy_without_free_face_goes_to_separate_sheets(db):
    from app.models import DocumentPage
    a, batch = _seed(db, n=1)
    a.duplex = True
    copy = db.query(Copy).first()
    db.add(DocumentPage(copy_id=copy.id, page_no=2))     # deux faces : aucune libre
    db.commit()
    assert not handwritten.free_verso(db, a, copy)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    appreciation_job.request(db, a, options=LETTRE)
    vague.apprecier(db, ask=_writer([]), **QUIET)
    ready = handwritten.files_of(a.id)
    assert ready["index"] == {} and ready["verso"] is None
    assert len(PdfReader(str(ready["sheets"])).pages) == 1   # la copie seule

def test_an_unreadable_answer_becomes_a_writing_advice(db):
    from app.models import Assessment, OcrAttempt, StudentResponse
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    copy = db.query(Copy).first()
    resp = db.query(StudentResponse).first()
    db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher_ocr",
                      raw_json={"touched": ["zone"], "unreadable": ["zone"]}, text="", latex="",
                      confidence=1.0))
    db.commit()
    facts = appreciation.detail_facts(db, copy, db.get(Assessment, a.id))
    assert "une réponse illisible" in facts["consignes"]
    assert not any(ch.isdigit() for line in facts["consignes"] for ch in line)
    assert "lisiblement" in appreciation.SYSTEM_DETAIL and "bien lire les consignes" in appreciation.SYSTEM_DETAIL
    assert appreciation.class_facts(db, a, [copy])["reponses_illisibles"] == "un élève sur un"


def test_extra_links_and_checks_are_said_simply(db):
    from app.models import Assessment, CopyItem, CopyItemResult, StudentResponse
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    copy = db.query(Copy).first()
    item = db.query(CopyItem).first()
    item.response_type = "matching"
    item.expected_json = {"pairs": [[0, 0], [1, 1]]}
    resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
    resp.selected_pairs = [[0, 0], [0, 1], [1, 1], [1, 0]]
    db.query(CopyItemResult).filter_by(copy_item_id=item.id).update({"success_ratio": 0.5})
    db.commit()
    facts = appreciation.detail_facts(db, copy, db.get(Assessment, a.id))
    assert "deux liens tracés en trop" in facts["consignes"]
    assert appreciation.class_facts(db, a, [copy]) is not None


def test_overlinked_reads_the_grader_decision(db):
    from app.models import CopyItem, GradingDecision, StudentResponse
    a, _batch = _seed(db, n=1)
    item = db.query(CopyItem).first()
    assert not appreciation.overlinked(db, item)          # pas un exercice à relier
    item.response_type = "matching"
    resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
    db.add(GradingDecision(response_id=resp.id, source="auto", score=1.5, max_score=2,
                           confidence=1.0, tier="B", reason_code="matching_overlinked",
                           status="auto", evidence_json={}))
    db.commit()
    assert appreciation.overlinked(db, item)


# ------------------------------------------------------------------ dossier par erreur type

def _qcm_item(chosen_ok: bool):
    from types import SimpleNamespace as NS
    feedback = {"options": {"carre": {"error": "math.geo.pythagore_carres",
                                      "text": "Tu as trouvé le carré : prends sa racine."},
                            "somme": {"error": "math.geo.pythagore_carres",
                                      "text": "Tu as additionné les longueurs."}},
                "wrong_answers": [{"value": 144, "error": "math.geo.pythagore_carres",
                                   "text": "Tu as trouvé RT au carré."}],
                "fallback": {"text": "Additionne les carrés, puis prends la racine."}}
    return NS(response_type="qcm_single", difficulty=3, expected_json={"correct": [0]},
              grading_json={"feedback": feedback, "option_ids": ["ok", "carre", "somme"]})


def test_every_micro_correction_is_read_with_its_certainty():
    from types import SimpleNamespace as NS
    from app.services import microcorrection
    item = _qcm_item(False)
    decision = NS(reason_code="qcm_wrong", score=0, max_score=1, evidence_json={})
    found = microcorrection.diagnoses(item, decision, NS(selected_choices=[1]), None)
    assert found == [{"code": "math.geo.pythagore_carres",
                      "texte": "Tu as trouvé le carré : prends sa racine.", "source": "prevue"}]
    written = NS(response_type="short_text", difficulty=3, expected_json={},
                 grading_json={"feedback": item.grading_json["feedback"]})
    found = microcorrection.diagnoses(written, NS(reason_code="numeric_mismatch", score=0, max_score=1,
                                                  evidence_json={}), NS(final_text="144"), None)
    assert [d["source"] for d in found] == ["prevue"] and "RT au carré" in found[0]["texte"]
    llm = NS(reason_code="llm", score=0, max_score=1, evidence_json={"llm": [
        {"message_libre": "Tu as pris la largeur entière au lieu de sa moitié.",
         "code_erreur": "math.raison.etape_manquante"}]})
    found = microcorrection.diagnoses(written, llm, NS(final_text="9"), None)
    assert found and found[0]["source"] == "ia"


def test_no_hedging_and_no_lost_points_for_a_weak_student():
    facts = json.dumps({"profil": {"approche": "generale"}, "erreurs": []})
    ok, _ = appreciation.check_paragraphs(["Tu as trouvé RT au carré : prends sa racine."],
                                          facts_text=facts, manuscrit=False)
    assert ok
    for text in ("Tu as peut-être oublié la racine.", "Tu as perdu deux points sur la toiture."):
        got, why = appreciation.check_paragraphs([text], facts_text=facts, manuscrit=False)
        assert got is None, text
    ok, _ = appreciation.check_paragraphs(["Tu as une partie des points sur l'énoncé."],
                                          facts_text=facts, manuscrit=False)
    assert ok                                     # une réussite partielle, pas une perte
    # consignes : « cela fait perdre des points », sans nombre, reste permis
    ok, _ = appreciation.check_paragraphs(["Deux liens en trop : cela fait perdre des points."],
                                          facts_text=facts, manuscrit=False)
    assert ok
    # bon élève : les points perdus, dits précisément
    strong = json.dumps({"erreurs": [{"exercices": [{"points": "un sur deux perdu"}]}]})
    ok, _ = appreciation.check_paragraphs(["Sur la toiture, tu perds un point sur deux."],
                                          facts_text=strong, manuscrit=False)
    assert ok
    # une virgule oubliée peut s'envisager, le résultat reste faux
    comma = json.dumps({"erreurs": [{"exercices": [{"virgule_oubliee": "même lu 4,0"}]}]})
    ok, _ = appreciation.check_paragraphs(["Tu as peut-être oublié une virgule, mais 4,0 m reste faux."],
                                          facts_text=comma, manuscrit=False)
    assert ok


def test_the_dossier_groups_errors_by_type(db):
    a, _batch = _seed(db, n=1)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    copy = db.query(Copy).filter_by(assessment_id=a.id).first()
    facts = appreciation.detail_facts(db, copy, a)
    assert facts["profil"]["approche"] in ("generale", "ciblee")
    assert "points_a_travailler" not in facts
    group = facts["erreurs"][0]
    ex = group["exercices"][0]
    assert ex["type_reponse"] == "raisonnement rédigé"
    assert "points" not in ex                     # pas un bon élève : jamais de points perdus
    assert "analyse_du_correcteur" in ex or "methode" in ex


def test_figure_data_gives_the_lengths_of_the_exercise():
    tikz = ("\\Cote{(R)}{(S)}{5 cm}{4mm} \\Cote{(S)}{(T)}{13 cm}{4mm} \\AngDroit{S}{R}{T} "
            "\\begin{tabular}{@{}l@{}r@{}}Hauteur $MF$ & 1,5~m \\\\ Débord & 0,3~m\\end{tabular}")
    assert appreciation.figure_data({"type": "tikz", "params": {"tikz": tikz}}) == [
        "RS = 5 cm", "ST = 13 cm", "angle droit en R", "Hauteur MF : 1,5 m", "Débord : 0,3 m"]
    assert appreciation.figure_data(None) == []
