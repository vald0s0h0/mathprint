"""Bilan de l'évaluation pour le professeur (option « compte rendu » de la fenêtre
Appréciations), dans le même esprit que les fiches des élèves (services.fiche).

Un ÉTAT DES LIEUX de cette correction, rien d'autre : ce que les élèves n'ont pas
compris, erreur par erreur, et les erreurs déjà faites dans les devoirs
précédents. Ni conseil, ni piste pédagogique : dire quoi enseigner n'est pas
notre rôle. Le professeur est vouvoyé (le texte reste surtout à la 3e personne).

- `facts` (sans LLM) : les ERREURS DU LOT (la même liste que sur les fiches des élèves),
  avec, pour chacune, le nombre d'élèves qui la font, la font en partie, l'évitent ou
  chez qui elle n'est pas observée, les exercices où elle est faite, ses PREUVES
  (micro-corrections prévues, réponses fausses fréquentes) et sa RÉPÉTITION (élèves
  qui la faisaient déjà dans un devoir précédent, d'après le journal des erreurs) ;
  les exercices les moins réussis, leurs causes prouvées et leurs réponses fausses,
  chacune avec l'attendu de SA variante (les données changent d'un élève à
  l'autre) ; les consignes mal lues. Les exercices sont désignés par leur sujet :
  leur numéro change d'une copie à l'autre. AUCUN NOM ne part au rédacteur : les
  élèves concernés sont gardés par identifiant (`rendu`) et nommés seulement à la
  mise en page ;
- `SYSTEM` : le rédacteur écrit des textes courts et factuels ; `check` refuse un
  identifiant, une position d'exercice, un conseil, le tutoiement, un LaTeX invalide ;
- `render` : le PDF (chiffres clés, histogramme des notes, cartes d'erreurs avec leur
  camembert, exercices les moins réussis). Tout texte passe par la typographie
  française (services.typography : espaces insécables) et les formules `$…$` sont
  rendues en images (services.mathrender), jamais imprimées brutes.
"""
from __future__ import annotations

import html
import io
import logging
import math
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (Flowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)
from sqlalchemy.orm import Session

from . import appreciation, fiche

logger = logging.getLogger(__name__)

FAILING = 0.6              # réussite moyenne sous laquelle un exercice est parmi les moins réussis
MAX_EXERCISES = 3
KIND = "bilan_fiche"


def _family(item) -> str:
    g = item.grading_json or {}
    return str(g.get("family_id") or item.generated_exercise_id or item.catalog_id or item.id)


def _note_line(notes: list[float]) -> dict:
    if not notes:
        return {}
    fmt = lambda x: f"{x:.1f}".replace(".", ",").replace(",0", "")
    return {"moyenne": f"{fmt(sum(notes) / len(notes))} sur 20",
            "plus_basse": f"{fmt(min(notes))} sur 20", "plus_haute": f"{fmt(max(notes))} sur 20",
            "repartition": (f"moins de 8 : {sum(n < 8 for n in notes)} élèves ; de 8 à 14 : "
                            f"{sum(8 <= n < 14 for n in notes)} ; 14 et plus : {sum(n >= 14 for n in notes)}")}


def _history(db: Session, assessment, copies, codes: list[str]) -> dict[str, dict[str, list[str]]]:
    """{code: {élève: [titres des devoirs précédents où il a fait l'erreur]}}, d'après
    le journal des erreurs (dernière révision de chaque couple carte/erreur)."""
    from ..models import Assessment, Copy, StudentLearningEvent
    from .error_journal import KIND_ERROR
    if not codes or not copies:
        return {}
    here = {c.id for c in copies}
    sids = list({c.student_id for c in copies})
    latest: dict[tuple[str, str], StudentLearningEvent] = {}
    for row in (db.query(StudentLearningEvent)
                .filter(StudentLearningEvent.student_id.in_(sids),
                        StudentLearningEvent.error_code.in_(codes))
                .order_by(StudentLearningEvent.revision).all()):
        latest[(row.copy_item_id, row.error_code)] = row
    rows = [r for r in latest.values() if r.kind == KIND_ERROR and r.observed and r.copy_id not in here]
    if not rows:
        return {}
    copy_ids = {r.copy_id for r in rows}
    owner = dict(db.query(Copy.id, Copy.assessment_id).filter(Copy.id.in_(copy_ids)).all())
    before = {}
    for a in db.query(Assessment).filter(Assessment.id.in_(set(owner.values()))).all():
        if a.id != assessment.id and (assessment.created_at is None or a.created_at is None
                                      or a.created_at < assessment.created_at):
            before[a.id] = a.title or "devoir sans titre"
    out: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        title = before.get(owner.get(r.copy_id))
        if title:
            titles = out.setdefault(r.error_code, {}).setdefault(r.student_id, [])
            if title not in titles:
                titles.append(title)
    return out


