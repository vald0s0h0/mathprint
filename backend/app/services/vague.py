"""Commande `vague` (plan forge2 §10.2) : la correction par LLM, lancée à la main
depuis le Mac, sur abonnement.

    corriger  : les réponses écrites en attente (motif `llm_queued`, ou
                `llm_unavailable` laissé par l'ancien chemin api), regroupées par
                exercice : l'énoncé et le dossier du correcteur une fois, puis les
                réponses pseudonymisées de la classe, par paquets ; puis le
                diagnostic des réponses fausses imprévues (services.diagnostic) :
                l'erreur type de chacune, sans toucher à sa note ;
    apprecier : la phrase de synthèse des copies finalisées qui l'attendent ; puis,
                pour les appréciations demandées par le professeur depuis le menu
                du lot : la liste des erreurs du devoir (une fois par devoir,
                services.fiche), les appréciations de chaque copie (fiche imprimée,
                ou lettre manuscrite), et enfin le bilan du professeur de chaque
                devoir dont toutes les copies sont écrites (services.bilan_prof).

La vague tient en trois temps, qui se séparent pour relever aussi la file du NAS
(services.vague_distante) : `exporter_*` (côté base : paquets JSON, prompt déjà
composé, réponses pseudonymisées), `demander` (côté moteur, sans base), puis
`importer_paquet` (côté base : revalidation et écriture). La vague locale les
enchaîne en mémoire.

Chaque paquet est un appel neuf et court (services.cli_llm), validé puis écrit
par le MÊME chemin que l'ancien correcteur (llm_grader.apply_results : seuil de
confiance compris), puis enregistré aussitôt. Une vague interrompue reprend
donc là où elle s'est arrêtée : un paquet écrit n'est plus en attente, il n'est
jamais refait. `essai` montre les paquets sans appeler le moteur ni écrire.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Assessment, Copy, CopyResult, GradingDecision, ScanBatch, Student
from . import (appreciation, bilan_prof, cli_llm, diagnostic, fiche, forgetting, llm_grader,
               microcorrection, refine)

# budget annoncé au moteur : 2 lignes ≈ 100 caractères, 4 lignes ≈ 200. La
# mesure qui fait foi reste celle de la bande imprimée (microcorrection._fits).
CHARS_PER_LINE = 50
SYNTHESIS_MAX_WORDS = 30
SYNTHESIS_MAX_CHARS = 220

_TU_RE = re.compile(r"\b(tu|ton|ta|tes|toi|te)\b|\bt['’]", re.I)
_POSITION_RE = re.compile(
    r"\b(r[ée]ponse|proposition|choix|case|ligne|colonne|option|cellule|question)s?\s+"
    r"(n°\s*)?([A-H]|\d+)\b", re.I)
_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?(?:/\d+)?")

Ask = Callable[[str, str], object]


@dataclass
class Bilan:
    paquets: int = 0            # paquets écrits
    corrigees: int = 0          # réponses notées par le moteur
    renvoyees: int = 0          # réponses renvoyées au professeur (confiance, illisible)
    echecs: int = 0             # paquets en échec, restés en attente
    messages_refuses: int = 0   # micro-corrections refusées : la carte reprend la main
    syntheses: int = 0
    appreciations: int = 0      # appréciations détaillées écrites (verso)
    refusees: int = 0           # appréciations refusées à la validation, restées en attente
    bilans: int = 0             # bilans de classe écrits
    listes: int = 0             # listes des erreurs d'un devoir écrites (services.fiche)
    arret: str = ""             # vague arrêtée (moteur absent, fenêtre d'usage épuisée)
    lignes: list[str] = field(default_factory=list)

    def texte(self) -> str:
        out = [f"Paquets traités : {self.paquets}",
               f"Réponses corrigées : {self.corrigees}, renvoyées au professeur : {self.renvoyees}",
               f"Paquets en échec : {self.echecs}"]
        if self.messages_refuses:
            out.append(f"Micro-corrections refusées : {self.messages_refuses}")
        if self.syntheses:
            out.append(f"Synthèses rédigées : {self.syntheses}")
        if self.appreciations or self.refusees:
            out.append(f"Appréciations rédigées : {self.appreciations}"
                       + (f", refusées (à refaire) : {self.refusees}" if self.refusees else ""))
        if self.bilans:
            out.append(f"Bilans de classe rédigés : {self.bilans}")
        if self.arret:
            out.append(f"Vague arrêtée : {self.arret}")
        return "\n".join(out)


# Paquets rédigés par le moteur des appréciations (settings.appreciation_engine et
# appreciation_effort, réglés sur la machine qui appelle le moteur : le Mac).
REDACTION = ("apprecier_detail", "bilan_classe", "erreurs_lot")


def redacteur(paquet: dict | None, moteur: str = "") -> str:
    """Le moteur qui rédige ce paquet : celui des appréciations, ou celui de secours
    pour un paquet de textes déjà refusés plusieurs fois (`secours`)."""
    if (paquet or {}).get("secours") and settings.appreciation_secours_engine:
        return settings.appreciation_secours_engine
    return settings.appreciation_engine or moteur


def _row_key(value) -> str:
    """Identifiant d'une fiche tel que le rédacteur l'a rendu : « C1 », « c 1 » ou 1
    valent « c1 »."""
    key = re.sub(r"\s+", "", str(value or "")).lower()
    return f"c{key}" if key.isdigit() else key


def _row_paragraphs(row: dict | None):
    """Les paragraphes d'une fiche rendue. Le rédacteur écrit parfois « paragraphs »
    ou un seul « texte » au lieu de « paragraphes » : même contenu, accepté."""
    if not isinstance(row, dict):
        return None
    for key in ("paragraphes", "paragraphs"):
        if isinstance(row.get(key), list):
            return row[key]
    for key in ("texte", "text", "appreciation", "appréciation"):
        if isinstance(row.get(key), str) and row[key].strip():
            return [p for p in re.split(r"\n\s*\n|\n", row[key]) if p.strip()]
    return None


def _refus(data: dict) -> int:
    try:
        return int((data or {}).get("detail_refus") or 0)
    except (TypeError, ValueError):
        return 0


def _asker(moteur: str, ask: Ask | None) -> Ask:
    if ask:
        return ask

    def call(system: str, text: str, paquet: dict | None = None):
        if (paquet or {}).get("type") in REDACTION:
            return cli_llm.ask(redacteur(paquet, moteur), system, text,
                               effort=settings.appreciation_effort or "")
        return cli_llm.ask(moteur, system, text)
    call.par_paquet = True
    return call


# ------------------------------------------------------------------ corriger


def packets(tasks: list[llm_grader.Task], size: int) -> list[list[llm_grader.Task]]:
    """Paquets d'un seul exercice, de `size` réponses au plus. Une copie n'est
    jamais coupée en deux : chaque paquet s'écrit seul, sans dépendre d'un autre."""
    by_exercise: dict[str, list[llm_grader.Task]] = {}
    for task in tasks:
        by_exercise.setdefault(task.exercise_key, []).append(task)
    out: list[list[llm_grader.Task]] = []
    for group in by_exercise.values():
        current: list[llm_grader.Task] = []
        count = 0
        for task in group:
            if current and count + len(task.fields) > size:
                out.append(current)
                current, count = [], 0
            current.append(task)
            count += len(task.fields)
        if current:
            out.append(current)
    return out


def _payload(pairs: list[tuple[llm_grader.Task, llm_grader.Field]]) -> dict:
    payload = llm_grader._payload(pairs)
    for answer, (task, _field) in zip(payload["reponses"], pairs):
        if task.feedback_lines > 0:
            answer["message_max"] = task.feedback_lines * CHARS_PER_LINE
    return payload


def _rows(raw) -> dict[str, dict]:
    rows = raw.get("corrections") if isinstance(raw, dict) else raw
    return {str(r.get("id")): r for r in rows or [] if isinstance(r, dict)}


def _answer_tokens(expected: str) -> list[str]:
    """La réponse attendue, quand elle est assez simple pour être repérée dans
    un message : un nombre, une fraction ou un mot."""
    head = (expected or "").split(" (", 1)[0]
    out = []
    for part in head.split(" ou "):
        part = part.strip().strip("$").strip()
        if _NUMBER_RE.fullmatch(part) or re.fullmatch(r"[^\W\d_]{2,24}", part):
            out.append(part)
    return out


def check_message(text: str, lines: int, expected: str = "") -> tuple[str, str]:
    """(message retenu, motif du refus). Un refus rend la main au message prévu
    par la carte."""
    text = " ".join(str(text or "").split())
    if not text:
        return "", "vide"
    if lines <= 0:
        return "", "carte sans micro-correction"
    if len(text) > lines * CHARS_PER_LINE or not microcorrection._fits(text, lines):
        return "", "trop long"
    if not _TU_RE.search(text):
        return "", "pas de tutoiement"
    if _POSITION_RE.search(text):
        return "", "cite une lettre ou une position"
    for token in _answer_tokens(expected):
        pattern = (rf"(?<![\d,./]){re.escape(token)}(?![\d,/]|[.,]\d)" if token[0].isdigit()
                   or token[0] == "-" else rf"\b{re.escape(token)}\b")
        if re.search(pattern, text, re.I):
            return "", "donne la réponse"
    return text, ""


def _still_pending(db: Session, task: llm_grader.Task) -> bool:
    """Le professeur a pu noter la réponse pendant l'appel : sa note fait foi."""
    decision = db.get(GradingDecision, task.decision_id) if task.decision_id else None
    return bool(decision and decision.status == "review_pending"
                and decision.reason_code in llm_grader.PENDING_REASONS)


