"""Appréciation en fiche (services.fiche) et bilan du professeur (services.bilan_prof) :
liste des erreurs du devoir, fiche de chaque copie, validation, mise en page, vague de
bout en bout. Aucun appel réseau : le rédacteur est une fonction."""
import json
import sys
from pathlib import Path

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_vague import _engine, _isolated, _seed, db  # noqa: F401  (fixtures)

from app.models import Copy
from app.services import appreciation_job, bilan_prof, fiche, handwritten, vague

QUIET = {"log": lambda *_: None}


# ------------------------------------------------------------------ rédacteur de test

def answer_lot(payload):
    return {"erreurs": [{"id": e["id"], "titre": "Se tromper dans la soustraction",
                         "regle": "Pose la soustraction en colonnes, puis vérifie par une addition."}
                        for e in payload["erreurs"]]}


def answer_bilan(payload):
    return {"titres_familles": {f["id"]: "La monnaie rendue" for f in payload["familles_exercices"]},
            "introduction": "La classe pose le calcul du prix, la **soustraction** bloque.",
            "erreurs": {e["id"]: "Les élèves retirent le plus petit chiffre du plus grand dans chaque colonne."
                        for e in payload["erreurs"]},
            "exercices": {x["id"]: "La soustraction finale est fausse chez la plupart des élèves."
                          for x in payload["exercices_moins_reussis"]},
            "consignes": ""}


def answer_fiche(copy):
    erreurs = {}
    for e in copy["erreurs"]:
        if e["statut"] in ("faite", "en_partie"):
            erreurs[e["id"]] = f"À l'exercice {e['faite'][0]['numero']}, tu as mal soustrait."
    return {"id": copy["id"], "introduction": "Tu as posé le calcul du prix total.",
            "erreurs": erreurs,
            "autres": {str(o["numero"]): "Tu as écrit une monnaie fausse." for o in copy.get("autres_exercices_faux", [])},
            "consignes": "", "conclusion": "Reprends la **soustraction** et vérifie-la par une addition."}


def answer_letter(copy):
    return {"id": copy["id"], "paragraphes": ["Tu as posé le calcul du prix total.",
                                              "Reprends la soustraction finale, vérifie-la en refaisant l'addition."]}


def redacteur(system, text, sent=None):
    """Répond à tout paquet de rédaction : liste du devoir, fiches, lettres, bilan."""
    payload = json.loads(text)
    if sent is not None:
        sent.append(payload)
    if "familles_exercices" in payload:
        return answer_bilan(payload)
    if "copies" in payload:
        if payload["copies"] and "registre" in payload["copies"][0]:
            return {"copies": [answer_fiche(c) for c in payload["copies"]]}
        return {"appreciations": [answer_letter(c) for c in payload["copies"]]}
    if "erreurs" in payload:
        return answer_lot(payload)
    return {"paragraphes": ["Bilan."]}


def _ready(db, n=2):
    a, batch = _seed(db, n=n)
    ask, _ = _engine()
    vague.corriger(db, ask=ask, **QUIET)
    return a, batch


# ------------------------------------------------------------------ bout en bout

def test_the_lot_list_comes_first_then_the_sheets_then_the_teacher_report(db):
    a, _batch = _ready(db)
    assert appreciation_job.options_of(a)["manuscrit"] is False      # la fiche par défaut
    assert appreciation_job.request(db, a) == 2
    assert vague.exporter_detail(db) == []               # la liste des erreurs du devoir d'abord
    assert vague.exporter_bilan_classe(db) == []
    lists = vague.exporter_erreurs_lot(db)
    assert len(lists) == 1 and lists[0]["ranking"][0][0] == "calc.soustraction"

    sent = []
    bilan = vague.apprecier(db, ask=lambda s, t: redacteur(s, t, sent), **QUIET)
    assert bilan.listes == 1 and bilan.appreciations == 2 and bilan.bilans == 1 and bilan.refusees == 0
    assert not any("Awa" in json.dumps(p, ensure_ascii=False) for p in sent)   # aucun nom au rédacteur

    db.refresh(a)
    state = a.class_appreciation_json
    assert state["erreurs_lot"][0]["titre"] == "Se tromper dans la soustraction"
    assert state["kind"] == bilan_prof.KIND and state["bilan"]["textes"]["titres_familles"]
    for copy in db.query(Copy).filter_by(assessment_id=a.id):
        detail = copy.appreciation_json["detail"]
        assert detail["format"] == "fiche" and detail["manuscrit"] is False
        sheet = detail["fiche"]
        assert sheet["devoir"] == "Contrôle" and sheet["erreurs"][0]["n"] == 1
        assert sheet["erreurs"][0]["statut"] in fiche.STATUTS
        assert detail["paragraphs"][0] == "Tu as posé le calcul du prix total."
        assert "**" not in " ".join(detail["paragraphs"])

    ready = handwritten.files_of(a.id)
    assert ready["verso"] and len(ready["index"]) == 2 and ready["bilan"]
    versos = PdfReader(str(ready["verso"]))
    assert len(versos.pages) == 2 and "Appréciation" in versos.pages[0].extract_text()
    assert "Bilan de l" in PdfReader(str(ready["bilan"])).pages[0].extract_text()

    sent.clear()
    vague.apprecier(db, ask=lambda s, t: redacteur(s, t, sent), **QUIET)
    assert sent == []                                    # tout est écrit : rien n'est refait


