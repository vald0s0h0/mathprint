"""Le plan d'un sujet, fait par script à partir du gabarit et de la banque (décisions 6, 15 à 17, 81).

Pour chaque version (sujet commun, niveau ou palier), une suite d'emplacements :
rôle, compétences, format, niveau, taille, points et minutes. Chaque emplacement est
rempli par la banque quand elle a une carte qui convient, sinon marqué « nouveau » :
c'est lui que l'IA écrira. Les pages fixent le plan : on retire ce qui déborde, puis
on comble la place restante avec de petites cartes de la banque.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ...models import (
    Assessment, Competency, Copy, CopyItem, ExercisePreference, GeneratedExercise,
)
from .. import manual_subject, pdfgen, sheet_engine
from ..runtime_settings import doc_templates
from . import catalog

# hauteur estimée (points PDF) d'une carte à écrire, par taille visée
SIZE_PT = {"XS": 75.0, "S": 115.0, "M": 165.0, "L": 245.0, "XL": 320.0}
SIZE_SECONDS = {"XS": 60, "S": 120, "M": 240, "L": 480, "XL": 720}
SITUATION_PT = 400.0
LEVEL_NAMES = {1: "facile", 2: "moyen", 3: "difficile"}
EXCLUDED_SOURCES = ("indigo",)          # décision 20 : plus d'Indigo dans les nouveaux sujets
NEW_TYPE = {   # format d'une carte à écrire, par mode et par niveau
    ("cv", 1): "qcm_single", ("cv", 2): "checkbox_grid", ("cv", 3): "matching",
    ("ocr1", 1): "short_text", ("ocr1", 2): "table_fill", ("ocr1", 3): "multi_blank",
    ("ocrn", 1): "multiline_text", ("ocrn", 2): "multiline_text", ("ocrn", 3): "multiline_text",
}


# ------------------------------------------------------------------ gabarits génériques
def _role(role, label, level, size, modes=None, *, situation=False, small=False, points=None):
    return {"role": role, "label": label, "level": level, "size": size, "modes": modes,
            "situation": situation, "small": small, "points": points}


def template(kind: str, pages: int, gabarit: dict | None = None) -> list[dict]:
    """Rôles du sujet, du plus simple au plus difficile (décision 25)."""
    pages = max(1, int(pages))
    if kind == "flash":
        per_page = [_role("automatisme", "Automatisme", 1 if i < 3 else 2, "XS" if i % 2 else "S",
                          small=True) for i in range(6)]
        return per_page * pages
    if kind == "probleme":
        return [_role("situation", "Problème", 3, "XL", ["ocrn", "ocr1", "cv"],
                      situation=True)]
    if kind == "examen" and gabarit:
        roles = [_role(r["role"], r["label"], r.get("level", 2), r.get("size", "M"), r.get("modes"),
                       situation=bool(r.get("contexte")), points=r.get("points"))
                 for r in gabarit.get("roles", [])]
        # « Exercices type examen » (décision 29) : les rôles qui tiennent dans les pages,
        # test objectif d'abord, situation en dernier.
        keep = {1: 2, 2: 4}.get(pages, len(roles))
        if keep >= len(roles):
            return roles
        first = [r for r in roles if r["level"] == 1][:1]
        last = [r for r in roles if r["situation"]][-1:]
        middle = [r for r in roles if r not in first and r not in last][:max(0, keep - len(first) - len(last))]
        return first + middle + last
    if kind == "remediation":
        return []                       # par besoins, voir `remediation_plan`
    # Varié : test objectif, renforcements, situation (gabarit « devoir »)
    roles = [_role("test_objectif", "Test objectif", 1, "S", ["cv"]),
             _role("renforcement", "Renforcement", 2, "M", ["ocr1", "cv"]),
             _role("renforcement", "Renforcement", 2, "S", ["ocr1", "cv"]),
             _role("situation", "Situation", 3, "L", ["ocrn", "ocr1", "cv"], situation=True)]
    for _ in range(pages - 1):
        roles[-1:-1] = [_role("renforcement", "Renforcement", 2, "M", ["ocr1", "cv"]),
                        _role("approfondissement", "Approfondissement", 3, "M", ["ocrn", "ocr1", "cv"]),
                        _role("test_objectif", "Test objectif", 1, "S", ["cv"])]
    return roles


# ------------------------------------------------------------------ banque
@dataclass
class Bank:
    rows: list
    measures: object
    served: set = field(default_factory=set)
    used: set = field(default_factory=set)

    def family(self, row) -> str:
        return row.twin_group or row.id


def school_year_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    year = now.year if now.month >= 8 else now.year - 1
    return datetime(year, 8, 15)


def served_families(db: Session, class_ids: list[str]) -> set[str]:
    """Familles déjà servies à ces classes cette année (décision 16)."""
    if not class_ids:
        return set()
    ids = [i for (i,) in db.query(CopyItem.generated_exercise_id)
           .join(Copy, Copy.id == CopyItem.copy_id)
           .join(Assessment, Assessment.id == Copy.assessment_id)
           .filter(Assessment.class_id.in_(class_ids), Assessment.created_at >= school_year_start(),
                   CopyItem.generated_exercise_id.isnot(None)).distinct()]
    if not ids:
        return set()
    out = set(ids)
    for row in db.query(GeneratedExercise).filter(GeneratedExercise.id.in_(ids)).all():
        if row.twin_group:
            out.add(row.twin_group)
    return out


def load_bank(db: Session, competency_ids: list[str], *, user_id: str | None,
              class_ids: list[str], guides: bool) -> Bank:
    disliked = {p.exercise_id for p in db.query(ExercisePreference)
                .filter_by(user_id=user_id or "", value="dislike")}
    rows = [r for r in db.query(GeneratedExercise)
            .filter(GeneratedExercise.competency_id.in_(competency_ids),
                    GeneratedExercise.status == "active",
                    GeneratedExercise.source.notin_(EXCLUDED_SOURCES))
            .order_by(GeneratedExercise.created_at.desc()).all()
            if r.id not in disliked and not (r.grading_json or {}).get("signalements_bloquants")]
    mode = pdfgen.GUIDES_INCLUDE if guides else pdfgen.GUIDES_NONE
    measures = manual_subject._CardMeasures(doc_templates(db), mode, db)
    return Bank(rows=rows, measures=measures, served=served_families(db, class_ids))


def _row_mode_ok(row, modes: list[str]) -> bool:
    return catalog.fits_modes(row.response_type, row.grading_json, row.expected_json, modes)


def _row_main_mode(row) -> str | None:
    found = catalog.response_modes(row.response_type, row.grading_json, row.expected_json)
    for m in ("ocrn", "ocr1", "cv"):
        if m in found:
            return m
    return None


def pick(bank: Bank, *, comps: list[str], mode: str | None, modes: list[str], level: int,
         situation: bool, max_height: float | None = None, allow_served: bool = False):
    """La meilleure carte de la banque pour un emplacement, ou None."""
    best, best_key = None, None
    for row in bank.rows:
        fam = bank.family(row)
        if fam in bank.used or (fam in bank.served and not allow_served):
            continue
        if row.competency_id not in comps or not _row_mode_ok(row, modes):
            continue
        # une situation ne remplit qu'un emplacement de situation, et réciproquement : un
        # composite dans un emplacement « test objectif » ferait déborder la page
        is_situation = row.kind == "probleme" or row.response_type == "composite"
        if situation != is_situation:
            continue
        if max_height is not None and bank.measures.height(row) > max_height:
            continue
        key = (abs((row.difficulty_level or 2) - level),
               0 if (mode is None or _row_main_mode(row) == mode) else 1,
               0 if (row.grading_json or {}).get("relu") or row.source == "forge" else 1)
        if best_key is None or key < best_key:
            best, best_key = row, key
    return best


# ------------------------------------------------------------------ plan
def _mode_sequence(modes: list[str], n: int) -> list[str]:
    """Modes des emplacements, au plus près des parts cibles (décision 35)."""
    target = catalog.shares(modes)
    counts = {m: 0 for m in modes}
    out = []
    for i in range(n):
        m = max(modes, key=lambda k: (target[k] * (i + 1) - counts[k], -modes.index(k)))
        counts[m] += 1
        out.append(m)
    return out


def _codes(db: Session, ids: list[str]) -> dict[str, Competency]:
    return {c.id: c for c in db.query(Competency).filter(Competency.id.in_(ids)).all()}


def _item_from_row(n, spec, row, comp_map, bank: Bank) -> dict:
    comp = comp_map.get(row.competency_id)
    return {"n": n, "role": spec["role"], "role_label": spec["label"],
            "competency_ids": [row.competency_id],
            "codes": [comp.short_id or comp.code] if comp else [],
            "response_type": row.response_type, "level": row.difficulty_level or spec["level"],
            "size": spec["size"], "source": "bank", "exercise_id": row.id,
            "height_pt": round(bank.measures.height(row), 1),
            "seconds": manual_subject.estimated_seconds(row),
            "relu": row.source == "forge", "situation": spec["situation"], "write": None}


# Tracé à écrire (format geo_construction, mode CV) : mode et taille par niveau,
# comme la grille de la forge (forge.TRACE_PLAN, TRACE_SIZES).
TRACE_MODE_BY_LEVEL = {1: "quadrillage", 2: "quadrillage", 3: "libre"}
TRACE_SIZE_BY_LEVEL = {1: "M", 2: "L", 3: "L"}


def traceable_ids(db: Session, comps: list[str], comp_map: dict) -> set[str]:
    """Compétences dont les cartes CV à écrire peuvent être des tracés : la leçon le
    déclare, sinon l'intitulé (catalog.traceable)."""
    return {cid for cid in comps if cid in comp_map
            and catalog.traceable(comp_map[cid].label, catalog.declared_traces(db, comp_map[cid]))}