def _refresh(db: Session, assessment_id: str) -> None:
    """Ce que le pipeline fait après la correction LLM : audit, recomptage des
    revues, finalisation (résultats, journal d'erreurs, overlays) si plus rien
    n'attend le professeur."""
    from . import pipeline   # import tardif : le pipeline charge beaucoup de choses
    batch = (db.query(ScanBatch).filter_by(assessment_id=assessment_id)
             .order_by(ScanBatch.created_at.desc()).first())
    if batch is not None and batch.status in ("graded", "review_pending"):
        pipeline.after_llm_grading(db, batch)
    db.commit()


def _sig(f: llm_grader.Field) -> str:
    """Empreinte d'un champ : l'import refuse un paquet dont la base a changé."""
    return hashlib.sha1(f"{f.student}|{f.expected}|{f.bareme}".encode()).hexdigest()[:10]


def _pid(kind: str, parts: list) -> str:
    return kind[0] + "-" + hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]


def exporter_corriger(db: Session, *, devoir: str | None = None,
                      classe: str | None = None) -> list[dict]:
    """Les paquets à corriger, en JSON : prompt et texte composés (réponses
    pseudonymisées), plus de quoi retrouver et valider chaque champ à l'import."""
    tasks = llm_grader.pending_tasks(db, assessment_id=devoir, class_id=classe)
    out = []
    for pack in packets(tasks, max(1, int(settings.correction_batch_size))):
        pairs = [(task, f) for task in pack for f in task.fields]
        champs = []
        for i, (task, f) in enumerate(pairs):
            f.key = f"r{i + 1}"
            champs.append({"cle": f.key, "decision": task.decision_id,
                           "champ": next(j for j, g in enumerate(task.fields) if g is f),
                           "sig": _sig(f)})
        text = (json.dumps(_payload(pairs), ensure_ascii=False)
                + "\n\nRends uniquement le JSON {\"corrections\":[...]}, un objet par id reçu.")
        out.append({"id": _pid("corriger", [[c["decision"], c["champ"], c["sig"]] for c in champs]),
                    "type": "corriger", "devoir": pack[0].assessment_id,
                    "titre": f"{pack[0].statement[:60]!r} · {len(pairs)} réponse(s), "
                             f"devoir {pack[0].assessment_id}",
                    "system": llm_grader.system_prompt(pack[0].context, vague=True),
                    "text": text, "champs": champs})
    return out


