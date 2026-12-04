"""« Rédiger les appréciations » (menu du lot) : demande, puis rédaction sur le Mac.

Rien n'est automatique : le professeur demande les appréciations d'un devoir
corrigé. La demande marque chaque copie finalisée (`detail_pending`) et le devoir
(bilan de classe `pending`). Ensuite :

- sur le Mac (édition « centre »), un fil de fond lance aussitôt la commande vague
  (claude -p, sur abonnement : settings.appreciation_engine et appreciation_effort),
  puis fait écrire chaque page par l'API manuscrite (services.handwritten.ecrire),
  et rend enfin les PDF d'appréciations (versos, feuilles séparées, bilan), sans
  toucher à l'overlay ;
- sur le NAS (édition « autonome », MATHPRINT_VAGUE_LOCALE) : même fil de fond, avec
  codex (settings.appreciation_engine, Terra) ; pas d'API manuscrite, la fiche et la
  lettre sont imprimées en police (MATHPRINT_HANDWRITING_ENGINE=police). Sans
  MATHPRINT_VAGUE_LOCALE, la demande attend la relève du Mac (`vague apprecier --nas`).

Un seul devoir rédigé à la fois : la fenêtre d'usage du moteur est partagée.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal
from ..models import Assessment, Copy, Student
from . import appreciation

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}      # devoir → {"running", "message", "at"}


def runs_here() -> bool:
    """Le moteur du rédacteur tourne-t-il sur cette instance ? Le Mac (centre) avec
    claude ; le NAS avec codex depuis le 04/12 (MATHPRINT_VAGUE_LOCALE)."""
    return settings.edition == "centre" or bool(settings.vague_locale)


# Par défaut : la fiche imprimée (services.fiche) ; l'écriture manuscrite garde la lettre.
DEFAULT_OPTIONS = {"manuscrit": False, "compte_rendu": True}


def options_of(assessment: Assessment) -> dict:
    """Options choisies dans la fenêtre Appréciations : écriture manuscrite (lettre,
    API de ~/handwriting) ou fiche imprimée (services.fiche) ; bilan de l'évaluation
    pour le professeur (services.bilan_prof)."""
    saved = (assessment.class_appreciation_json or {}).get("options") or {}
    return {k: bool(saved.get(k, v)) for k, v in DEFAULT_OPTIONS.items()}


def request(db: Session, assessment: Assessment, *, redo: bool = False,
            options: dict | None = None) -> int:
    """Marque les copies finalisées à rédiger. Retourne leur nombre. Changer
    l'écriture (manuscrite ou imprimée) refait les textes : leur forme en dépend."""
    previous = options_of(assessment)
    chosen = {**previous, **{k: bool(v) for k, v in (options or {}).items() if k in DEFAULT_OPTIONS}}
    redo = redo or chosen["manuscrit"] != previous["manuscrit"] and bool(assessment.class_appreciation_json)
    copies = db.query(Copy).filter_by(assessment_id=assessment.id, status="finalized").all()
    count = 0
    for copy in copies:
        data = copy.appreciation_json
        if data is None:
            # jamais rendue : la zone Appréciation de l'en-tête est calculée ici,
            # sinon le rendu de l'overlay la croirait déjà faite
            data = appreciation.build_appreciation(db, assessment.id, db.get(Student, copy.student_id))
        data = dict(data)
        if data.get("detail") and not redo:
            continue
        data["detail_pending"] = True
        data.pop("detail_refus", None)       # nouvelle demande : le rédacteur ordinaire d'abord
        data.pop("detail_motif", None)
        copy.appreciation_json = data
        count += 1
    from . import bilan_prof, handwritten
    state = dict(assessment.class_appreciation_json or {})
    state["options"] = chosen
    if redo:
        # tout réécrire : la liste des erreurs du devoir est refaite avec la classe actuelle
        state.pop("erreurs_lot", None)
        state.pop("lot_refus", None)
    if not chosen["compte_rendu"]:
        state["pending"] = False                  # aucun compte rendu demandé
    elif (count or redo or not state.get("paragraphs")
          or state.get("kind") not in ("compte_rendu", bilan_prof.KIND)):
        state["pending"] = True
        state.pop("refus", None)
        state.pop("motif", None)
    # une copie au moins a une face libre : le lot passe en recto-verso dès la demande,
    # sauf si son overlay est déjà parti en recto seul (feuilles séparées seulement)
    if not assessment.duplex and not state.get("verso") and _printed_one_sided(db, assessment):
        state["feuilles_seules"] = True
    elif any(handwritten.free_verso(db, assessment, c) for c in copies):
        state["verso"] = True
    assessment.class_appreciation_json = state
    db.commit()
    return count


