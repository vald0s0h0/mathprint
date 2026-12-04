"""Indigo : la banque des exercices relus (`IndigoExercise`) et leur publication.

Les exercices naissent dans Astra (manuels) et dans l'assistant Sujets. Ce module
les expose à l'écran Banque (admin), garde les verdicts de relecture, et publie
(bake) les exercices validés vers des fichiers versionnés que chaque démarrage sème
dans la banque (`GeneratedExercise`). L'ancienne extraction « dans l'app » (OCR,
segmentation, vision, LLM, worker de fond) a été retirée le 04/12 (audit, décision 4).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import datetime, timezone

from ..config import _APP_DIR, settings
from ..models import (Competency, CompetencyFramework, GeneratedExercise, SystemSetting,
                      IndigoExercise)
from . import exercise_gen, figures, scoring
from . import statement as statement_mod
from . import typography

logger = logging.getLogger("app.indigo")

# ------------------------------------------------------------------ dossiers

def crop_abs_path(rel: str):
    """Chemin absolu d'un crop stocké (rel = chemin relatif à data_dir)."""
    return settings.data_dir / rel


# ------------------------------------------------------------------- API publique

def review_notes(ex: IndigoExercise) -> list[str]:
    raw = ex.raw_ocr_json or {}
    goldfish = (raw.get("quality") or {}).get("goldfish") or {}
    notes = list(dict.fromkeys([*(raw.get("review_notes") or []),
                               *(goldfish.get("notes") or [])]))
    if goldfish.get("flag") and not notes:
        notes.append("Goldfish : exercice à vérifier.")
    return notes


def needs_review(ex: IndigoExercise) -> bool:
    from .exercise_review import requires_intervention
    return requires_intervention(ex)


def exercise_out(db, ex: IndigoExercise) -> dict:
    comp = db.get(Competency, ex.competency_id)
    grading = ex.grading_json or {}
    short = (comp.short_id or comp.code) if comp else ""
    if comp and ex.badge_type in ("probleme", "enigme"):
        short = comp.chapter_code
    # ID facile à retrouver dans le manuel : compétence + numéro de badge (ex. « A1.1-29 »)
    ref = f"{short}-{ex.source_number}" if short and ex.source_number else (short or ex.source_number)
    return {
        "id": ex.id, "ref": ref, "extraction_id": ex.extraction_id,
        "competency_id": ex.competency_id,
        "competency_short_id": short,
        "competency_label": comp.label if comp else "",
        "competency_code": comp.code if comp else "",
        "source_page": ex.source_page, "source_number": ex.source_number,
        "order_index": ex.order_index,
        "badge_type": ex.badge_type, "difficulty": ex.difficulty,
        # trio base / dérivé facile / dérivé difficile (§ services.indigo_qcm)
        "variant_kind": ex.variant_kind or "base",
        "derived_from_id": ex.derived_from_id,
        "badge_color": ex.badge_color_json,
        "title": ex.title, "tags": ex.tags_json,
        "has_figure": ex.has_figure,
        # exercice jugé DÉPENDANT d'un schéma/image (indice textuel + Claude,
        # cf. _mentions_figure) : si vrai ET has_figure faux, aucune image n'a pu
        # être rattachée (ni OCR ni repli) — à traiter en priorité par l'admin.
        "figure_required": ex.figure_required,
        # Réserves de relecture posées par le mode « QCM multipass » : ce que les
        # portes reprochent encore à l'exercice conservé. Une liste vide veut
        # dire « rien à signaler », pas « pas encore contrôlé ».
        "review_notes": review_notes(ex),
        # Sous-ensemble GRAVE des réserves : ce que la passe de retouche n'a pas
        # su réparer (réponse fausse, consigne incompréhensible, figure
        # indispensable et muette). À traiter avant de valider l'exercice.
        "review_blocking": list((ex.raw_ocr_json or {}).get("review_blocking") or []),
        # Avis de l'admin sur la carte : « like », « dislike » (à reprendre en CLI) ou rien.
        "review_verdict": (ex.raw_ocr_json or {}).get("review_verdict"),
        "review_comment": (ex.raw_ocr_json or {}).get("review_comment", ""),
        "review_cause": (ex.raw_ocr_json or {}).get("review_cause"),
        "review_history": (ex.raw_ocr_json or {}).get("review_history", []),
        "needs_review": needs_review(ex),
        # Rattachement à la compétence non confirmé : exercice à ranger.
        "competency_confirmed": bool(
            (ex.raw_ocr_json or {}).get("competency_confirmed", True)),
        # normalisé à l'affichage : rattrape les exercices créés avant les fixes
        # de rédaction (blank dé-wrappé, sauts de ligne a./b./c.)
        "statement": statement_mod.normalize(ex.statement),
        "response_type": ex.response_type,
        # False = l'ADAPTATION LLM (DeepSeek) n'a rien produit et l'exercice est un
        # REPLI OCR BRUT (short_text, guide/corrigé « à compléter », ni QCM ni
        # placement d'image) : ce n'est pas une « mauvaise génération » mais un
        # ÉCHEC silencieux de l'étape d'adaptation (clé DeepSeek pro absente, budget
        # atteint, erreur API). Surfacé pour ne plus le confondre avec la qualité.
        "adapted": bool((ex.raw_ocr_json or {}).get("adapted")),
        "expected": ex.expected_json, "grading": grading,
        "choices": grading.get("choices") or [],
        # libellés de tableau (table_fill) pour l'aperçu — vivent dans grading
        "row_labels": grading.get("row_labels"), "col_labels": grading.get("col_labels"),
        # nombre EXACT de lignes du champ « raisonnement rédigé » (multiline_text),
        # tel qu'il sera imprimé — pour un aperçu fidèle dans l'onglet Exercices
        "lines": grading.get("lines"),
        # barème : LU dans grading_json, jamais dupliqué en colonne (§ barème).
        # `item_bareme` résout le repli des exercices d'avant le champ.
        "bareme_points": scoring.item_bareme(grading, ex.response_type),
        # normalisés à l'affichage comme l'énoncé : puces « • » (jamais « - »),
        # pastilles a./b./1., espaces — l'aperçu du guide/corrigé est cohérent
        "correction_solution": statement_mod.normalize(ex.correction_solution or ""),
        "correction_guide": statement_mod.normalize(ex.correction_guide or ""),
        "raw_ocr": ex.raw_ocr_json,
        "status": ex.status,
        # extrait du manuel = image de RÉFÉRENCE (non éditable) ; la FIGURE
        # (schéma/dessin de l'énoncé) est le crop éditable, cf. nudge_figure
        "crop_url": f"/api/indigo/exercises/{ex.id}/crop.png" if ex.crop_path else None,
        # Version dans l'URL : après édition le chemin physique reste identique,
        # mais toutes les cartes React doivent re-fetcher les nouveaux octets.
        "figure_url": (f"/api/indigo/exercises/{ex.id}/figure.png"
                       f"?v={int(ex.updated_at.timestamp() * 1_000_000)}")
                      if ex.figure_path else None,
        "figure_box": ex.figure_box_json,
    }