def _filtrer(raw, gardes: set[str]):
    """Retire les réponses des champs devenus sans objet (le professeur les a notées)."""
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict) and str(r.get("id")) in gardes]
    if isinstance(raw, dict) and isinstance(raw.get("corrections"), list):
        return {**raw, "corrections": _filtrer(raw["corrections"], gardes)}
    return raw


def importer_corriger(db: Session, paquet: dict, raw, *, moteur: str,
                      log: Callable[[str], None], bilan: Bilan) -> None:
    """Valide la réponse du moteur et l'écrit, par le chemin de toujours. Tout
    vient de la base ; le paquet ne sert qu'à retrouver ses champs."""
    head = paquet.get("titre") or paquet.get("id")
    champs = paquet.get("champs")
    if not isinstance(champs, list) or not champs or not paquet.get("devoir"):
        bilan.echecs += 1
        log(f"{head} : paquet illisible")
        return
    by_decision = {t.decision_id: t for t in
                   llm_grader.pending_tasks(db, assessment_id=str(paquet["devoir"]))}
    pairs, seen = [], set()
    for c in champs:
        try:
            cle, dec, idx, sig = str(c["cle"]), c["decision"], int(c["champ"]), c["sig"]
        except (KeyError, TypeError, ValueError):
            bilan.echecs += 1
            log(f"{head} : champ illisible")
            return
        task = by_decision.get(dec)
        if task is None:
            continue    # plus en attente : déjà écrit, ou noté par le professeur
        if (not re.fullmatch(r"r\d{1,4}", cle) or cle in seen or not 0 <= idx < len(task.fields)
                or _sig(task.fields[idx]) != sig):
            bilan.echecs += 1
            log(f"{head} : paquet refusé (champ inconnu ou modifié depuis l'export)")
            return
        seen.add(cle)
        task.fields[idx].key = cle
        pairs.append((task, task.fields[idx]))
    if not pairs:
        log(f"{head} : déjà traité")
        return
    try:
        if len(pairs) < len(champs):
            raw = _filtrer(raw, seen)
        normalized = llm_grader._normalize_grading_response(raw, pairs)
    except ValueError as e:
        bilan.echecs += 1
        log(f"{head} : réponse refusée ({e})")
        return
    rows = _rows(raw)
    results = {r["id"]: r for r in normalized["corrections"]}
    for task, f in pairs:
        result = dict(results[f.key])
        result.pop("message_libre", None)   # ici le message est rédigé, pas libre
        written = rows.get(f.key, {}).get("message")
        if written and result["verdict"] != "juste":
            kept, why = check_message(written, task.feedback_lines, f.expected)
            if kept:
                result["message_redige"] = kept
            else:
                bilan.messages_refuses += 1
                log(f"  message refusé ({why}) : {str(written)[:80]!r}")
        f.result = result
        task.engine = moteur
    tasks = list({id(task): task for task, _f in pairs}.values())
    live = [task for task in tasks if _still_pending(db, task)]
    to_teacher = llm_grader.apply_results(db, live)
    db.commit()
    bilan.paquets += 1
    bilan.renvoyees += to_teacher
    bilan.corrigees += len(live) - to_teacher
    log(f"{head} : écrit ({len(live) - to_teacher} notée(s), {to_teacher} au professeur)")
    for assessment_id in dict.fromkeys(task.assessment_id for task in live if task.assessment_id):
        _refresh(db, assessment_id)


# ----------------------------------------------------------------- diagnostiquer

def exporter_diagnostiquer(db: Session, *, devoir: str | None = None,
                           classe: str | None = None) -> list[dict]:
    """Les réponses fausses imprévues, par paquets d'un même devoir."""
    entries = diagnostic.pending(db, assessment_id=devoir, class_id=classe)
    by_assessment: dict[str, list[dict]] = {}
    for entry in entries:
        by_assessment.setdefault(entry["assessment_id"], []).append(entry)
    size = max(1, int(settings.correction_batch_size))
    out = []
    for assessment_id, group in by_assessment.items():
        context = llm_grader.assessment_context(db, assessment_id)
        for start in range(0, len(group), size):
            pack = group[start:start + size]
            data, keys = diagnostic.payload(pack)
            if not keys:
                continue
            text = (json.dumps(data, ensure_ascii=False)
                    + "\n\nRends uniquement le JSON {\"diagnostics\":[...]}, un objet par id reçu.")
            out.append({"id": _pid("diagnostiquer", [[k["decision"], k["champ"], k["sig"]] for k in keys]),
                        "type": "diagnostiquer", "devoir": assessment_id,
                        "titre": f"diagnostic · {len(keys)} réponse(s) fausse(s) imprévue(s), devoir {assessment_id}",
                        "system": diagnostic.system_prompt(context), "text": text, "champs": keys})
    return out


