"""Indigo (banque admin) : catalogue, verdicts de relecture, publication et semis.

L'extraction « dans l'app » (CV, segmentation OCR, LLM) a été retirée le 04/12 avec
ses tests ; restent ceux du code encore servi par l'écran Banque et le démarrage.
"""
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.db import Base
from app.models import (Competency, CompetencyFramework, GeneratedExercise,
                        IndigoExercise)
from app.services import exercise_gen, figures, indigo, pdfgen
from app.routers.indigo import summary as indigo_summary


# --------------------------------------------------- relecture finale (Sonnet)

def _grid_raw(correct=(0, 1, 0)):
    return {"kind": "application", "bareme_points": 2,
            "statement": "Pour chaque affirmation, coche la bonne case.",
            "response_type": "checkbox_grid",
            "answer": {"type": "grid", "cols": ["Vrai", "Faux"],
                       "rows": [{"label": "$2$ divise $A$", "correct": correct[0]},
                                {"label": "$A$ est multiple de $7$", "correct": correct[1]},
                                {"label": "$A$ est divisible par $6$", "correct": correct[2]}]},
            "correction": "Un diviseur divise sans reste.",
            "correction_solution": "$A=2\\times3^2\\times5^2$.",
            "source_number": "63", "needs_figure": False}


def test_checkbox_grid_rejects_out_of_range_correct(db):
    from app.services import exercise_gen
    comp = _comp(db)
    raw = _grid_raw(correct=(0, 5, 0))          # 5 hors [0,1]
    assert exercise_gen._validate_exercise(raw, comp, db, set(),
                                           allow_geometry_text=True) is None
    assert "correct" in exercise_gen.diagnose_rejection(raw, comp)


def test_grid_grading_scores_per_row():
    from app.services import grading
    g = {"max_score": 3, "comparator": "grid", "cols": ["Vrai", "Faux"],
         "rows": [{"correct": 0}, {"correct": 1}, {"correct": 0}]}
    assert grading.grade({}, g, "", 0.99, selected_choices=[0, 1, 0])["score"] == 3.0
    assert grading.grade({}, g, "", 0.99, selected_choices=[0, 0, 0])["score"] == 2.0
    # blanc (rien coché) sur une ligne = 0 pour cette ligne, pas de revue
    assert grading.grade({}, g, "", 0.99, selected_choices=[0, -1, 0])["score"] == 2.0
    # lecture ambiguë (None) -> revue
    assert grading.grade({}, g, "", 0.99, selected_choices=None)["reason_code"] == "grid_unreadable"


def _composite_raw():
    return {"kind": "application", "bareme_points": 3,
            "statement": "On considère $A = 2 \\times 3^2$ et $B = 2^2 \\times 3 \\times 7$.",
            "response_type": "composite",
            "answer": {"type": "composite", "parts": [
                {"response_type": "checkbox_grid",
                 "statement": "Coche la bonne case.",
                 "answer": {"type": "grid", "cols": ["Vrai", "Faux"],
                            "rows": [{"label": "$2$ divise $A$", "correct": 0},
                                     {"label": "$A$ est multiple de $7$", "correct": 1}]}},
                {"response_type": "short_text", "statement": "Donne le PGCD de $A$ et $B$.",
                 "answer": {"type": "integer", "value": 6}}]},
            "correction": "Un diviseur divise sans reste.",
            "correction_solution": "$PGCD(A,B)=2\\times3=6$.",
            "source_number": "63", "needs_figure": False}


def test_composite_rejects_forbidden_part_types(db):
    from app.services import exercise_gen
    comp = _comp(db)
    raw = _composite_raw()
    raw["answer"]["parts"][1] = {"response_type": "manual_drawing",
                                 "statement": "Trace la figure.", "answer": {}}
    assert exercise_gen._validate_exercise(raw, comp, db, set(),
                                           allow_geometry_text=True) is None


