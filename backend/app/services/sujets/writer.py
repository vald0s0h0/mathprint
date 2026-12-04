"""Écriture des cartes manquantes d'un sujet, par l'IA, contrôlées par la forge existante.

Décisions 64 à 69, 81, 84, 85 de docs/idees/forge-sujets-decisions.md :
  • un run forge par passe d'écriture ; le modèle voit tout le sujet (cartes de la
    banque résumées en une ligne) et écrit toutes les familles d'un seul appel ;
  • le script complète ce qu'il sait déduire (family_id, temps, clés de fuite…) ;
  • une réparation ne renvoie que la famille fautive et ses erreurs ;
  • puis les contrôles de la forge : check, rendu, goldfish, relecture, brouillons ;
  • une famille qui échoue encore est remplacée par la banque ou retirée.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.orm import Session

from ...models import Competency, Sujet
from . import catalog, ia

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[4]
MAX_REPAIRS = 3
SYSTEM = ("Tu écris des exercices originaux pour un sujet d'évaluation imprimé, corrigé "
          "automatiquement. Tu suis exactement le contrat décrit. Tu réponds uniquement par "
          "un objet JSON valide, sans texte autour.")


class WriterError(RuntimeError):
    pass


def forge_dir() -> Path:
    return Path(os.environ.get("MATHPRINT_FORGE_DIR") or REPO / "agents" / "forge")


def modules() -> SimpleNamespace:
    """Les modules de la forge (agents/forge), importés à la demande."""
    path = str(forge_dir())
    if not Path(path).is_dir():
        raise WriterError("Forge introuvable : réglez MATHPRINT_FORGE_DIR.")
    if path not in sys.path:
        sys.path.insert(0, path)
    import familles  # noqa: E402
    import forge  # noqa: E402
    import goldfish  # noqa: E402
    import lecon  # noqa: E402
    import relecture  # noqa: E402
    return SimpleNamespace(forge=forge, familles=familles, goldfish=goldfish,
                           relecture=relecture, lecon=lecon)


# ------------------------------------------------------------------ préparation
def _engine_pitfalls() -> str:
    """Section « Pièges connus du moteur » de la consigne : relue tant que chaque
    piège n'est pas corrigé dans le code (décision 69)."""
    text = (forge_dir() / "CONSIGNE-EXERCICES.md").read_text(encoding="utf-8")
    start = text.find("## Pièges connus du moteur")
    return text[start:].strip() if start >= 0 else ""


def slot_name(item: dict, index: int) -> str:
    return f"{'p' if item['response_type'] == 'composite' else 's'}{index:02d}"


def _slot(entry: dict, forge) -> dict:
    item = entry["item"]
    level = int(item.get("level") or 2)
    palier = item.get("palier")
    if palier is not None:
        level = catalog.palier_level(palier)   # guides permis sur un moyen, interdits sur un difficile
    base = {"slot": entry["slot"], "level": level, "difficulty": forge.LEVEL_NAMES[level],
            "size": item.get("size") or "M", "figure": False}
    if item["response_type"] == "composite":
        return {**base, "kind": "problem", "competencies": item["codes"] or [],
                "response_type": "composite", "parts": 1 if palier == 2 else 3}
    slot = {**base, "kind": "exercise", "competency": (item["codes"] or [""])[0],
            "response_type": item["response_type"]}
    if item["response_type"] in catalog.DRAW_TYPES:
        # figure à compléter ou tracé libre : mode et taille du plan (planner._new_item,
        # au même niveau), sur lesquels la page a été calculée ; la forge vérifie le mode
        slot.update(trace_mode=item.get("trace_mode"),
                    size=item.get("size") or forge.TRACE_SIZES.get(level, slot["size"]))
    return slot