def test_rewriting_everything_rebuilds_the_lot_list(db):
    a, _batch = _ready(db, n=1)
    appreciation_job.request(db, a)
    vague.apprecier(db, ask=redacteur, **QUIET)
    db.refresh(a)
    assert a.class_appreciation_json["erreurs_lot"]
    appreciation_job.request(db, a)                      # nouvelle copie seulement : liste gardée
    db.refresh(a)
    assert "erreurs_lot" in a.class_appreciation_json
    appreciation_job.request(db, a, redo=True)
    db.refresh(a)
    assert "erreurs_lot" not in a.class_appreciation_json
    assert len(vague.exporter_erreurs_lot(db)) == 1


def test_a_lot_without_any_typical_error_needs_no_list(db, monkeypatch):
    a, _batch = _ready(db, n=1)
    monkeypatch.setattr(fiche, "lot_ranking", lambda db, copies: [])
    appreciation_job.request(db, a)
    assert vague.exporter_erreurs_lot(db) == []
    bilan = vague.apprecier(db, ask=redacteur, **QUIET)
    assert bilan.appreciations == 1 and bilan.bilans == 1
    copy = db.query(Copy).first()
    assert copy.appreciation_json["detail"]["fiche"]["erreurs"] == []


def test_a_refused_lot_list_stays_pending_then_goes_to_the_rescue_engine(db, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "appreciation_secours_after", 2)
    a, _batch = _ready(db, n=1)
    appreciation_job.request(db, a)

    def no_titles(system, text):
        payload = json.loads(text)
        if "erreurs" in payload and "copies" not in payload and "familles_exercices" not in payload:
            return {"erreurs": [{"id": "E1", "titre": "", "regle": ""}]}
        return redacteur(system, text)
    for _ in range(2):
        bilan = vague.apprecier(db, ask=no_titles, **QUIET)
        assert bilan.refusees == 1 and bilan.appreciations == 0
    assert vague.exporter_erreurs_lot(db)[0]["secours"] is True


# ------------------------------------------------------------------ validation

FACTS = {"felicitations": False, "registre": "simple",
         "erreurs": [{"id": "E1", "titre": "Oublier la racine", "statut": "faite"},
                     {"id": "E2", "titre": "Mal repérer l'hypoténuse", "statut": "evitee"}],
         "autres_exercices_faux": [{"numero": 6}]}
LAYOUT = {"seqs": [1, 2, 3, 4, 5, 6], "faite": {"E1": [4], "E2": []}, "evitee": {"E1": [], "E2": [2]}}


def _row(**kw):
    row = {"introduction": "Tu réussis l'exercice 2.", "conclusion": "Reprends la racine.",
           "erreurs": {"E1": "À l'exercice 4, tu as oublié la racine.", "E2": "Bien évitée."},
           "autres": {"6": "Exercice 6 : tu as écrit 40 m, c'est impossible."}, "consignes": ""}
    row.update(kw)
    return row


def test_a_sheet_keeps_only_the_numbers_of_its_own_copy():
    texts, why = fiche.check_copy(_row(), FACTS, LAYOUT)
    assert why == "" and texts["erreurs"]["E2"] == ""          # évitée : l'étiquette suffit
    assert texts["autres"]["6"] == "Tu as écrit 40 m, c'est impossible."   # numéro déjà imprimé
    bad = _row(erreurs={"E1": "À l'exercice 7, tu as oublié la racine."})
    assert "hors de la fiche" in fiche.check_copy(bad, FACTS, LAYOUT)[1]
    assert "inexistant" in fiche.check_copy(_row(conclusion="Revois l'exercice 9."), FACTS, LAYOUT)[1]
    assert "sans phrase" in fiche.check_copy(_row(erreurs={}), FACTS, LAYOUT)[1]