def importer_diagnostiquer(db: Session, paquet: dict, raw, *, moteur: str,
                           log: Callable[[str], None], bilan: Bilan) -> None:
    """Revalide contre la base (réponse inchangée depuis l'export), puis écrit."""
    head = paquet.get("titre") or paquet.get("id")
    keys = paquet.get("champs")
    if not isinstance(keys, list) or not keys or not paquet.get("devoir"):
        bilan.echecs += 1
        log(f"{head} : paquet illisible")
        return
    entries = diagnostic.pending(db, assessment_id=str(paquet["devoir"]))
    _data, current = diagnostic.payload(entries)
    live = {(k["decision"], k["champ"]): k["sig"] for k in current}
    kept = [k for k in keys if live.get((k.get("decision"), k.get("champ"))) == k.get("sig")]
    if not kept:
        log(f"{head} : déjà traité")
        return
    try:
        wanted = {k["cle"] for k in kept}
        rows = raw.get("diagnostics") if isinstance(raw, dict) else raw
        rows = [r for r in rows or [] if isinstance(r, dict) and str(r.get("id")) in wanted]
        results = diagnostic.normalize({"diagnostics": rows}, kept)
    except (ValueError, TypeError, AttributeError) as e:
        bilan.echecs += 1
        log(f"{head} : réponse refusée ({e})")
        return
    coded = diagnostic.apply(db, entries, kept, results, engine=moteur)
    db.commit()
    bilan.paquets += 1
    log(f"{head} : {coded} erreur(s) nommée(s) sur {len(kept)}")


def demander(paquet: dict, call: Ask):
    """Le moteur sur un paquet exporté : aucune base. Lève CliError."""
    if getattr(call, "par_paquet", False):
        return call(paquet["system"], paquet["text"], paquet)
    return call(paquet["system"], paquet["text"])


def importer_paquet(db: Session, paquet: dict, raw, *, moteur: str = "haiku",
                    log: Callable[[str], None] = print, bilan: Bilan | None = None) -> Bilan:
    bilan = bilan or Bilan()
    fn = {"apprecier": importer_apprecier, "diagnostiquer": importer_diagnostiquer,
          "apprecier_detail": importer_detail, "bilan_classe": importer_bilan_classe,
          "erreurs_lot": importer_erreurs_lot}.get(
        paquet.get("type"), importer_corriger)
    fn(db, paquet, raw, moteur=moteur, log=log, bilan=bilan)
    return bilan


def _verifier_moteur(moteur: str, bilan: Bilan) -> bool:
    try:
        cli_llm.engine_cli(moteur)
    except cli_llm.CliError as e:
        bilan.arret = str(e)
        return False
    return True


def executer(db: Session, paquets: list[dict], *, moteur: str, essai: bool, ask: Ask | None,
             log: Callable[[str], None], bilan: Bilan) -> None:
    """Exporter -> demander -> importer, en mémoire, paquet par paquet."""
    if essai or not paquets:
        for n, p in enumerate(paquets, 1):
            log(f"[{n}/{len(paquets)}] {p['titre']}")
        return
    if ask is None and not _verifier_moteur(moteur, bilan):
        return
    call = _asker(moteur, ask)
    for n, p in enumerate(paquets, 1):
        head = f"[{n}/{len(paquets)}] {p['titre']}"
        try:
            raw = demander(p, call)
        except cli_llm.CliError as e:
            if e.stop:
                bilan.arret = str(e)
                log(f"{head} : arrêt ({e})")
                return
            bilan.echecs += 1
            log(f"{head} : échec ({e})")
            continue
        importer_paquet(db, {**p, "titre": head}, raw, moteur=moteur, log=log, bilan=bilan)


def corriger(db: Session, *, moteur: str = "haiku", devoir: str | None = None,
             classe: str | None = None, essai: bool = False, ask: Ask | None = None,
             log: Callable[[str], None] = print, bilan: Bilan | None = None) -> Bilan:
    bilan = bilan or Bilan()
    paquets = exporter_corriger(db, devoir=devoir, classe=classe)
    log(f"{sum(len(p['champs']) for p in paquets)} réponse(s) en attente, {len(paquets)} paquet(s).")
    executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    if not bilan.arret:
        paquets = exporter_diagnostiquer(db, devoir=devoir, classe=classe)
        if paquets:
            log(f"{sum(len(p['champs']) for p in paquets)} réponse(s) fausse(s) imprévue(s) à "
                f"diagnostiquer, {len(paquets)} paquet(s).")
            executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    return bilan


# ----------------------------------------------------------------- apprecier

_APPRECIER = (
    "\n\nTu reçois plusieurs copies dans {\"copies\":[...]}. Rends "
    "{\"syntheses\":[{\"id\":str,\"synthesis\":str}]}, un objet par copie reçue, "
    "en appliquant à chacune la règle ci-dessus."
)


def waiting_copies(db: Session, *, devoir: str | None = None,
                   classe: str | None = None) -> list[Copy]:
    q = db.query(Copy).filter(Copy.status == "finalized", Copy.appreciation_json.isnot(None))
    if devoir:
        q = q.filter(Copy.assessment_id == devoir)
    if classe:
        q = q.join(Assessment, Copy.assessment_id == Assessment.id).filter(
            Assessment.class_id == classe)
    return [c for c in q.order_by(Copy.assessment_id, Copy.id).all()
            if (c.appreciation_json or {}).get("synthesis_pending")]


def check_synthesis(text, student: Student) -> str | None:
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if len(text) > SYNTHESIS_MAX_CHARS or len(text.split()) > SYNTHESIS_MAX_WORDS:
        return None
    names = [w for w in re.split(r"\W+", student.name or "") if len(w) >= 3]
    if any(re.search(rf"\b{re.escape(w)}\b", text, re.I) for w in names):
        return None
    return text