def prepare_run(db: Session, sujet: Sujet, entries: list[dict], label: str) -> Path:
    m = modules()
    forge = m.forge
    comps = db.query(Competency).filter(Competency.id.in_(sujet.competency_ids_json or [])).all()
    if not comps:
        raise WriterError("Compétences du sujet introuvables")
    framework_comps = db.query(Competency).filter_by(framework_id=comps[0].framework_id).all()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run = forge.data_dir() / "runs" / f"sujet-{sujet.id[:8]}-{label}-{stamp}"
    run.mkdir(parents=True, exist_ok=True)
    (run / "familles").mkdir(exist_ok=True)
    programme, cycle, subject = sujet.program_id or "fr", sujet.grade_level, sujet.subject_id or "math"
    extracts, whole, faits, read = [], [], [], []
    referential = None
    chapters = sorted({c.chapter_code for c in comps})
    for chapter in chapters:
        chapter_comps = sorted([c for c in framework_comps if c.chapter_code == chapter],
                               key=lambda c: (c.order_index or 0, c.code))
        ctx = forge.build_context(run, programme=programme, cycle=cycle, subject=subject,
                                  chapter_comps=chapter_comps, competency=None, problems=True,
                                  all_comps=framework_comps)
        referential = referential or Path(ctx["referential"])
        lesson = Path(ctx["lecon"])
        if lesson.exists():
            extracts.append(lesson.read_text(encoding="utf-8"))
        fiche = Path(ctx["fiche"])
        if fiche.exists():
            whole.append(fiche.read_text(encoding="utf-8"))
        faits += [f for f in (ctx.get("faits") or []) if f not in faits]
        read.append(ctx)
    grid = [_slot(e, forge) for e in entries]
    context_path = forge.compose_context(
        run / "contexte.md", subject=subject, programme=programme, grids=[grid],
        lesson_text="\n\n".join(extracts) or "(Pas de leçon écrite pour ce chapitre : appuie-toi sur le référentiel.)",
        referential=referential, whole_lesson="\n\n".join(whole), figures=True)
    lesson_file = run / "lecon.md"
    lesson_file.write_text("\n\n".join(extracts) or "", encoding="utf-8")
    # anti-copie (forge.copy_corpus) : les sources des chapitres, réunies
    source_file = run / "sources.md"
    source_file.write_text("\n\n".join(Path(c["source"]).read_text(encoding="utf-8")
                                        for c in read if c.get("source") and Path(c["source"]).exists()),
                           encoding="utf-8")
    by_code = {}
    for c in comps:
        by_code[forge.comp_code(c)] = c
    forge.dump_json(run / "grid.json", grid)
    forge.dump_json(run / "payload.json", {
        "run_id": run.name, "programme": programme, "cycle": cycle, "subject": subject,
        "serie": None, "volume": "sujet", "suite": False, "model": "assistant-sujets",
        "version": forge.VERSION, "prompt_version": "sujet-1", "mode": "sujet", "pilot": False,
        "complement": False, "traces": 0,
        "relecture": bool(extracts) and bool(faits), "trace_profile": None,
        "chapter": {"code": comps[0].chapter_code, "name": comps[0].chapter_name},
        "competency": None,
        "competencies": [{"code": code, "label": c.label, "id": c.id} for code, c in by_code.items()],
        "context": {"read_order": [str(context_path)], "fiche": read[0]["fiche"] if read else "",
                    "lecon": str(lesson_file), "fiche_ready": bool(extracts), "source": str(source_file),
                    "referential": str(referential) if referential else "",
                    "faits": faits if extracts else None},
        "sujet_id": sujet.id, "created_at": datetime.now().isoformat(timespec="seconds")})
    return run


# ------------------------------------------------------------------ consigne
def _bank_line(item: dict, db: Session) -> str:
    from ...models import GeneratedExercise
    row = db.get(GeneratedExercise, item.get("exercise_id")) if item.get("exercise_id") else None
    text = re.sub(r"\s+", " ", (row.statement if row else "") or "")[:140]
    return f"{item['n']}. [banque, {item['response_type']}, {', '.join(item.get('codes') or [])}] {text}"