def _exercise_number_key(ex: IndigoExercise) -> tuple:
    """Clé de tri par NUMÉRO d'exercice du manuel (source_number), numérique et
    croissant — l'ordre de lecture que l'utilisateur voit sur la référence
    (A1.1-2, A1.1-3, A1.1-10…). Les numéros non numériques (rares) passent
    après, triés sur leur texte ; page + order_index départagent des ex-æquo."""
    m = re.match(r"\s*0*(\d+)", ex.source_number or "")
    num = int(m.group(1)) if m else 10 ** 9
    return (num, ex.source_number or "", ex.source_page, ex.order_index)


def list_exercises(db, competency_id: str | None = None,
                   extraction_id: str | None = None,
                   status: str | None = None) -> list[IndigoExercise]:
    q = db.query(IndigoExercise)
    if competency_id:
        q = q.filter(IndigoExercise.competency_id == competency_id)
    if extraction_id:
        q = q.filter(IndigoExercise.extraction_id == extraction_id)
    if status:
        q = q.filter(IndigoExercise.status == status)
    # tri par numéro d'exercice (source_number) — SQL trierait « 10 » avant « 2 »
    # (lexicographique), on trie donc numériquement en Python.
    return sorted(q.all(), key=_exercise_number_key)


# --------------------------------------------------- figure d'une FAMILLE
# Un exercice source donne un TRIO (facile / base / difficile) qui partage la
# même situation, donc la même figure : c'est la même image du manuel, recadrée
# une seule fois par l'admin. Corriger le cadrage sur l'un et laisser les deux
# autres avec l'ancien n'a aucun sens pédagogique — et c'est un piège classique,
# puisque rien à l'écran ne dit que les trois cartes montrent trois fichiers
# différents. Toute modification d'image se propage donc à la famille.
#
# Chaque ligne garde son PROPRE fichier (jamais un chemin partagé) : c'est ce
# qui permet à `delete_exercise` de supprimer les fichiers de la ligne qu'il
# efface sans vider les images de ses sœurs.


REVIEW_CAUSES = ("fait_faux", "regle_matiere", "format_rendu", "consigne", "pedagogie")