def facts(db: Session, assessment, copies, lot: list[dict]) -> tuple[dict, dict]:
    """(fiche de la classe pour le rédacteur, sans nom ; données de mise en page)."""
    from ..models import CopyResult, StudentResponse
    from .pipeline import effective_reading
    by_code = {e["code"]: e["id"] for e in lot}
    status = {e["id"]: Counter() for e in lot}
    who = {e["id"]: {s: [] for s in fiche.STATUTS} for e in lot}
    where = {e["id"]: Counter() for e in lot}
    proofs = {e["id"]: Counter() for e in lot}         # micro-corrections prévues
    answers = {e["id"]: Counter() for e in lot}        # réponses fausses, avec l'attendu
    fam_rows: dict[str, list] = {}
    fam_first: dict[str, int] = {}
    consignes = Counter()
    notes = []
    for copy in copies:
        note = appreciation._note20(db.query(CopyResult).filter_by(copy_id=copy.id).first())
        if note is not None:
            notes.append(note)
        scan = fiche.scan_copy(db, copy)
        for e in lot:
            s = fiche.status_of(scan, e["code"])
            status[e["id"]][s] += 1
            who[e["id"]][s].append(copy.student_id)
        links = checks = unread = False
        for item, res in appreciation._copy_rows(db, copy):
            fam = _family(item)
            fam_first[fam] = min(fam_first.get(fam, 99), item.sequence)
            codes, entry, found = [], {}, []
            if res.success_ratio < 1:
                entry, found = appreciation._wrong_entry(db, item, res, precise=False)
                codes = list(dict.fromkeys(d["code"] for d in found if fiche.closed(d["code"])))
                for code in codes:
                    if code not in by_code:
                        continue
                    eid = by_code[code]
                    where[eid][fam] += 1
                    proofs[eid].update({d["texte"] for d in found
                                        if d["code"] == code and d["source"] == "prevue" and d["texte"]})
                    written = entry.get("ecrit")
                    if written and written != "rien" and item.response_type not in appreciation.QCM_TYPES:
                        expected = appreciation._cut_cells(
                            " | ".join(appreciation._expected_cells(item.expected_json or {})), 30)
                        answers[eid][(fam, written, expected.strip(" |"))] += 1
                if appreciation.unreadable_units(db, item):
                    unread = True
                resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
                if resp is not None and item.response_type == "matching":
                    reading = effective_reading(db, resp.zone_id) if resp.zone_id else None
                    pairs = (reading.raw_json or {}).get("pairs") if reading else None
                    pairs = resp.selected_pairs or [] if pairs is None else pairs
                    links |= len({tuple(p) for p in pairs}) > len((item.expected_json or {}).get("pairs") or [])
                elif resp is not None and item.response_type in ("qcm_single", "qcm_multiple"):
                    checks |= (len(set(resp.selected_choices or []))
                               > len((item.expected_json or {}).get("correct") or []))
            fam_rows.setdefault(fam, []).append((item, res, codes, entry, found))
        consignes.update({"liens tracés en trop": links, "cases cochées en trop": checks,
                          "réponses illisibles": unread})

    fams = sorted(fam_rows, key=lambda k: (fam_first[k], k))
    fid = {k: f"F{i + 1}" for i, k in enumerate(fams)}
    fam_facts, to_fix = [], []
    for k in fams:
        rows = fam_rows[k]
        mean = sum(r.success_ratio for _i, r, *_x in rows) / len(rows)
        fam_facts.append({"id": fid[k], "enonce": appreciation._plain(rows[0][0].statement, 160),
                          "reussite": f"{round(100 * mean)} %"})
        if mean >= FAILING:
            continue
        wrong, causes, codes, blank = Counter(), Counter(), Counter(), 0
        for item, res, cds, entry, found in rows:
            if res.success_ratio >= 1:
                continue
            answer = str(res.answer_text or "").strip()
            if not answer and item.response_type not in appreciation.QCM_TYPES:
                blank += 1
            elif answer and item.response_type not in appreciation.QCM_TYPES + ("checkbox_grid",):
                expected = appreciation._cut_cells(
                    " | ".join(appreciation._expected_cells(item.expected_json or {})), 30)
                wrong[(entry.get("ecrit") or appreciation._clean_answer(answer),
                       expected.strip(" |"))] += 1
            causes.update({d["texte"] for d in found if d["source"] == "prevue" and d["texte"]})
            codes.update(by_code[c] for c in cds if c in by_code)
        failed = sum(1 for _i, r, *_x in rows if r.success_ratio < 1)
        item0 = next((i for i, *_r in rows if i.generated_exercise_id), rows[0][0])
        entry = {"id": fid[k],
                 "variantes": "les données changent d'un élève à l'autre ; énoncé et figure "
                              "ci-dessous sont ceux d'un élève",
                 "reussite": f"{round(100 * mean)} %", "en_echec": f"{failed} élèves sur {len(rows)}",
                 "enonce": appreciation._plain(item0.statement, 300),
                 "attendu": appreciation._cut_cells(
                     " | ".join(appreciation._expected_cells(item0.expected_json or {})), 60)}
        if item0.generated_exercise_id:
            from ..models import GeneratedExercise
            row = db.get(GeneratedExercise, item0.generated_exercise_id)
            data = appreciation.figure_data(row.figure_json if row else None)
            if data:
                entry["donnees_figure"] = data
        if wrong:
            entry["reponses_fausses_frequentes"] = [
                f"{w}" + (f", attendu {x} pour sa variante" if x else "") + f" ({c} élèves)"
                for (w, x), c in wrong.most_common(4)]
        if blank:
            entry["sans_reponse"] = f"{blank} élèves"
        if causes:
            entry["causes_certaines"] = [f"{t} ({c} élèves)" for t, c in causes.most_common(3)]
        if codes:
            entry["erreurs_du_lot"] = [f"{e} ({c} élèves)" for e, c in codes.most_common()]
        frequent = [[w, x, c] for (w, x), c in wrong.most_common(3) if c >= 2]
        to_fix.append((mean, entry, item0.generated_exercise_id, frequent))
    to_fix.sort(key=lambda x: x[0])
    to_fix = to_fix[:MAX_EXERCISES]

    history = _history(db, assessment, copies, [e["code"] for e in lot])
    repeats = {}
    for e in lot:
        concerned = who[e["id"]]["faite"] + who[e["id"]]["en_partie"]
        seen = history.get(e["code"]) or {}
        again = [s for s in concerned if s in seen]
        titles = Counter(t for s in again for t in seen[s])
        repeats[e["id"]] = {"eleves": len(again), "devoirs": [t for t, _c in titles.most_common(3)]}

    def evidence(eid):
        out = {}
        if proofs[eid]:
            out["causes_certaines"] = [f"{t} ({c} élèves)" for t, c in proofs[eid].most_common(4)]
        if answers[eid]:
            out["reponses_fausses"] = [
                f"{fid[f]} : {w}" + (f", attendu {x} pour sa variante" if x else "") + f" ({c} élèves)"
                for (f, w, x), c in answers[eid].most_common(4)]
        return out

    llm = {"devoir": assessment.title, "eleves": len(copies), "notes": _note_line(notes),
           "familles_exercices": fam_facts,
           "erreurs": [{"id": e["id"], "titre": e["titre"], "regle_de_reference": e["regle"],
                        "eleves": {k: v for k, v in status[e["id"]].items() if v},
                        "concernes": status[e["id"]]["faite"] + status[e["id"]]["en_partie"],
                        "ou": [f"{fid[f]} ({c} élèves)" for f, c in where[e["id"]].most_common(3)],
                        **evidence(e["id"]),
                        **({"deja_faite_avant": f"{repeats[e['id']]['eleves']} de ces élèves, dans : "
                                                + ", ".join(repeats[e["id"]]["devoirs"])}
                           if repeats[e["id"]]["eleves"] else {})}
                       for e in lot],
           "exercices_moins_reussis": [x[1] for x in to_fix],
           "consignes": {k: f"{v} élèves" for k, v in consignes.items() if v}}
    rendu = {"notes": notes, "eleves": len(copies),
             "statuts": {e: dict(c) for e, c in status.items()},
             "qui": who,
             "ou": {e: [[fid[f], c] for f, c in where[e].most_common(3)] for e in where},
             "repetitions": repeats,
             "exercices": [{"id": x[1]["id"], "reussite": x[1]["reussite"], "en_echec": x[1]["en_echec"],
                            "reponses": x[3], "sans_reponse": x[1].get("sans_reponse"), "carte": x[2]}
                           for x in to_fix],
             "consignes": llm["consignes"]}
    return llm, rendu


