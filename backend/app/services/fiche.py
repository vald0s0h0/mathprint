"""Appréciation « fiche » : l'appréciation imprimée de chaque élève (option « texte
imprimé » de la fenêtre Appréciations).

Simple et structurée, la même pour toute la classe :

- les ERREURS DU LOT : les erreurs types de la taxonomie fermée que les cartes du
  devoir permettent d'observer (microcorrection.error_targets), rangées par nombre
  d'élèves qui les font, au plus MAX_ERRORS. Un seul appel au rédacteur pour tout le
  lot leur donne un titre et une règle en langage simple (`lot_payload`,
  `check_lot`) ; la liste est gardée sur le devoir (class_appreciation_json
  ["erreurs_lot"]) et sert aussi au bilan du professeur (services.bilan_prof) ;
- pour chaque copie (`copy_facts`, sans LLM) : le statut de chaque erreur du lot —
  faite, en partie (faite ici, évitée là), évitée, pas observée — avec les numéros
  d'exercice DE CETTE COPIE (l'ordre des cartes change d'une copie à l'autre), les
  autres exercices faux, les consignes mal lues ;
- le rédacteur écrit seulement des textes très courts (`SYSTEM`) : introduction, une
  phrase par erreur faite, une par autre exercice faux, consignes, conclusion.
  `check_copy` refuse un numéro d'exercice absent de la fiche, une hésitation
  (« peut-être »), des points perdus, du LaTeX ;
- `draw_page` met la fiche en page : en-tête et note, cartes d'erreurs au statut
  lisible même en noir et blanc (coche, croix), autres exercices, consignes,
  « Pour le prochain devoir ».

L'écriture manuscrite garde la lettre en paragraphes (services.appreciation) : une
fiche en cartes ne s'écrit pas à la main.
"""
from __future__ import annotations

import html
import re
from collections import Counter

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Paragraph
from sqlalchemy.orm import Session

from . import appreciation

MAX_ERRORS = 5
PHRASE_MAX_WORDS = 32          # « 22 mots au plus » demandés ; marge pour les nombres
INTRO_MAX_WORDS = 60
MAX_OTHERS = 3                 # autres exercices faux, hors de la liste, sur la fiche
FICHE_FORMAT = "fiche"

STATUTS = ("faite", "en_partie", "evitee", "absente")


def closed(code: str | None) -> bool:
    """Une erreur de la taxonomie fermée : ni « autre », ni habitude de réponse."""
    return bool(code) and code != "autre" and not str(code).startswith("comptage.")


def _lettres_une(n: int) -> str:
    from . import lettres
    return "une" if n == 1 else lettres.en_lettres(n)


# ------------------------------------------------------------------ lecture d'une copie