def test_composite_card_renders_one_zone_per_part():
    """Le composite s'imprime en UNE carte mais produit une zone PAR PARTIE (une
    CopyItem par partie), chacune corrigée par la pipeline existante."""
    import io
    from reportlab.pdfgen import canvas
    from app.services import scoring
    grid_g = {"comparator": "grid", "max_score": 2, "cols": ["Vrai", "Faux"],
              "rows": [{"label": "$2$ divise $A$", "correct": 0}]}
    parts = [
        {"response_type": "checkbox_grid", "statement": "Coche.",
         "grading": scoring.with_bareme(grid_g, "checkbox_grid"),
         "expected": {"type": "grid", "cols": ["Vrai", "Faux"], "rows": grid_g["rows"]}},
        {"response_type": "short_text", "statement": "PGCD ?",
         "grading": scoring.with_bareme({"comparator": "numeric", "max_score": 1}, "short_text"),
         "expected": {"type": "integer", "value": 6}}]
    item = {"kind": "exercise", "response_type": "composite", "item_id": "i0",
            "part_item_ids": ["i0", "i1"], "statement": "Contexte de l'exercice composite.",
            "correction": "Guide.", "grading": {"parts": parts}, "level3": 3,
            "calc": "autorisee", "is_probleme": False, "figure": None}
    c = canvas.Canvas(io.BytesIO())
    zones = pdfgen.render_copy(c, student_name="T", class_name="3e", title="T",
                               assessment_type="DS", items=[item],
                               pages_meta=[{"page_id": "p0", "payload": "MP1|p0|0"}], font_size=9)
    assert [z["item_id"] for z in zones] == ["i0", "i1"]
    assert [z["type"] for z in zones] == ["checkbox_grid", "short_text"]
    assert zones[0]["meta"].get("boxes")               # la grille a ses cases CV


def test_place_figure_marker_respects_explicit_author_order():
    from app.services import statement as s
    t = "On considère le triangle $ABC$.\na. Longueur de $AB$ ? {{blank}}\n{{figure}}"
    out = s.place_figure_marker(t, True)
    assert out == t
    # sans figure disponible : marqueur parasite retiré
    assert "{{figure}}" not in s.place_figure_marker("Texte\n{{figure}}", False)


def test_list_exercises_orders_by_numeric_exercise_number(db):
    comp = _comp(db)
    # insérés dans le désordre, numéros à un et deux chiffres
    for i, (num, page) in enumerate([("10", 2), ("2", 1), ("1", 1), ("21", 3)]):
        db.add(IndigoExercise(id=f"e{i}", extraction_id="x", competency_id=comp.id,
                              grade_level="3e", source_page=page, source_number=num,
                              order_index=i))
    db.commit()
    got = [ex.source_number for ex in indigo.list_exercises(db, competency_id=comp.id)]
    # tri NUMÉRIQUE (pas lexicographique « 10 » avant « 2 »)
    assert got == ["1", "2", "10", "21"]


# ------------------------------------------------------- publication (bake+seed)

@pytest.fixture
def db(tmp_path, monkeypatch):
    # data_dir = le volume : c'est là que publish écrit désormais (cf.
    # services.indigo, deux couches volume/image). _IMAGE_PUB_DIR est détourné
    # pour qu'aucun test n'écrive ni ne lise le contenu versionné du dépôt.
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(indigo, "_IMAGE_PUB_DIR", tmp_path / "image")
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _comp(db):
    fw = CompetencyFramework(grade_level="3e", name="T")
    db.add(fw); db.flush()
    c = Competency(framework_id=fw.id, code="A1.1", short_id="A1.1", label="Diviseurs",
                   domain_code="A", domain_name="Nombres", chapter_code="A1",
                   chapter_name="Nombres entiers", order_index=1)
    db.add(c); db.commit()
    return c