def subject_overview(db: Session, sujet: Sujet, entries: list[dict]) -> str:
    """Le sujet entier, tel que le modèle doit le voir : cartes de la banque résumées en
    une ligne, cartes à écrire désignées par leur emplacement (décisions 17, 67)."""
    s = sujet.settings_json or {}
    slots = {(e["version"], e["item"]["n"]): e["slot"] for e in entries}
    lines = [f"Type : {catalog.KIND_LABELS.get(sujet.kind, sujet.kind)} · niveau {sujet.grade_level} · "
             f"programme {sujet.program_id} · {s.get('pages', 1)} page(s).",
             "Modes de réponse permis : " + ", ".join(catalog.MODE_LABELS[m] for m in
                                                       catalog.allowed_modes(sujet.kind, s.get("modes") or [])) + "."]
    for vi, version in enumerate(sujet.plan_json or []):
        lines.append(f"\n## Version « {version['label']} » (élèves de niveau {version['levels'][0]} à {version['levels'][1]} sur 10)")
        for item in version.get("items", []):
            slot = slots.get((vi, item["n"]))
            if slot:
                lines.append(f"{item['n']}. [À ÉCRIRE : {slot}] {item['role_label']} · {item['response_type']}")
            elif item.get("source") == "bank":
                lines.append(_bank_line(item, db))
            else:
                lines.append(f"{item['n']}. [déjà écrit] {item['role_label']} · {item['response_type']}")
    return "\n".join(lines)


def _slot_brief(entry: dict, comp_labels: dict, forge, db: Session) -> str:
    slot = entry["grid"]
    item = entry["item"]
    lo, hi = forge.time_bounds(slot, slot["response_type"])
    codes = slot.get("competencies") or [slot.get("competency")]
    labels = "; ".join(f"{c} — {comp_labels.get(c, '')}" for c in codes if c)
    out = [f"- **{slot['slot']}** · {item['role_label']} · {slot['kind']} · {slot['difficulty']} · "
           f"format `{slot['response_type']}` · taille {slot['size']} · {lo}–{hi} s · compétence(s) : {labels}"]
    if slot["response_type"] in catalog.DRAW_TYPES:
        out.append(f"  Tracé lu par la CV : {forge.trace_brief(slot)}. Figure de départ dans `construction` "
                   "(contrat « Géométrie à tracer »), pas dans `figure`.")
    elif any(catalog.figure_friendly(comp_labels.get(c, "")) for c in codes if c):
        out.append("  Figure d'énoncé recommandée : cette compétence se lit mieux sur un dessin "
                   "(figure codée, repère, graphique, schéma de la situation). Ne t'en passe que si "
                   "elle n'apporte rien à cette question.")
    if slot["kind"] == "problem":
        # un tracé est toujours une carte seule (contrôle de la forge) : jamais une partie
        allowed = [t for t in entry.get("types") or [] if t not in catalog.DRAW_TYPES]
        out.append(f"  Composite de {slot['parts']} partie(s) au plus, avec un titre ; chaque partie porte "
                   "sa `competency` (toutes les compétences listées doivent être couvertes).")
        if allowed:
            written = [t for t in allowed if t in ("short_text", "multi_blank", "table_fill", "multiline_text")]
            out.append("  Formats permis pour les parties : " + ", ".join(f"`{t}`" for t in allowed) + "."
                       + (" Une situation ne se résume pas à des cases à cocher : au moins une partie se rédige ou "
                          "se remplit (" + ", ".join(f"`{t}`" for t in written) + ")." if written else ""))
        out.append("  Aucune partie ne révèle la réponse d'une autre : un résultat qu'une partie demande n'est "
                   "jamais écrit ni sous-entendu dans une partie suivante. « On admet que… » ne sert qu'à "
                   "donner un résultat qui n'est demandé nulle part.")
    palier = item.get("palier")
    if palier is not None:
        out.append("  " + [
            "Palier ACCOMPAGNÉ du problème commun : la situation découpée en étapes, réponses à cocher ou "
            "courtes, un coup de pouce (guide) par étape qui ne donne jamais la réponse.",
            "Palier GUIDÉ du même problème : la même situation et les mêmes étapes, sans coup de pouce "
            "(`guide_omission_reason`: \"palier guidé : étapes sans coup de pouce\").",
            "Palier AUTONOME du même problème : la même situation, une seule partie `multiline_text` "
            "qui pose la question finale ; l'élève rédige toute la démarche (`llm_brief` détaillé).",
        ][palier])
    if item.get("source") == "adapt" and item.get("exercise_id"):
        from ...models import GeneratedExercise
        row = db.get(GeneratedExercise, item["exercise_id"])
        if row is not None:
            out.append("  Adapte cette carte de la banque (nouvelle version, autres valeurs) : "
                       + re.sub(r"\s+", " ", row.statement or "")[:400])
    if item.get("ask"):
        out.append(f"  Demande du professeur pour cette carte : {item['ask']}")
    return "\n".join(out)