def scan_copy(db: Session, copy) -> dict:
    """Ce que la copie dit des erreurs types, sans LLM : {seqs, faite{code: [exercice]},
    evitee{code: [n°]}, cible{code: [n°]}, autres[exercice], consignes[str]}."""
    from ..models import StudentResponse
    from .microcorrection import error_targets
    from .pipeline import effective_reading
    rows = appreciation._copy_rows(db, copy)
    out = {"seqs": sorted(i.sequence for i, _r in rows), "faite": {}, "evitee": {}, "cible": {},
           "autres": [], "consignes": [], "reussis": [i.sequence for i, r in rows if r.success_ratio >= 1],
           "total": len(rows)}
    for item, res in rows:
        targets = {t for t in error_targets(item) if closed(t)}
        for t in sorted(targets):
            out["cible"].setdefault(t, []).append(item.sequence)
        if res.success_ratio >= 1:
            for t in sorted(targets):
                out["evitee"].setdefault(t, []).append(item.sequence)
            continue
        unreadable = appreciation.unreadable_units(db, item)
        entry, found = appreciation._wrong_entry(db, item, res, precise=False)
        codes = list(dict.fromkeys(d["code"] for d in found if closed(d["code"])))
        for code in codes:
            own = [d["texte"] for d in found if d["code"] == code and d["source"] == "prevue" and d["texte"]]
            e = {"numero": item.sequence, "exercice": appreciation._plain(item.statement, 90)}
            for k in ("ecrit", "attendu", "invraisemblable", "donnees_figure", "analyse_du_correcteur"):
                if entry.get(k):
                    e[k] = entry[k]
            if own:
                e["cause_certaine"] = own[:2]
            out["faite"].setdefault(code, []).append(e)
        if not codes and not unreadable:
            e = {"numero": item.sequence, "exercice": appreciation._plain(item.statement, 90)}
            for k in ("ecrit", "attendu", "cause_certaine", "invraisemblable", "donnees_figure",
                      "analyse_du_correcteur", "methode"):
                if entry.get(k):
                    e[k] = entry[k]
            out["autres"].append(e)
        # consignes mal lues, avec le numéro de l'exercice
        if unreadable:
            out["consignes"].append(f"exercice {item.sequence} : réponse illisible")
            continue
        resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
        if resp is None:
            continue
        if item.response_type == "matching":
            reading = effective_reading(db, resp.zone_id) if resp.zone_id else None
            pairs = (reading.raw_json or {}).get("pairs") if reading else None
            pairs = resp.selected_pairs or [] if pairs is None else pairs
            extra = len({tuple(p) for p in pairs}) - len((item.expected_json or {}).get("pairs") or [])
            if extra > 0:
                out["consignes"].append(f"exercice {item.sequence} : {_lettres_une(extra)} "
                                        f"lien{'s' if extra > 1 else ''} en trop")
        elif item.response_type in ("qcm_single", "qcm_multiple"):
            extra = (len(set(resp.selected_choices or []))
                     - len((item.expected_json or {}).get("correct") or []))
            if extra > 0:
                out["consignes"].append(f"exercice {item.sequence} : {_lettres_une(extra)} "
                                        f"case{'s' if extra > 1 else ''} cochée{'s' if extra > 1 else ''} en trop")
    return out


def status_of(scan: dict, code: str) -> str:
    faite, evitee = scan["faite"].get(code), scan["evitee"].get(code)
    if faite and evitee:
        return "en_partie"
    return "faite" if faite else "evitee" if evitee else "absente"


# ------------------------------------------------------------------ erreurs du lot

def lot_ranking(db: Session, copies) -> list[tuple[str, int]]:
    """Les erreurs types que le devoir permet d'observer, la plus faite d'abord :
    [(code, nombre d'élèves qui la font)], au plus MAX_ERRORS."""
    committed, targeted = Counter(), Counter()
    for copy in copies:
        scan = scan_copy(db, copy)
        committed.update(scan["faite"].keys())
        targeted.update(scan["cible"].keys())
    codes = sorted(targeted, key=lambda k: (-committed[k], -targeted[k], k))[:MAX_ERRORS]
    return [(code, committed[code]) for code in codes]


SYSTEM_LOT = (
    "Tu prépares, pour un devoir corrigé, la liste des erreurs à connaître, imprimée sur "
    "l'appréciation de chaque élève. Pour chaque erreur (libellé de la taxonomie, "
    "aide-mémoire), écris :\n"
    "- titre : l'erreur en langage simple, pour un élève de collège, 3 à 7 mots, "
    "commençant par un verbe à l'infinitif (ex. « Oublier la racine carrée »). Pas de jargon.\n"
    "- regle : la règle à retenir, une phrase de 15 mots au plus, mots simples, au présent. "
    "Elle dit QUOI FAIRE pour éviter l'erreur, concrètement (quand utiliser quoi, quel geste "
    "faire) ; pas une définition abstraite. Pas de LaTeX : écris les carrés avec ² (AB²).\n"
    'JSON strict : {"erreurs":[{"id":"E1","titre":str,"regle":str}]}')


def lot_payload(ranking: list[tuple[str, int]], subject: str = "math") -> dict:
    from . import aides, need_groups
    return {"erreurs": [{"id": f"E{i + 1}", "libelle": need_groups.error_label(code, subject),
                         "aide": aides.aide(code, subject)} for i, (code, _n) in enumerate(ranking)]}


