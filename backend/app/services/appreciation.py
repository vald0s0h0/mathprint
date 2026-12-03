"""Zone Appréciation enrichie (§ appréciation) : partie déterministe (progrès
de compétences depuis ce sujet, jamais de rouge) + courte synthèse Claude
Haiku, calées sur la zone Appréciation de l'en-tête (pdfgen.header_geometry).

Cet appel produisait aussi une « trame » d'exercices pour le sujet suivant.
Elle a été supprimée : écrite à la correction, elle pariait sur une date de
sujet suivant que personne ne connaissait, alors que c'est exactement le délai
écoulé qui décide de ce qu'il faut retravailler. La trame est désormais
calculée sans LLM au moment de composer le sujet, sur l'historique réel
(services.student_history).
"""
import json
import re

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Competency, CompetencyEvidence, CompetencyStateHistory, Copy, CopyItem, Student
from . import aides, forgetting, providers
from .runtime_settings import appreciation_synthesis_enabled

MAX_COMPETENCIES = 3

SYSTEM = (
    "Tu produis, pour une copie de mathématiques corrigée, un JSON strict à un "
    "seul champ. \"synthesis\" : une phrase courte et encourageante (1 "
    "phrase, 25 mots maximum), fondée uniquement sur les progrès de "
    "compétences fournis, jamais de ton négatif, jamais de comparaison avec "
    "d'autres élèves, pas de nom propre (chaîne vide si aucun progrès)."
)


def compute_competency_progress(db: Session, assessment_id: str, student_id: str) -> list[dict]:
    """Compétences travaillées dans CE sujet avec un progrès positif mesurable
    depuis la correction, triées par delta décroissant. Jamais de delta <= 0
    (§ pas de rouge, jamais de signal négatif)."""
    copy = (db.query(Copy).filter_by(assessment_id=assessment_id, student_id=student_id)
            .first())
    if not copy:
        return []
    item_ids = [i for (i,) in db.query(CopyItem.id).filter_by(copy_id=copy.id).all()]
    if not item_ids:
        return []
    evidences = (db.query(CompetencyEvidence)
                 .filter(CompetencyEvidence.student_id == student_id,
                         CompetencyEvidence.item_id.in_(item_ids)).all())
    progress: dict[str, dict] = {}
    for ev in evidences:
        hist = (db.query(CompetencyStateHistory)
                .filter_by(evidence_id=ev.id).first())
        if not hist:
            continue
        before = (hist.before_json or {}).get("mastery")
        after = (hist.after_json or {}).get("mastery")
        if before is None or after is None:
            continue
        delta = after - before
        if delta <= 0:
            continue  # pas de rouge, pas de neutre : on omet ce qui ne progresse pas
        existing = progress.get(ev.competency_id)
        if existing is None or delta > existing["delta"]:
            progress[ev.competency_id] = {"delta": delta, "pct_acquired": after}

    out = []
    for comp_id, data in progress.items():
        comp = db.get(Competency, comp_id)
        if not comp:
            continue
        # le libellé de compétence seul (ex. "Automatismes") ne dit rien sans
        # son chapitre (H2) : ce compte rendu imprimé les affiche toujours ensemble
        name = f"{comp.chapter_name} · {comp.label}" if comp.chapter_name else comp.label
        out.append({"competency_name": name, "pct_acquired": data["pct_acquired"],
                    "delta": data["delta"]})
    out.sort(key=lambda p: p["delta"], reverse=True)
    return out[:MAX_COMPETENCIES]


def synthesis_wanted(db: Session, progress: list[dict], due: list[dict]) -> bool:
    """Une phrase de synthèse est-elle à rédiger ? Désactivée par défaut
    (Paramètres > Pédagogie) : la partie déterministe de l'appréciation
    (progrès de compétences) reste affichée sans elle."""
    return appreciation_synthesis_enabled(db) and bool(progress or due)


def synthesis_payload(student: Student, progress: list[dict], due: list[dict]) -> dict:
    """Ce que voit le rédacteur : le pseudonyme, jamais le nom (RM-010). Les
    compétences dues permettent d'encourager sur ce qui vient."""
    return {"pseudonym": student.llm_pseudonym, "progress": progress,
            "due_competencies": due[:5]}


def _build_synthesis(db: Session, student: Student, progress: list[dict],
                     due: list[dict]) -> str:
    """Un seul appel Claude Haiku (JSON) : la phrase de la zone Appréciation.
    Chemin api seulement : en mode commande, la phrase est rédigée plus tard
    par `vague apprecier` (cf. build_appreciation)."""
    if not synthesis_wanted(db, progress, due):
        return ""
    try:
        result = providers.claude_json(
            db, "appreciation_synthesis", SYSTEM, synthesis_payload(student, progress, due),
            max_tokens=250, correlation_id=student.llm_pseudonym)
    except Exception:
        return ""
    return result.get("synthesis") or ""


def build_appreciation(db: Session, assessment_id: str, student: Student) -> dict:
    """Payload complet {progress, synthesis} pour l'overlay et le cache Copy.
    En mode commande, `synthesis_pending` marque la phrase à rédiger par la
    commande vague ; l'overlay part sans elle et sera régénéré ensuite."""
    progress = compute_competency_progress(db, assessment_id, student.id)
    due = forgetting.due_competencies(db, student.id)
    if settings.correction_mode != "api":
        return {"progress": progress, "synthesis": "",
                **({"synthesis_pending": True} if synthesis_wanted(db, progress, due) else {})}
    return {"progress": progress,
            "synthesis": _build_synthesis(db, student, progress, due)}


# ------------------------------------------------- appréciation détaillée (verso)
#
# Quelques paragraphes manuscrits au verso de la copie, rédigés par Haiku à la
# demande du professeur (menu du lot, cf. routers.assessments). Toute l'analyse
# est ici, sans LLM : la fiche choisit les faits, met les durées et les compteurs
# en lettres (le moteur manuscrit écrit mal les chiffres), et dit ce qu'on n'a
# PAS le droit d'affirmer (aucun progrès sur une compétence vue pour la première
# fois). Le rédacteur ne fait que mettre en mots.

STATEMENT_CHARS = 200
ANSWER_CHARS = 40
QCM_TYPES = ("qcm_single", "qcm_multiple", "matching", "manual_drawing")
# Remplissage : deux tiers de la feuille au plus, pour que rien ne soit jamais coupé.
# L'API écrit 37 lignes par page à partir de 24 mm du haut, environ 50 caractères par
# ligne : deux tiers de la feuille font 24 lignes, lignes vides et formule comprises
# (mesuré le 2026-11-22 : 22 lignes estimées remplissent 59 % de la page). Un texte
# plus long est refusé à l'import et redemandé, jamais tronqué.
HAND_CHARS_PER_LINE = 50
FORMULA_LINES = 3
MAX_LINES = 24
DETAIL_MAX_CHARS = 950
CLASS_MAX_CHARS = 1000