SYSTEM = (
    "Vous rédigez pour le professeur l'état des lieux d'une évaluation de mathématiques "
    "corrigée. Il est imprimé en fiche : chiffres, camemberts, listes d'élèves et répétitions "
    "sont déjà mis en page à partir de la fiche ; vous écrivez seulement les textes, courts, "
    "factuels, en français simple, à la troisième personne (« les élèves », « la classe », "
    "« une partie des élèves »). Si vous vous adressez au professeur, vouvoyez-le ; jamais de "
    "tutoiement. Aucun nom d'élève (vous n'en avez pas).\n"
    "C'est un CONSTAT, pas un conseil : ne dites jamais quoi enseigner, quoi faire en classe, "
    "quoi revoir ou reprendre ; ni « au tableau », ni « il faut », ni « prochaine séance », ni "
    "« groupes ». Décrivez seulement ce que les élèves ont fait et ce qu'ils n'ont pas compris.\n"
    "Les causes_certaines sont des micro-corrections écrites POUR L'ÉLÈVE, au tutoiement : "
    "reformulez-les à la troisième personne (« Tu as fait 1 − cos α » devient « des élèves ont "
    "calculé 1 − cos α »).\n"
    "Champs :\n"
    "- titres_familles : pour CHAQUE id de familles_exercices, un titre de 2 à 4 mots qui "
    "désigne l'exercice par son sujet (« La toiture », « Calcul de RT », « Réciproque, triangle "
    "GHK »). Les numéros d'exercice changent d'une copie à l'autre : n'en écrivez jamais.\n"
    "- introduction : deux phrases au plus : le niveau de la classe (moyenne, répartition) et "
    "le constat principal du devoir.\n"
    "- erreurs : pour chaque id (E1…), deux phrases de 40 mots au plus en tout : ce que les "
    "élèves n'ont pas compris, appuyé sur causes_certaines et reponses_fausses (ce qu'ils ont "
    "écrit ou calculé à la place). Sans preuve, restez général sur la notion. Ne redites ni les "
    "effectifs ni la règle ; les répétitions (deja_faite_avant) sont imprimées à côté.\n"
    "- exercices : pour chaque id de exercices_moins_reussis, deux phrases au plus : ce qui a "
    "bloqué les élèves. Une réponse fausse ne s'explique que par causes_certaines ; sans cause "
    "certaine, dites seulement qu'elle est fausse, ou impossible si elle l'est nettement par "
    "rapport à l'attendu de sa variante. N'expliquez jamais une réponse avec les données d'un "
    "seul élève : elles changent d'un élève à l'autre.\n"
    "- consignes : une phrase de constat s'il y a des consignes mal lues, sinon chaîne vide.\n"
    "L'ordre et les numéros des exercices changent d'une copie à l'autre : jamais « le premier "
    "exercice », « le dernier », « l'exercice 6 ». Désignez un exercice par son titre entre "
    "guillemets « », jamais par son id (F1, E1…).\n"
    "Mettez en gras (**…**) au plus un mot-clé par phrase. Une formule s'écrit en LaTeX entre $ "
    "(ex. $\\sin^2 \\alpha + \\cos^2 \\alpha = 1$, $\\sqrt{25}$) ; un mot ou un nombre seul reste "
    "en texte.\n"
    'JSON strict : {"titres_familles":{"F1":str,…},"introduction":str,"erreurs":{"E1":str,…},'
    '"exercices":{"F3":str,…},"consignes":str}')