def set_review_verdict(db, ex: IndigoExercise, value: str | None,
                       comment: str | None = None, cause: str | None = None) -> IndigoExercise:
    """Avis de relecture de l'admin. `updated_at` ne bouge pas : il versionne l'URL
    de la figure, et un avis ne change rien à la carte imprimée. Un refus porte sa
    cause : elle désigne le niveau de la forge à corriger et la confiance à retirer."""
    if cause is not None and cause not in REVIEW_CAUSES:
        raise ValueError(f"cause inconnue : {cause}")
    from . import exercise_review
    # Les jumelles d'une carte (autres valeurs, autre disposition) partagent son avis :
    # une famille se publie ou se reprend entière.
    for row in [ex, *twin_siblings(db, ex)]:
        raw = {k: v for k, v in (row.raw_ocr_json or {}).items() if k != "review_verdict"}
        if comment is not None:
            raw["review_comment"] = comment.strip()
        if value != "dislike":
            raw.pop("review_cause", None)
        elif cause is not None:
            raw["review_cause"] = cause
        row.raw_ocr_json = {**raw, "review_verdict": value} if value else raw
        exercise_review.append(row, exercise_review.event(
            "accepted" if value == "like" else "disliked" if value == "dislike" else "unrated",
            "Accepté par l’administrateur" if value == "like" else
            "À reprendre selon l’administrateur" if value == "dislike" else "Avis retiré",
            actor="admin", comment=raw.get("review_comment", "")))
    db.commit()
    return ex


def twin_siblings(db, ex: IndigoExercise) -> list[IndigoExercise]:
    """Les autres jumelles du brouillon `ex` (même famille de la forge), sans lui."""
    group = ((ex.grading_json or {}).get("twin") or {}).get("group")
    if not group:
        return []
    return [row for row in db.query(IndigoExercise).filter(
                IndigoExercise.extraction_id == ex.extraction_id, IndigoExercise.id != ex.id).all()
            if ((row.grading_json or {}).get("twin") or {}).get("group") == group]


def publish_competency(db, competency_id: str, user_id: str | None) -> dict:
    """Valide et publie d'un coup les exercices d'une compétence, sans toucher aux
    autres. Une carte au pouce baissé attend sa reprise : elle ne part pas en banque.
    Les problèmes appartiennent au chapitre entier et restent hors de ce geste."""
    rows = [ex for ex in list_exercises(db, competency_id)
            if ex.badge_type not in ("probleme", "enigme")]
    kept = [ex for ex in rows if (ex.raw_ocr_json or {}).get("review_verdict") != "dislike"]
    now = datetime.now(timezone.utc)
    for ex in kept:
        if ex.status != "validated":
            ex.status, ex.validated_by, ex.validated_at, ex.updated_at = "validated", user_id, now, now
    return {"published": publish_rows(db, kept), "skipped": len(rows) - len(kept)}


def publication_selection(db, competency_ids: list[str]) -> dict:
    """Plan sans écriture pour la sélection affichée, problèmes compris."""
    from . import exercise_review
    rows = db.query(IndigoExercise).filter(
        IndigoExercise.competency_id.in_(competency_ids)).order_by(IndigoExercise.id).all()
    published = {r['id'] for r in load_published().get('exercises', [])}
    updates = publication_updates(db, rows)
    kept = [r for r in rows if (r.raw_ocr_json or {}).get('review_verdict') != 'dislike'
            and (r.status != 'validated' or r.id not in published or updates.get(r.id))]
    return {'rows': kept, 'pending': len(kept),
            'skipped': sum((r.raw_ocr_json or {}).get('review_verdict') == 'dislike' for r in rows),
            'unsettled': sum(needs_review(r) for r in kept),
            'fingerprint': exercise_review.fingerprint({
                'rows': [exercise_review.snapshot(r) for r in rows], 'pending': [r.id for r in kept]})}


# ------------------------------------------------------------- publication (bake)
#
# Les exercices VALIDÉS sont figés dans des fichiers VERSIONNÉS du repo, sous
# le dossier du package `app` (livré dans l'image Docker, cf. _APP_DIR) — donc
# présents à l'identique dans TOUS les déploiements, contrairement aux
# brouillons qui vivent dans la DB de l'instance admin. Au démarrage, chaque
# déploiement charge ce JSON et sème des lignes GeneratedExercise (source
# "indigo") : les exercices Indigo transitent alors par la banque et les sujets
# comme n'importe quelle autre source, SANS que l'onglet Exercices soit présent.