def check_lot(raw, ranking: list[tuple[str, int]]) -> tuple[list[dict] | None, str]:
    """([{id, code, titre, regle, classe}], "") ou (None, motif)."""
    rows = {str((r or {}).get("id") or "").strip().upper(): r
            for r in ((raw or {}).get("erreurs") if isinstance(raw, dict) else None) or []
            if isinstance(r, dict)}
    out = []
    for i, (code, n) in enumerate(ranking):
        key = f"E{i + 1}"
        row = rows.get(key) or {}
        titre = " ".join(str(row.get("titre") or "").split())
        regle = " ".join(str(row.get("regle") or row.get("règle") or "").split())
        if not titre or not regle:
            return None, f"{key} sans titre ou sans règle"
        if len(titre.split()) > 10 or len(regle.split()) > 26:
            return None, f"{key} trop long"
        if "$" in titre + regle:
            return None, "LaTeX"
        out.append({"id": key, "code": code, "titre": titre.rstrip("."), "regle": regle, "classe": n})
    return out, ""


def lot_errors(db: Session, assessment, copies=None) -> list[dict] | None:
    """La liste du devoir : celle gardée sur le devoir ; [] si le devoir ne permet
    d'observer aucune erreur type (rien à rédiger) ; None tant qu'elle attend le
    rédacteur."""
    from ..models import Copy
    saved = (assessment.class_appreciation_json or {}).get("erreurs_lot")
    if isinstance(saved, list):
        return saved
    if copies is None:
        copies = db.query(Copy).filter_by(assessment_id=assessment.id, status="finalized").all()
    return [] if not lot_ranking(db, copies) else None


# ------------------------------------------------------------------ fiche d'une copie

def copy_facts(db: Session, copy, assessment, lot: list[dict]) -> tuple[dict, dict]:
    """(fiche lue par le rédacteur, aucun nom ; données de mise en page)."""
    from . import lettres, scoring
    scan = scan_copy(db, copy)
    when = scoring.assessment_date(assessment, copy)
    when = when.replace(tzinfo=None) if when and when.tzinfo else when
    prof = appreciation._profile(db, copy, when)
    note = prof.pop("_note", None)
    full = len(scan["reussis"])
    facts: dict = {"note": prof.get("note"), "registre": prof["registre"],
                   "felicitations": prof["felicitations"], "historique": prof.get("historique"),
                   "reussis": (f"{lettres.en_lettres(full)} exercice{'s' if full > 1 else ''} sur "
                               f"{lettres.en_lettres(scan['total'])}"),
                   "exercices_reussis": scan["reussis"], "erreurs": []}
    for e in lot:
        item = {"id": e["id"], "titre": e["titre"], "statut": status_of(scan, e["code"])}
        if scan["faite"].get(e["code"]):
            item["faite"] = scan["faite"][e["code"]][:2]
        if scan["evitee"].get(e["code"]):
            item["evitee_aux_exercices"] = scan["evitee"][e["code"]]
        facts["erreurs"].append(item)
    if scan["autres"]:
        facts["autres_exercices_faux"] = scan["autres"][:MAX_OTHERS]
    if scan["consignes"]:
        facts["consignes"] = scan["consignes"]
    layout = {"note": note, "seqs": scan["seqs"],
              "faite": {e["id"]: [x["numero"] for x in scan["faite"].get(e["code"], [])] for e in lot},
              "evitee": {e["id"]: scan["evitee"].get(e["code"], []) for e in lot}}
    return {k: v for k, v in facts.items() if v not in (None, [], "")} | {"erreurs": facts["erreurs"]}, layout