OUTPUT_RULES = """
# Ce que tu rends

Un seul objet JSON :
{"familles": [ {"slot": "s01", "jeux": [...], "carte": {...}}, ... ],
 "consigne_non_suivie": ["demande du professeur que tu n'as pas pu suivre, et pourquoi"]}

- Une famille par emplacement « À ÉCRIRE », au contrat des formats ci-dessus (jeux, `<<…>>`, dispositions).
- Figures d'énoncé : utilise-les dès qu'elles servent la leçon, le chapitre ou l'exercice.
  Une figure géométrique codée, un repère, un graphique, un diagramme, un schéma de la situation
  (plan, carte, objet) se lit plus vite qu'une phrase et évite de donner la réponse dans le texte.
  Une figure s'écrit en TikZ dans la charte (« Figures : charte commune ») :
  `"figure": {"kind": "tikz", "spec": {"tikz": "\\begin{tikzpicture}…\\end{tikzpicture}"}}` ;
  dans un composite, une partie peut porter sa propre figure. Prévois sa taille dès le dessin
  (93 × 90 mm au plus) ; les valeurs qui changent d'un jeu à l'autre s'écrivent `<<…>>` dans le
  dessin aussi. Pas de figure décorative : `"figure": null` quand le dessin n'aide pas.
- Figures à compléter et tracés libres : seulement aux emplacements `geo_construction` ; ils sont
  lus par la CV (correction gratuite) et comptent comme des réponses à cocher.
- Toutes les cartes forment UN sujet : progression du facile au difficile, aucune question qui en
  trahit une autre, aucun doublon avec les cartes de la banque listées, pas deux fois le même guide.
- Les champs que le script déduit peuvent être omis : `family_id`, `leak_keys`, `gives`.
"""


def build_prompt(db: Session, sujet: Sujet, run: Path, entries: list[dict]) -> str:
    m = modules()
    modes = catalog.allowed_modes(sujet.kind, (sujet.settings_json or {}).get("modes") or [])
    types = [t for mode in modes for t in catalog.MODE_TYPES[mode]]
    entries = [dict(e, types=types) for e in entries]
    context = (run / "contexte.md").read_text(encoding="utf-8")
    comp_labels = {c["code"]: c["label"] for c in m.forge.load_json(run / "payload.json")["competencies"]}
    briefs = "\n".join(_slot_brief(e, comp_labels, m.forge, db) for e in entries)
    consigne = (sujet.prompt or "").strip()[:1000]
    return (f"{context}\n\n<!-- ===== Pièges ===== -->\n\n{_engine_pitfalls()}\n\n"
            f"# Le sujet\n\n{subject_overview(db, sujet, entries)}\n\n"
            f"# Familles à écrire\n\n{briefs}\n\n"
            + (f"# Demande du professeur (les réglages ci-dessus l'emportent)\n<<<\n{consigne}\n>>>\n\n" if consigne else "")
            + OUTPUT_RULES)


def repair_prompt(base_prompt: str, failing: dict[str, dict], errors: dict[str, list[str]]) -> str:
    """Même préfixe (mis en cache) ; seulement les familles fautives et leurs erreurs."""
    body = "\n\n".join(f"## {slot}\nErreurs :\n" + "\n".join(f"- {e}" for e in errors[slot][:12])
                       + f"\nFamille rendue :\n```json\n{json.dumps(fam, ensure_ascii=False)}\n```"
                       for slot, fam in failing.items())
    return (base_prompt + "\n\n# Réparation\nCes familles ont été refusées par les contrôles. Réécris-les "
            "entières en corrigeant chaque erreur ; rends le même objet JSON, avec seulement ces "
            "familles.\n\nRappels qui règlent la plupart des refus :\n"
            "- une réponse, un distracteur ou une valeur attendue ne s'écrit jamais en dur : `<<calcul>>` "
            "(« answer.value '0,92' ne vaut pas 24/26 » veut dire : écris `<<b/c>>`, puis arrondis avec "
            "`|dec2` si l'énoncé le demande) ;\n"
            "- chaque jeu de valeurs doit donner une autre réponse, sur chaque partie ; une partie dont la "
            "réponse ne dépend pas des valeurs (une définition, une propriété) doit mélanger ses propositions "
            "par `dispositions`, et la famille garder au moins une partie calculée ;\n"
            "- une jumelle refusée (`p01.j2d1 : …`) fait tomber toute la famille : corrige la famille, en "
            "vérifiant le calcul avec chaque jeu.\n\n"
            f"{body}\n")