# La mise en forme demandée par le moteur manuscrit (~/handwriting, prompt
# texte-pour-ecriture-manuscrite.txt), adaptée : les nombres en lettres, et la
# seule exception d'une formule LaTeX, rendue à part dans la typographie officielle.
HAND_FORM = (
    "Écris en français, texte brut, phrases courtes. Chaque paragraphe est une chaîne du "
    "tableau : ils seront séparés par une ligne vide.\n"
    "Caractères permis uniquement : lettres, accents en minuscule, . , ! ' \" ( ) -\n"
    "Écris en toutes lettres : les nombres, euros, pour cent, degrés, plus, moins, égale, "
    "fois, divisé par, au carré.\n"
    "Interdits : ? ; : / « » … œ, chiffres, symboles, émojis, listes, titres, majuscules "
    "accentuées (tourne la phrase autrement : « Note », pas « Écris »). Pas de question : "
    "dis « demande-toi si… ».\n"
    "Seule exception : une formule vraiment indispensable, une au plus, forme un paragraphe "
    "seul, entièrement entre $$ et $$ (LaTeX) ; le texte reprend au paragraphe suivant."
)

# Sans écriture manuscrite : texte imprimé (police classique, en rouge). Aucune
# contrainte de caractères : seules les formules restent en paragraphe isolé.
PRINT_FORM = (
    "Écris en français correct, texte brut, phrases courtes, typographie normale. Chaque "
    "paragraphe est une chaîne du tableau. Chiffres permis pour les valeurs. Pas de liste, "
    "pas de titre, pas d'émoji. Les formules sont permises (trois au plus) et recommandées "
    "quand elles aident : chacune forme un paragraphe seul, entièrement entre $$ et $$ "
    "(LaTeX), pour être affichée sur sa propre ligne ; jamais de LaTeX au milieu d'une phrase."
)
PRINT_MAX_CHARS = 1800
PRINT_MAX_FORMULAS = 3


def system_detail(manuscrit: bool = True) -> str:
    """La consigne du rédacteur : forme du moteur manuscrit, ou forme imprimée."""
    length = ("Longueur : neuf-cents caractères au plus en tout, paragraphes de "
              "trois-cent-cinquante caractères au plus : le texte ne doit pas remplir plus des "
              "deux tiers d'une page. " if manuscrit else
              "Longueur : mille-huit-cents caractères au plus en tout (sans compter les "
              "formules). ")
    sep = "," if manuscrit else " :"
    return (
    "Tu rédiges l'appréciation d'une copie de mathématiques corrigée, imprimée au verso "
    "et adressée à l'élève (tutoiement), à partir de son dossier. Réponds en JSON strict.\n"
    + (HAND_FORM if manuscrit else PRINT_FORM) + "\n"
    + length + "Sans titre, sans date, sans note chiffrée, sans nom.\n"
    "Langue : très clair, phrases courtes, un seul fait par phrase. profil.registre règle "
    "les mots : simple (phrases de dix mots au plus, mots de tous les jours), standard, "
    "precis (vocabulaire mathématique exact).\n"
    "Le dossier vient de la correction, exercice par exercice (donnees_figure : les données "
    "que l'élève lit sur la figure de l'exercice). Dans chaque exercice de "
    "erreurs : cause_certaine est PROUVÉE (la réponse de l'élève est exactement une fausse "
    "réponse prévue par l'exercice) ; analyse_du_correcteur est l'analyse de sa réponse par "
    "le correcteur. Affirme-les : n'écris jamais « peut-être », « sans doute », "
    "« probablement ». Sans cause donnée, dis ce qui ne va pas (la valeur, son "
    "invraisemblance) et la méthode, sans inventer de cause.\n"
    "Plan, chaque partie dans son propre paragraphe :\n"
    "1. Bilan : une phrase sur ce qui est réussi (reussites, reussi) et, s'il y en a, les "
    "erreurs évitées (erreurs_evitees, vaincues), sans l'embellir.\n"
    f"2. Une partie par erreur de erreurs, dans l'ordre. Elle commence par « Première "
    f"erreur{sep} », « Deuxième erreur{sep} », « Troisième erreur{sep} », suivi de l'erreur "
    "dite simplement (s'il n'y a qu'une erreur : « Ton erreur" + sep + " » au lieu de « Première "
    "erreur »). Le reste dépend de profil.approche :\n"
    "   - lecon (élève en grande difficulté) : une seule erreur, expliquée cristal clair. "
    "D'abord la leçon en deux ou trois phrases très simples (aide.regle, aide.astuce). Puis la "
    "démarche pour trouver le résultat de SON exercice, étape par étape, une étape par "
    "phrase (« D'abord… Ensuite… Enfin… »), avec les données de l'énoncé, la methode et "
    "demarche_juste ; une formule en paragraphe seul si elle aide. Ici tu peux donner le "
    "résultat attendu, à la fin de la démarche. Finis par comment vérifier (aide.verifier).\n"
    "   - generale (l'élève fait beaucoup d'erreurs) : reste général, ne détaille pas les "
    "calculs. Nomme l'erreur, un seul exemple court (le sujet de l'exercice, ce qu'il a "
    "écrit), puis la leçon : la règle, l'astuce pour la retenir et comment vérifier, tirées "
    "de aide, avec des mots simples.\n"
    "   - ciblee (l'élève connaît le sujet mais se trompe encore) : sois précis. Pour chaque "
    "exercice, nomme-le par son sujet (« le triangle RST », « la toiture »), dis ce qu'il a "
    "écrit et EXACTEMENT pourquoi c'est faux (cause_certaine, analyse_du_correcteur ; à "
    "défaut, la methode de l'exercice). "
    "Utilise dans_ce_devoir : s'il a évité cette erreur ailleurs, dis-lui qu'il sait faire "
    "et que c'est une étape oubliée ou un piège précis ; s'il l'a faite plusieurs fois, dis "
    "que c'est la même erreur à chaque fois. Puis le geste qui l'aurait évitée (aide.verifier).\n"
    "   Si invraisemblable est donné : dis que cette valeur est impossible dans la situation "
    "et pourquoi, et apprends-lui à se demander « est-ce possible ? » avant de rendre. Si "
    "virgule_oubliee est donné : une virgule a pu être oubliée, mais le résultat reste faux. "
    "Si deja_commise est donné, dis que l'erreur est déjà revenue ; si revient est vrai, que "
    "l'exercice reviendra au prochain devoir. Ne donne pas la valeur attendue (sauf approche "
    "lecon). Si "
    "type_reponse est « réponse seule », l'élève calcule au brouillon : ne dis jamais que sa "
    "démarche n'est pas visible ; pour un raisonnement rédigé, commente sa démarche.\n"
    "   Points perdus : n'en parle que si l'exercice porte points (bon élève), et alors "
    "précisément (« un point sur deux ») ; sinon jamais, c'est décourageant.\n"
    "3. Si consignes existe : un paragraphe qui dit simplement chaque fait (« tu as tracé "
    "deux liens en trop », « tu as coché une case en trop », « deux réponses étaient "
    "illisibles »), que cela fait perdre des points, et qu'il faut bien lire les consignes "
    "(et écrire lisiblement dans la case pour les réponses illisibles).\n"
    "4. a_revoir : une phrase pour finir, s'il existe. Si autres_erreurs existe, tu peux "
    "dire que les autres erreurs sont corrigées sur la copie.\n"
    "La dernière phrase reste concrète, jamais une conclusion générale. Verbes actifs. On ne "
    "connaît pas le genre de l'élève : évite les accords qui le désignent. N'invente rien : "
    "aucun calcul, aucune valeur, aucune observation absente du dossier. Jamais de reproche, "
    "jamais de comparaison avec d'autres élèves.\n"
    "Si profil.felicitations est faux (note sous la moyenne), aucun mot de félicitation "
    "(« bravo », « félicitations », « super », « bon début », « vraie base », « base solide », "
    "« bon appui ») : dis la réussite telle qu'elle est, sobrement."
    )