# DEUX COUCHES, et c'est la clé du déploiement NAS.
#
# `_IMAGE_PUB_DIR` est livré DANS l'image (versionné dans le repo) : c'est le
# socle commun de tous les déploiements, en lecture seule. Le conteneur est
# recréé à chaque `docker compose pull && up -d`, donc tout ce qu'on y écrit
# disparaît en silence — et `seed_published`, appelé au démarrage, remettrait
# la banque à l'état du repo sans le moindre message.
#
# `_VOLUME_PUB_DIR` vit sur le VOLUME persistant (/data). C'est là que
# `publish` écrit, pour que le professeur puisse extraire, corriger et publier
# depuis le NAS sans perdre son travail à la mise à jour suivante.
#
# La lecture prend le volume s'il existe, l'image sinon : une instance qui n'a
# jamais publié (tous les autres déploiements) lit le contenu livré, et
# l'instance qui publie lit le sien. Pour diffuser à tout le monde, on exporte
# le volume en archive (`export_bundle`) que l'on commite dans le repo — d'où
# elle repart dans l'image au build suivant.
_IMAGE_PUB_DIR = _APP_DIR / "data" / "indigo"
# Ce qui transite par ce canal de publication : les exercices dérivés d'Indigo,
# qui coexistent un temps, et ceux de la forge, qui les remplacent.
PIPELINE_FORGE = "forge"
PUBLISHED_SOURCES = ("indigo", PIPELINE_FORGE)


def _volume_pub_dir():
    return settings.data_dir / "indigo" / "published"


def _generated_at(jf) -> datetime | None:
    try:
        stamp = json.loads(jf.read_text(encoding="utf-8")).get("generated_at") or ""
        dt = datetime.fromisoformat(str(stamp))
    except Exception:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _image_stamp() -> str:
    """Horodatage (brut) du contenu livré dans l'image, "" s'il n'y en a pas."""
    try:
        data = json.loads((_IMAGE_PUB_DIR / "exercises.json").read_text(encoding="utf-8"))
    except Exception:
        return ""
    return str(data.get("generated_at") or "")


def _read_dir():
    """Couche qui fait autorité en LECTURE : le DÉPÔT (l'image), sauf publication
    locale construite PAR-DESSUS l'image actuellement livrée.

    Chaque écriture du volume note l'image sur laquelle elle s'appuie
    (`base_image` = horodatage de l'image à ce moment). Le volume ne l'emporte
    que si cette base est l'image en service : une publication faite sur le NAS
    survit donc au redémarrage, mais dès que le dépôt livre un nouveau contenu
    (nouvelle image), il prend la main — quelle que soit la date du volume. Un
    volume ancien sans `base_image` (avant ce mécanisme) cède toujours la place
    à l'image : c'est ce qui masquait le contenu du dépôt sur un NAS qui avait
    publié une fois."""
    vol = _volume_pub_dir()
    vol_json, img_json = vol / "exercises.json", _IMAGE_PUB_DIR / "exercises.json"
    if not vol_json.exists():
        return _IMAGE_PUB_DIR
    if not img_json.exists():
        return vol
    try:
        base = str(json.loads(vol_json.read_text(encoding="utf-8")).get("base_image") or "")
    except Exception:
        return _IMAGE_PUB_DIR
    return vol if base and base == _image_stamp() else _IMAGE_PUB_DIR


def _publish_stamp() -> str:
    """Horodatage d'une écriture de publication : maintenant, et toujours APRÈS
    l'image livrée — sinon une publication locale pourrait passer pour plus
    ancienne que l'image (horloges décalées) et disparaître à la lecture."""
    stamp = datetime.now(timezone.utc)
    img = _generated_at(_IMAGE_PUB_DIR / "exercises.json")
    if img is not None and img >= stamp:
        from datetime import timedelta
        stamp = img + timedelta(seconds=1)
    return stamp.isoformat()


def _repo_mirror_enabled() -> bool:
    """Publier écrit-il aussi dans le dépôt ? Réglage explicite, sinon : oui
    seulement sur un clone git dont le dossier d'image est le VRAI dossier du
    dépôt (jamais dans une image Docker, jamais dans un test qui le redirige)."""
    if settings.indigo_publish_to_repo is not None:
        return bool(settings.indigo_publish_to_repo)
    return (_IMAGE_PUB_DIR == _APP_DIR / "data" / "indigo"
            and (_APP_DIR.parents[1] / ".git").exists())