def test_summary_separates_competency_exercises_from_chapter_problems(db):
    c1 = _comp(db)
    c2 = Competency(framework_id=c1.framework_id, code="A1.2", short_id="A1.2",
                    label="Multiples", domain_code="A", domain_name="Nombres",
                    chapter_code="A1", chapter_name="Nombres entiers", order_index=2)
    db.add(c2); db.flush()
    db.add_all([
        IndigoExercise(id="summary-ex", competency_id=c1.id, badge_type="exercice", status="draft"),
        IndigoExercise(id="summary-p1", competency_id=c1.id, badge_type="probleme", status="draft"),
        IndigoExercise(id="summary-p2", competency_id=c2.id, badge_type="enigme", status="validated"),
        GeneratedExercise(id="summary-pub-ex", competency_id=c1.id, difficulty_level=2,
                          statement="Exercice", source="indigo", kind="application"),
        GeneratedExercise(id="summary-pub-p", competency_id=c2.id, difficulty_level=3,
                          statement="Problème", source="indigo", kind="probleme"),
    ])
    db.commit()

    rows = indigo_summary("3e", db)
    by_id = {r["competency_id"]: r for r in rows}
    assert (by_id[c1.id]["draft"], by_id[c1.id]["validated"], by_id[c1.id]["published"]) == (1, 0, 1)
    assert (by_id[c2.id]["draft"], by_id[c2.id]["validated"], by_id[c2.id]["published"]) == (0, 0, 0)
    # Compteurs communs au chapitre, identiques sur les deux lignes pour rowSpan.
    for row in by_id.values():
        assert (row["problem_draft"], row["problem_validated"], row["problem_published"]) == (1, 1, 1)


def test_review_counts_include_goldfish_and_dislikes_but_exclude_likes(db):
    comp = _comp(db)
    signals = [
        {},
        {"review_notes": ["À vérifier"]},
        {"quality": {"goldfish": {"flag": True, "notes": []}}},
        {"review_verdict": "dislike"},
        {"review_notes": ["Signalement"], "review_verdict": "dislike"},
        {"review_notes": ["Signalement"], "review_verdict": "like"},
    ]
    cards = [IndigoExercise(competency_id=comp.id, badge_type="exercice", raw_ocr_json=raw)
             for raw in signals]
    problem = IndigoExercise(competency_id=comp.id, badge_type="probleme",
                             raw_ocr_json={"review_verdict": "dislike"})
    db.add_all([*cards, problem]); db.commit()
    assert indigo_summary("3e", db)[0]["needs_review"] == 5
    assert indigo.exercise_out(db, cards[2])["review_notes"] == ["Goldfish : exercice à vérifier."]
    for card in [*cards, problem]:
        indigo.set_review_verdict(db, card, "like")
    assert indigo_summary("3e", db)[0]["needs_review"] == 0
    indigo.set_review_verdict(db, cards[1], None)
    assert indigo_summary("3e", db)[0]["needs_review"] == 1


def _publish_validated(db) -> int:
    """Publie les exercices validés (voie de l'écran Banque : publish_rows)."""
    return indigo.publish_rows(db, db.query(IndigoExercise).filter_by(status="validated").all())


def test_publish_seed_and_bank_source(db, tmp_path):
    c = _comp(db)
    # crop + figure sur disque (comme le pipeline les produit)
    (tmp_path / "indigo" / "drafts").mkdir(parents=True)
    cv2.imwrite(str(tmp_path / "indigo" / "drafts" / "x.png"), np.full((40, 60, 3), 210, np.uint8))
    cv2.imwrite(str(tmp_path / "indigo" / "drafts" / "x_fig.png"), np.full((30, 30, 3), 180, np.uint8))
    db.add(IndigoExercise(
        id="x", competency_id=c.id, grade_level="3e", source_number="12",
        badge_type="probleme", difficulty=3, title="Le partage",
        statement="Combien de parts ?", response_type="short_text",
        expected_json={"type": "integer", "value": 4}, grading_json={"comparator": "numeric", "max_score": 1},
        correction_guide="Attention aux unités.", correction_solution="4 parts.",
        status="validated", crop_path="indigo/drafts/x.png",
        has_figure=True, figure_path="indigo/drafts/x_fig.png"))
    db.commit()

    assert _publish_validated(db) == 1
    assert indigo._pub_paths()[3].exists()                      # exercises.json
    # la publication atterrit sur le VOLUME (persistant), jamais dans l'image
    assert (indigo._volume_pub_dir() / "figures" / "x.png").exists()
    assert not (indigo._IMAGE_PUB_DIR / "exercises.json").exists()

    ge = db.query(GeneratedExercise).filter_by(source="indigo").one()
    assert ge.kind == "probleme"
    assert ge.figure_json["type"] == "image"                    # figure = crop image
    assert "calculator" not in ge.raw_extract_json["indigo"]

    # publié sur l'échelle à 3 niveaux, sans repli de conversion (fichier v2)
    assert ge.difficulty_level == 3
    # sélectionnable comme source de sujet
    pool = exercise_gen.ensure_bank(db, c, 3, source="indigo")
    assert len(pool) == 1 and pool[0].id == "x"