_IDS = re.compile(r"\b[EF]\d+\b")
_POSITION = re.compile(r"\b(premier|dernier|deuxième|second|troisième) exercice\b|\bexercice\s+\d", re.I)
_TU = re.compile(r"\b(tu|toi|ton|ta|tes|t['’])(?=\W)", re.I)
_ADVICE = re.compile(
    r"\b(au tableau|en classe|prochaine séance|il faut|il faudra|il faudrait|faites|faire faire|"
    r"proposez|reprenez|reprendre|revoir|retravailler|insistez|insister|pensez à|conseil\w*|"
    r"recommand\w*|groupes? de besoin|vous pouvez|vous pourriez|vous devriez|à travailler|"
    r"remédiation|priorité)\b", re.I)


_FUNCS = re.compile(r"\\(sin|cos|tan)(?![A-Za-z])")


def _latex(text: str) -> str:
    """Le LaTeX du rédacteur dans la liste blanche de mathrender : \\cos → \\mathrm{cos}."""
    return _FUNCS.sub(r"\\mathrm{\1}", str(text or ""))


def _outside_math(text: str) -> str:
    return re.sub(r"\$[^$]*\$", " ", text)


def check(raw, llm: dict) -> tuple[dict | None, str]:
    """(textes, "") ou (None, motif)."""
    from .mathrender import has_valid_math
    if not isinstance(raw, dict):
        return None, "réponse illisible"
    titles = raw.get("titres_familles") if isinstance(raw.get("titres_familles"), dict) else {}
    errors = raw.get("erreurs") if isinstance(raw.get("erreurs"), dict) else {}
    exos = raw.get("exercices") if isinstance(raw.get("exercices"), dict) else {}
    clean = lambda x: fiche._clean(_latex(x))
    out = {"titres_familles": {}, "erreurs": {}, "exercices": {},
           "introduction": clean(raw.get("introduction")),
           "consignes": clean(raw.get("consignes")) if llm.get("consignes") else ""}
    for f in llm.get("familles_exercices") or []:
        t = clean(titles.get(f["id"])).rstrip(".")
        if not t or len(t.split()) > 7:
            return None, f"titre de {f['id']} manquant ou trop long"
        out["titres_familles"][f["id"]] = t
    for e in llm.get("erreurs") or []:
        t = clean(errors.get(e["id"]))
        if not t:
            return None, f"constat de {e['id']} manquant"
        if len(_outside_math(t).split()) > 60:
            return None, f"constat de {e['id']} trop long"
        out["erreurs"][e["id"]] = t
    for x in llm.get("exercices_moins_reussis") or llm.get("exercices_a_reprendre") or []:
        t = clean(exos.get(x["id"]))
        if not t:
            return None, f"exercice {x['id']} sans texte"
        out["exercices"][x["id"]] = t
    if not out["introduction"]:
        return None, "introduction vide"
    texts = [out["introduction"], out["consignes"], *out["erreurs"].values(),
             *out["exercices"].values(), *out["titres_familles"].values()]
    whole = _outside_math(" ".join(texts))
    if _IDS.search(whole):
        return None, "identifiant (E1, F1) dans le texte"
    if _POSITION.search(whole):
        return None, "position ou numéro d'exercice"
    if appreciation._HEDGE.search(whole):
        return None, "hésitation (« peut-être »)"
    if _TU.search(whole):
        return None, "tutoiement"
    m = _ADVICE.search(whole)
    if m:
        return None, f"conseil (« {m.group(0)} ») : un constat seulement"
    if any(t.count("$") % 2 or not has_valid_math(t) for t in texts):
        return None, "LaTeX invalide"
    return out, ""


def paragraphs_of(state: dict) -> list[str]:
    """Le bilan en paragraphes simples (fenêtre Appréciations)."""
    from .mathrender import strip_math
    t = state.get("textes") or {}
    plain = lambda s: strip_math(str(s or "").replace("**", ""))
    return [p for p in (plain(t.get("introduction")), plain(t.get("conclusion"))) if p]