def _mirror_to_repo() -> bool:
    """Recopie la publication du volume dans le dépôt (backend/app/data/indigo) :
    JSON + seules images référencées, les orphelines retirées. Le prochain
    commit livre alors ces exercices à tous les déploiements — plus d'export
    ZIP à décompresser à la main."""
    if not _repo_mirror_enabled():
        return False
    _, v_crops, v_figs, v_json = _layout(_volume_pub_dir())
    if not v_json.exists():
        return False
    _, r_crops, r_figs, r_json = _layout(_IMAGE_PUB_DIR)
    data = json.loads(v_json.read_text(encoding="utf-8"))
    for folder in (r_crops, r_figs):
        folder.mkdir(parents=True, exist_ok=True)
    wanted = {"crops": set(), "figures": set()}
    for rec in data.get("exercises", []):
        for key, src, dest, kind in (("crop_file", v_crops, r_crops, "crops"),
                                     ("figure_file", v_figs, r_figs, "figures")):
            name = rec.get(key)
            if name and (src / name).exists():
                shutil.copyfile(src / name, dest / name)
                wanted[kind].add(name)
    for folder, kind in ((r_crops, "crops"), (r_figs, "figures")):
        for f in folder.glob("*.png"):
            if f.name not in wanted[kind]:
                f.unlink()
    repo_data = {k: v for k, v in data.items() if k != "base_image"}
    r_json.write_text(json.dumps(repo_data, ensure_ascii=False, indent=1), encoding="utf-8")
    logger.info("Indigo : publication recopiée dans le dépôt (%s exercice(s))",
                len(data.get("exercises", [])))
    return True


def _write_dir():
    """Couche d'ÉCRITURE : toujours le volume — jamais l'image, qui est
    reconstruite à chaque mise à jour."""
    d = _volume_pub_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _layout(base):
    return base, base / "crops", base / "figures", base / "exercises.json"


def _pub_paths():
    """Chemins de LECTURE du contenu publié (cf. _read_dir)."""
    return _layout(_read_dir())


def _promote_to_volume() -> None:
    """Recopie le contenu livré dans l'image vers le volume, une seule fois.

    Nécessaire avant toute écriture PARTIELLE (retrait d'un exercice) : sans
    ça on modifierait l'image — c'est-à-dire rien du tout, la modification
    partant avec le conteneur. `publish`, lui, réécrit tout et n'en a pas
    besoin."""
    # le volume fait déjà autorité (cf. _read_dir) : rien à promouvoir. Sinon —
    # pas de volume, ou volume PLUS ANCIEN que l'image livrée — l'image le remplace.
    if _read_dir() != _IMAGE_PUB_DIR:
        return
    src_base, src_crops, src_figs, src_json = _layout(_IMAGE_PUB_DIR)
    if not src_json.exists():
        return
    _, crops, figs, jf = _layout(_write_dir())
    for folder in (crops, figs):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
    for folder, dest in ((src_crops, crops), (src_figs, figs)):
        if folder.is_dir():
            for f in folder.glob("*.png"):
                shutil.copyfile(f, dest / f.name)
    shutil.copyfile(src_json, jf)
    logger.info("Indigo : contenu publié promu de l'image vers le volume (%s)", jf)


def _resolve_competency(db, code: str, grade: str, program: str | None = None,
                        subject: str | None = None, path: str | None = None):
    """Résout le code stable dans son référentiel, sans confondre les pays.

    Les anciennes publications ne portent que le code : on les accepte si
    celui-ci identifie une seule compétence pour le niveau donné.
    """
    query = (db.query(Competency).join(CompetencyFramework)
             .filter(Competency.code == code, CompetencyFramework.grade_level == grade))
    if program:
        query = query.filter(CompetencyFramework.program_id == program)
    if subject:
        query = query.filter(CompetencyFramework.subject_id == subject)
    if program and subject:
        query = query.filter(CompetencyFramework.path_id == path)
    matches = query.limit(2).all()
    return matches[0] if len(matches) == 1 else None


class PublishRefused(RuntimeError):
    """Publication refusée pour ne pas détruire du contenu déjà en place."""