def _printed_one_sided(db: Session, assessment: Assessment) -> bool:
    from . import overlay_queue
    batch = overlay_queue.overlay_batch(db, assessment.id)
    record = (batch.overlay_print_json or {}) if batch else {}
    return bool(record) and record.get("status") not in ("error", "failed")


_PACKET = re.compile(r"^\[(\d+)/(\d+)\] (.*)$")
_WAITING = re.compile(r"^(\d+) (synthèse|appréciation)\S* .*?(\d+) paquet")


def human_message(line: str) -> str:
    """Le journal de la vague, en clair pour la fenêtre : étape et paquets faits,
    jamais d'identifiant. "" pour une ligne qui ne change pas l'étape affichée."""
    line = line.strip()
    m = _WAITING.match(line)
    if m:
        what = "Préparation des fiches" if m.group(2) == "synthèse" else "Rédaction des appréciations"
        return f"{what}…"
    if line.startswith("1 bilan") or "bilan(s) de classe" in line:
        return "Rédaction du compte rendu…"
    if "liste(s) des erreurs" in line:
        return "Liste des erreurs du devoir…"
    m = _PACKET.match(line)
    if m:
        n, total, title = int(m.group(1)), int(m.group(2)), m.group(3)
        if "compte rendu" in title:
            return "Compte rendu rédigé" if title.endswith("écrit") else "Rédaction du compte rendu…"
        if "erreurs du devoir" in title:
            return "Liste des erreurs du devoir…"
        what = ("Rédaction des appréciations" if "appréciation" in title
                else "Préparation des fiches")
        if total == 1:
            return f"{what}…"
        return f"{what} : {n} paquet{'s' if n > 1 else ''} sur {total} fait{'s' if n > 1 else ''}"
    m = re.match(r"^Écriture (\d+) sur (\d+)$", line)
    if m:
        return f"Écriture manuscrite : {m.group(1)} pages sur {m.group(2)}"
    if line.startswith("Écriture"):
        return line
    return ""


def progress(db: Session, assessment: Assessment | None) -> dict | None:
    """État léger pour la ligne du lot (sondée toutes les 4 s) : None si rien ne se
    rédige ni n'attend. `waiting` : demande posée ici, rédigée par la relève du Mac."""
    if assessment is None:
        return None
    state = _STATE.get(assessment.id) or {}
    running = bool(state.get("running"))
    queued = assessment.id in _RESUME
    if not running and not queued and (runs_here() or not assessment.class_appreciation_json):
        return None
    copies = db.query(Copy).filter_by(assessment_id=assessment.id, status="finalized").all()
    pending = sum(1 for c in copies if waits(c.appreciation_json))
    if not running and not pending and not queued:
        return None
    return {"running": running, "waiting": not running, "copies": len(copies),
            "done": len(copies) - pending, "message": state.get("message") or ""}


def abandoned(data: dict | None) -> bool:
    """Texte refusé aussi par le moteur de secours : il reste demandé (chaque passage
    le retente), mais il n'est plus compté comme « en cours »."""
    from .vague import _refus
    return _refus(data or {}) > max(1, settings.appreciation_secours_after)


def waits(data: dict | None) -> bool:
    """La copie attend-elle encore son appréciation (demandée, pas abandonnée) ?"""
    return bool((data or {}).get("detail_pending")) and not abandoned(data)


def is_running(assessment_id: str) -> bool:
    return bool((_STATE.get(assessment_id) or {}).get("running"))


def status(db: Session, assessment: Assessment) -> dict:
    from . import handwritten
    copies = db.query(Copy).filter_by(assessment_id=assessment.id, status="finalized").all()
    done = sum(1 for c in copies if ((c.appreciation_json or {}).get("detail") or {}).get("paragraphs")
               and not (c.appreciation_json or {}).get("detail_pending"))
    pending = sum(1 for c in copies if waits(c.appreciation_json))
    refused = sum(1 for c in copies if (c.appreciation_json or {}).get("detail_pending")
                  and abandoned(c.appreciation_json))
    bilan = assessment.class_appreciation_json or {}
    state = _STATE.get(assessment.id) or {}
    return {"copies": len(copies), "done": done, "pending": pending, "refused": refused,
            "bilan": bilan.get("paragraphs"), "bilan_pending": bool(bilan.get("pending")),
            "running": bool(state.get("running")), "message": state.get("message") or "",
            "runs_here": runs_here(), "rendu": handwritten.files_of(assessment.id)["rendu"],
            "options": options_of(assessment),
            "feuilles_seules": handwritten.separate_only(assessment)}