def test_a_sheet_refuses_hedging_lost_points_praise_and_names():
    hedge = _row(erreurs={"E1": "À l'exercice 4, tu as peut-être oublié la racine."})
    assert "hésitation" in fiche.check_copy(hedge, FACTS, LAYOUT)[1]
    points = _row(conclusion="Tu perds deux points ici.")
    assert "points" in fiche.check_copy(points, FACTS, LAYOUT)[1]
    praise = _row(introduction="Bravo pour ce devoir.")
    assert "félicitations" in fiche.check_copy(praise, FACTS, LAYOUT)[1]
    named = _row(introduction="Awa, tu réussis l'exercice 2.")
    assert "nom" in fiche.check_copy(named, FACTS, LAYOUT, names=["Awa"])[1]
    assert "LaTeX" in fiche.check_copy(_row(conclusion="Calcule $x^2$."), FACTS, LAYOUT)[1]


def test_the_sheet_is_laid_out_on_one_page(tmp_path):
    lot = [{"id": "E1", "code": "a", "titre": "Oublier la racine", "regle": "Prends la racine à la fin."},
           {"id": "E2", "code": "b", "titre": "Mal repérer l'hypoténuse", "regle": "Repère l'angle droit."}]
    texts, _ = fiche.check_copy(_row(), FACTS, LAYOUT)
    sheet = fiche.build(FACTS, {**LAYOUT, "note": 12.6}, texts, lot, "Pythagore")
    assert [e["statut"] for e in sheet["erreurs"]] == ["faite", "evitee"]
    assert fiche.fits(sheet)
    paras = fiche.paragraphs_of(sheet)
    assert paras[1] == "1. Oublier la racine : À retravailler (ex. 4). À l'exercice 4, tu as oublié la racine."
    assert paras[2] == "2. Mal repérer l'hypoténuse : Évitée (ex. 2)."
    pdf = tmp_path / "f.pdf"
    handwritten.render_pages(pdf, [{"paragraphs": paras, "fiche": sheet, "manuscrit": False}])
    text = PdfReader(str(pdf)).pages[0].extract_text()
    assert "12,5 / 20" in text and "Autres exercices à revoir" in text and "Pour le prochain devoir" in text


def test_the_lot_list_is_checked():
    ranking = [("math.geo.pythagore_carres", 35)]
    ok, _ = fiche.check_lot({"erreurs": [{"id": "e1", "titre": "Oublier les carrés.", "regle": "Écris les carrés."}]},
                            ranking)
    assert ok == [{"id": "E1", "code": "math.geo.pythagore_carres", "titre": "Oublier les carrés",
                   "regle": "Écris les carrés.", "classe": 35}]
    assert fiche.check_lot({"erreurs": []}, ranking)[0] is None


def test_the_teacher_report_is_a_plain_statement_without_advice():
    llm = {"familles_exercices": [{"id": "F1"}], "erreurs": [{"id": "E1"}],
           "exercices_moins_reussis": [{"id": "F1"}], "consignes": {}}
    good = {"titres_familles": {"F1": "La toiture"}, "introduction": "Classe fragile.",
            "erreurs": {"E1": "Les élèves ajoutent les longueurs au lieu de leurs carrés : $3^2 + 4^2$."},
            "exercices": {"F1": "Personne n'a trouvé la longueur."}}
    assert bilan_prof.check(good, llm)[1] == ""
    assert "position" in bilan_prof.check({**good, "introduction": "Le dernier exercice a bloqué."}, llm)[1]
    assert "identifiant" in bilan_prof.check({**good, "introduction": "F1 a bloqué."}, llm)[1]
    assert "titre" in bilan_prof.check({**good, "titres_familles": {}}, llm)[1]
    assert "conseil" in bilan_prof.check({**good, "introduction": "Il faut revoir les carrés."}, llm)[1]
    assert "conseil" in bilan_prof.check({**good, "introduction": "Au tableau, poser AB²."}, llm)[1]
    assert "tutoiement" in bilan_prof.check({**good, "introduction": "Tu verras que la classe bloque."}, llm)[1]
    assert "LaTeX" in bilan_prof.check({**good, "introduction": "Classe fragile sur $\\foo{x$."}, llm)[1]


def test_the_teacher_report_prints_formulas_and_non_breaking_spaces():
    out = bilan_prof.rich("Combien ? Ils écrivent $1-\\cos\\,\\alpha$ : faux.")
    assert "\u00a0?" in out and "\u00a0:" in out and "\u202f" not in out
    assert "\\cos" not in out and "$" not in out


def test_affiner_shows_the_printed_page_as_an_image(db):
    from app.routers import scans as scans_router
    a, _batch = _ready(db, n=1)
    copy = db.query(Copy).first()
    appreciation_job.request(db, a)
    vague.apprecier(db, ask=redacteur, **QUIET)
    db.refresh(copy)
    view = scans_router.refine_copy(copy.id, db)
    assert view["appreciation"] and len(view["appreciation_key"]) == 12
    png = scans_router.appreciation_preview(copy.id, 400, db).body
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    import io
    assert Image.open(io.BytesIO(png)).size[0] == 400