# ------------------------------------------------------------------ familles
def normalize(family: dict, grid_slot: dict, sujet: Sujet, forge, comp_labels: dict) -> dict:
    """Complète ce que le script sait déduire (décision 65)."""
    family = dict(family)
    carte = dict(family.get("carte") or {})
    if "faits" in family and "faits" not in carte:
        carte["faits"] = family.pop("faits")
    family["slot"] = grid_slot["slot"]
    carte["slot"] = grid_slot["slot"]
    carte.setdefault("response_type", grid_slot["response_type"])
    carte.setdefault("family_id", f"sujet-{sujet.id[:6]}-{grid_slot['slot']}")
    carte.setdefault("leak_keys", [])
    carte.setdefault("gives", [])
    carte.setdefault("figure", None)
    if not carte.get("micro_skill"):
        codes = grid_slot.get("competencies") or [grid_slot.get("competency")]
        carte["micro_skill"] = "; ".join(comp_labels.get(c, c) for c in codes if c)[:160] or "savoir-faire"
    lo, hi = forge.time_bounds(grid_slot, carte.get("response_type"))
    seconds = carte.get("estimated_seconds")
    if not isinstance(seconds, int):
        try:
            seconds = int(float(seconds))
        except (TypeError, ValueError):
            seconds = (lo + hi) // 2
    carte["estimated_seconds"] = max(lo, min(hi, seconds))
    family["carte"] = carte
    return family


def _write_families(run: Path, families: dict[str, dict]) -> None:
    for slot, fam in families.items():
        (run / "familles" / f"{slot}.json").write_text(json.dumps(fam, ensure_ascii=False, indent=1),
                                                         encoding="utf-8")


def _errors_by_slot(report, forge) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, info in (report.slots or {}).items():
        for err in info.get("errors") or []:
            out.setdefault(key.split(".", 1)[0], []).append(f"{key} : {err}" if "." in key else err)
    return out


def _drop_slots(run: Path, slots: set[str], forge) -> None:
    """Retire des emplacements du run : la forge n'écrit les brouillons que d'un run complet."""
    grid = [s for s in forge.load_json(run / "grid.json") if s["slot"] not in slots]
    forge.dump_json(run / "grid.json", grid)
    for folder in ("familles", "slots", "jumelles", "cards"):
        d = run / folder
        if d.is_dir():
            for f in d.iterdir():
                if f.name.split(".", 1)[0] in slots:
                    f.unlink(missing_ok=True)


def _grid_slots(run: Path, forge) -> set[str]:
    return {s["slot"] for s in forge.load_json(run / "grid.json")}


def _parse_families(answer, wanted: set[str]) -> tuple[dict[str, dict], list[str]]:
    if isinstance(answer, list):
        answer = {"familles": answer}
    if not isinstance(answer, dict):
        raise WriterError("Réponse de l'IA illisible")
    fams = {}
    for fam in answer.get("familles") or []:
        if isinstance(fam, dict) and fam.get("slot") in wanted:
            fams[fam["slot"]] = fam
    notes = [str(x) for x in answer.get("consigne_non_suivie") or [] if str(x).strip()]
    return fams, notes