def exporter_apprecier(db: Session, *, devoir: str | None = None,
                       classe: str | None = None) -> list[dict]:
    copies = waiting_copies(db, devoir=devoir, classe=classe)
    size = max(1, int(settings.correction_batch_size))
    out = []
    for i in range(0, len(copies), size):
        pack = copies[i:i + size]
        keys = {f"c{j + 1}": c for j, c in enumerate(pack)}
        payload = {"copies": [
            {"id": key, **appreciation.synthesis_payload(
                db.get(Student, c.student_id), (c.appreciation_json or {}).get("progress") or [],
                forgetting.due_competencies(db, c.student_id))}
            for key, c in keys.items()]}
        out.append({"id": _pid("apprecier", sorted(c.id for c in pack)), "type": "apprecier",
                    "devoir": pack[0].assessment_id,
                    "titre": f"{len(pack)} copie(s), devoir {pack[0].assessment_id}",
                    "system": appreciation.SYSTEM + _APPRECIER,
                    "text": json.dumps(payload, ensure_ascii=False),
                    "copies": {k: c.id for k, c in keys.items()}})
    return out


def importer_apprecier(db: Session, paquet: dict, raw, *, moteur: str,
                       log: Callable[[str], None], bilan: Bilan) -> None:
    head = paquet.get("titre") or paquet.get("id")
    ids = paquet.get("copies")
    if not isinstance(ids, dict) or not ids:
        bilan.echecs += 1
        log(f"{head} : paquet illisible")
        return
    waiting = {c.id: c for c in db.query(Copy).filter(
        Copy.id.in_([str(v) for v in ids.values()]), Copy.status == "finalized",
        Copy.appreciation_json.isnot(None)).all()
        if (c.appreciation_json or {}).get("synthesis_pending")}
    keys = {str(k): waiting[str(v)] for k, v in ids.items() if str(v) in waiting}
    if not keys:
        log(f"{head} : déjà traité")
        return
    rows = {str(r.get("id")): r for r in (raw.get("syntheses") if isinstance(raw, dict) else None) or []
            if isinstance(r, dict)}
    if not set(rows) >= set(keys) or not set(rows) <= {str(k) for k in ids}:
        bilan.echecs += 1
        log(f"{head} : réponse refusée (identifiants manquants ou inattendus)")
        return
    touched: set[str] = set()
    for key, copy in keys.items():
        text = check_synthesis(rows[key].get("synthesis"), db.get(Student, copy.student_id))
        if text is None:
            log(f"  synthèse refusée pour {key} : {str(rows[key].get('synthesis'))[:80]!r}")
            continue
        data = dict(copy.appreciation_json or {})
        data.pop("synthesis_pending", None)
        data["synthesis"] = text
        copy.appreciation_json = data
        result = db.query(CopyResult).filter_by(copy_id=copy.id).first()
        if result is not None:
            result.appreciation = text
        touched.add(copy.assessment_id)
        bilan.syntheses += 1
    for assessment_id in touched:
        batch = (db.query(ScanBatch).filter_by(assessment_id=assessment_id)
                 .order_by(ScanBatch.created_at.desc()).first())
        if batch is not None:
            refine.mark_changed(db, batch.id)   # l'overlay est à régénérer
    db.commit()
    bilan.paquets += 1
    log(f"{head} : écrit")


def apprecier(db: Session, *, moteur: str = "haiku", devoir: str | None = None,
              classe: str | None = None, essai: bool = False, ask: Ask | None = None,
              log: Callable[[str], None] = print, bilan: Bilan | None = None) -> Bilan:
    bilan = bilan or Bilan()
    paquets = exporter_apprecier(db, devoir=devoir, classe=classe)
    if paquets:
        log(f"{sum(len(p['copies']) for p in paquets)} synthèse(s) d'appréciation en attente, "
            f"{len(paquets)} paquet(s).")
        executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    if bilan.arret:
        return bilan
    paquets = exporter_erreurs_lot(db, devoir=devoir, classe=classe)
    if paquets:
        log(f"{len(paquets)} liste(s) des erreurs du devoir à rédiger.")
        executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    if bilan.arret:
        return bilan
    paquets = exporter_detail(db, devoir=devoir, classe=classe)
    log(f"{sum(len(p['copies']) for p in paquets)} appréciation(s) détaillée(s) en attente, "
        f"{len(paquets)} paquet(s).")
    executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    if bilan.arret:
        return bilan
    paquets = exporter_bilan_classe(db, devoir=devoir, classe=classe)
    if paquets:
        log(f"{len(paquets)} bilan(s) de classe à rédiger.")
        executer(db, paquets, moteur=moteur, essai=essai, ask=ask, log=log, bilan=bilan)
    return bilan


# ------------------------------------------------- appréciation détaillée (verso)

_DETAIL = (
    "\n\nTu reçois plusieurs fiches dans {\"copies\":[...]}. Rends "
    "{\"appreciations\":[{\"id\":str,\"paragraphes\":[str]}]}, une entrée par fiche reçue."
)
DETAIL_BATCH = 6


def _student_names(student: Student | None) -> list[str]:
    return [w for w in re.split(r"\W+", (student.name if student else "") or "") if len(w) >= 3]


def detail_waiting(db: Session, *, devoir: str | None = None,
                   classe: str | None = None) -> list[Copy]:
    q = db.query(Copy).filter(Copy.status == "finalized", Copy.appreciation_json.isnot(None))
    if devoir:
        q = q.filter(Copy.assessment_id == devoir)
    if classe:
        q = q.join(Assessment, Copy.assessment_id == Assessment.id).filter(
            Assessment.class_id == classe)
    return [c for c in q.order_by(Copy.assessment_id, Copy.id).all()
            if (c.appreciation_json or {}).get("detail_pending")]