def _new_item(n, spec, comps: list[str], comp_map, mode: str | None, modes: list[str],
              traces: dict | None = None, traceable: set[str] | frozenset = frozenset(),
              palier: int | None = None) -> dict:
    """`traces` : compteur des cartes CV à écrire par compétence de `traceable` ; une sur
    deux devient un tracé (figure à compléter, ou tracé libre au niveau difficile), sauf
    sur un automatisme (`small`). Dans un palier, le tracé suit le niveau que la rédaction
    lui donne (catalog.palier_level)."""
    level = spec["level"]
    trace_mode = None
    size = spec["size"]
    if spec["situation"]:
        rtype = "composite"
    else:
        m = mode if mode in modes else modes[0]
        rtype = NEW_TYPE[(m, level)]
        comp = comp_map.get(comps[0]) if comps else None
        # un automatisme (Flash) reste une question rapide : jamais un tracé de 4 à 8 min
        if (m == "cv" and traces is not None and comp is not None and comp.id in traceable
                and not spec.get("small")):
            count = traces.get(comp.id, 0)
            traces[comp.id] = count + 1
            if count % 2 == 0:
                drawn = catalog.palier_level(palier) if palier is not None else level
                rtype, trace_mode = "geo_construction", TRACE_MODE_BY_LEVEL[drawn]
                size = TRACE_SIZE_BY_LEVEL[drawn]
    spec = {**spec, "size": size}
    item = _new_item_dict(n, spec, comps, comp_map, rtype, level)
    if trace_mode:
        item["trace_mode"] = trace_mode
    return item