SYSTEM = (
    "Tu écris l'appréciation d'une copie de mathématiques (collège), pour l'élève, en le "
    "tutoyant. Elle est imprimée sous forme de fiche : une introduction, puis la liste des "
    "erreurs du devoir (la même liste pour toute la classe, déjà imprimée avec leur titre, "
    "leur statut, les numéros d'exercice et la règle à retenir), puis une conclusion. Tu "
    "écris seulement les textes. Français simple, phrases courtes, aucun jargon.\n\n"
    "Champs à écrire :\n"
    "- introduction : une ou deux phrases courtes. Ce qui est réussi (reussis), sans redire "
    "la note. Si felicitations est faux, ne félicite pas : constate simplement.\n"
    "- erreurs : pour chaque id (E1…), UNE phrase très courte, 22 mots au plus.\n"
    "  Le statut et les numéros sont déjà imprimés sur l'étiquette de la carte : ne les "
    "redis pas en tête de phrase (pas de « Évitée à… », « Faite à… »).\n"
    "  · statut faite : commence par « À l'exercice 6, tu… » et dis ce qui s'est passé : ce "
    "que l'élève a écrit et pourquoi c'est faux (cause_certaine est prouvée ; sinon "
    "analyse_du_correcteur). La règle est imprimée sous ta phrase : ne la répète pas.\n"
    "  · statut en_partie : comme faite, sur l'exercice où elle est faite.\n"
    "  · statut evitee : chaîne vide (l'étiquette suffit).\n"
    "  · statut absente : chaîne vide.\n"
    "- autres : pour chaque exercice de autres_exercices_faux (faux, hors de la liste), UNE "
    "phrase très courte, 22 mots au plus, clé = son numéro (déjà imprimé devant ta phrase : "
    "ne le répète pas) : ce que l'élève a écrit et pourquoi c'est faux (une valeur "
    "impossible se dit impossible, avec la donnée de la figure qui le montre). Sans "
    "autres_exercices_faux : objet vide.\n"
    "- consignes : si la fiche a « consignes », une phrase courte qui les dit avec le numéro "
    "d'exercice ; sinon chaîne vide.\n"
    "- conclusion : une ou deux phrases courtes : la chose la plus importante à travailler "
    "(la première erreur faite de la liste), puis un encouragement simple et sincère.\n\n"
    "Règles :\n"
    "- Les numéros d'exercice changent d'une copie à l'autre : n'utilise QUE ceux de cette "
    "fiche, sous la forme « exercice 6 » ou « exercices 2 et 5 ». Tu peux ajouter un mot "
    "pour situer (« l'exercice 6, la toiture »).\n"
    "- La cause est connue : jamais « peut-être », « sans doute », « probablement ».\n"
    "- Ne parle jamais de points perdus.\n"
    "- Ne donne pas le résultat attendu d'un exercice faux, sauf registre simple.\n"
    "- Registre simple : mots très simples, 12 mots par phrase au plus. Registre precis : tu "
    "peux être plus technique.\n"
    "- Mets en gras (**…**) au plus un mot-clé par phrase : ce qu'il faut retenir. Pas de "
    "LaTeX, pas de $ ; écris les carrés avec ² (AB²) et la racine avec √.\n\n"
    "Tu reçois plusieurs fiches dans {\"copies\":[...]}. Rends une entrée par fiche reçue. "
    'JSON strict : {"copies":[{"id":"c1","introduction":str,"erreurs":{"E1":str,…},'
    '"autres":{"6":str,…},"consignes":str,"conclusion":str}]}')

_EXERCISE_NUMBERS = re.compile(r"\bexercices?\s+((?:n°\s*)?\d+(?:\s*(?:,|et)\s*\d+)*)", re.I)


def _numbers_in(text: str) -> list[set[int]]:
    return [{int(x) for x in re.findall(r"\d+", m.group(1))} for m in _EXERCISE_NUMBERS.finditer(text)]


def _clean(text) -> str:
    return " ".join(str(text or "").replace(" ", " ").split())