def exporter_detail(db: Session, *, devoir: str | None = None,
                    classe: str | None = None) -> list[dict]:
    """Paquets de fiches d'un même devoir. La fiche voyage avec le paquet : l'import
    valide les formules contre elle, même quand il a lieu sur le NAS."""
    copies = detail_waiting(db, devoir=devoir, classe=classe)
    by_assessment: dict[str, list[Copy]] = {}
    for c in copies:
        by_assessment.setdefault(c.assessment_id, []).append(c)
    out = []
    from . import appreciation_job
    for assessment_id, group in by_assessment.items():
        assessment = db.get(Assessment, assessment_id)
        manuscrit = appreciation_job.options_of(assessment)["manuscrit"]
        # les copies refusées plusieurs fois partent seules au moteur de secours
        limit = max(1, settings.appreciation_secours_after)
        normal = [c for c in group if _refus(c.appreciation_json) < limit]
        rescue = [c for c in group if _refus(c.appreciation_json) >= limit]
        packs = ([(normal[i:i + DETAIL_BATCH], False) for i in range(0, len(normal), DETAIL_BATCH)]
                 + [(rescue[i:i + DETAIL_BATCH], True) for i in range(0, len(rescue), DETAIL_BATCH)])
        if not manuscrit:
            # fiche imprimée : la liste des erreurs du devoir d'abord (exporter_erreurs_lot)
            lot = fiche.lot_errors(db, assessment)
            if lot is None:
                continue
            for pack, secours in packs:
                keys = {f"c{j + 1}": c for j, c in enumerate(pack)}
                facts, layouts = {}, {}
                for k, c in keys.items():
                    facts[k], layouts[k] = fiche.copy_facts(db, c, assessment, lot)
                payload = {"copies": [{"id": k, **f} for k, f in facts.items()]}
                out.append({"id": _pid("apprecier_detail", sorted(c.id for c in pack)),
                            "type": "apprecier_detail", "format": fiche.FICHE_FORMAT,
                            "devoir": assessment_id, "secours": secours, "manuscrit": False,
                            "titre": (f"{len(pack)} appréciation(s), devoir {assessment_id}"
                                      + (" (moteur de secours)" if secours else "")),
                            "system": fiche.SYSTEM,
                            "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                            "copies": {k: c.id for k, c in keys.items()},
                            "faits": {k: json.dumps(f, ensure_ascii=False) for k, f in facts.items()},
                            "mises_en_page": layouts, "lot": lot, "devoir_titre": assessment.title or ""})
            continue
        for pack, secours in packs:
            keys = {f"c{j + 1}": c for j, c in enumerate(pack)}
            facts = {k: appreciation.detail_facts(db, c, assessment) for k, c in keys.items()}
            payload = {"copies": [{"id": k, **f} for k, f in facts.items()]}
            out.append({"id": _pid("apprecier_detail", sorted(c.id for c in pack)),
                        "type": "apprecier_detail", "devoir": assessment_id, "secours": secours,
                        "titre": (f"{len(pack)} appréciation(s), devoir {assessment_id}"
                                  + (" (moteur de secours)" if secours else "")),
                        "system": appreciation.system_detail(manuscrit) + _DETAIL,
                        "manuscrit": manuscrit,
                        "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                        "copies": {k: c.id for k, c in keys.items()},
                        "faits": {k: json.dumps(f, ensure_ascii=False) for k, f in facts.items()}})
    return out


def _publish_appreciations(db: Session, assessment_ids: set[str],
                           log: Callable[[str], None]) -> None:
    """Rend les PDF d'appréciations (versos, feuilles, bilan) sans toucher à
    l'overlay : ses marques n'ont pas changé, un lot déjà imprimé le reste."""
    from . import handwritten, overlay_queue
    for assessment_id in assessment_ids:
        assessment = db.get(Assessment, assessment_id)
        batch = overlay_queue.overlay_batch(db, assessment_id)
        if assessment is None or batch is None:
            continue
        try:
            from .pipeline import _copies_in_scan_order
            handwritten.publish(db, assessment, _copies_in_scan_order(db, batch, assessment_id))
        except Exception as e:      # jamais bloquant : le prochain rendu d'overlay les refera
            log(f"  appréciations non rendues en PDF ({type(e).__name__}: {e})")