def _published_record(db, ex: IndigoExercise, crops, figs, *, copy_images: bool = True) -> dict:
    """Un exercice validé figé en enregistrement publiable, ses images copiées.

    Extrait de `publish` pour être partagé avec `publish_rows` (publication
    IMMÉDIATE d'une famille) : les deux voies doivent écrire exactement le même
    enregistrement, sinon un exercice publié à chaud différerait du même exercice
    republié en bloc — et la différence ne se verrait qu'à l'usage."""
    comp = db.get(Competency, ex.competency_id)
    framework = db.get(CompetencyFramework, comp.framework_id) if comp else None
    crop_file = fig_file = ""
    if ex.crop_path and crop_abs_path(ex.crop_path).exists():
        crop_file = f"{ex.id}.png"
        if copy_images:
            shutil.copyfile(crop_abs_path(ex.crop_path), crops / crop_file)
    if ex.has_figure and ex.figure_path and crop_abs_path(ex.figure_path).exists():
        fig_file = f"{ex.id}.png"
        if copy_images:
            shutil.copyfile(crop_abs_path(ex.figure_path), figs / fig_file)
    spec = (ex.raw_ocr_json or {}).get("figure_spec") or {}
    procedural = ({"type": spec["kind"], "params": spec["spec"]}
                  if ex.has_figure and not ex.figure_box_json
                  and spec.get("kind") in figures.DECLARATIVE_TYPES
                  and isinstance(spec.get("spec"), dict) else None)
    # Provenance de la pipeline forge. Une clé absente désigne un exercice issu
    # d'Indigo : les publications antérieures restent lues telles quelles.
    raw = ex.raw_ocr_json or {}
    forge = ({"source": PIPELINE_FORGE, "source_version": raw.get("source_version") or "",
              "estimated_seconds": int(raw.get("estimated_seconds") or 0),
              "quality": raw.get("quality") or {}}
             if raw.get("pipeline") == PIPELINE_FORGE else {})
    # Typographie française (insécables, guillemets, LaTeX…) posée ICI, une
    # seule fois : c'est l'entonnoir par lequel TOUT exercice validé entre en
    # banque — Astra, Gemini, retouche du professeur après génération.
    return typography.apply_to_record({
        "id": ex.id, "competency_code": comp.code if comp else "",
        "program_id": framework.program_id if framework else None,
        "subject_id": framework.subject_id if framework else None,
        "path_id": framework.path_id if framework else None,
        "grade_level": framework.grade_level if framework else ex.grade_level, "source_number": ex.source_number,
        "badge_type": ex.badge_type, "difficulty": ex.difficulty,
        "variant_kind": ex.variant_kind or "base",
        "derived_from_id": ex.derived_from_id,
        "title": ex.title, "tags": ex.tags_json,
        "statement": ex.statement, "response_type": ex.response_type,
        # `grading` porte le barème (bareme_points) : rien à publier à côté
        "expected": ex.expected_json, "grading": ex.grading_json,
        "correction_guide": ex.correction_guide,
        "correction_solution": ex.correction_solution,
        "has_figure": ex.has_figure, "crop_file": crop_file, "figure_file": fig_file,
        **({"figure_json": procedural} if procedural else {}),
        "model": ex.model, "prompt_version": ex.prompt_version,
        **forge,
    })


def publication_updates(db, rows: list[IndigoExercise]) -> dict[str, bool]:
    """Version admin différente de celle publiée, y compris les anciens exports.

    Compare le contenu effectif plutôt que les dates : un like, une validation ou
    une relecture ne change pas la version publiée. Aucun fichier n'est écrit.
    """
    import hashlib
    from .exercise_review import fingerprint

    records = {rec["id"]: rec for rec in load_published().get("exercises", [])}
    _, crops, figs, _ = _pub_paths()
    fields = ("competency_code", "grade_level", "source_number", "badge_type", "difficulty",
              "variant_kind", "derived_from_id", "title", "tags", "statement", "response_type",
              "expected", "grading", "correction_guide", "correction_solution", "has_figure", "figure_json")

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest() if path and path.is_file() else None

    def signature(record, crop, figure):
        typed = typography.apply_to_record(record)
        content = {key: typed.get(key) for key in fields}
        content["crop_sha256"], content["figure_sha256"] = digest(crop), digest(figure)
        return fingerprint(content)

    updates = {}
    for ex in rows:
        old = records.get(ex.id)
        if old is None:
            updates[ex.id] = False  # Nouveau brouillon : à publier, pas à mettre à jour.
            continue
        current = _published_record(db, ex, None, None, copy_images=False)
        updates[ex.id] = signature(
            current, crop_abs_path(ex.crop_path) if ex.crop_path else None,
            crop_abs_path(ex.figure_path) if ex.has_figure and ex.figure_path else None) != signature(
                old, crops / old["crop_file"] if old.get("crop_file") else None,
                figs / old["figure_file"] if old.get("figure_file") else None)
    return updates