def check_copy(row, facts: dict, layout: dict, *, names: list[str] | None = None) -> tuple[dict | None, str]:
    """(textes, "") ou (None, motif). Un numéro d'exercice hors de la fiche, une
    hésitation, des points perdus, du LaTeX : refusé (le texte est redemandé)."""
    if not isinstance(row, dict):
        return None, "fiche oubliée par le rédacteur"
    out = {"introduction": _clean(row.get("introduction")), "conclusion": _clean(row.get("conclusion")),
           "consignes": _clean(row.get("consignes")) if facts.get("consignes") else "",
           "erreurs": {}, "autres": {}}
    if not out["introduction"] or not out["conclusion"]:
        return None, "introduction ou conclusion vide"
    if len(out["introduction"].split()) > INTRO_MAX_WORDS or len(out["conclusion"].split()) > INTRO_MAX_WORDS:
        return None, "introduction ou conclusion trop longue"
    errors = row.get("erreurs") if isinstance(row.get("erreurs"), dict) else {}
    for e in facts.get("erreurs") or []:
        text = _clean(errors.get(e["id"]))
        if e["statut"] in ("evitee", "absente"):
            text = ""                       # l'étiquette suffit
        elif not text:
            return None, f"{e['id']} sans phrase"
        if len(text.split()) > PHRASE_MAX_WORDS:
            return None, f"{e['id']} trop longue"
        allowed = set(layout["faite"].get(e["id"], [])) | set(layout["evitee"].get(e["id"], []))
        for got in _numbers_in(text):
            if not got <= allowed:
                return None, f"{e['id']} : exercice {sorted(got - allowed)} hors de la fiche"
        out["erreurs"][e["id"]] = text
    others = row.get("autres") if isinstance(row.get("autres"), dict) else {}
    for e in facts.get("autres_exercices_faux") or []:
        key = str(e["numero"])
        text = _clean(others.get(key))
        if not text:
            return None, f"exercice {key} (autre) sans phrase"
        if len(text.split()) > PHRASE_MAX_WORDS:
            return None, f"exercice {key} (autre) trop long"
        # le numéro est imprimé devant la phrase : « Exercice 6 : » repris en tête est retiré
        text = re.sub(rf"^(?:À l['’])?[Ee]xercice\s+{key}\s*[:,]\s*", "", text)
        text = text[:1].upper() + text[1:]
        for got in _numbers_in(text):
            if got != {e["numero"]}:
                return None, f"exercice {key} (autre) : mauvais numéro"
        out["autres"][key] = text
    seqs = set(layout.get("seqs") or [])
    for part in (out["introduction"], out["conclusion"], out["consignes"]):
        for got in _numbers_in(part):
            if not got <= seqs:
                return None, f"exercice {sorted(got - seqs)} inexistant"
    whole = " ".join([out["introduction"], out["conclusion"], out["consignes"],
                      *out["erreurs"].values(), *out["autres"].values()])
    if appreciation._HEDGE.search(whole):
        return None, "hésitation (« peut-être »)"
    if appreciation._POINTS_LOST.search(whole):
        return None, "points perdus annoncés"
    if "$" in whole or "\\" in whole:
        return None, "LaTeX dans le texte"
    if not facts.get("felicitations") and re.search(r"\b(bravo|félicitations|excellent)\b", whole, re.I):
        return None, "félicitations sous la moyenne"
    if appreciation.name_in(whole, names):
        return None, "nom de l'élève dans le texte"
    return out, ""


def build(facts: dict, layout: dict, texts: dict, lot: list[dict], devoir: str) -> dict:
    """La fiche gardée sur la copie (appreciation_json["detail"]["fiche"]) : tout ce
    qu'il faut pour la mettre en page, sans relire la base."""
    statuts = {e["id"]: e["statut"] for e in facts.get("erreurs") or []}
    return {
        "devoir": devoir, "note": layout.get("note"),
        "introduction": texts["introduction"], "conclusion": texts["conclusion"],
        "consignes": texts.get("consignes") or "",
        "erreurs": [{"n": i + 1, "titre": e["titre"], "regle": e["regle"],
                     "statut": statuts.get(e["id"], "absente"),
                     "faite": layout["faite"].get(e["id"], []), "evitee": layout["evitee"].get(e["id"], []),
                     "texte": texts["erreurs"].get(e["id"], "")} for i, e in enumerate(lot)],
        "autres": [{"numero": int(k), "texte": v} for k, v in texts.get("autres", {}).items()],
    }


LABELS = {"faite": "À retravailler", "en_partie": "En partie", "evitee": "Évitée", "absente": "Pas observée"}


def nums(ns) -> str:
    ns = sorted(ns)
    if not ns:
        return ""
    return str(ns[0]) if len(ns) == 1 else ", ".join(map(str, ns[:-1])) + " et " + str(ns[-1])


def where(e: dict) -> str:
    if e["statut"] == "faite":
        return f"ex. {nums(e['faite'])}"
    if e["statut"] == "en_partie":
        return f"faite ex. {nums(e['faite'])} · évitée ex. {nums(e['evitee'])}"
    if e["statut"] == "evitee":
        return f"ex. {nums(e['evitee'])}"
    return ""