def importer_detail(db: Session, paquet: dict, raw, *, moteur: str,
                    log: Callable[[str], None], bilan: Bilan) -> None:
    head = paquet.get("titre") or paquet.get("id")
    ids = paquet.get("copies")
    if not isinstance(ids, dict) or not ids:
        bilan.echecs += 1
        log(f"{head} : paquet illisible")
        return
    waiting = {c.id: c for c in db.query(Copy).filter(
        Copy.id.in_([str(v) for v in ids.values()]), Copy.status == "finalized",
        Copy.appreciation_json.isnot(None)).all()
        if (c.appreciation_json or {}).get("detail_pending")}
    keys = {str(k): waiting[str(v)] for k, v in ids.items() if str(v) in waiting}
    if not keys:
        log(f"{head} : déjà traité")
        return
    is_fiche = paquet.get("format") == fiche.FICHE_FORMAT
    listed = (raw.get("copies") or raw.get("appreciations")) if isinstance(raw, dict) else None
    rows = {_row_key(r.get("id")): r for r in listed or [] if isinstance(r, dict)}
    faits = paquet.get("faits") or {}
    touched: set[str] = set()
    for key, copy in keys.items():
        row = rows.get(_row_key(key))
        manuscrit = paquet.get("manuscrit", True) is not False
        names = _student_names(db.get(Student, copy.student_id))
        detail = None
        if is_fiche:
            paragraphs, reason = None, ""
            try:
                facts = json.loads(str(faits.get(key) or "{}"))
            except ValueError:
                facts = {}
            layout = (paquet.get("mises_en_page") or {}).get(key) or {}
            texts, reason = fiche.check_copy(row, facts, layout, names=names)
            if texts is not None:
                built = fiche.build(facts, layout, texts, paquet.get("lot") or [],
                                    str(paquet.get("devoir_titre") or ""))
                if not fiche.fits(built):
                    reason = "fiche trop longue pour la page"
                else:
                    paragraphs = fiche.paragraphs_of(built)
                    detail = {"format": fiche.FICHE_FORMAT, "fiche": built}
        else:
            paragraphs, reason = appreciation.check_paragraphs(
                _row_paragraphs(row), facts_text=str(faits.get(key) or ""), names=names,
                manuscrit=manuscrit)
        if paragraphs is None:
            if row is None:
                reason = "fiche oubliée par le rédacteur"
            elif not is_fiche and _row_paragraphs(row) is None:
                reason = f"fiche sans texte (champs rendus : {', '.join(sorted(map(str, row))) or 'aucun'})"
            bilan.refusees += 1
            data = dict(copy.appreciation_json or {})
            # compté : au-delà de appreciation_secours_after, le moteur de secours la reprend
            data["detail_refus"] = _refus(data) + 1
            data["detail_motif"] = reason
            copy.appreciation_json = data
            log(f"  {key} refusée ({reason}), reste en attente")
            continue
        data = dict(copy.appreciation_json or {})
        data.pop("detail_pending", None)
        data.pop("detail_refus", None)
        data.pop("detail_motif", None)
        data["detail"] = {**(detail or {}), "paragraphs": paragraphs, "manuscrit": manuscrit,
                          "engine": redacteur(paquet, moteur)}
        copy.appreciation_json = data
        touched.add(copy.assessment_id)
        bilan.appreciations += 1
    db.commit()
    _publish_appreciations(db, touched, log)
    bilan.paquets += 1
    log(f"{head} : écrit")


def lot_waiting(db: Session, *, devoir: str | None = None,
                classe: str | None = None) -> list[Assessment]:
    """Devoirs dont la liste des erreurs manque : des fiches imprimées ou le bilan du
    professeur l'attendent."""
    from . import appreciation_job
    ids = {c.assessment_id for c in detail_waiting(db, devoir=devoir, classe=classe)}
    q = db.query(Assessment).filter(Assessment.class_appreciation_json.isnot(None))
    if devoir:
        q = q.filter(Assessment.id == devoir)
    if classe:
        q = q.filter(Assessment.class_id == classe)
    ids |= {a.id for a in q.all() if (a.class_appreciation_json or {}).get("pending")}
    out = []
    for assessment_id in sorted(ids):
        a = db.get(Assessment, assessment_id)
        if a is None or isinstance((a.class_appreciation_json or {}).get("erreurs_lot"), list):
            continue
        options = appreciation_job.options_of(a)
        fiches = any(c.assessment_id == a.id for c in detail_waiting(db, devoir=a.id)) and not options["manuscrit"]
        if fiches or ((a.class_appreciation_json or {}).get("pending") and options["compte_rendu"]):
            out.append(a)
    return out


def exporter_erreurs_lot(db: Session, *, devoir: str | None = None,
                         classe: str | None = None) -> list[dict]:
    """Un paquet par devoir : titre et règle, en langage simple, des erreurs types que le
    devoir permet d'observer (services.fiche). Un devoir qui n'en permet aucune n'en a
    pas besoin (liste vide, sans rédacteur)."""
    out = []
    for a in lot_waiting(db, devoir=devoir, classe=classe):
        copies = db.query(Copy).filter_by(assessment_id=a.id, status="finalized").all()
        ranking = fiche.lot_ranking(db, copies)
        if not ranking:
            continue
        subject = getattr(a, "subject_id", None) or "math"
        secours = _refus({"detail_refus": (a.class_appreciation_json or {}).get("lot_refus")}) \
            >= max(1, settings.appreciation_secours_after)
        text = json.dumps(fiche.lot_payload(ranking, subject), ensure_ascii=False, separators=(",", ":"))
        out.append({"id": _pid("erreurs_lot", [a.id]), "type": "erreurs_lot", "devoir": a.id,
                    "secours": secours, "ranking": [list(r) for r in ranking],
                    "titre": f"erreurs du devoir, devoir {a.id}" + (" (moteur de secours)" if secours else ""),
                    "system": fiche.SYSTEM_LOT, "text": text})
    return out


def importer_erreurs_lot(db: Session, paquet: dict, raw, *, moteur: str,
                         log: Callable[[str], None], bilan: Bilan) -> None:
    head = paquet.get("titre") or paquet.get("id")
    a = db.get(Assessment, str(paquet.get("devoir") or ""))
    if a is None or isinstance((a.class_appreciation_json or {}).get("erreurs_lot"), list):
        log(f"{head} : déjà traité")
        return
    ranking = [(str(code), int(n)) for code, n in paquet.get("ranking") or []]
    lot, reason = fiche.check_lot(raw, ranking)
    state = dict(a.class_appreciation_json or {})
    if lot is None:
        bilan.refusees += 1
        state["lot_refus"] = _refus({"detail_refus": state.get("lot_refus")}) + 1
        a.class_appreciation_json = state
        db.commit()
        log(f"{head} : refusée ({reason}), reste en attente")
        return
    state.pop("lot_refus", None)
    state["erreurs_lot"] = lot
    a.class_appreciation_json = state
    db.commit()
    bilan.listes += 1
    bilan.paquets += 1
    log(f"{head} : écrit")