def publish_rows(db, rows: list[IndigoExercise]) -> int:
    """Publie IMMÉDIATEMENT quelques exercices, sans réécrire tout le fichier.

    C'est la voie du mode « QCM multipass » : dès qu'une famille atteint READY,
    ses trois exercices partent en banque, sans attendre la fin de l'extraction
    ni un clic sur « Publier ». Une extraction interrompue à la moitié laisse
    donc derrière elle des exercices RÉELLEMENT utilisables, pas un tas de
    brouillons.

    Écriture PARTIELLE, donc `_promote_to_volume` d'abord — sinon on modifierait
    l'image, c'est-à-dire rien (le conteneur est recréé à chaque mise à jour).
    Republier un exercice déjà publié le REMPLACE (même id) : la fonction est
    idempotente, une famille régénérée écrase proprement la précédente.

    Retourne le nombre d'exercices publiés. Ne touche PAS aux autres : à la
    différence de `publish`, elle n'a rien à effacer, donc pas de garde-fou de
    remise à zéro à prévoir."""
    rows = [ex for ex in rows if ex is not None]
    if not rows:
        return 0
    _promote_to_volume()
    _, crops, figs, jf = _layout(_write_dir())
    crops.mkdir(parents=True, exist_ok=True)
    figs.mkdir(parents=True, exist_ok=True)
    data = load_published() if jf.exists() else {}
    records = [r for r in data.get("exercises", [])]
    new_records = [_published_record(db, ex, crops, figs) for ex in rows]
    for rec in new_records:
        if not _resolve_competency(db, rec["competency_code"], rec["grade_level"],
                                   rec.get("program_id"), rec.get("subject_id"), rec.get("path_id")):
            raise PublishRefused("Compétence introuvable ou ambiguë : publication impossible.")
    new_ids = {r["id"] for r in new_records}
    payload = {"version": settings.indigo_schema_version,
               "grade_level": data.get("grade_level", "3e"),
               "generated_at": _publish_stamp(), "base_image": _image_stamp(),
               "exercises": [r for r in records if r.get("id") not in new_ids]
                            + new_records}
    jf.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    _mirror_to_repo()
    # la banque suit dans la foulée : sans ce semis, les exercices n'existeraient
    # que dans le fichier et n'apparaîtraient qu'au prochain redémarrage.
    db.query(GeneratedExercise).filter(GeneratedExercise.id.in_(list(new_ids))).delete(
        synchronize_session=False)
    for rec in new_records:
        _seed_record(db, payload, rec, figs)
    db.commit()
    logger.info("Indigo : %s exercice(s) publié(s) à chaud (%s au total)",
                len(new_records), len(payload["exercises"]))
    return len(new_records)


def published_status() -> dict:
    """D'où vient le contenu publié que lit CETTE instance, et combien il pèse.
    Sert à ce que le professeur voie noir sur blanc si sa publication est sur
    le volume (persistante) ou s'il lit encore le contenu livré dans l'image."""
    read_dir = _read_dir()
    on_volume = read_dir != _IMAGE_PUB_DIR
    data = load_published()
    return {"count": len(data.get("exercises", [])),
            "on_volume": on_volume,
            "source": "volume" if on_volume else "image",
            "path": str(read_dir),
            "generated_at": data.get("generated_at", "")}