def test_seed_resolves_competency_by_code_not_id(db, tmp_path):
    """Les ids de compétence sont régénérés par déploiement : le seed doit
    résoudre par CODE, pas par l'id stocké à la publication."""
    c = _comp(db)
    (tmp_path / "indigo" / "drafts").mkdir(parents=True)
    cv2.imwrite(str(tmp_path / "indigo" / "drafts" / "y.png"), np.full((40, 60, 3), 210, np.uint8))
    db.add(IndigoExercise(id="y", competency_id=c.id, grade_level="3e", statement="Q",
                          response_type="short_text", status="validated",
                          crop_path="indigo/drafts/y.png"))
    db.commit()
    _publish_validated(db)
    # nouvelle DB "déploiement" : même compétence, id DIFFÉRENT
    eng2 = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng2)
    from sqlalchemy.orm import sessionmaker as sm
    db2 = sm(bind=eng2)()
    _comp(db2)
    assert indigo.seed_published(db2) == 1
    assert db2.query(GeneratedExercise).filter_by(source="indigo").count() == 1


def test_published_declarative_figure_survives_reseeding(db, tmp_path):
    comp = _comp(db)
    spec = {"points": {"A": [0, 0], "B": [3, 0], "C": [1, 2]},
            "polygons": [["A", "B", "C"]]}
    png = tmp_path / "indigo/drafts/geo.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(figures.render_figure({"type": "geo", "params": spec}))
    row = IndigoExercise(id="geo", competency_id=comp.id, grade_level="3e",
                         statement="Observe.", response_type="short_text", status="validated",
                         has_figure=True, figure_path="indigo/drafts/geo.png",
                         raw_ocr_json={"figure_spec": {"kind": "geo", "spec": spec}})
    db.add(row); db.commit()
    _publish_validated(db)
    assert indigo.load_published()["exercises"][0]["figure_json"] == {"type": "geo", "params": spec}
    assert db.get(GeneratedExercise, "geo").figure_json == {"type": "geo", "params": spec}
    indigo.seed_published(db)
    assert db.get(GeneratedExercise, "geo").figure_json["type"] == "geo"


def test_render_figure_image_type(tmp_path):
    p = tmp_path / "f.png"
    cv2.imwrite(str(p), np.full((20, 20, 3), 128, np.uint8))
    out = figures.render_figure({"type": "image", "params": {"path": str(p)}})
    assert out[:4] == b"\x89PNG"
    assert figures.validate_figure({"type": "image", "params": {"path": str(p)}}) is not None


# ------------------------------------------------ rédaction / mise en page (bug 30/07)

def test_normalize_repairs_times_tab_wrapped_blank_and_spacing():
    """Le rapport de bug Indigo : « \\times » cassé en tabulation par un JSON mal
    échappé, case « {{blank}} » enveloppée de $ et d'accolades, espaces manquants."""
    corrupted = ("Complète :\n"
                 "- $60 = 2 \times${{${{blank}}$}}\n"
                 "-$60 = 3 \times${{${{blank}}$}}\n"
                 "Le nombre$60$ possède {{blank}} diviseurs.")
    from app.services import statement as s
    out = s.normalize(corrupted)
    assert "\\times" in out and "\t" not in out           # tabulation -> \times
    assert "{{${{blank}}$}}" not in out                    # plus d'enveloppe parasite
    assert out.count("{{blank}}") == 3
    # une ligne ne commence jamais par « - » : la puce est convertie en « • »
    assert "• $60 = 2 \\times${{blank}}" in out            # puce, case collée à la formule
    assert not any(ln.startswith("-") for ln in out.split("\n"))
    assert "Le nombre $60$ possède" in out                 # espace avant la formule