# ------------------------------------------------------------------ une passe d'écriture
def write_pass(db: Session, sujet: Sujet, entries: list[dict], *, label: str, report_cb=None) -> dict:
    """Écrit les emplacements `entries` ([{version, item, slot}]) et rend
    {slot: draft_id} pour ceux qui ont passé tous les contrôles, plus les échecs."""
    m = modules()
    forge = m.forge
    progress = dict(sujet.progress_json or {})
    say = report_cb or (lambda step, msg: None)
    run_name = (progress.get("runs") or {}).get(label)
    run = forge.data_dir() / "runs" / run_name if run_name else None
    if run is None or not run.exists():
        run = prepare_run(db, sujet, entries, label)
        progress.setdefault("runs", {})[label] = run.name
        sujet.progress_json = progress
        db.commit()
    payload = forge.load_json(run / "payload.json")
    if "source" not in payload["context"]:          # run préparé par une version antérieure
        (run / "sources.md").touch()
        payload["context"]["source"] = str(run / "sources.md")
        forge.dump_json(run / "payload.json", payload)
    grid = {s["slot"]: s for s in forge.load_json(run / "grid.json")}
    for e in entries:
        e["grid"] = grid.get(e["slot"]) or _slot(e, forge)
    entries = [e for e in entries if e["slot"] in grid]
    comp_labels = {c["code"]: c["label"] for c in forge.load_json(run / "payload.json")["competencies"]}
    usage = list(sujet.usage_json or [])
    notes: list[str] = list(progress.get("consigne_non_suivie") or [])
    failed: dict[str, str] = {}
    prompt = build_prompt(db, sujet, run, entries)

    def ask(text: str) -> dict[str, dict]:
        answer, engine = ia.ask(SYSTEM, text, usage=usage)
        sujet.usage_json = list(usage)
        current = dict(sujet.progress_json or {})
        current["engine"] = engine
        sujet.progress_json = current
        progress["engine"] = engine
        db.commit()
        fams, more = _parse_families(answer, set(grid))
        notes.extend(n for n in more if n not in notes)
        return fams

    families: dict[str, dict] = {}
    for f in (run / "familles").glob("*.json"):
        families[f.stem] = json.loads(f.read_text(encoding="utf-8"))
    missing = [e["slot"] for e in entries if e["slot"] not in families]
    if missing:
        say("redaction", f"Rédaction de {len(missing)} carte(s)")
        got = ask(prompt)
        families.update({k: normalize(v, grid[k], sujet, forge, comp_labels) for k, v in got.items()})
        _write_families(run, families)
    still = {e["slot"] for e in entries} - set(families)
    if still:
        got = ask(prompt + "\n\nTu as oublié ces emplacements : " + ", ".join(sorted(still)))
        families.update({k: normalize(v, grid[k], sujet, forge, comp_labels) for k, v in got.items()})
        _write_families(run, families)
    for slot in {e["slot"] for e in entries} - set(families):
        failed[slot] = "non écrite par l'IA"

    # contrôles du contrat, avec réparation ciblée
    say("verification", "Vérification des maths et du contrat")
    for attempt in range(MAX_REPAIRS + 1):
        _drop_slots(run, set(failed), forge)
        report, _contracts = forge.check(db, run)
        errors = {k: v for k, v in _errors_by_slot(report, forge).items() if k not in failed}
        if not errors:
            break
        if attempt == MAX_REPAIRS:
            for slot, errs in errors.items():
                failed[slot] = "contrôles : " + " ; ".join(errs[:3])
            _drop_slots(run, set(failed), forge)
            break
        fixed = ask(repair_prompt(prompt, {s: families[s] for s in errors if s in families}, errors))
        for k, v in fixed.items():
            if k in errors:
                families[k] = normalize(v, grid[k], sujet, forge, comp_labels)
        _write_families(run, {k: families[k] for k in errors if k in families})

    if not _grid_slots(run, forge):
        progress["consigne_non_suivie"] = notes
        sujet.progress_json = progress
        db.commit()
        return {"written": {}, "failed": failed, "run": run.name, "heights": {}}

    # rendu : mise en page refusée → une réécriture, puis abandon
    say("rendu", "Mise en page des cartes")
    for attempt in range(2):
        summary = forge.render(db, run)
        blocked = (set(summary.get("writing") or []) | set(summary.get("leading") or [])
                   | set(summary.get("geometry") or []) | set(summary.get("too_tall") or [])
                   | {g for g, mm in (summary.get("family_heights") or {}).items() if mm.get("too_different")})
        blocked = {b.split(".", 1)[0] for b in blocked} - set(failed)
        if not blocked:
            break
        if attempt == 1:
            for slot in blocked:
                failed[slot] = "mise en page refusée"
            _drop_slots(run, blocked, forge)
            forge.check(db, run)
            summary = forge.render(db, run)
            break
        hints = [h for h in forge.lot_hints(summary, "exercise") if any(b in h for b in blocked)]
        fixed = ask(repair_prompt(prompt, {s: families[s] for s in blocked if s in families},
                                  {s: [h for h in hints if s in h] or ["mise en page refusée"] for s in blocked}))
        for k, v in fixed.items():
            if k in blocked:
                families[k] = normalize(v, grid[k], sujet, forge, comp_labels)
        _write_families(run, {k: families[k] for k in blocked if k in families})
        report, _ = forge.check(db, run)
        bad = set(_errors_by_slot(report, forge)) - set(failed)
        for slot in bad:
            failed[slot] = "contrôles après mise en page"
        _drop_slots(run, set(failed), forge)

    # lecture par un élève sans contexte (goldfish) puis relecture du sujet
    cli = ia.ENGINES.get(progress.get("engine") or "opus")
    cli = cli if cli in ("claude", "codex") else ("claude" if ia.binary_of("opus") else None)
    if cli and _grid_slots(run, forge):
        say("goldfish", "Lecture par un élève sans contexte")
        try:
            state = m.goldfish.run(run, cli=cli)
            flagged = {k.split(".", 1)[0]: v for k, v in (state.get("verdicts") or {}).items()
                       if v.get("severity") == "blocker"}
            flagged = {k: v for k, v in flagged.items() if k not in failed}
            if flagged:
                fixed = ask(repair_prompt(prompt, {s: families[s] for s in flagged if s in families},
                                          {s: ["Un élève sans contexte bloque : " + " | ".join(v.get("notes") or [])]
                                           for s, v in flagged.items()}))
                for k, v in fixed.items():
                    if k in flagged:
                        families[k] = normalize(v, grid[k], sujet, forge, comp_labels)
                _write_families(run, {k: families[k] for k in flagged if k in families})
                report, _ = forge.check(db, run)
                for slot in set(_errors_by_slot(report, forge)) - set(failed):
                    failed[slot] = "contrôles après lecture élève"
                _drop_slots(run, set(failed), forge)
                forge.render(db, run)
                state = m.goldfish.run(run, cli=cli, slots=sorted(set(flagged) - set(failed)))
                for k, v in (state.get("verdicts") or {}).items():
                    g = k.split(".", 1)[0]
                    if g in flagged and v.get("severity") == "blocker" and g not in failed:
                        failed[g] = "bloquée par la lecture élève : " + " | ".join(v.get("notes") or [])
                _drop_slots(run, set(failed), forge)
                forge.check(db, run)
                forge.render(db, run)
        except Exception as exc:          # le lecteur est un contrôle de plus, pas une condition
            logger.warning("Goldfish indisponible pour %s : %s", run.name, exc)
        payload = forge.load_json(run / "payload.json")
        if payload.get("relecture") and _grid_slots(run, forge):
            say("relecture", "Relecture du sujet")
            try:
                for _ in range(2):
                    m.relecture.run(run, cli=cli)
                    pending = [p for p in m.relecture.problems(run) if "BLOQU" in p.upper() or "bloqu" in p]
                    blocked = {p.split(" ", 1)[0].split(".", 1)[0] for p in pending} - set(failed)
                    if not blocked:
                        break
                    state = m.relecture.load_state(run)["verdicts"]
                    fixed = ask(repair_prompt(prompt, {s: families[s] for s in blocked if s in families},
                                              {s: [f"Relecteur : {(state.get(s) or {}).get('critique', '')}"]
                                               + [f"Relecteur : {n}" for n in (state.get(s) or {}).get("notes") or []]
                                               for s in blocked}))
                    for k, v in fixed.items():
                        if k in blocked:
                            families[k] = normalize(v, grid[k], sujet, forge, comp_labels)
                    _write_families(run, {k: families[k] for k in blocked if k in families})
                    forge.check(db, run)
                    forge.render(db, run)
            except Exception as exc:
                logger.warning("Relecture indisponible pour %s : %s", run.name, exc)
                payload["relecture"] = False
                forge.dump_json(run / "payload.json", payload)
            # une relecture qui n'aboutit pas ne bloque pas l'écriture des brouillons
            if m.relecture.problems(run):
                payload["relecture"] = False
                forge.dump_json(run / "payload.json", payload)

    # Contrôle final : une réparation tardive (lecture élève, relecture) peut avoir cassé
    # le contrat. Une famille fautive est retirée, jamais écrite.
    report, _ = forge.check(db, run)
    late = set(_errors_by_slot(report, forge)) - set(failed)
    if late:
        errs = _errors_by_slot(report, forge)
        fixed = ask(repair_prompt(prompt, {s_: families[s_] for s_ in late if s_ in families}, errs))
        for k, v in fixed.items():
            if k in late:
                families[k] = normalize(v, grid[k], sujet, forge, comp_labels)
        _write_families(run, {k: families[k] for k in late if k in families})
        report, _ = forge.check(db, run)
        late = set(_errors_by_slot(report, forge)) - set(failed)
        if not late:
            # la carte réparée doit être rendue de nouveau ; la relecture ne la rejoue pas
            forge.render(db, run)
            payload = forge.load_json(run / "payload.json")
            if payload.get("relecture") and m.relecture.problems(run):
                payload["relecture"] = False
                forge.dump_json(run / "payload.json", payload)
    if late:
        errs = _errors_by_slot(report, forge)
        for slot in late:
            failed[slot] = "contrôles après réparation : " + " ; ".join(errs[slot][:2])
        _drop_slots(run, late, forge)
        forge.check(db, run)
        if _grid_slots(run, forge):
            forge.render(db, run)
    written: dict[str, str] = {}
    heights: dict[str, float] = {}
    if _grid_slots(run, forge):
        say("brouillons", "Écriture des brouillons")
        try:
            result = forge.persist(db, run, replace=True)
        except SystemExit as exc:            # la forge s'arrête par SystemExit : jamais le worker
            db.rollback()
            raise WriterError(f"Écriture des brouillons refusée : {exc}") from exc
        for line in result.get("written") or []:
            key, _, draft = line.partition(" → ")
            if "." not in key:
                written[key] = draft
        for slot in result.get("ecartees") or []:
            failed[slot] = "écartée par le relecteur"
            written.pop(slot, None)
        rendered = forge.load_json(run / "render.json") if (run / "render.json").exists() else {}
        for key, card in (rendered.get("cards") or {}).items():
            if "." not in key:
                heights[key] = float(card.get("height_mm") or 0) * 2.835
    progress = dict(sujet.progress_json or {})
    progress["consigne_non_suivie"] = notes
    sujet.progress_json = progress
    sujet.usage_json = usage
    db.commit()
    return {"written": written, "failed": failed, "run": run.name, "heights": heights}