def paragraphs_of(fiche: dict) -> list[str]:
    """La fiche en paragraphes de texte simple : lue dans Affiner, comptée par la
    fenêtre Appréciations."""
    plain = lambda t: str(t or "").replace("**", "")
    out = [plain(fiche["introduction"])]
    for e in fiche.get("erreurs") or []:
        status = LABELS[e["statut"]] + (f" ({where(e)})" if where(e) else "")
        out.append(f"{e['n']}. {e['titre']} : {status}." + (f" {plain(e['texte'])}" if e.get("texte") else ""))
    for o in fiche.get("autres") or []:
        out.append(f"Exercice {o['numero']} : {plain(o['texte'])}")
    if fiche.get("consignes"):
        out.append(plain(fiche["consignes"]))
    out.append(plain(fiche["conclusion"]))
    return [p for p in out if p.strip()]


# ------------------------------------------------------------------ mise en page

PAGE_W, PAGE_H = A4
M = 17 * mm
INK = HexColor("#1f2430")
GREY = HexColor("#6b7280")
LINE = HexColor("#d9dce1")
RED, AMBER, GREEN, NEUTRAL = HexColor("#b02c38"), HexColor("#b7791f"), HexColor("#2f7d4f"), HexColor("#8a8f98")
COLORS = {  # couleur, fond, symboles (✔ coche, ✘ croix) : lisible sans couleur
    "faite": (RED, HexColor("#fbeef0"), "x"),
    "en_partie": (AMBER, HexColor("#fdf5e6"), "vx"),
    "evitee": (GREEN, HexColor("#edf7f1"), "v"),
    "absente": (NEUTRAL, HexColor("#f4f5f7"), ""),
}
SIZES = (12, 11.5, 11, 10.5, 10, 9.5, 9)
SANS, SANS_MEDIUM, SANS_BOLD, SERIF = "FicheSans", "FicheSans-Medium", "FicheSans-Bold", "FicheSerif"
_FONTS_READY = False


def fonts() -> None:
    """Fira Sans et DM Serif Display (assets/fonts), enregistrées une fois."""
    global _FONTS_READY
    if _FONTS_READY:
        return
    from pathlib import Path

    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase.ttfonts import TTFont
    folder = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    pdfmetrics.registerFont(TTFont(SANS, str(folder / "FiraSans-Regular.ttf")))
    pdfmetrics.registerFont(TTFont(SANS_MEDIUM, str(folder / "FiraSans-Medium.ttf")))
    pdfmetrics.registerFont(TTFont(SANS_BOLD, str(folder / "FiraSans-SemiBold.ttf")))
    pdfmetrics.registerFont(TTFont(SERIF, str(folder / "DMSerifDisplay-Regular.ttf")))
    for italic in (0, 1):
        addMapping(SANS, 0, italic, SANS)
        addMapping(SANS, 1, italic, SANS_BOLD)
    _FONTS_READY = True


def rich(text) -> str:
    """Texte du rédacteur pour un Paragraph : échappé, **gras** rendu, sans LaTeX."""
    t = str(text or "").replace(" ", " ")
    t = re.sub(r"\$([^$]*)\$", lambda m: m.group(1).replace("^2", "²").replace("\\sqrt", "√")
               .replace("{", "").replace("}", ""), t)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(t, quote=False))


def style(size, color=INK, lead=1.32, **kw) -> ParagraphStyle:
    return ParagraphStyle("fiche", fontName=SANS, fontSize=size, leading=size * lead, textColor=color, **kw)


def _para(c, text, x, y, w, st) -> float:
    p = Paragraph(text, st)
    _w, h = p.wrap(w, 10_000)
    if c is not None:
        p.drawOn(c, x, y - h)
    return h


def _symbols(c, x, base, size, symbols, color) -> float:
    """Coche et croix tracées (aucune police ne les garantit)."""
    k = size * 0.62
    c.setLineWidth(1.3)
    c.setStrokeColor(color)
    c.setLineCap(1)
    for s in symbols:
        if s == "v":
            c.line(x, base + k * 0.5, x + k * 0.35, base + k * 0.1)
            c.line(x + k * 0.35, base + k * 0.1, x + k, base + k)
        else:
            c.line(x + 0.5, base + 0.3, x + k - 0.5, base + k - 0.3)
            c.line(x + 0.5, base + k - 0.3, x + k - 0.5, base + 0.3)
        x += size * 0.95
    return x