def test_repair_latex_control_chars_only_inside_math():
    from app.services import statement as s
    # \frac cassé (form-feed) dans une formule -> restauré
    assert s.repair_latex_control_chars("$\x0crac{1}{2}$") == "$\\frac{1}{2}$"
    # un vrai saut de ligne hors formule n'est jamais touché
    assert s.repair_latex_control_chars("Ligne 1\nLigne 2") == "Ligne 1\nLigne 2"


def test_mathtext_accepts_short_inequality_commands():
    """\\le / \\ge (formes courtes, fréquentes dans les corrigés de division)
    étaient refusées car mathtext ne connaît que \\leq / \\geq."""
    from app.services import mathrender
    assert mathrender.sanitize_latex(r"0 \le r < b") is not None
    assert mathrender.sanitize_latex(r"x \ge 5") is not None
    assert mathrender.sanitize_latex(r"a \leq b") is not None   # forme longue inchangée


def test_mathtext_accepts_the_function_arrow_of_the_syllabus():
    """« $f : x \\mapsto 3x^2 - 5$ » est LE vocabulaire du chapitre sur les
    fonctions. Absente de la liste blanche, la flèche faisait refuser des
    énoncés parfaitement corrects — une variante perdue par exercice sur les
    pages 67-68 du manuel."""
    from app.services import mathrender
    assert mathrender.sanitize_latex(r"f : x \mapsto 3x^2 - 5") is not None
    assert mathrender.sanitize_latex(r"x \to 3x") is not None
    # la liste blanche n'est qu'un premier filtre : le rendu d'essai tranche
    assert mathrender.sanitize_latex(r"x \inventedcommand y") is None


def test_normalize_keeps_blank_between_two_formulas():
    """Bug multi_blank : une case propre ENTRE deux formules ($34$ … {{blank}}
    … $85$) était emballée à tort (le $ fermant de l'une + le $ ouvrant de
    l'autre lus comme un span). La réparation est désormais consciente des spans."""
    from app.services import statement as s
    raw = "a. Le nombre $34$ ? {{blank}}\nb. Le nombre $85$ ? {{blank}}"
    assert s.normalize(raw) == raw
    # la case DANS une vraie formule reste extraite ; le double-wrap réel réparé
    assert s.normalize("Le nombre $85blank$.") == "Le nombre $85${{blank}}."
    assert "{{blank}}" in s.normalize(r"$60 = 2 \times${{${{blank}}$}}")
    assert "${{blank}}$" not in s.normalize(r"$60 = 2 \times${{${{blank}}$}}")


def test_normalize_breaks_numbered_subquestions():
    """« 1. … 2. … » : chaque sous-question numérotée sur sa propre ligne."""
    from app.services import statement as s
    out = s.normalize("Calcule. 1. $2+3$ 2. $4+5$")
    assert out == "Calcule.\n1. $2+3$\n2. $4+5$"
    # étiquette numérotée reconnue comme sous-question (pastille)
    assert s.subquestion_label("1. $2+3$") == ("1", "$2+3$")


def test_normalize_never_starts_line_with_dash():
    from app.services import statement as s
    out = s.normalize("Étapes :\n- Jour 1\n- Jour 2")
    assert not any(ln.startswith("-") for ln in out.split("\n"))
    assert out.count("•") == 2


def test_figure_marker_split_and_strip():
    """Marqueur de placement d'image {{figure}} : découpage avant/après, retrait
    propre, et survie à la normalisation (le rendu s'en sert pour poser l'image
    au bon endroit)."""
    from app.services import statement as s
    assert s.has_figure_marker("Voici.\n{{figure}}\na. Q ?") is True
    assert s.has_figure_marker("Pas d'image ici.") is False
    before, after = s.split_figure_marker("Voici.\n{{figure}}\na. Q ? {{blank}}")
    assert before == "Voici." and after == "a. Q ? {{blank}}"
    assert s.split_figure_marker("aucun marqueur") == ("aucun marqueur", None)
    assert "{{figure}}" not in s.strip_figure_marker("x\n{{figure}}\ny")
    # normalize conserve le marqueur (sur sa ligne) — le rendu en a besoin
    assert "{{figure}}" in s.normalize("Voici le losange.\n{{figure}}\na. Nature ? {{blank}}")