SYSTEM_DETAIL = system_detail(True)

SYSTEM_CLASS = (
    "Tu rédiges pour le professeur le bilan d'un devoir de mathématiques corrigé, écrit à la "
    "main, à partir de la fiche de la classe (aucun nom d'élève). Réponds en JSON strict "
    "{\"paragraphes\":[str]}.\n"
    + HAND_FORM + "\n"
    "Longueur : trois ou quatre paragraphes courts, neuf-cent-cinquante caractères au plus en "
    "tout (cent-soixante mots) : le texte ne doit pas remplir plus des deux tiers d'une page. "
    "Sans titre ni date.\n"
    "Fond, sans jamais nommer la fiche : ce que la classe maîtrise (rien s'il n'y a pas de "
    "compétence réussie) ; puis les deux ou trois points à reprendre en classe (erreurs, "
    "habitudes, réponses illisibles, liaisons en trop), avec le nombre d'élèves concernés, "
    "chacun avec une piste concrète : reprends la règle et l'astuce de aides quand elles sont "
    "données, à redire ou à afficher au tableau ; enfin les erreurs vaincues s'il y en a. Ton "
    "factuel et bref."
)


def _cut_cells(text: str, limit: int) -> str:
    """Coupe une suite de cases « a | b | c » ENTRE deux cases : une case tronquée
    (« 8/15 » devenue « 8/1 ») ferait dire au rédacteur une valeur fausse."""
    if len(text) <= limit:
        return text
    out = ""
    for cell in text.split(" | "):
        trial = f"{out} | {cell}" if out else cell
        if len(trial) > limit:
            break
        out = trial
    return (out + " | …") if out else text[:limit].rsplit(" ", 1)[0] + " …"


# Une fraction lue dans une case de tableau arrive en couple « [15, 17] » : 15/17.
_PAIR_RE = re.compile(r"\[\s*(-?\d+(?:[.,]\d+)?)\s*,\s*(-?\d+(?:[.,]\d+)?)\s*\]")
_AIDE_RE = re.compile(r"\{\{\s*aide\s*\}\}.*", re.S)
_SLOT_RE = re.compile(r"\{\{[^{}]*\}\}")
COMPETENCY_CHARS = 70