def _new_item_dict(n, spec, comps, comp_map, rtype, level) -> dict:
    return {"n": n, "role": spec["role"], "role_label": spec["label"], "competency_ids": comps,
            "codes": [(comp_map[c].short_id or comp_map[c].code) for c in comps if c in comp_map],
            "response_type": rtype, "level": level, "size": spec["size"], "source": "new",
            # une situation écrite mesure environ 400 pt (essais du 3/12) : bien plus que sa taille
            "exercise_id": None, "height_pt": max(SIZE_PT[spec["size"]], SITUATION_PT) if spec["situation"] else SIZE_PT[spec["size"]],
            "seconds": SIZE_SECONDS[spec["size"]], "situation": spec["situation"],
            "write": "big" if spec["size"] in ("M", "L", "XL") or spec["situation"] else "small"}


def _fits(items: list[dict], pages: int) -> bool:
    heights = [it["height_pt"] for it in items]
    tiers = [pdfgen.reading_tier(it.get("level") or 2, bool(it.get("situation"))) for it in items]
    return sheet_engine.pack_best(heights, tiers, pages) is not None


def _capacity(pages: int) -> float:
    m = pdfgen.column_metrics(pages)
    return sum(2 * h for h in m["column_h"])


def _points(items: list[dict], base: int, gabarit_points: bool) -> None:
    """Barème réparti selon le temps, arrondi au demi-point, total = la base."""
    if not items:
        return
    if gabarit_points and all(it.get("gab_points") for it in items):
        total = sum(it["gab_points"] for it in items)
        raw = [it["gab_points"] * base / total for it in items]
    else:
        total = sum(max(30, it["seconds"]) for it in items)
        raw = [max(30, it["seconds"]) * base / total for it in items]
    pts = [max(0.5, round(r * 2) / 2) for r in raw]
    diff = base - sum(pts)
    order = sorted(range(len(items)), key=lambda i: -raw[i])
    # Un tour complet sans retouche possible arrête la boucle : douze cartes sur 5 ne
    # descendent pas sous 0,5 point chacune (le total dépasse alors un peu la base).
    while abs(diff) >= 0.25:
        step = 0.5 if diff > 0 else -0.5
        moved = False
        for i in order:
            if abs(diff) < 0.25:
                break
            if pts[i] + step >= 0.5:
                pts[i] += step
                diff -= step
                moved = True
        if not moved:
            break
    for it, p in zip(items, pts):
        it["points"] = int(p) if float(p).is_integer() else p