# ------------------------------------------------------------------ rendu

W, H = A4
M = 15 * mm
CW = W - 2 * M
INK, GREY, LINE = fiche.INK, fiche.GREY, fiche.LINE
SOFT = HexColor("#9aa0a9")
PAPER = HexColor("#f6f7f9")
RED, AMBER, GREEN = fiche.RED, fiche.AMBER, fiche.GREEN
NEUTRAL = HexColor("#c9cdd3")
TINT = {RED: HexColor("#fbeef0"), AMBER: HexColor("#fdf5e6"), GREEN: HexColor("#edf7f1")}
NBSP, NNBSP = " ", " "
_SLICES = (("faite", "faite", RED), ("en_partie", "en partie", AMBER),
           ("evitee", "évitée", GREEN), ("absente", "pas observée", NEUTRAL))


class _Math:
    """Formules `$…$` en images (typographie des sujets), écrites dans un dossier
    temporaire le temps de la mise en page."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="bilan-math-"))
        self.n = 0

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def img(self, latex: str, size: float, color) -> str | None:
        from . import mathrender
        clean = mathrender.sanitize_latex(latex)
        if clean is None:
            return None
        try:
            png, w, h, d = mathrender.render_math_png(clean, size * 0.96, color=f"#{color.hexval()[2:]}")
        except Exception as e:      # une formule en échec reste en texte
            logger.warning("bilan : formule non rendue %r : %s", latex, e)
            return None
        self.n += 1
        path = self.dir / f"m{self.n}.png"
        path.write_bytes(png)
        return f'<img src="{path}" width="{w:.2f}" height="{h:.2f}" valign="{-d:.2f}"/>'


_MATH: _Math | None = None


def _tex(text: str) -> str:
    """Une réponse lue (« \\frac{3}{5} ») sans $ devient une formule."""
    text = str(text or "")
    return f"${text}$" if "\\" in text and "$" not in text else text


def rich(text, size: float = 10, color=INK) -> str:
    """Texte pour un Paragraph : typographie française (espaces insécables), échappé,
    **gras** rendu, formules `$…$` en images."""
    from . import mathrender, typography
    t = typography.french(_latex(text))
    # ReportLab coupe sur l'espace fine (U+202F) et Fira Sans n'a pas son glyphe :
    # l'espace insécable ordinaire la remplace, sans jamais couper.
    t = t.replace(NNBSP, NBSP)
    out = []
    for content, is_math in mathrender.split_math_spans(t):
        if not is_math:
            out.append(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(content, quote=False)))
            continue
        if re.fullmatch(r"[\d\s.,{}]+", content):      # un nombre seul reste dans la police du texte
            out.append(html.escape(content.replace("{,}", ","), quote=False))
            continue
        tag = _MATH.img(content, size, color) if _MATH else None
        out.append(tag or html.escape(mathrender.strip_math(f"${content}$"), quote=False))
    return "".join(out).replace("**", "")


def _st(size=10.5, color=INK, lead=1.38, **kw):
    return fiche.style(size, color, lead=lead, **kw)


def _p(text, size=10.5, color=INK, **kw) -> Paragraph:
    return Paragraph(rich(text, size, color), _st(size, color, **kw))


def _plural(text: str) -> str:
    return re.sub(r"\b1 élèves\b", "1 élève", re.sub(r"(\d)\.(\d)", r"\1,\2", str(text)))


def _fmt(x: float) -> str:
    return f"{x:.1f}".replace(".", ",").replace(",0", "")


class _Donut(Flowable):
    """Camembert en anneau des statuts d'une erreur, effectif concerné au centre."""

    def __init__(self, parts, size, center: str, sub: str):
        super().__init__()
        self.parts, self.size, self.center, self.sub = [p for p in parts if p[1]], size, center, sub

    def wrap(self, *_a):
        return self.size, self.size

    def draw(self):
        c = self.canv
        r = self.size / 2
        total = sum(n for _n, n, _c in self.parts) or 1
        angle = 90.0
        for _name, n, color in self.parts:
            extent = -360.0 * n / total
            c.setFillColor(color)
            c.setStrokeColor(white)
            c.setLineWidth(1.4)
            if len(self.parts) == 1:
                c.circle(r, r, r, stroke=0, fill=1)
            else:
                c.wedge(0, 0, self.size, self.size, angle, extent, stroke=1, fill=1)
            angle += extent
        c.setFillColor(white)
        c.circle(r, r, r * 0.62, stroke=0, fill=1)
        c.setFillColor(INK)
        c.setFont(fiche.SANS_BOLD, 15)
        c.drawCentredString(r, r - 1.5, self.center)
        c.setFillColor(GREY)
        c.setFont(fiche.SANS, 7.2)
        c.drawCentredString(r, r - 10, self.sub)


class _Legend(Flowable):
    """Légende du camembert : pastille, libellé, effectif."""

    def __init__(self, parts, width):
        super().__init__()
        self.parts, self.w = [p for p in parts if p[1]], width

    def wrap(self, *_a):
        return self.w, 10.5 * len(self.parts)

    def draw(self):
        c = self.canv
        y = 10.5 * len(self.parts) - 8
        for name, n, color in self.parts:
            c.setFillColor(color)
            c.circle(3, y + 2.6, 2.6, stroke=0, fill=1)
            c.setFillColor(GREY)
            c.setFont(fiche.SANS, 7.8)
            c.drawString(9, y, name)
            c.setFillColor(INK)
            c.setFont(fiche.SANS_BOLD, 7.8)
            c.drawRightString(self.w, y, str(n))
            y -= 10.5