def _plain(text: str, limit: int) -> str:
    """L'énoncé sans mise en forme ni aide : les cases à remplir deviennent « … »."""
    from .mathrender import strip_math
    text = _SLOT_RE.sub(" … ", _AIDE_RE.sub("", str(text or "")))
    text = strip_math(text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _expected_cells(expected: dict) -> list[str]:
    from .ocr_context import expected_text
    if (expected or {}).get("type") == "table":
        return [expected_text(cell) if isinstance(cell, dict) else str(cell or "")
                for row in expected.get("cells") or [] for cell in row]
    return [expected_text(expected or {})]


def _card_hints(statement: str, answer: str, expected: dict) -> list[tuple[str, str]]:
    from . import answer_hints
    cells = _expected_cells(expected)
    if len(cells) > 1:
        return answer_hints.table_hints(statement, [c.strip() for c in answer.split("|")], cells)
    return answer_hints.hints(statement, answer, cells[0] if cells else "")


# Où l'élève devait écrire, selon le type de réponse : le conseil « écris lisiblement,
# dans la case prévue » doit nommer ce qu'il a sous les yeux.
_WRITING_PLACE = {"table_fill": "case", "multi_blank": "case", "short_text": "case",
                  "multiline_text": "cadre", "qcm_single": "coche", "qcm_multiple": "coche",
                  "checkbox_grid": "coche", "matching": "liaison"}
_PLACE_WORDS = {"case": "des cases à remplir", "cadre": "un cadre de rédaction",
                "coche": "des cases à cocher", "liaison": "des liaisons à tracer"}


def unreadable_units(db: Session, item: CopyItem) -> int:
    """Nombre de réponses (zone ou cases) que le professeur a déclarées illisibles
    dans OCRiser (raw_json["unreadable"] de la lecture retenue)."""
    from ..models import StudentResponse
    from .pipeline import effective_reading
    resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
    if resp is None or not resp.zone_id:
        return 0
    reading = effective_reading(db, resp.zone_id)
    return len((reading.raw_json or {}).get("unreadable") or []) if reading else 0


def _unreadable_fact(db: Session, rows) -> str | None:
    """« deux réponses illisibles, dans des cases à remplir », ou None."""
    from . import lettres
    count, places = 0, []
    for item, _res in rows:
        n = unreadable_units(db, item)
        if n:
            count += n
            place = _PLACE_WORDS.get(_WRITING_PLACE.get(item.response_type, "case"))
            if place and place not in places:
                places.append(place)
    if not count:
        return None
    what = "une réponse illisible" if count == 1 else f"{lettres.en_lettres(count)} réponses illisibles"
    return f"{what}, non comptée{'s' if count > 1 else ''}, dans {' et '.join(places)}"


def overlinked(db: Session, item: CopyItem) -> bool:
    """Exercice à relier où l'élève a relié un point à plus de points que la
    consigne ne le demande (décision du correcteur « matching_overlinked »)."""
    from ..models import GradingDecision, StudentResponse
    if item.response_type != "matching":
        return False
    resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
    if resp is None:
        return False
    decision = (db.query(GradingDecision).filter_by(response_id=resp.id)
                .order_by(GradingDecision.created_at.desc()).first())
    return bool(decision and decision.reason_code == "matching_overlinked")


def _overlinked_fact(db: Session, rows) -> str | None:
    """« un point relié à plusieurs points au lieu d'un seul, sur deux exercices à relier »."""
    from . import lettres
    n = sum(1 for item, _res in rows if overlinked(db, item))
    if not n:
        return None
    where = "un exercice à relier" if n == 1 else f"{lettres.en_lettres(n)} exercices à relier"
    return f"un point relié à plusieurs points alors que la consigne n'en demandait qu'un, sur {where}"


def _competency_name(db: Session, competency_id: str | None) -> str:
    comp = db.get(Competency, competency_id) if competency_id else None
    if not comp:
        return ""
    label = comp.label
    return label if len(label) <= COMPETENCY_CHARS else label[:COMPETENCY_CHARS - 1].rstrip() + "…"


def _copy_rows(db: Session, copy: Copy):
    """[(CopyItem, CopyItemResult)] de la copie, dans l'ordre du sujet."""
    from ..models import CopyItemResult, CopyResult
    result = db.query(CopyResult).filter_by(copy_id=copy.id).first()
    if result is None:
        return []
    rows = (db.query(CopyItem, CopyItemResult)
            .join(CopyItemResult, CopyItemResult.copy_item_id == CopyItem.id)
            .filter(CopyItemResult.copy_result_id == result.id)
            .order_by(CopyItem.sequence).all())
    return rows


def detail_facts(db: Session, copy: Copy, assessment) -> dict:
    """La fiche d'une copie, telle que la lit le rédacteur. Aucun nom, aucune date
    absolue ; durées et compteurs en lettres."""
    from datetime import datetime, timezone

    from ..models import CopyItemResult, StudentLearningEvent
    from . import error_journal, lettres, need_groups, revenge, scoring

    subject = getattr(assessment, "subject_id", None) or "math"
    when = scoring.assessment_date(assessment, copy)
    when = when.replace(tzinfo=None) if when and when.tzinfo else when
    rows = _copy_rows(db, copy)
    by_item = {item.id: (item, res) for item, res in rows}

    # -- compétences : réussies, et vues pour la première fois
    earlier: dict[str, list[float]] = {}
    comp_ids = {res.competency_id for _i, res in rows if res.competency_id}
    if comp_ids:
        for prev in (db.query(CopyItemResult)
                     .filter(CopyItemResult.student_id == copy.student_id,
                             CopyItemResult.competency_id.in_(comp_ids),
                             CopyItemResult.copy_item_id.notin_(list(by_item)))
                     .all()):
            at = prev.occurred_at.replace(tzinfo=None) if prev.occurred_at and prev.occurred_at.tzinfo \
                else prev.occurred_at
            if at is None or when is None or at <= when:
                earlier.setdefault(prev.competency_id, []).append(prev.success_ratio)
    reussi, seen = [], set()
    for _item, res in rows:
        cid = res.competency_id
        if not cid or cid in seen:
            continue
        seen.add(cid)
        name = _competency_name(db, cid)
        if not name:
            continue
        before = earlier.get(cid) or []
        here = [r.success_ratio for _i, r in rows if r.competency_id == cid]
        if min(here) >= 1:
            # « première réussite » se lisait « du premier coup » : seul le progrès est dit
            progress = bool(before) and max(before) < 1
            reussi.append(f"{name} (progrès : réussie après des échecs)" if progress else name)

    # -- erreurs types de cette copie, la plus répétée d'abord
    stats = {s.code: s for s in error_journal.error_stats(db, copy.student_id, subject)}
    current = [r for r in error_journal._current_rows(db, copy.student_id, subject)]
    here_rows = [r for r in current if r.copy_id == copy.id]
    first_seen: dict[str, datetime] = {}
    for r in current:
        if r.observed and r.occurred_at:
            at = r.occurred_at.replace(tzinfo=None) if r.occurred_at.tzinfo else r.occurred_at
            if r.error_code not in first_seen or at < first_seen[r.error_code]:
                first_seen[r.error_code] = at
    try:
        returning = set(revenge.revenge_groups(db, copy.student_id, subject).values())
    except Exception:
        returning = set()
    observed, habits = [], []
    for r in here_rows:
        if not r.observed:
            continue
        if r.error_code.startswith(need_groups.COUNT_PREFIX):
            if r.error_code not in habits:
                habits.append(r.error_code)
        elif all(o.error_code != r.error_code for o in observed):
            observed.append(r)

    def times(code: str) -> int:
        return stats[code].occurrences if code in stats else 1

    observed.sort(key=lambda r: (-times(r.error_code), aides.aide(r.error_code, subject) is None))

    # -- erreurs évitées ici (déjà commises avant), erreurs vaincues sur cette copie
    evitees = []
    for r in here_rows:
        if r.observed or r.error_code.startswith(need_groups.COUNT_PREFIX):
            continue
        since = first_seen.get(r.error_code)
        if since and when and since < when:
            label = need_groups.error_label(r.error_code, subject)
            if label not in evitees:
                evitees.append(label)
    vaincues = []
    for code, row, still in error_journal.closures(db, copy.student_id, subject):
        if still and row.copy_id == copy.id:
            label = need_groups.error_label(code, subject)
            if label not in vaincues:
                vaincues.append(label)

    evitees = [e for e in evitees if e not in vaincues]

    # -- une compétence ancienne à revoir : seulement du même chapitre que ce devoir,
    # sinon elle tombe comme un cheveu sur la soupe
    a_revoir = None
    chapters = {c.chapter_name for c in (db.get(Competency, cid) for cid in comp_ids)
                if c is not None and c.chapter_name}
    for due in forgetting.due_competencies(db, copy.student_id):
        if due["competency_id"] in comp_ids:
            continue
        comp = db.get(Competency, due["competency_id"])
        if comp is None or not comp.chapter_name or comp.chapter_name not in chapters:
            continue
        name = _competency_name(db, due["competency_id"])
        gap = lettres.duree(due.get("days_since"))
        if name and gap:
            a_revoir = f"{name}, pas travaillée depuis {gap}"
            break

    # -- profil de l'élève : la note décide du registre (la langue) et de l'approche.
    # Beaucoup d'erreurs : rester général, la règle de la leçon et son astuce. Peu
    # d'erreurs : être précis, dire exactement pourquoi l'élève s'est trompé.
    profil = _profile(db, copy, when)
    note = profil.get("_note")
    profil["approche"] = ("lecon" if note is not None and note < APPROACH_LESSON_BELOW
                          else "generale" if note is not None and note < APPROACH_TARGETED_FROM
                          else "ciblee")
    groups = _error_groups(db, rows, subject, precise=note is not None and note >= POINTS_SAID_FROM,
                           general=profil["approche"] != "ciblee",
                           lesson=profil["approche"] == "lecon")
    # Combien d'erreurs traiter : une sous cinq sur vingt (l'erreur de base), deux
    # au-dessus de cinq, trois au-dessus de neuf ; les plus coûteuses d'abord.
    wanted = (1 if note is None or note <= 5 or profil["approche"] == "lecon"
              else 2 if note <= 9 else 3)
    evitees_ici = _avoided(rows, subject, {g.get("_code") for g in groups})
    erreurs = []
    for group in groups[:wanted]:
        code = group.pop("_code", None)
        here = group.pop("_n", 1)
        times = stats[code].occurrences if code and code in stats else here
        before = max(0, times - here)
        if before:
            group["deja_commise"] = (f"{'une' if before == 1 else lettres.en_lettres(before)} fois "
                                     "dans des devoirs précédents")
        if code and code in returning:
            group["revient"] = True
        # l'aide-mémoire : toute la leçon pour l'approche générale ; pour l'approche
        # ciblée, il monte avec la répétition (vérifier, puis la règle, puis l'astuce)
        if group.get("aide") and profil["approche"] == "ciblee":
            group["aide"] = _graded_aide(group["aide"], times)
        erreurs.append({k: v for k, v in group.items() if v})
    for group in groups[wanted:]:
        group.pop("_code", None)
        group.pop("_n", None)
    said = {g["erreur"] for g in erreurs}
    reussites = _successes(rows, profil)
    profil.pop("_note", None)

    facts: dict = {"profil": profil}
    for key, value in (("consignes", _instruction_facts(db, rows)),
                       ("reussi", reussi[:2]), ("reussites", reussites),
                       ("erreurs_evitees", evitees_ici[:2]),
                       ("vaincues", [v for v in vaincues if v not in said]
                        if profil["approche"] != "lecon" else []),
                       ("evitees_depuis", [e for e in evitees if e not in said][:1]
                        if profil["approche"] != "lecon" else []),
                       ("erreurs", erreurs),
                       ("autres_erreurs", _others_text(len(groups) - len(erreurs))),
                       ("a_revoir", a_revoir)):
        if value:
            facts[key] = value
    return facts


def _instruction_facts(db: Session, rows) -> list[str]:
    """Ce qui a coûté des points faute d'avoir bien lu la consigne, dit simplement :
    liens tracés en trop, cases cochées en trop, réponses illisibles."""
    from ..models import StudentResponse
    from . import lettres
    from .pipeline import effective_reading
    links = checks = 0
    for item, res in rows:
        if res.success_ratio >= 1:
            continue
        resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
        if resp is None:
            continue
        if item.response_type == "matching":
            reading = effective_reading(db, resp.zone_id) if resp.zone_id else None
            pairs = ((reading.raw_json or {}).get("pairs") if reading else None)
            if pairs is None:
                pairs = resp.selected_pairs or []
            expected = (item.expected_json or {}).get("pairs") or []
            links += max(0, len({tuple(p) for p in pairs}) - len(expected))
        elif item.response_type in ("qcm_single", "qcm_multiple"):
            correct = (item.expected_json or {}).get("correct") or []
            checks += max(0, len(set(resp.selected_choices or [])) - len(correct))
    out = []
    if links:
        out.append(f"{lettres.en_lettres(links)} lien{'s' if links > 1 else ''} tracé{'s' if links > 1 else ''} en trop")
    if checks:
        out.append(f"{'une' if checks == 1 else lettres.en_lettres(checks)} case{'s' if checks > 1 else ''} cochée{'s' if checks > 1 else ''} en trop")
    unreadable = sum(unreadable_units(db, item) for item, _r in rows)
    if unreadable:
        out.append(f"{'une' if unreadable == 1 else lettres.en_lettres(unreadable)} réponse{'s' if unreadable > 1 else ''} illisible{'s' if unreadable > 1 else ''}")
    return out


# Registres d'écriture, d'après la note sur vingt du devoir.
REGISTER_SIMPLE_BELOW = 6.0      # grande difficulté : la leçon, cristal clair
REGISTER_PRECISE_FROM = 14.0


def _note20(result) -> float | None:
    if result is None or not result.points_total:
        return None
    return 20.0 * (result.points_earned or 0.0) / result.points_total


def _profile(db: Session, copy: Copy, when) -> dict:
    """Note, tendance des devoirs précédents, registre d'écriture (en lettres)."""
    from ..models import Assessment, CopyResult
    from . import lettres
    from .scoring import assessment_date
    here = db.query(CopyResult).filter_by(copy_id=copy.id).first()
    note = _note20(here)
    past = []
    for res in db.query(CopyResult).filter(CopyResult.student_id == copy.student_id,
                                           CopyResult.copy_id != copy.id).all():
        a = db.get(Assessment, res.assessment_id)
        at = assessment_date(a) if a else None
        at = at.replace(tzinfo=None) if at and at.tzinfo else at
        if at is None or when is None or at <= when:
            if (n := _note20(res)) is not None:
                past.append((at, n))
    past.sort(key=lambda x: (x[0] is None, x[0]))
    registre = ("simple" if note is not None and note < REGISTER_SIMPLE_BELOW
                else "precis" if note is not None and note >= REGISTER_PRECISE_FROM else "standard")
    out = {"registre": registre, "felicitations": note is None or note >= 10, "_note": note}
    if note is not None:
        half = round(note * 2) / 2
        whole, frac = int(half), half - int(half)
        out["note"] = (f"{lettres.en_lettres(whole)}{' et demi' if frac else ''} sur vingt")
    if not past:
        out["historique"] = "premier devoir noté"
    else:
        mean = sum(n for _a, n in past[-3:]) / len(past[-3:])
        if note is not None:
            out["historique"] = ("en progrès" if note >= mean + 2 else
                                 "en baisse" if note <= mean - 2 else "stable")
    return out


_SPACED_DIGITS = re.compile(r"^(?:[A-Za-z](?:\s?[A-Za-z]){0,2}\s*=\s*)?(\d(?:\s\d)+)(\s*[a-zA-Z]{0,3})$")


def _reading_hint(answer: str) -> str | None:
    """« A F = 4 0 m » : chiffres séparés par la lecture. Deux lectures possibles."""
    m = _SPACED_DIGITS.match(answer.strip())
    if not m:
        if re.fullmatch(r"\d[\d\s.,]*\d", answer.strip()) and " " in answer:
            return re.sub(r"\s+", "", answer).replace(".", ",")      # « 2 . 6 » : 2,6
        return None
    digits = m.group(1).split()
    joined = "".join(digits)
    unit = m.group(2).strip()
    comma = f"{digits[0]},{''.join(digits[1:])}"
    return f"{joined} {unit} ou {comma} {unit}".replace("  ", " ").strip()


REASONED_TYPES = ("multiline_text",)
# « aucune démarche visible » : vrai, mais hors sujet pour une case de réponse seule
_NO_STEPS = re.compile(r"[;,.]?\s*(?:et\s+)?(?:aucune|pas de|sans)\s+(?:démarche|calcul|raisonnement)"
                       r"(?:\s+(?:n'est\s+)?(?:visible|écrit|apparente?|montrée?))?", re.I)
_SPACED_RUN = re.compile(r"\d(?:\s\d)+")
_FIRST_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")


_TEX_UNIT = re.compile(r"\\(?:mathrm|text|mbox)\s*\{\s*~?\s*([^{}]*)\}")
_SPACED_LETTERS = re.compile(r"(?<=\b[a-zA-Z]) (?=[a-zA-Z]\b)")
_VALUE = re.compile(r"-?\d+(?:[.,]\d+)?\s*(?:[a-zA-Zµ²³]{1,3}\b)?")


def _clean_answer(answer: str) -> str:
    """Ce que l'élève a écrit, sans les traces de la lecture : « 4 0 m » → « 40 m »,
    « 9 c m » → « 9 cm », « 0,4 \\mathrm{~cm} » → « 0,4 cm »."""
    text = _TEX_UNIT.sub(lambda m: " " + m.group(1).strip(), answer)
    text = text.replace("\\,", " ").replace("~", " ").replace("$", "")
    text = _SPACED_RUN.sub(lambda m: m.group(0).replace(" ", ""), text)
    text = _SPACED_LETTERS.sub("", text)
    text = re.sub(r"(\d)\s*([,.])\s*(\d)", r"\1,\3", text)
    return " ".join(text.split())


def _number(text: str) -> float | None:
    m = _FIRST_NUMBER.search(text or "")
    return float(m.group(0).replace(",", ".")) if m else None


def _plausibility(raw: str, written: str, expected: str) -> dict:
    """Esprit critique : une réponse dix fois trop grande (ou petite) est impossible dans
    la situation ; des chiffres séparés à la lecture (« 4 0 ») peuvent cacher une virgule
    oubliée, ce qui reste faux si 4,0 n'est pas non plus la réponse."""
    out: dict = {}
    got, want = _number(written), _number(expected)
    if got is None or not want:
        return out
    ratio = abs(got / want) if want else 0
    if ratio >= 5 or (got and ratio <= 0.2):
        value = (_VALUE.search(written).group(0) if _VALUE.search(written) else written).strip()
        out["invraisemblable"] = (f"{value} est {'beaucoup trop grand' if ratio >= 5 else 'beaucoup trop petit'} "
                                  "pour la situation de l'énoncé : cette réponse est impossible")
    spaced = _SPACED_RUN.search(raw)
    if spaced:
        digits = spaced.group(0).split()
        comma = float(f"{digits[0]}.{''.join(digits[1:])}")
        if abs(comma - want) > 1e-9:
            out["virgule_oubliee"] = (f"même lu {digits[0]},{''.join(digits[1:])} (virgule oubliée), "
                                      "le résultat reste faux")
    return out


APPROACH_LESSON_BELOW = 6.0       # grande difficulté : la leçon et la démarche, pas à pas
APPROACH_TARGETED_FROM = 10.0     # sous la moyenne : approche générale (la leçon)
POINTS_SAID_FROM = 14.0           # bon élève : les points perdus peuvent être dits, précisément
ORDINALS = ("Première erreur", "Deuxième erreur", "Troisième erreur")


_COTE = re.compile(r"\\Cote\{\(?(\w+)\)?\}\{\(?(\w+)\)?\}\{([^{}]+)\}")
_RIGHT_ANGLE = re.compile(r"\\AngDroit\{(\w+)\}\{(\w+)\}\{(\w+)\}")
_TABLE_ROW = re.compile(r"([^\\&{}]+?)\s*&\s*([^\\&{}]+?)\s*(?:\\\\|\\end)")


def figure_data(figure: dict | None) -> list[str]:
    """Les données que l'élève lit sur la figure TikZ d'un exercice : cotes
    (« RS = 5 cm »), angle droit, lignes d'un tableau (« Hauteur MF : 1,5 m »)."""
    tikz = str(((figure or {}).get("params") or {}).get("tikz") or "")
    if not tikz:
        return []
    clean = lambda t: " ".join(t.replace("$", "").replace("~", " ").split())
    out = [f"{a}{b} = {clean(v)}" for a, b, v in _COTE.findall(tikz)]
    out += [f"angle droit en {b}" for _a, b, _c in _RIGHT_ANGLE.findall(tikz)]
    body = tikz.split("tabular}", 1)[-1] if "tabular" in tikz else ""
    out += [f"{clean(k)} : {clean(v)}" for k, v in _TABLE_ROW.findall(body)
            if not k.strip().startswith("@")]
    return list(dict.fromkeys(out))[:8]


def _wrong_entry(db: Session, item, res, precise: bool,
                 lesson: bool = False) -> tuple[dict, list[dict]]:
    """Un exercice raté : ce que l'élève a écrit, l'attendu, et TOUTES les
    micro-corrections de sa réponse (microcorrection.diagnoses), pas seulement celle
    imprimée sous la carte. Retourne (fiche, diagnostics)."""
    from ..models import GradingDecision, StudentResponse
    from . import lettres, microcorrection
    from .pipeline import effective_reading
    resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
    decision = (db.query(GradingDecision).filter_by(response_id=resp.id)
                .order_by(GradingDecision.created_at.desc()).first()) if resp else None
    reading = effective_reading(db, resp.zone_id) if resp and resp.zone_id else None
    # leçon (grande difficulté) : l'énoncé entier, ses données servent à la démarche
    entry: dict = {"exercice": _plain(item.statement, 600 if lesson else 200)}
    if item.generated_exercise_id:
        from ..models import GeneratedExercise
        row = db.get(GeneratedExercise, item.generated_exercise_id)
        data = figure_data(row.figure_json if row else None)
        if data:
            entry["donnees_figure"] = data
    if item.response_type not in QCM_TYPES + ("checkbox_grid",):
        # une case de réponse seule : le calcul se fait au brouillon, la démarche n'a pas
        # à être visible ; un cadre de rédaction : le raisonnement fait partie de la réponse
        entry["type_reponse"] = ("raisonnement rédigé" if item.response_type in REASONED_TYPES
                                 else "réponse seule, calculée au brouillon")
    if precise:
        bareme = res.bareme_points or res.max_score or 0
        lost = bareme - (res.points_earned or 0)
        whole = lambda x: lettres.en_lettres(int(x)) if float(x).is_integer() else str(x).replace(".", ",")
        entry["points"] = f"{whole(lost)} sur {whole(bareme)} perdu{'s' if lost > 1 else ''}"
    answer = _PAIR_RE.sub(r"\1/\2", str(res.answer_text or "")).strip()
    expected = " | ".join(_expected_cells(item.expected_json or {}))
    if item.response_type not in QCM_TYPES + ("checkbox_grid",) and answer:
        written = _clean_answer(answer)
        entry["ecrit"] = _cut_cells(written, ANSWER_CHARS)
        if expected.strip(" |"):
            entry["attendu"] = _cut_cells(expected, ANSWER_CHARS)
            entry.update(_plausibility(answer, written, expected))
    elif not answer.strip():
        entry["ecrit"] = "rien"
    found = microcorrection.diagnoses(item, decision, resp, reading) if decision is not None else []
    certain = [d["texte"] for d in found if d["source"] == "prevue" and d["texte"]]
    ia = [d["texte"] for d in found if d["source"] in ("ia", "mesure", "professeur") and d["texte"]]
    if decision is not None:
        for field in ((decision.evidence_json or {}).get("diagnostic") or {}).get("champs") or []:
            motif = field.get("motif") if isinstance(field, dict) else None
            if motif:
                if item.response_type not in REASONED_TYPES:
                    motif = _NO_STEPS.sub("", motif).strip(" ;,.")
                if motif and motif not in ia:
                    ia.append(motif)
    feedback = (item.grading_json or {}).get("feedback") or {}
    if certain:
        entry["cause_certaine"] = certain[:3]
        entry.pop("virgule_oubliee", None)      # la cause est connue : pas de lecture rivale
    if lesson or not certain:
        # la méthode de l'exercice (son message de repli)
        method = str((feedback.get("fallback") or {}).get("text") or "")
        if method:
            entry["methode"] = method
    if lesson:
        # ce qu'aurait fait une réponse juste : le fil de la démarche à expliquer
        right = str((feedback.get("correct") or {}).get("text") or "")
        if right:
            entry["demarche_juste"] = right
        expected = " | ".join(_expected_cells(item.expected_json or {}))
        if expected.strip(" |"):
            entry["attendu"] = _cut_cells(expected, ANSWER_CHARS)
    if ia:
        entry["analyse_du_correcteur"] = ia[:2]
    return entry, found


def _error_groups(db: Session, rows, subject: str, *, precise: bool, general: bool,
                  lesson: bool = False) -> list[dict]:
    """Les erreurs de la copie, groupées par erreur type de la taxonomie : chacune avec
    les exercices où elle est commise (et ce qui le prouve), le nombre d'exercices où
    elle est évitée, et son aide-mémoire. Les plus coûteuses d'abord. Une réponse
    fausse sans erreur type forme son propre groupe ; une réponse vide aussi."""
    from . import lettres, microcorrection, need_groups
    groups: dict[str, dict] = {}
    for item, res in rows:
        bareme = res.bareme_points or res.max_score or 0
        lost = bareme - (res.points_earned or 0)
        if lost <= 0 or res.success_ratio >= 1:
            continue
        if unreadable_units(db, item) and not str(res.answer_text or "").strip():
            continue            # illisible : dit par « consignes »
        entry, found = _wrong_entry(db, item, res, precise, lesson)
        codes = [d["code"] for d in found if d["code"] and not d["code"].startswith("comptage.")
                 and d["code"] != "autre"]
        blank = any(d["code"] == microcorrection.NO_ANSWER for d in found) or entry.get("ecrit") == "rien"
        key = codes[0] if codes else (microcorrection.NO_ANSWER if blank else f"item:{item.id}")
        own = [d["texte"] for d in found if d["source"] == "prevue" and d["texte"] and d["code"] == key]
        if own and entry.get("cause_certaine"):
            entry["cause_certaine"] = own[:3]
        g = groups.setdefault(key, {"_code": key if codes or blank else None, "_lost": 0.0,
                                    "_first": item.sequence, "exercices": []})
        g["_lost"] += lost
        g["exercices"].append(entry)
    out = []
    for key, g in groups.items():
        code = g["_code"]
        if code == microcorrection.NO_ANSWER:
            label = aides.label(code) or "exercice laissé sans réponse"
        elif code:
            label = need_groups.error_label(code, subject)
        else:
            label = "réponse fausse, sans cause identifiée"
        group = {"erreur": label}
        if code and code != microcorrection.NO_ANSWER:
            committed = len(g["exercices"])
            avoided = sum(1 for item, res in rows if res.success_ratio >= 1
                          and code in microcorrection.error_targets(item))
            group["dans_ce_devoir"] = (f"commise sur {lettres.en_lettres(committed)} exercice"
                                       f"{'s' if committed > 1 else ''}"
                                       + (f", évitée sur {lettres.en_lettres(avoided)}" if avoided else
                                          ", jamais évitée"))
        # le plus parlant d'abord : ce que l'élève a écrit, avec une cause prouvée.
        # Approche générale : un exemple suffit, la leçon compte plus que le détail.
        shown = sorted(g["exercices"], key=lambda e: ("ecrit" not in e or e.get("ecrit") == "rien",
                                                        "cause_certaine" not in e))
        group["exercices"] = shown[:1] if general else shown[:3]
        if code:
            aide = aides.aide(code, subject)
            if aide:
                group["aide"] = aide
        group["_code"] = code
        group["_n"] = len(g["exercices"])
        out.append((g["_lost"], code is not None and code != microcorrection.NO_ANSWER,
                    -g["_first"], group))
    out.sort(key=lambda x: (-x[0], not x[1], -x[2]))
    return [g for *_k, g in out]


def _others_text(n: int) -> str | None:
    from . import lettres
    if n <= 0:
        return None
    return ("une autre erreur, corrigée sur la copie" if n == 1
            else f"{lettres.en_lettres(n)} autres erreurs, corrigées sur la copie")


def _avoided(rows, subject: str, committed: set) -> list[str]:
    """Erreurs types que ce devoir permettait de faire, que l'élève n'a jamais faites
    ici : « oublier la racine (évitée sur trois exercices) »."""
    from collections import Counter
    from . import lettres, microcorrection, need_groups
    seen: Counter = Counter()
    for item, res in rows:
        if res.success_ratio >= 1:
            seen.update(microcorrection.error_targets(item))
    return [f"{need_groups.error_label(code, subject)} (évitée sur {lettres.en_lettres(n)} "
            f"exercice{'s' if n > 1 else ''})"
            for code, n in seen.most_common() if code not in committed and n >= 2]



def _public(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def _successes(rows, profil: dict) -> str | None:
    """« sept exercices sur huit réussis », ou une réussite partielle pour un élève
    en difficulté (« la moitié des points sur un exercice »)."""
    from . import lettres
    total = len(rows)
    full = sum(1 for _i, r in rows if r.success_ratio >= 1)
    if full:
        return f"{lettres.en_lettres(full)} exercice{'s' if full > 1 else ''} réussi{'s' if full > 1 else ''} sur {lettres.en_lettres(total)}"
    partial = [(_i, r) for _i, r in rows if 0 < r.success_ratio < 1]
    if partial:
        item, _r = partial[0]
        return f"une partie des points sur l'exercice « {_plain(item.statement, 70)} »"
    return None


def _graded_aide(aide: dict | None, times: int) -> dict | None:
    """L'aide-mémoire selon la répétition de l'erreur : la vérification seule la
    première fois, la règle en plus la deuxième, l'astuce à partir de la troisième."""
    if not aide:
        return None
    keep = ("verifier",) if times <= 1 else ("regle", "verifier") if times == 2 \
        else ("regle", "astuce", "verifier")
    return {k: aide[k] for k in keep if aide.get(k)} or None


def class_facts(db: Session, assessment, copies: list[Copy]) -> dict:
    """La fiche de la classe : fréquences seulement, aucun nom."""
    from collections import Counter

    from ..models import CopyItemResult
    from . import error_journal, lettres, need_groups

    subject = getattr(assessment, "subject_id", None) or "math"
    n = len(copies)
    errors, hints_by, vanquished = Counter(), Counter(), Counter()
    unreadable_students = overlinked_students = 0
    labels: dict[str, str] = {}
    success: dict[str, list[float]] = {}
    for copy in copies:
        rows = _copy_rows(db, copy)
        if any(unreadable_units(db, item) for item, _res in rows):
            unreadable_students += 1
        if any(overlinked(db, item) for item, _res in rows):
            overlinked_students += 1
        here = [r for r in error_journal._current_rows(db, copy.student_id, subject)
                if r.copy_id == copy.id and r.observed]
        errors.update({r.error_code for r in here})
        for r in here:
            labels.setdefault(r.error_code, need_groups.error_label(r.error_code, subject, r.message))
        families = set()
        for item, res in rows:
            if res.competency_id:
                success.setdefault(res.competency_id, []).append(res.success_ratio)
            if res.success_ratio < 1 and item.response_type not in QCM_TYPES and res.answer_text:
                families |= {f for f, _l in _card_hints(item.statement, res.answer_text,
                                                         item.expected_json or {})}
        hints_by.update(families)
        vanquished.update({need_groups.error_label(code, subject)
                           for code, row, still in error_journal.closures(db, copy.student_id, subject)
                           if still and row.copy_id == copy.id})
    from . import answer_hints

    def count(k: int) -> str:
        return f"{lettres.en_lettres(k)} élève{'s' if k > 1 else ''} sur {lettres.en_lettres(n)}"

    comps = []
    for cid, ratios in success.items():
        name = _competency_name(db, cid)
        if name:
            rate = sum(ratios) / len(ratios)
            comps.append((rate, name))
    comps.sort(reverse=True)
    facts = {
        "eleves": lettres.en_lettres(n),
        "competences_reussies": [name for rate, name in comps if rate >= 0.75][:3],
        "competences_fragiles": [name for rate, name in comps if rate < 0.5][-3:],
        "erreurs_frequentes": [f"{labels[code]} : {count(k)}" for code, k in errors.most_common(4) if k >= 2],
        "aides": [{"erreur": labels[code], **a} for code, k in errors.most_common(2)
                  if k >= 2 and (a := aides.aide(code, subject))],
        "habitudes": [f"{answer_hints.HABIT_LABELS[f]} : {count(k)}"
                      for f, k in hints_by.most_common(3) if k >= 2 and f in answer_hints.HABIT_LABELS],
        "vaincues": [f"{label} : {count(k)}" for label, k in vanquished.most_common(3)],
        "reponses_illisibles": count(unreadable_students) if unreadable_students else None,
        "liaisons_en_trop": count(overlinked_students) if overlinked_students else None,
    }
    return {k: v for k, v in facts.items() if v}


# Validation de ce que rend le rédacteur : un paragraphe de texte part vers le
# moteur manuscrit (ses seuls caractères, aucun chiffre : services.aides), une
# formule part vers LaTeX.
_FORMULA_RE = re.compile(r"^\s*\$\$(.+?)\$\$\s*$", re.S)
_NUMBER_IN_TEX = re.compile(r"\d+(?:[.,]\d+)?")


def is_formula(paragraph: str) -> bool:
    return bool(_FORMULA_RE.match(paragraph or ""))


def formula_latex(paragraph: str) -> str:
    m = _FORMULA_RE.match(paragraph or "")
    return m.group(1).strip() if m else ""


# L'API manuscrite écrit un paragraphe de plus de 420 caractères en plusieurs passes,
# dont la jonction déborde de la marge droite (constaté le 2026-11-22) : un paragraphe
# trop long est coupé à une fin de phrase, au plus près du milieu.
PARAGRAPH_MAX_CHARS = 380
_SENTENCE_END = re.compile(r"(?<=[.!])\s+")


def split_long(text: str, limit: int = PARAGRAPH_MAX_CHARS) -> list[str]:
    if len(text) <= limit:
        return [text]
    cuts = [m.end() for m in _SENTENCE_END.finditer(text)]
    if not cuts:
        return [text]
    cut = min(cuts, key=lambda c: abs(c - len(text) / 2))
    return split_long(text[:cut].strip(), limit) + split_long(text[cut:].strip(), limit)


def hand_lines(paragraphs: list[str]) -> int:
    """Lignes manuscrites estimées : paragraphes, lignes vides entre eux, formules."""
    import math
    lines = sum(FORMULA_LINES if is_formula(p) else math.ceil(len(p) / HAND_CHARS_PER_LINE)
                for p in paragraphs)
    return lines + max(0, len(paragraphs) - 1)


_UNITS = r"(?:mm|cm|dm|km|m|mL|cL|dL|L|mg|cg|g|kg|t|s|min|h|ms|°C|°|%|€|cm²|m²|km²|cm³|m³|dm³)"


def typo_fr(text: str) -> str:
    """Espaces insécables du français, pour qu'un saut de ligne ne sépare jamais : un
    signe double de ce qui précède (« : ; ! ? »), les guillemets de leur contenu, un
    nombre de son unité (40 m), les tranches d'un nombre (4 500), les membres d'une
    égalité courte (AF = 40 m)."""
    nb = "\u00a0"
    text = re.sub(r"\s*([;:!?])(?=\s|$)", nb + r"\1", text)
    text = re.sub(r"«\s*", "«" + nb, text)
    text = re.sub(r"\s*»", nb + "»", text)
    text = re.sub(r"(\d) (?=" + _UNITS + r"(?![\w²³]))", r"\1" + nb, text)
    text = re.sub(r"(?<=\d) (?=\d{3}\b)", nb, text)
    text = re.sub(r"(?<=\S) = (?=\S)", nb + "=" + nb, text)
    return text


_PRAISE = re.compile(r"\b(bravo|félicitations?|felicitations?|super|excellent|bon début|bon debut|"
                     r"beau travail|bien joué|bien joue|vraie base|base solide|bon appui|bon départ|"
                     r"bon depart|belle réussite|belle reussite)\b", re.I)


_HEDGE = re.compile(r"\b(peut-être|peut être|sans doute|probablement|il se peut)\b", re.I)
# « tu as perdu deux points », « un point sur deux » : décourageant sous quatorze sur
# vingt. « Cela fait perdre des points » (consignes) reste permis : aucun nombre.
_NUM = r"(?:\d+(?:[.,]\d+)?|un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|demi|tous)"
_POINTS_LOST = re.compile(
    rf"\b(?:perd\w*|valai\w*|vaut|coût\w*|coûte\w*)\b[^.!?]{{0,25}}?\b{_NUM}(?:\s+et\s+demi)?\s+points?\b"
    rf"|\b{_NUM}(?:\s+et\s+demi)?\s+points?\s+(?:perdus?|en moins)\b", re.I)


def _no_praise(facts_text: str) -> bool:
    """Note sous la moyenne (profil.felicitations faux) : pas de félicitations."""
    try:
        return (json.loads(facts_text or "{}").get("profil") or {}).get("felicitations") is False
    except (ValueError, AttributeError):
        return False


def name_in(text: str, names) -> bool:
    """Le texte nomme-t-il l'élève ? Un mot du nom ne compte qu'écrit avec sa
    majuscule (« Awa », « AWA ») : pour « Léa Petit », « un petit oubli » n'est pas
    son nom. Le rédacteur ne connaît pas le nom : seule une rencontre fortuite avec
    un mot courant le ferait apparaître en minuscules."""
    for word in names or []:
        if not word:
            continue
        pattern = rf"(?<!\w){re.escape(word[0].upper())}(?i:{re.escape(word[1:])})(?!\w)"
        if re.search(pattern, text or ""):
            return True
    return False


def check_paragraphs(raw, *, facts_text: str, names: list[str] = (), max_paragraphs: int = 5,
                     max_chars: int = DETAIL_MAX_CHARS, max_formulas: int = 1,
                     manuscrit: bool = True) -> tuple[list[str] | None, str]:
    """(paragraphes nettoyés, "") ou (None, motif du refus). `manuscrit` : texte pour
    le moteur manuscrit (ses seuls caractères) ; sinon texte imprimé, typographie libre."""
    from .mathrender import sanitize_latex
    if not isinstance(raw, list) or not raw:
        return None, "aucun paragraphe"
    out, formulas, total = [], 0, 0
    allowed_numbers = set(_NUMBER_IN_TEX.findall(facts_text or ""))
    for para in raw:
        if not isinstance(para, str) or not para.strip():
            continue
        para = para.strip()
        if is_formula(para):
            formulas += 1
            latex = formula_latex(para)
            if sanitize_latex(latex) is None:
                return None, f"formule illisible : {latex[:40]!r}"
            stray = [n for n in _NUMBER_IN_TEX.findall(latex) if n not in allowed_numbers
                     and n.replace(".", ",") not in allowed_numbers and n not in ("0", "1", "2")]
            if stray:
                return None, f"nombre absent de la fiche dans une formule : {stray[0]}"
            out.append(f"$${latex}$$")
            continue
        if manuscrit:
            text = aides.normalize(" ".join(para.split()))
            bad = aides.hand_problems(text)
            if bad:
                return None, f"caractère interdit dans le texte manuscrit : {bad[0]}"
            total += len(text)
            out.extend(split_long(text))
        else:
            text = " ".join(para.split())
            if "$" in text or "\\" in text:
                return None, "LaTeX dans le texte imprimé"
            total += len(text)
            out.append(typo_fr(text))
    if not manuscrit:
        # imprimé : le nombre de paragraphes importe peu, seule compte la page
        from .handwritten import printed_fits
        max_formulas = max(max_formulas, PRINT_MAX_FORMULAS)
        max_chars = max(max_chars, PRINT_MAX_CHARS)
        if out and formulas <= max_formulas and total <= max_chars and not printed_fits(out):
            return None, "trop long pour la page imprimée"
    if not out or formulas > max_formulas or (manuscrit and len(out) > max_paragraphs + 3):
        return None, ("trop de formules" if formulas > max_formulas
                      else "nombre de paragraphes hors limites")
    if total > max_chars or (manuscrit and hand_lines(out) > MAX_LINES):
        if not manuscrit:
            return None, f"trop long : {total} caractères pour {max_chars} au plus"
        return None, (f"trop long : {hand_lines(out)} lignes manuscrites pour {MAX_LINES} au plus "
                      "(deux tiers de la page)")
    if any(name_in(p, names) for p in out):
        return None, "nom propre"
    if _no_praise(facts_text) and any(_PRAISE.search(p) for p in out if not is_formula(p)):
        return None, "félicitations sous la moyenne"
    text = " ".join(p for p in out if not is_formula(p))
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if _HEDGE.search(sentence) and not ("virgule" in sentence and "virgule_oubliee" in (facts_text or "")):
            return None, "hésitation (« peut-être ») : le diagnostic est donné"
    if '"points"' not in (facts_text or "") and _POINTS_LOST.search(text):
        return None, "points perdus annoncés à un élève qui n'est pas en réussite"
    return out, ""