def start(assessment_id: str, *, write_only: bool = False, queue: bool = True) -> bool:
    """Lance la rédaction (ou, `write_only`, la seule écriture à la main des pages
    déjà rédigées) dans un fil de fond. False si une rédaction tourne déjà : la
    rédaction demandée (`queue`) attend alors son tour, lancée à la fin de l'autre."""
    with _LOCK:
        if any(s.get("running") for s in _STATE.values()):
            if queue and not write_only and assessment_id not in _RESUME:
                _RESUME.append(assessment_id)
            return False
        _STATE[assessment_id] = {"running": True, "message": "Rédaction en cours",
                                 "at": datetime.now(timezone.utc).isoformat()}
    threading.Thread(target=_work, args=(assessment_id, write_only), name=f"apprecier-{assessment_id[:8]}",
                     daemon=True).start()
    return True


def _say(assessment_id: str, message: str) -> None:
    _STATE[assessment_id] = {**(_STATE.get(assessment_id) or {}), "message": message}


def _work(assessment_id: str, write_only: bool = False) -> None:
    from . import handwritten, vague

    lines: list[str] = []

    def log(line: str) -> None:
        lines.append(line)
        message = human_message(line)
        if message:
            _say(assessment_id, message)

    # la synthèse aussi passe par le moteur des appréciations (le NAS n'a pas claude)
    moteur = settings.appreciation_engine or "haiku"
    db = SessionLocal()
    try:
        if write_only:
            bilan, message = vague.Bilan(), "Pages réécrites à la main"
        else:
            _say(assessment_id, "Rédaction en cours")
            bilan = vague.apprecier(db, moteur=moteur, devoir=assessment_id, log=log)
            # un texte refusé (trop long, caractère) reste en attente : redemandé deux fois
            for _ in range(2):
                if not bilan.refusees or bilan.arret:
                    break
                bilan.refusees = 0
                vague.apprecier(db, moteur=moteur, devoir=assessment_id, log=log, bilan=bilan)
            message = bilan.texte().replace("\n", " · ")
        assessment = db.get(Assessment, assessment_id)
        if assessment is not None and not bilan.arret:
            _say(assessment_id, "Écriture manuscrite en cours" if options_of(assessment)["manuscrit"]
                 else "Mise en page des appréciations")
            written = handwritten.ecrire(db, assessment, log=log)
            vague._publish_appreciations(db, {assessment_id}, log)
            if not written["api"]:
                message += " · API manuscrite injoignable : appréciations imprimées en police rouge"
            elif written["echecs"]:
                message += f" · {written['echecs']} page(s) non écrite(s) à la main (police rouge)"
        _STATE[assessment_id] = {"running": False, "message": message}
    except Exception as e:
        logger.exception("Appréciations du devoir %s", assessment_id)
        db.rollback()
        _STATE[assessment_id] = {"running": False, "message": f"Échec : {e}"}
    finally:
        db.close()
        for line in lines[-20:]:
            logger.info("apprecier %s : %s", assessment_id[:8], line)
    if _RESUME:
        _start_next()


# Devoirs dont la rédaction a été coupée (redémarrage du serveur) : repris un par un.
_RESUME: list[str] = []


def _start_next() -> None:
    """Lance le premier devoir en attente. Si une autre rédaction vient de partir,
    il reste en tête de file : celle-ci le lancera en finissant."""
    if not _RESUME:
        return
    nxt = _RESUME.pop(0)
    if not start(nxt, queue=False):
        _RESUME.insert(0, nxt)


def resume_interrupted(db: Session) -> list[str]:
    """Au démarrage du serveur (Mac seulement) : les devoirs dont des copies attendent
    encore leur appréciation, ou leur compte rendu, reprennent là où ils en étaient.
    La demande du professeur est dans la base (`detail_pending`, `pending`) : un
    redémarrage ne la perd pas."""
    if not runs_here():
        return []
    ids = {c.assessment_id for c in db.query(Copy).filter(
        Copy.status == "finalized", Copy.appreciation_json.isnot(None)).all()
        if (c.appreciation_json or {}).get("detail_pending")}
    ids |= {a.id for a in db.query(Assessment).filter(
        Assessment.class_appreciation_json.isnot(None)).all()
        if (a.class_appreciation_json or {}).get("pending")}
    _RESUME[:] = sorted(ids)
    if _RESUME:
        logger.info("Appréciations interrompues, reprises : %s", ", ".join(i[:8] for i in _RESUME))
        _start_next()
    return sorted(ids)