def _pill(c, x_right, y_top, label, color, fill, symbols, size=8.6) -> tuple[float, float]:
    tw = pdfmetrics.stringWidth(label, SANS_MEDIUM, size)
    sw = len(symbols) * size * 0.95
    w = tw + sw + (5 if symbols else 0) + 12
    h = size + 7
    if c is not None:
        x = x_right - w
        c.setFillColor(fill)
        c.setStrokeColor(color)
        c.setLineWidth(0.8)
        c.roundRect(x, y_top - h, w, h, h / 2, stroke=1, fill=1)
        cx = _symbols(c, x + 6, y_top - h + 4.2, size, symbols, color)
        c.setFillColor(color)
        c.setFont(SANS_MEDIUM, size)
        c.drawString(cx + (5 if symbols else 0), y_top - h + 4.4, label)
    return w, h


def _card(c, y, e, size) -> float:
    color, fill, symbols = COLORS[e["statut"]]
    label = LABELS[e["statut"]] + (f" · {where(e)}" if where(e) else "")
    pad, inner_x = 3.2 * mm, M + 10 * mm
    pw, ph = _pill(None, 0, 0, label, color, fill, symbols)
    full_w = PAGE_W - M - inner_x - pad
    title_w = full_w - pw - 4 * mm
    under = title_w < 55 * mm               # étiquette longue : sous le titre
    if under:
        title_w = full_w
    title = f"<b>{rich(e['titre'])}</b>"
    t_h = _para(None, title, 0, 0, title_w, style(size + 1.2))
    parts = []
    if e.get("texte"):
        parts.append((rich(e["texte"]), style(size)))
    if e["statut"] != "evitee" and e.get("regle"):
        parts.append((f"<b>À retenir :</b> {rich(e['regle'])}", style(size - 1, GREY)))
    heights = [_para(None, t, 0, 0, full_w, st) for t, st in parts]
    head = max(t_h, ph) + (ph + 2 if under else 0)
    h = pad + head + sum(heights) + 1.6 * len(parts) + pad
    if c is not None:
        c.setFillColor(fill if e["statut"] != "absente" else white)
        c.setStrokeColor(LINE if e["statut"] == "absente" else color)
        c.setLineWidth(0.7)
        c.roundRect(M, y - h, PAGE_W - 2 * M, h, 3.2 * mm, stroke=1, fill=1)
        c.setFillColor(color)
        c.roundRect(M, y - h, 2.2 * mm, h, 1.1 * mm, stroke=0, fill=1)
        cy = y - pad - (size + 1.2) * 0.62
        c.circle(M + 6.6 * mm, cy, 2.7 * mm, stroke=0, fill=1)
        c.setFillColor(white)
        c.setFont(SANS_BOLD, 9)
        c.drawCentredString(M + 6.6 * mm, cy - 3.2, str(e["n"]))
        _para(c, title, inner_x, y - pad, title_w, style(size + 1.2))
        if under:
            _pill(c, inner_x + pw, y - pad - t_h - 2, label, color, fill, symbols)
        else:
            _pill(c, PAGE_W - M - pad, y - pad, label, color, fill, symbols)
        yy = y - pad - head - 1.6
        for (text, st), hh in zip(parts, heights):
            _para(c, text, inner_x, yy, full_w, st)
            yy -= hh + 1.6
    return h


def _note_text(note) -> str:
    if note is None:
        return ""
    half = round(float(note) * 2) / 2
    return (f"{int(half)}" if half.is_integer() else f"{half}".replace(".", ",")) + " / 20"