def bilan_waiting(db: Session, *, devoir: str | None = None,
                  classe: str | None = None) -> list[Assessment]:
    """Devoirs dont le bilan est demandé et dont plus aucune copie n'attend."""
    q = db.query(Assessment).filter(Assessment.class_appreciation_json.isnot(None))
    if devoir:
        q = q.filter(Assessment.id == devoir)
    if classe:
        q = q.filter(Assessment.class_id == classe)
    out = []
    for a in q.all():
        if not (a.class_appreciation_json or {}).get("pending"):
            continue
        if detail_waiting(db, devoir=a.id):
            continue
        out.append(a)
    return out


def exporter_bilan_classe(db: Session, *, devoir: str | None = None,
                          classe: str | None = None) -> list[dict]:
    out = []
    for a in bilan_waiting(db, devoir=devoir, classe=classe):
        copies = db.query(Copy).filter_by(assessment_id=a.id, status="finalized").all()
        if not copies:
            continue
        lot = fiche.lot_errors(db, a, copies)
        if lot is None:
            continue            # la liste des erreurs du devoir attend le rédacteur
        facts, rendu = bilan_prof.facts(db, a, copies, lot)
        text = json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
        secours = _refus({"detail_refus": (a.class_appreciation_json or {}).get("refus")}) \
            >= max(1, settings.appreciation_secours_after)
        out.append({"id": _pid("bilan_classe", [a.id]), "type": "bilan_classe", "devoir": a.id,
                    "format": bilan_prof.KIND, "secours": secours, "rendu": rendu, "lot": lot,
                    "titre": f"compte rendu, devoir {a.id}" + (" (moteur de secours)" if secours else ""),
                    "system": bilan_prof.SYSTEM, "text": text, "faits": text})
    return out


def importer_bilan_classe(db: Session, paquet: dict, raw, *, moteur: str,
                          log: Callable[[str], None], bilan: Bilan) -> None:
    head = paquet.get("titre") or paquet.get("id")
    a = db.get(Assessment, str(paquet.get("devoir") or ""))
    if a is None or not (a.class_appreciation_json or {}).get("pending"):
        log(f"{head} : déjà traité")
        return
    new = paquet.get("format") == bilan_prof.KIND
    cartes = paquet.get("cartes") or {}
    if new:
        try:
            facts = json.loads(str(paquet.get("faits") or "{}"))
        except ValueError:
            facts = {}
        texts, reason = bilan_prof.check(raw, facts)
        paragraphs = None
        if texts is not None:
            state_bilan = {"textes": texts, "rendu": paquet.get("rendu") or {}, "lot": paquet.get("lot") or []}
            paragraphs = bilan_prof.paragraphs_of(state_bilan) or [texts["introduction"]]
    else:                       # paquet exporté par une version précédente
        from . import compte_rendu
        paragraphs, reason = compte_rendu.check(
            raw.get("paragraphes") if isinstance(raw, dict) else None, cartes=cartes)
    if paragraphs is None:
        bilan.refusees += 1
        state = dict(a.class_appreciation_json or {})
        state["refus"] = _refus({"detail_refus": state.get("refus")}) + 1
        state["motif"] = reason
        a.class_appreciation_json = state
        db.commit()
        log(f"{head} : refusé ({reason}), reste en attente")
        return
    keep = {k: v for k, v in (a.class_appreciation_json or {}).items()
            if k in ("verso", "options", "feuilles_seules", "erreurs_lot")}
    if new:
        a.class_appreciation_json = {**keep, "paragraphs": paragraphs, "kind": bilan_prof.KIND,
                                     "bilan": state_bilan, "engine": redacteur(paquet, moteur)}
    else:
        a.class_appreciation_json = {**keep, "paragraphs": paragraphs, "cartes": cartes,
                                     "kind": "compte_rendu", "engine": redacteur(paquet, moteur)}
    db.commit()
    _publish_appreciations(db, {a.id}, log)
    bilan.bilans += 1
    bilan.paquets += 1
    log(f"{head} : écrit")


def exporter(db: Session, taches: list[str], *, devoir: str | None = None,
             classe: str | None = None) -> list[dict]:
    taches = taches or ["tout"]
    out = []
    if "corriger" in taches or "tout" in taches:
        out += exporter_corriger(db, devoir=devoir, classe=classe)
        out += exporter_diagnostiquer(db, devoir=devoir, classe=classe)
    if "apprecier" in taches or "tout" in taches:
        out += exporter_apprecier(db, devoir=devoir, classe=classe)
        # les fiches attendent la liste des erreurs de leur devoir : la vague distante
        # repasse pour elles (vague_distante.run)
        out += exporter_erreurs_lot(db, devoir=devoir, classe=classe)
        out += exporter_detail(db, devoir=devoir, classe=classe)
        # les bilans attendent que toutes les copies du devoir soient écrites :
        # la vague distante repasse une seconde fois pour eux (vague_distante.run)
        out += exporter_bilan_classe(db, devoir=devoir, classe=classe)
    return out


def run(db: Session, taches: list[str], **kw) -> Bilan:
    """`taches` : corriger, apprecier ou tout (les deux, dans cet ordre)."""
    taches = taches or ["tout"]
    bilan = Bilan()
    if "corriger" in taches or "tout" in taches:
        corriger(db, bilan=bilan, **kw)
    if ("apprecier" in taches or "tout" in taches) and not bilan.arret:
        apprecier(db, bilan=bilan, **kw)
    return bilan