class _Histogram(Flowable):
    """Notes sur 20 par tranches de 2 points, colorées par niveau (moins de 8,
    de 8 à 14, 14 et plus)."""

    def __init__(self, notes, width, height=24 * mm):
        super().__init__()
        self.notes, self.w, self.h = notes, width, height

    def wrap(self, *_a):
        return self.w, self.h

    def draw(self):
        c = self.canv
        bins = [0] * 10
        for x in self.notes:
            bins[min(9, max(0, int(x // 2)))] += 1
        top = max(bins) or 1
        base, plot_h = 10, self.h - 22
        gap = 2.2
        bw = self.w / 10
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(0, base, self.w, base)
        for i, n in enumerate(bins):
            color = RED if i * 2 < 8 else AMBER if i * 2 < 14 else GREEN
            if n:
                h = max(2.5, plot_h * n / top)
                c.setFillColor(color)
                c.roundRect(i * bw + gap / 2, base, bw - gap, h, 1.6, stroke=0, fill=1)
                c.rect(i * bw + gap / 2, base, bw - gap, min(h, 1.6), stroke=0, fill=1)
                c.setFillColor(INK)
                c.setFont(fiche.SANS_MEDIUM, 7.2)
                c.drawCentredString(i * bw + bw / 2, base + h + 2.2, str(n))
        c.setFillColor(GREY)
        c.setFont(fiche.SANS, 7)
        for v in (0, 4, 8, 12, 16, 20):
            x = self.w * v / 20
            c.drawCentredString(min(max(x, 3), self.w - 4), 1.5, str(v))
        c.setFont(fiche.SANS_MEDIUM, 7.6)
        c.drawString(0, self.h - 8, "Répartition des notes sur 20")
        x = self.w
        for label, color in (("14 et plus", GREEN), ("8 à 14", AMBER), ("moins de 8", RED)):
            wd = stringWidth(label, fiche.SANS, 7)
            x -= wd
            c.setFillColor(GREY)
            c.setFont(fiche.SANS, 7)
            c.drawString(x, self.h - 8, label)
            c.setFillColor(color)
            c.circle(x - 5, self.h - 5.6, 2.3, stroke=0, fill=1)
            x -= 13


def _box(rows, widths, style=(), pad=(4.5 * mm, 4 * mm, 3.2 * mm, 3.4 * mm)):
    t = Table(rows, colWidths=widths)
    left, right, top, bottom = pad
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), left), ("RIGHTPADDING", (0, 0), (-1, -1), right),
                           ("TOPPADDING", (0, 0), (-1, -1), top), ("BOTTOMPADDING", (0, 0), (-1, -1), bottom),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), *style]))
    return t


def _bare(rows, widths, valign="TOP"):
    return _box(rows, widths, [("VALIGN", (0, 0), (-1, -1), valign)], pad=(0, 0, 0, 0))


def _card(content, color=None):
    style = [("ROUNDEDCORNERS", [7, 7, 7, 7]), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
             ("BACKGROUND", (0, 0), (-1, -1), white)]
    if color:
        style.append(("BACKGROUND", (0, 0), (-1, -1), TINT.get(color, white)))
    return _box([[content]], [CW], style)


def _heading(text, sub=None):
    t = _bare([[Paragraph(rich(text, 9), fiche.ParagraphStyle(
                    "sec", fontName=fiche.SANS_BOLD, fontSize=9, leading=11, textColor=GREY,
                    spaceShrinkage=0)),
                Paragraph(rich(sub or "", 8), _st(8, SOFT, alignment=2))]], [CW * 0.55, CW * 0.45], "BOTTOM")
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.6, LINE), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return [Spacer(1, 5 * mm), t, Spacer(1, 2.5 * mm)]


def _names(db: Session, ids: list[str]) -> list[str]:
    from ..models import Student
    out = []
    for sid in ids:
        student = db.get(Student, sid)
        out.append((student.name or "").strip() if student else "?")
    if out and all(n.isdigit() for n in out):
        return ["n° " + ", ".join(sorted(out, key=int))]
    return sorted(out, key=lambda n: (n.split()[-1].lower() if n.split() else n))


def _card_png(db: Session, exercise_id: str | None) -> bytes | None:
    if not exercise_id:
        return None
    from ..models import GeneratedExercise
    from . import card_preview, card_warm
    row = db.get(GeneratedExercise, exercise_id)
    if row is None:
        return None
    try:
        return card_preview.render(card_preview.resolve_card(card_warm.card_for_catalog(row), db), True, False)
    except Exception as e:      # une carte en échec n'empêche pas le bilan
        logger.warning("bilan : carte %s non rendue : %s", exercise_id, e)
        return None


def _quote(title: str) -> str:
    return f"« {title} »"