def cleanup_run(run_name: str) -> None:
    m = modules()
    path = m.forge.data_dir() / "runs" / run_name
    if path.is_dir() and run_name.startswith("sujet-"):
        shutil.rmtree(path, ignore_errors=True)


RUN_KEEP_DAYS = 7


def prune_runs(db: Session, *, now: datetime | None = None) -> list[str]:
    """Efface les dossiers `runs/sujet-*` devenus inutiles, gardés RUN_KEEP_DAYS jours pour
    un diagnostic (audit du 2026-12-04, décision 10) :
    - sujet publié depuis plus de 7 jours : plus modifiable, ses cartes sont copiées dans
      la banque (bank.publish) ;
    - sujet supprimé, dossier de plus de 7 jours.
    Un sujet prêt mais pas encore publié garde son run : retouches et réécritures relisent
    les familles qui s'y trouvent (service._family_path)."""
    from datetime import timedelta, timezone
    try:
        root = modules().forge.data_dir() / "runs"
    except Exception:                                      # forge absente (NAS) : rien à faire
        return []
    if not root.is_dir():
        return []
    now = now or datetime.now(timezone.utc)
    limit = now - timedelta(days=RUN_KEEP_DAYS)
    sujets = {s.id[:8]: s for s in db.query(Sujet).all()}
    removed = []
    for path in root.iterdir():
        if not (path.is_dir() and path.name.startswith("sujet-")):
            continue
        sujet = sujets.get(path.name[len("sujet-"):][:8])
        if sujet is None:
            old = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < limit
        else:
            published = sujet.published_at
            if published is not None and published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            old = sujet.status == "published" and published is not None and published < limit
        if old:
            cleanup_run(path.name)
            removed.append(path.name)
    return removed