def load_published() -> dict:
    _, _, _, jf = _pub_paths()
    if not jf.exists():
        return {"exercises": []}
    try:
        return json.loads(jf.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Indigo : exercises.json illisible")
        return {"exercises": []}


# Version du fichier publié à partir de laquelle `difficulty` est déjà sur
# l'échelle à TROIS niveaux. En deçà (fichier écrit avant la migration), il
# porte encore un 1-5 qu'il faut replier — et on ne peut pas trancher sur la
# seule valeur : « 3 » valait « moyen » avant et « difficile » après.
_LEVEL3_SCHEMA_VERSION = 2


def _published_level(data: dict, rec: dict) -> int:
    """Niveau 1-3 d'un exercice publié, quelle que soit la version du fichier."""
    try:
        version = int(data.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    raw = rec.get("difficulty", 2)
    if version >= _LEVEL3_SCHEMA_VERSION:
        try:
            return min(3, max(1, int(raw)))
        except (TypeError, ValueError):
            return 2
    return exercise_gen.to_level3(raw)


_SEED_FINGERPRINT_KEY = "indigo_seed_fingerprint"


def _seed_fingerprint(db, figs) -> str:
    """Empreinte de tout ce dont dépend le semis : le fichier publié (octets), le dossier
    des figures (chemins écrits en banque), la version de l'application (logique de
    `_seed_record`) et l'ensemble des compétences (`_resolve_competency`)."""
    import hashlib
    from ..version import __version__
    _, _, _, jf = _pub_paths()
    h = hashlib.sha256()
    h.update(jf.read_bytes() if jf.exists() else b"")
    h.update(f"|{figs}|{__version__}|".encode())
    for (cid,) in db.query(Competency.id).order_by(Competency.id):
        h.update(cid.encode())
    return h.hexdigest()


def seed_published(db, *, only_if_changed: bool = False) -> int:
    """Charge les exercices publiés en lignes GeneratedExercise (source=indigo).
    Idempotent : purge puis réinsère (le fichier versionné fait autorité).
    Appelé au démarrage de TOUS les déploiements, avec `only_if_changed` : si
    l'empreinte (`_seed_fingerprint`) et le nombre de lignes en banque sont ceux du
    dernier semis, rien n'est refait (audit du 2026-12-04, décision 3). Une purge de la
    banque change le nombre de lignes, donc force un nouveau semis."""
    from .runtime_settings import get_setting
    _, _crops, figs, _ = _pub_paths()
    fingerprint = _seed_fingerprint(db, figs)
    data = load_published()
    if only_if_changed:
        last = get_setting(db, _SEED_FINGERPRINT_KEY) or {}
        # seulement les lignes de CE fichier : les sujets publiés (sujets.bank) sèment
        # aussi des lignes de ces sources
        ids = [rec["id"] for rec in data.get("exercises", []) if rec.get("id")]
        present = sum(db.query(GeneratedExercise).filter(
            GeneratedExercise.source.in_(PUBLISHED_SOURCES),
            GeneratedExercise.id.in_(ids[i:i + 500])).count() for i in range(0, len(ids), 500))
        if last.get("fingerprint") == fingerprint and last.get("seeded") == present:
            logger.info("Indigo : banque publiée inchangée (%s exercice(s)), semis évité", present)
            return present
    db.query(GeneratedExercise).filter(GeneratedExercise.source.in_(PUBLISHED_SOURCES)).delete(
        synchronize_session=False)
    n = sum(1 for rec in data.get("exercises", []) if _seed_record(db, data, rec, figs))
    row = db.get(SystemSetting, _SEED_FINGERPRINT_KEY)
    if row is None:
        row = SystemSetting(key=_SEED_FINGERPRINT_KEY)
        db.add(row)
    row.value_json = {"fingerprint": fingerprint, "seeded": n}
    db.commit()
    total = len(data.get("exercises", []))
    (logger.warning if n < total else logger.info)(
        "Indigo : %s/%s exercice(s) publiés semés en banque (source %s, %s)",
        n, total, "volume" if _read_dir() != _IMAGE_PUB_DIR else "image",
        data.get("generated_at", "?"))
    return n


def _seed_record(db, data: dict, rec: dict, figs) -> bool:
    """Sème UN exercice publié en ligne GeneratedExercise. False = sauté.

    Partagé par `seed_published` (démarrage, tout le fichier) et `publish_rows`
    (publication à chaud d'une famille) : une seule écriture de la ligne de
    banque, donc aucune divergence possible entre les deux chemins."""
    comp = _resolve_competency(db, rec.get("competency_code", ""),
                               rec.get("grade_level", "3e"), rec.get("program_id"),
                               rec.get("subject_id"), rec.get("path_id"))
    if comp is None:
        return False  # compétence absente de ce déploiement : on saute proprement
    procedural = rec.get("figure_json") or {}
    fig_json = (figures.validate_figure(procedural)
                if procedural.get("type") in figures.DECLARATIVE_TYPES else None)
    if fig_json is None and rec.get("figure_file"):
        fig_json = {"type": "image", "params": {"path": str(figs / rec["figure_file"])}}
    # Jumelles de la forge : une seule est active, les autres attendent l'impression.
    twin = (rec.get("grading") or {}).get("twin") or {}
    db.add(GeneratedExercise(
        twin_group=twin.get("group"), twin_jeu=int(twin.get("jeu") or 0),
        twin_disposition=int(twin.get("disposition") or 0),
        id=rec["id"], competency_id=comp.id,
        difficulty_level=_published_level(data, rec), variant=0,
        statement=rec.get("statement", ""), correction=rec.get("correction_guide", ""),
        response_type=rec.get("response_type", "short_text"),
        expected_json=rec.get("expected") or {}, grading_json=rec.get("grading") or {},
        source=rec.get("source") or "indigo",
        source_version=rec.get("source_version") or "",
        estimated_seconds=int(rec.get("estimated_seconds") or 0),
        quality_json=rec.get("quality") or {},
        kind="probleme" if rec.get("badge_type") in ("probleme", "enigme") else "application",
        status="twin" if twin and not twin.get("principal") else "active", figure_json=fig_json,
        raw_extract_json={rec.get("source") or "indigo": {k: rec.get(k) for k in (
            "badge_type", "difficulty", "title", "tags",
            "correction_solution", "crop_file", "source_number",
            "variant_kind", "derived_from_id")}},
        model=rec.get("model", ""), prompt_version=rec.get("prompt_version", "")))
    return True


def published_rows(db, competency, level: int) -> list:
    """Pool Indigo (fini) pour (compétence, niveau) — appelé par
    exercise_gen.ensure_bank via la source "indigo"."""
    return (db.query(GeneratedExercise)
            .filter(GeneratedExercise.competency_id == competency.id,
                    GeneratedExercise.difficulty_level == level,
                    GeneratedExercise.status == "active",
                    GeneratedExercise.source.in_(PUBLISHED_SOURCES)).all())