def _error_card(db, i, e, t, r, n, fam_title):
    s = (r.get("statuts") or {}).get(e["id"]) or {}
    who = (r.get("qui") or {}).get(e["id"]) or {}
    concerned = (who.get("faite") or []) + (who.get("en_partie") or [])
    others = (who.get("evitee") or []) + (who.get("absente") or [])
    k = len(concerned)
    color = RED if n and k >= n / 3 else AMBER if k else GREEN
    side = 32 * mm
    text_w = CW - side - 9 * mm - 6 * mm

    head = Paragraph(f"<font color='#{color.hexval()[2:]}'>{i + 1:02d}</font>{NBSP}{NBSP} "
                     f"{rich(e['titre'], 12.5)}",
                     fiche.ParagraphStyle("t", fontName=fiche.SANS_BOLD, fontSize=12.5, leading=15,
                                          textColor=INK))
    body = [head, Spacer(1, 2.2 * mm), _p(t["erreurs"].get(e["id"], ""), 10.2, lead=1.42)]
    rep = (r.get("repetitions") or {}).get(e["id"]) or {}
    if rep.get("eleves"):
        m = rep["eleves"]
        devoirs = ", ".join(_quote(d) for d in rep.get("devoirs") or [])
        body += [Spacer(1, 2.2 * mm), _box(
            [[Paragraph(f"<b>Erreur répétée.</b> {rich(_plural(f'{m} élèves'), 9)} sur les {k} concernés "
                        f"la faisaient déjà dans {rich(devoirs, 9)}.", _st(9, INK))]],
            [text_w], [("BACKGROUND", (0, 0), (-1, -1), TINT[AMBER]), ("ROUNDEDCORNERS", [4, 4, 4, 4])],
            pad=(2.6 * mm, 2.6 * mm, 1.6 * mm, 1.9 * mm))]
    where = [f"{_quote(fam_title.get(f, f))} ({c})" for f, c in (r.get("ou") or {}).get(e["id"], [])]
    meta = []
    if where:
        meta.append(f"<font color='#{SOFT.hexval()[2:]}'>Où</font>{NBSP}{NBSP}{rich(', '.join(where), 8.6)}")
    if not concerned:
        who_txt = "personne"
    elif len(concerned) <= 14:
        who_txt = ", ".join(_names(db, concerned))
    else:
        who_txt = (f"toute la classe sauf {', '.join(_names(db, others))}" if others else "toute la classe")
    meta.append(f"<font color='#{SOFT.hexval()[2:]}'>Élèves</font>{NBSP}{NBSP}{rich(who_txt, 8.6)}")
    body += [Spacer(1, 2.2 * mm)] + [Paragraph(x, _st(8.6, GREY, lead=1.35)) for x in meta]

    parts = [(label, s.get(key, 0), col) for key, label, col in _SLICES]
    chart = [_Donut(parts, 23 * mm, str(k), f"sur {n}"), Spacer(1, 2 * mm), _Legend(parts, side - 4 * mm)]
    chart_cell = _bare([[c] for c in chart], [side - 4 * mm])
    chart_cell.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER")]))
    inner = _bare([[body, chart_cell]], [text_w + 6 * mm, side - 4 * mm])
    return KeepTogether([_card(inner), Spacer(1, 2.5 * mm)])


def render(path: Path | str, db: Session, *, title: str, state: dict, lot: list[dict]) -> int:
    """Le PDF du bilan. Retourne son nombre de pages."""
    global _MATH
    fiche.fonts()
    _MATH = _Math()
    try:
        return _render(path, db, title=title, state=state, lot=lot)
    finally:
        _MATH.close()
        _MATH = None


