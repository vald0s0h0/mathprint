"""Assistant Sujets : figures d'énoncé encouragées, tracés comptés en CV, TikZ sur le NAS."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.services import tikz_warm, tikzfig
from app.services.sujets import catalog, planner, writer


def test_traces_count_as_computer_vision():
    assert "geo_construction" in catalog.MODE_TYPES["cv"]
    assert catalog.response_modes("geo_construction") == {"cv"}
    assert catalog.fits_modes("geo_construction", {}, {}, ["cv"])
    assert not catalog.fits_modes("geo_construction", {}, {}, ["ocr1", "ocrn"])


def test_labels_decide_traces_and_recommended_figures():
    assert catalog.traceable("Construire le symétrique d'une figure")
    assert not catalog.traceable("Calculer une longueur avec le théorème de Pythagore")
    assert catalog.figure_friendly("Calculer une longueur avec le théorème de Pythagore")
    assert catalog.figure_friendly("Lire les coordonnées d'un point dans un repère")
    assert not catalog.figure_friendly("Développer une expression littérale")
    # un verbe de construction ne suffit pas : il faut un objet géométrique
    assert not catalog.traceable("Transformer les fractions rationnelles par division euclidienne")
    assert not catalog.traceable("Construire un tableau de proportionnalité")
    assert catalog.traceable("Compléter une figure par symétrie axiale")
    # la déclaration de la leçon l'emporte sur l'intitulé
    assert not catalog.traceable("Construire le symétrique d'une figure", "aucun")
    assert catalog.traceable("Résoudre un problème", "partiel")
    # mots entiers : « aire » n'est pas dans « nécessaire », ni « plan » dans « planifier »
    for label in ("Utiliser le vocabulaire nécessaire", "Planifier un calcul", "Consolider les acquis",
                  "Écarter une valeur aberrante", "Intersection de deux ensembles"):
        assert not catalog.figure_friendly(label), label
    assert catalog.figure_friendly("Calculer l'aire d'un disque")
    assert catalog.figure_friendly("Se repérer dans le plan")


def test_lesson_declaration_decides_traces(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    forge = writer.modules().forge
    lesson = forge.lecon_path("fr", "5e", "G1", "math")
    lesson.parent.mkdir(parents=True)
    lesson.write_text("# G1\n\n## C1 Symétrie\n\nTracés : aucun\n\n## C2 Autre\n\nRien.\n", encoding="utf-8")
    framework = SimpleNamespace(program_id="fr", grade_level="5e", subject_id="math")
    db = SimpleNamespace(get=lambda _model, _id: framework)
    declared = SimpleNamespace(framework_id="f", chapter_code="G1", short_id="C1", code="C1")
    silent = SimpleNamespace(framework_id="f", chapter_code="G1", short_id="C2", code="C2")
    assert catalog.declared_traces(db, declared) == "aucun"
    assert catalog.declared_traces(db, silent) is None


def _comp(cid, label):
    return SimpleNamespace(id=cid, label=label, short_id=cid.upper(), code=cid.upper())


def test_one_cv_card_out_of_two_becomes_a_trace_on_a_traceable_competency():
    comp_map = {"c1": _comp("c1", "Construire l'image d'une figure par une translation"),
                "c2": _comp("c2", "Résoudre une équation")}
    spec = planner._role("renforcement", "Renforcement", 2, "S", ["cv"])
    traces: dict = {}
    drawable = {"c1"}
    first = planner._new_item(1, spec, ["c1"], comp_map, "cv", ["cv"], traces, drawable)
    second = planner._new_item(2, spec, ["c1"], comp_map, "cv", ["cv"], traces, drawable)
    other = planner._new_item(3, spec, ["c2"], comp_map, "cv", ["cv"], traces, drawable)
    hard = planner._new_item(4, {**spec, "level": 3}, ["c1"], comp_map, "cv", ["cv"], traces, drawable)
    assert first["response_type"] == "geo_construction" and first["trace_mode"] == "quadrillage"
    assert first["size"] == "L" and first["height_pt"] == planner.SIZE_PT["L"]
    assert second["response_type"] == "checkbox_grid"
    assert other["response_type"] == "checkbox_grid" and "trace_mode" not in other
    assert hard["response_type"] == "geo_construction" and hard["trace_mode"] == "libre"
    # une carte OCR ne devient jamais un tracé
    ocr = planner._new_item(5, spec, ["c1"], comp_map, "ocr1", ["ocr1"], traces, drawable)
    assert ocr["response_type"] == "table_fill"


def test_a_palier_trace_is_planned_and_written_at_the_same_level():
    forge = writer.modules().forge
    comp_map = {"c1": _comp("c1", "Construire l'image d'une figure par une translation")}
    easy = planner._role("renforcement", "Renforcement", 1, "S", ["cv"])
    autonomous = planner._new_item(1, easy, ["c1"], comp_map, "cv", ["cv"], {}, {"c1"}, palier=2)
    guided = planner._new_item(1, easy, ["c1"], comp_map, "cv", ["cv"], {}, {"c1"}, palier=1)
    assert autonomous["trace_mode"] == "libre" and guided["trace_mode"] == "quadrillage"
    for item, palier in ((autonomous, 2), (guided, 1)):
        item = {**item, "palier": palier, "role_label": "Renforcement", "codes": ["C1"]}
        slot = writer._slot({"slot": "s01", "item": item}, forge)
        assert slot["level"] == catalog.palier_level(palier)
        assert slot["size"] == item["size"] == forge.TRACE_SIZES[slot["level"]]
        assert slot["trace_mode"] == item["trace_mode"]


def test_problem_parts_are_never_offered_as_traces():
    forge = writer.modules().forge
    item = {"n": 1, "role_label": "Situation", "response_type": "composite", "codes": ["C1"],
            "level": 2, "size": "L"}
    slot = writer._slot({"slot": "p01", "item": item}, forge)
    brief = writer._slot_brief({"grid": slot, "item": item, "types": list(catalog.MODE_TYPES["cv"])},
                               {"C1": "Construire un triangle"}, forge, None)
    assert "Formats permis pour les parties" in brief and "geo_construction" not in brief


def test_writer_briefs_traces_and_recommends_figures():
    forge = writer.modules().forge
    trace_item = {"n": 1, "role_label": "Renforcement", "response_type": "geo_construction",
                  "codes": ["C1"], "level": 2, "size": "L", "trace_mode": "quadrillage"}
    slot = writer._slot({"slot": "s01", "item": trace_item}, forge)
    assert slot["trace_mode"] == "quadrillage" and slot["size"] == forge.TRACE_SIZES[2]
    brief = writer._slot_brief({"grid": slot, "item": trace_item},
                               {"C1": "Construire le symétrique d'un triangle"}, forge, None)
    assert "Tracé lu par la CV" in brief and "construction" in brief
    qcm_item = {"n": 2, "role_label": "Test objectif", "response_type": "qcm_single",
                "codes": ["C2"], "level": 1, "size": "S"}
    qslot = writer._slot({"slot": "s02", "item": qcm_item}, forge)
    brief = writer._slot_brief({"grid": qslot, "item": qcm_item},
                               {"C2": "Calculer l'aire d'un triangle"}, forge, None)
    assert "Figure d'énoncé recommandée" in brief
    plain = writer._slot_brief({"grid": qslot, "item": qcm_item},
                               {"C2": "Développer une expression"}, forge, None)
    assert "Figure" not in plain
    assert "n'imprime pas encore" not in writer.OUTPUT_RULES
    assert '"kind": "tikz"' in writer.OUTPUT_RULES


def test_figures_compiled_here_go_to_the_instance_folder(tmp_path, monkeypatch):
    reserve, runtime = tmp_path / "reserve", tmp_path / "data" / "tikz"
    monkeypatch.setattr(tikzfig, "STORE_DIR", reserve)
    monkeypatch.setattr(settings, "tikz_dir", runtime)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    body = r"\begin{tikzpicture}\draw[trait] (0,0)--(1,0);\end{tikzpicture}"
    monkeypatch.setattr(tikzfig, "tectonic_binary", lambda: "tectonic")
    monkeypatch.setattr(tikzfig, "compile_pdf", lambda b, binary: b"%PDF")
    monkeypatch.setattr(tikzfig, "rasterize", lambda pdf: b"PNG")
    monkeypatch.setattr(tikzfig, "_store_inspection", lambda b, pdf: [])
    assert tikzfig.render({"tikz": body}) == b"PNG"
    key = tikzfig.figure_key(tikzfig.lint({"tikz": body}))
    assert (runtime / f"{key}.png").exists() and not reserve.exists()
    # la réserve livrée avec le code reste lue en premier
    reserve.mkdir()
    (reserve / f"{key}.png").write_bytes(b"RESERVE")
    assert tikzfig.render({"tikz": body}) == b"RESERVE"


def test_warm_loads_every_kit():
    assert set(tikz_warm.KITS) == set(tikzfig.EXTENSIONS)


@pytest.mark.skipif(tikzfig.tectonic_binary() is None, reason="Tectonic absent")
def test_warm_compiles_the_whole_charte():
    assert tikzfig.warm() > 1000