def build_version(db: Session, *, kind: str, comps: list[str], modes: list[str], pages: int,
                  bank: Bank, comp_map: dict, level_shift: int = 0, base: int = 20,
                  gabarit: dict | None = None, palier: int | None = None) -> list[dict]:
    specs = template(kind, pages, gabarit)
    seq = _mode_sequence(modes, len(specs))
    items: list[dict] = []
    traces: dict[str, int] = {}
    drawable = traceable_ids(db, comps, comp_map)
    comp_cycle = itertools.cycle(comps)
    for i, spec in enumerate(specs):
        spec = {**spec, "level": max(1, min(3, spec["level"] + level_shift))}
        spec_modes = [m for m in (spec["modes"] or modes) if m in modes] or modes
        mode = seq[i] if seq[i] in spec_modes else spec_modes[0]
        if spec["situation"]:
            chosen = comps[:3] if len(comps) <= 3 else [next(comp_cycle) for _ in range(3)]
        else:
            chosen = [next(comp_cycle)]
        row = None if palier is not None else pick(
            bank, comps=chosen if not spec["situation"] else comps, mode=mode, modes=spec_modes,
            level=spec["level"], situation=spec["situation"])
        n = i + 1
        if row is not None:
            bank.used.add(bank.family(row))
            item = _item_from_row(n, spec, row, comp_map, bank)
        else:
            item = _new_item(n, spec, chosen, comp_map, mode, spec_modes, traces, drawable, palier)
        if spec.get("points"):
            item["gab_points"] = spec["points"]
        if palier is not None:
            item["palier"] = palier
        items.append(item)
    # Les pages fixent le plan : retirer d'abord les cartes « petites » en trop.
    while len(items) > 1 and not _fits(items, pages):
        drop = next((it for it in reversed(items) if not it["situation"]), items[-1])
        items.remove(drop)
        if drop.get("exercise_id"):
            bank.used.discard(next((bank.family(r) for r in bank.rows if r.id == drop["exercise_id"]), None))
    # Puis combler la place restante avec de petites cartes de la banque (décision 81).
    if kind not in ("probleme", "examen"):
        capacity = _capacity(pages)
        for _ in range(12):
            used_h = sum(it["height_pt"] for it in items)
            room = capacity - used_h
            if room < SIZE_PT["XS"]:
                break
            comp = next(comp_cycle)
            row = pick(bank, comps=[comp], mode=None, modes=modes, level=1 + level_shift if level_shift > 0 else 1,
                       situation=False, max_height=room)
            if row is None:
                row = pick(bank, comps=comps, mode=None, modes=modes, level=2, situation=False, max_height=room)
            if row is None:
                break
            spec = _role("automatisme" if kind == "flash" else "test_objectif",
                         "Automatisme" if kind == "flash" else "Complément", row.difficulty_level or 1,
                         "S", small=True)
            candidate = _item_from_row(0, spec, row, comp_map, bank)
            candidate["fill"] = True
            if not _fits(items + [candidate], pages):
                bank.used.add(bank.family(row))          # trop haute : ne plus la proposer
                continue
            bank.used.add(bank.family(row))
            situations = [it for it in items if it["situation"]]
            items = [it for it in items if not it["situation"]] + [candidate] + situations
    items.sort(key=lambda it: (it["situation"], it["level"]))
    for n, it in enumerate(items, start=1):
        it["n"] = n
    _points(items, base, gabarit_points=kind == "examen")
    return items