def _render(path, db, *, title, state, lot) -> int:
    t, r = state["textes"], state["rendu"]
    n = r.get("eleves") or 0
    notes = r.get("notes") or []
    fam_title = t.get("titres_familles") or {}
    story = []

    head = _bare([[Paragraph("Bilan de l’évaluation", fiche.ParagraphStyle(
        "h", fontName=fiche.SERIF, fontSize=25, leading=28, textColor=INK)),
                   Paragraph(f"<b>{rich(title, 11)}</b><br/>"
                             f"<font color='#{GREY.hexval()[2:]}'>{n} copies corrigées</font>",
                             _st(11, INK, alignment=2, lead=1.3))]], [CW * 0.6, CW * 0.4], "BOTTOM")
    head.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 1.2, INK), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [head, Spacer(1, 5 * mm)]

    if notes:
        def tile(big, small):
            return [Paragraph(big, fiche.ParagraphStyle("b", fontName=fiche.SANS_BOLD, fontSize=21,
                                                        leading=24, textColor=INK)),
                    Paragraph(small, _st(8.2, GREY))]
        tw = CW * 0.2
        hw = CW - 2 * tw - 2 * 3 * mm
        tiles = _bare([[_box([[tile(f"{_fmt(sum(notes) / len(notes))}<font size='11' color='#6b7280'> / 20"
                                    "</font>", "moyenne de la classe")]], [tw],
                             [("BACKGROUND", (0, 0), (-1, -1), PAPER), ("ROUNDEDCORNERS", [6, 6, 6, 6])],
                             pad=(4 * mm, 3 * mm, 3.5 * mm, 3.5 * mm)),
                        "",
                        _box([[tile(f"{_fmt(min(notes))}{NBSP}–{NBSP}{_fmt(max(notes))}",
                                    "note la plus basse et la plus haute")]], [tw],
                             [("BACKGROUND", (0, 0), (-1, -1), PAPER), ("ROUNDEDCORNERS", [6, 6, 6, 6])],
                             pad=(4 * mm, 3 * mm, 3.5 * mm, 3.5 * mm)),
                        "",
                        _Histogram(notes, hw)]],
                      [tw, 3 * mm, tw, 3 * mm, hw])
        story += [tiles, Spacer(1, 5 * mm)]
    story.append(_p(t["introduction"], 11.2, lead=1.45))

    if lot:
        story += _heading("CE QUE LES ÉLÈVES N’ONT PAS COMPRIS",
                          "les erreurs du devoir, comme sur les appréciations des élèves")
    for i, e in enumerate(lot):
        story.append(_error_card(db, i, e, t, r, n, fam_title))

    exercises = r.get("exercices") or []
    if exercises:
        story += _heading("LES EXERCICES LES MOINS RÉUSSIS",
                          "désignés par leur sujet, pas par leur numéro")
    for x in exercises:
        stats = (f"<b>{rich(x['reussite'], 9)}</b> de réussite{NBSP}{NBSP}·{NBSP}{NBSP}"
                 f"{rich(_plural(x['en_echec']), 9)} en échec")
        if x.get("sans_reponse"):
            stats += f"{NBSP}{NBSP}·{NBSP}{NBSP}{rich(_plural(x['sans_reponse']), 9)} sans réponse"
        png = _card_png(db, x.get("carte"))
        img_w = 60 * mm if png else 0
        right_w = CW - 9 * mm - (img_w + 5 * mm if png else 0)
        right = [Paragraph(rich(fam_title.get(x["id"], "Exercice"), 12.5), fiche.ParagraphStyle(
                     "x", fontName=fiche.SANS_BOLD, fontSize=12.5, leading=15, textColor=INK)),
                 Spacer(1, 1), Paragraph(stats, _st(9, GREY)), Spacer(1, 2.2 * mm),
                 _p(t["exercices"].get(x["id"], ""), 10.2, lead=1.42)]
        answers = [a for a in x.get("reponses") or [] if isinstance(a, list)]
        if answers:
            rows = [[Paragraph(rich("Réponse fausse", 8), _st(8, SOFT)),
                     Paragraph(rich("Attendu (sa variante)", 8), _st(8, SOFT)),
                     Paragraph("Élèves", _st(8, SOFT, alignment=2))]]
            rows += [[Paragraph(rich(_tex(w), 9.2), _st(9.2)), Paragraph(rich(_tex(a), 9.2), _st(9.2, GREY)),
                      Paragraph(f"<b>{c}</b>", _st(9.2, alignment=2))] for w, a, c in answers]
            tbl = _box(rows, [right_w * 0.45, right_w * 0.4, right_w * 0.15],
                       [("LINEBELOW", (0, 0), (-1, -2), 0.5, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")],
                       pad=(0, 0, 1.6 * mm, 1.6 * mm))
            right += [Spacer(1, 2.5 * mm), tbl]
        if png:
            from reportlab.lib.utils import ImageReader
            iw, ih = ImageReader(io.BytesIO(png)).getSize()
            h = min(img_w * ih / iw, 110 * mm)
            picture = _box([[Image(io.BytesIO(png), width=h * iw / ih, height=h)]], [img_w],
                           [("BOX", (0, 0), (-1, -1), 0.5, LINE), ("ROUNDEDCORNERS", [4, 4, 4, 4])],
                           pad=(0, 0, 0, 0))
            inner = _bare([[picture, "", right]], [img_w, 5 * mm, right_w])
        else:
            inner = _bare([[right]], [right_w])
        story += [KeepTogether([_card(inner), Spacer(1, 2.5 * mm)])]

    if r.get("consignes"):
        counts = f"{NBSP}{NBSP}·{NBSP}{NBSP}".join(
            f"{rich(k, 9)}{NBSP}: <b>{rich(_plural(v), 9)}</b>" for k, v in r["consignes"].items())
        body = [Paragraph("Consignes mal lues", fiche.ParagraphStyle(
                    "c", fontName=fiche.SANS_BOLD, fontSize=11, leading=14, textColor=INK)),
                Spacer(1, 1), Paragraph(counts, _st(9, GREY))]
        if t.get("consignes"):
            body += [Spacer(1, 1.5 * mm), _p(t["consignes"], 10.2)]
        story += [Spacer(1, 1 * mm), KeepTogether([_card(body)])]

    pages = {"n": 0}

    def footer(c, doc):
        pages["n"] = doc.page
        c.setStrokeColor(LINE)
        c.setLineWidth(0.5)
        c.line(M, 11.5 * mm, W - M, 11.5 * mm)
        c.setFont(fiche.SANS, 7.8)
        c.setFillColor(GREY)
        c.drawString(M, 8 * mm, f"{title} · bilan de l’évaluation")
        c.drawRightString(W - M, 8 * mm, f"page {doc.page}")
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=M, rightMargin=M, topMargin=M, bottomMargin=17 * mm,
                      title="Bilan de l’évaluation").build(story, onFirstPage=footer, onLaterPages=footer)
    return pages["n"]