def _layout(c, fiche: dict, size: float, label: str) -> float:
    """Dessine (c) ou mesure (c None) la fiche ; retourne le y du bas."""
    y = PAGE_H - M
    if c is not None:
        c.setFillColor(INK)
        c.setFont(SERIF, 22)
        c.drawString(M, y - 20, "Appréciation")
        c.setFillColor(GREY)
        c.setFont(SANS, 9.5)
        sub = " · ".join(x for x in (fiche.get("devoir") or "", label) if x)
        c.drawString(M, y - 34, sub[:110])
        note = _note_text(fiche.get("note"))
        if note:
            c.setFillColor(INK)
            c.setFont(SANS_BOLD, 17)
            tw = pdfmetrics.stringWidth(note, SANS_BOLD, 17)
            c.setStrokeColor(INK)
            c.setLineWidth(1.1)
            c.roundRect(PAGE_W - M - tw - 16, y - 28, tw + 16, 26, 6, stroke=1, fill=0)
            c.drawString(PAGE_W - M - tw - 8, y - 21, note)
        c.setStrokeColor(LINE)
        c.setLineWidth(0.8)
        c.line(M, y - 42, PAGE_W - M, y - 42)
    y -= 42 + 5 * mm
    y -= _para(c, rich(fiche["introduction"]), M, y, PAGE_W - 2 * M, style(size + 0.8)) + 5 * mm
    errors = fiche.get("erreurs") or []
    if errors:
        if c is not None:
            c.setFillColor(INK)
            c.setFont(SANS_BOLD, size + 2.5)
            c.drawString(M, y - size - 2, f"Les {len(errors)} erreurs à connaître dans ce devoir"
                         if len(errors) > 1 else "L'erreur à connaître dans ce devoir")
            c.setFillColor(GREY)
            c.setFont(SANS, size - 1.5)
            c.drawRightString(PAGE_W - M, y - size - 2, "la même liste pour toute la classe")
        y -= size + 2 + 3.5 * mm
        for e in errors:
            y -= _card(c, y, e, size) + 2.2 * mm
    if fiche.get("autres"):
        y -= 2 * mm
        width = PAGE_W - 2 * M - 8 * mm
        lines = [f"<b>Exercice {o['numero']} :</b> {rich(o['texte'])}" for o in fiche["autres"]]
        h = sum(_para(None, line, 0, 0, width, style(size)) + 1.5 for line in lines) + size + 7 * mm
        if c is not None:
            c.setStrokeColor(INK)
            c.setLineWidth(0.7)
            c.setDash(2, 2)
            c.roundRect(M, y - h, PAGE_W - 2 * M, h, 3.2 * mm, stroke=1, fill=0)
            c.setDash()
            c.setFillColor(INK)
            c.setFont(SANS_BOLD, size + 0.5)
            c.drawString(M + 4 * mm, y - 4 * mm - size + 1, "Autres exercices à revoir")
        yy = y - 4 * mm - size - 2.5
        for line in lines:
            yy -= _para(c, line, M + 4 * mm, yy, width, style(size)) + 1.5
        y -= h + 2.2 * mm
    if fiche.get("consignes"):
        width = PAGE_W - 2 * M - 16 * mm
        h = _para(None, rich(fiche["consignes"]), 0, 0, width, style(size)) + size + 9 * mm
        if c is not None:
            c.setFillColor(COLORS["en_partie"][1])
            c.setStrokeColor(AMBER)
            c.setLineWidth(0.7)
            c.roundRect(M, y - h, PAGE_W - 2 * M, h, 3.2 * mm, stroke=1, fill=1)
            c.setFillColor(AMBER)
            c.circle(M + 6.2 * mm, y - 4 * mm - 4, 3.3 * mm, stroke=0, fill=1)
            c.setFillColor(white)
            c.setFont(SANS_BOLD, 11)
            c.drawCentredString(M + 6.2 * mm, y - 4 * mm - 7.8, "!")
            c.setFillColor(AMBER)
            c.setFont(SANS_BOLD, size + 0.5)
            c.drawString(M + 12 * mm, y - 4 * mm - size + 2, "Lis bien la consigne")
            _para(c, rich(fiche["consignes"]), M + 12 * mm, y - 4 * mm - size - 3, width, style(size))
        y -= h + 2.2 * mm
    y -= 2 * mm
    if c is not None:
        c.setStrokeColor(LINE)
        c.setLineWidth(0.8)
        c.line(M, y, PAGE_W - M, y)
        c.setFillColor(INK)
        c.setFont(SANS_BOLD, size + 1)
        c.drawString(M, y - 4 * mm - size + 1, "Pour le prochain devoir")
    y -= 4 * mm + size + 3
    y -= _para(c, rich(fiche["conclusion"]), M, y, PAGE_W - 2 * M, style(size + 0.8))
    return y


def fits(fiche: dict) -> bool:
    fonts()
    return _layout(None, fiche, SIZES[-1], "") >= M


def draw_page(c, fiche: dict, *, label: str = "") -> None:
    """Une fiche sur une page A4, à la plus grande taille de texte qui tient."""
    fonts()
    size = SIZES[-1]
    for size in SIZES:
        if _layout(None, fiche, size, label) >= M:
            break
    _layout(c, fiche, size, label)