def remediation_plan(db: Session, comps: list[str], class_ids: list[str], comp_map: dict,
                     bank: Bank, modes: list[str]) -> list[dict]:
    """Remédiation (décisions 31 à 33) : un emplacement par compétence en souffrance,
    rempli par les jumelles de la banque ; le modèle n'écrit que pour les compétences
    sans carte. Les copies restent personnalisées par élève à la génération."""
    from ..forgetting import due_competencies
    from ...models import Student
    need: dict[str, int] = {c: 0 for c in comps}
    for st in db.query(Student).filter(Student.class_id.in_(class_ids), Student.active.is_(True)):
        for d in due_competencies(db, st.id):
            if d["competency_id"] in need:
                need[d["competency_id"]] += 1
    ordered = sorted(comps, key=lambda c: -need[c])
    drawable = traceable_ids(db, ordered, comp_map)
    # une carte par compétence : l'alternance « un tracé sur deux » court sur tout le plan
    traceable_written = 0
    items = []
    for n, cid in enumerate(ordered, start=1):
        row = pick(bank, comps=[cid], mode=None, modes=modes, level=2, situation=False, allow_served=True)
        spec = _role("besoin", f"Besoin · {need[cid]} élève{'s' if need[cid] > 1 else ''}", 2, "M")
        if row is not None:
            item = _item_from_row(n, spec, row, comp_map, bank)
        else:
            mode = _mode_sequence(modes, 1)[0]
            candidate = cid in drawable and (mode if mode in modes else modes[0]) == "cv"
            allowed = {cid} if candidate and traceable_written % 2 == 0 else set()
            traceable_written += candidate
            item = _new_item(n, spec, [cid], comp_map, mode, modes, {}, allowed)
        item["students_in_need"] = need[cid]
        items.append(item)
    for it in items:
        it["points"] = "—"
    return items


def build_plan(db: Session, *, kind: str, comps: list[str], settings: dict, class_ids: list[str],
               user_id: str | None, gabarit: dict | None = None) -> list[dict]:
    """Le plan complet : une entrée par version (décisions 40, 41, 26)."""
    modes = catalog.allowed_modes(kind, settings.get("modes") or [])
    if not modes:
        raise ValueError("Cochez au moins un mode de réponse")
    if not comps:
        raise ValueError("Cochez au moins une compétence")
    pages = max(1, min(6, int(settings.get("pages") or 1)))
    base = int(settings.get("base") or 20)
    comp_map = _codes(db, comps)
    bank = load_bank(db, comps, user_id=user_id, class_ids=class_ids,
                     guides=bool(settings.get("guides")))
    if kind == "remediation":
        return [{"key": "perso", "label": "Personnalisé", "levels": [1, 10],
                 "items": remediation_plan(db, comps, class_ids, comp_map, bank, modes)}]
    versions = catalog.tiers(kind, settings.get("diff") or "commun", settings.get("n_levels") or 3)
    out = []
    for i, version in enumerate(versions):
        if kind == "probleme" and "palier" in version:
            # Paliers (décision 26) : sans OCR multiligne, pas de palier autonome (37).
            palier = version["palier"]
            if palier == 2 and "ocrn" not in modes:
                palier = 1
            shift = 0
        else:
            palier = None
            n = len(versions)
            shift = 0 if n == 1 else round((i - (n - 1) / 2) * (2 / max(1, n - 1)))
        items = build_version(db, kind=kind, comps=comps, modes=modes, pages=pages, bank=bank,
                              comp_map=comp_map, level_shift=shift, base=base, gabarit=gabarit,
                              palier=palier)
        out.append({**version, "items": items})
    return out


def summary(plan: list[dict]) -> dict:
    items = [it for v in plan for it in v.get("items", [])]
    new = sum(1 for it in items if it["source"] == "new")
    adapt = sum(1 for it in items if it["source"] == "adapt")
    bank = sum(1 for it in items if it["source"] == "bank")
    minutes = max((math.ceil(sum(it["seconds"] for it in v["items"]) / 60) for v in plan if v.get("items")),
                  default=0)
    # Estimation (décision 13) : ~22 k tokens par carte écrite, ~12 k par adaptation,
    # préfixe et relectures compris. À recaler sur les sujets réellement écrits.
    return {"new": new, "adapt": adapt, "bank": bank, "minutes": minutes,
            "tokens_estimate": new * 22000 + adapt * 12000 + (8000 if new or adapt else 0)}
