"""Onglet Paramètres → Données (§9.6) : vue d'ensemble et suppression
définitive des classes, élèves, sujets et corrections — y compris les
fichiers stockés sur le volume. Contrairement aux suppressions "douces"
existantes (archivage de classe, désactivation d'élève), tout ici est
irréversible : pas de corbeille, pas d'audit de restauration.
"""
import shutil
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import event, or_
from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    Annotation, Assessment, Competency, ConnectorPrintJob, Copy, CopyItem, CopyItemResult,
    CopyResult, CompetencyEvidence, CompetencyStateHistory, DocumentPage,
    FileObject, GeneratedExercise, GradingDecision, Job, ManualReview,
    OcrAttempt, OcrCrop, OcrDecision, OcrEngineRead, OcrJob, ResponseZone, SchoolClass,
    ScanBatch, ScannedPage, Student,
    OcrShadowReading, StudentCompetencyState, StudentLearningEvent, StudentLevel, StudentReport,
    StudentResponse,
)
from .print_connectors import _job_document_path

_AFTER_COMMIT = "data_admin_files_after_commit"


def _after_commit(db: Session, action: Callable[[], None]) -> None:
    """Efface un fichier seulement une fois la suppression VALIDÉE en base.

    Avant, fichiers et dossiers partaient d'abord ; si la base refusait ensuite
    (clé étrangère oubliée), elle revenait en arrière mais pas le disque. Le
    03/12, quatre « Effacer la correction » en erreur 500 ont ainsi détruit le
    PDF et les images d'un lot (6e3 « Les opérations ») resté intact en base,
    et le dépôt suivant a remplacé ses 26 pages par 2."""
    pending = db.info.get(_AFTER_COMMIT)
    if pending is None:
        pending = db.info[_AFTER_COMMIT] = []

        def run(session: Session) -> None:
            for act in session.info.pop(_AFTER_COMMIT, []):
                act()

        def drop(session: Session) -> None:
            session.info.pop(_AFTER_COMMIT, None)

        event.listen(db, "after_commit", run, once=True)
        event.listen(db, "after_rollback", drop, once=True)
    pending.append(action)


def _unlink_after_commit(db: Session, path: Path) -> None:
    _after_commit(db, lambda: path.unlink(missing_ok=True))


def _rmtree_after_commit(db: Session, path: Path) -> None:
    _after_commit(db, lambda: shutil.rmtree(path, ignore_errors=True))


def _delete_ocr_cascade(db: Session, *, batch_ids: list[str] | None = None,
                        zone_ids: list[str] | None = None) -> None:
    """Lecture OCR multicouche (découpes, tâches moteurs, lectures, décisions) d'un
    lot ou de zones : `ocr_crops` référence le lot ET la zone, `ocr_decisions` la
    zone. Oubliées, elles faisaient échouer toute suppression de correction ou
    d'élève passée par la cascade (erreur 500 au moment de la validation)."""
    conds = []
    if batch_ids:
        conds.append(OcrCrop.batch_id.in_(batch_ids))
    if zone_ids:
        conds.append(OcrCrop.zone_id.in_(zone_ids))
    if not conds:
        return
    crops = db.query(OcrCrop.id, OcrCrop.image_path).filter(or_(*conds)).all()
    crop_ids = [c.id for c in crops]
    if crop_ids:
        db.query(OcrEngineRead).filter(OcrEngineRead.crop_id.in_(crop_ids)).delete(synchronize_session=False)
        db.query(OcrJob).filter(OcrJob.crop_id.in_(crop_ids)).delete(synchronize_session=False)
        db.query(OcrDecision).filter(OcrDecision.crop_id.in_(crop_ids)).delete(synchronize_session=False)
    if zone_ids:
        db.query(OcrDecision).filter(OcrDecision.zone_id.in_(zone_ids)).delete(synchronize_session=False)
    if batch_ids:
        db.query(OcrDecision).filter(OcrDecision.batch_id.in_(batch_ids)).delete(synchronize_session=False)
    if crop_ids:
        db.query(OcrCrop).filter(OcrCrop.id.in_(crop_ids)).delete(synchronize_session=False)
    for crop in crops:
        if crop.image_path:   # relatif au volume de données (ocr_cascade)
            _unlink_after_commit(db, settings.data_dir / crop.image_path)


def _delete_file_objects(db: Session, owner_type: str, owner_ids: list[str]) -> int:
    rows = (db.query(FileObject)
            .filter(FileObject.owner_type == owner_type, FileObject.owner_id.in_(owner_ids))
            .all()) if owner_ids else []
    for fo in rows:
        _unlink_after_commit(db, Path(fo.storage_path))
    n = len(rows)
    if owner_ids:
        db.query(FileObject).filter(
            FileObject.owner_type == owner_type, FileObject.owner_id.in_(owner_ids),
        ).delete(synchronize_session=False)
    return n


def _delete_copies(db: Session, copy_ids: list[str]) -> None:
    """Supprime des copies et tout ce qui en dérive (items, pages, zones,
    réponses, décisions, revues, annotations). Ne touche pas aux lots de
    scan eux-mêmes : d'autres copies du même lot peuvent y survivre (cas
    d'une suppression d'élève au sein d'une classe intacte)."""
    if not copy_ids:
        return
    db.query(StudentLearningEvent).filter(
        StudentLearningEvent.copy_id.in_(copy_ids)).delete(synchronize_session=False)
    item_ids = [i.id for i in db.query(CopyItem.id).filter(CopyItem.copy_id.in_(copy_ids)).all()]
    page_ids = [p.id for p in db.query(DocumentPage.id).filter(DocumentPage.copy_id.in_(copy_ids)).all()]
    zone_ids = [z.id for z in db.query(ResponseZone.id).filter(ResponseZone.item_id.in_(item_ids)).all()]
    if zone_ids:
        db.query(OcrShadowReading).filter(OcrShadowReading.zone_id.in_(zone_ids)).delete(synchronize_session=False)
        _delete_ocr_cascade(db, zone_ids=zone_ids)
    response_ids = [r.id for r in
                    db.query(StudentResponse.id).filter(StudentResponse.copy_item_id.in_(item_ids)).all()]
    decision_ids = [d.id for d in
                    db.query(GradingDecision.id).filter(GradingDecision.response_id.in_(response_ids)).all()]

    # résultats consolidés (§ barème) : dérivés des copies, ils en deviennent
    # orphelins si on ne les supprime pas ici (CopyItemResult d'abord, il pointe
    # vers CopyResult).
    result_ids = [r.id for r in db.query(CopyResult.id).filter(CopyResult.copy_id.in_(copy_ids)).all()]

    db.query(ManualReview).filter(ManualReview.decision_id.in_(decision_ids)).delete(synchronize_session=False)
    db.query(GradingDecision).filter(GradingDecision.id.in_(decision_ids)).delete(synchronize_session=False)
    db.query(StudentResponse).filter(StudentResponse.id.in_(response_ids)).delete(synchronize_session=False)
    db.query(OcrAttempt).filter(OcrAttempt.zone_id.in_(zone_ids)).delete(synchronize_session=False)
    db.query(Annotation).filter(Annotation.copy_id.in_(copy_ids)).delete(synchronize_session=False)
    db.query(ScannedPage).filter(ScannedPage.page_id.in_(page_ids)).delete(synchronize_session=False)
    db.query(ResponseZone).filter(ResponseZone.id.in_(zone_ids)).delete(synchronize_session=False)
    db.query(DocumentPage).filter(DocumentPage.id.in_(page_ids)).delete(synchronize_session=False)
    db.query(CopyItemResult).filter(CopyItemResult.copy_result_id.in_(result_ids)).delete(synchronize_session=False)
    db.query(CopyItemResult).filter(CopyItemResult.copy_item_id.in_(item_ids)).delete(synchronize_session=False)
    db.query(CopyResult).filter(CopyResult.copy_id.in_(copy_ids)).delete(synchronize_session=False)
    db.query(CopyItem).filter(CopyItem.id.in_(item_ids)).delete(synchronize_session=False)

    cache_dirs = {c[0] for c in db.query(Assessment.id).join(
        Copy, Copy.assessment_id == Assessment.id).filter(Copy.id.in_(copy_ids)).all()}
    for aid in cache_dirs:
        for cid in copy_ids:
            _unlink_after_commit(
                db, settings.data_dir / "assessments" / aid / "generated" / "copies" / f"{cid}.pdf")

    db.query(Copy).filter(Copy.id.in_(copy_ids)).delete(synchronize_session=False)


def delete_assessment(db: Session, assessment: Assessment) -> dict:
    """Supprime un sujet (brouillon ou déjà généré/corrigé) et l'intégralité
    de ses données : copies, lots de scan, fichiers PDF/images sur le
    volume."""
    copy_ids = [c.id for c in db.query(Copy.id).filter_by(assessment_id=assessment.id).all()]
    batch_ids = [b.id for b in db.query(ScanBatch.id).filter_by(assessment_id=assessment.id).all()]

    _delete_copies(db, copy_ids)
    # lots blocked/non identifiés : pas rattachés à une page, donc pas couverts
    # par _delete_copies (qui filtre par page_id) — nettoyage explicite ici.
    db.query(ScannedPage).filter(ScannedPage.batch_id.in_(batch_ids)).delete(synchronize_session=False)
    _delete_ocr_cascade(db, batch_ids=batch_ids)
    _delete_file_objects(db, "scan_batch", batch_ids)
    db.query(ScanBatch).filter(ScanBatch.id.in_(batch_ids)).delete(synchronize_session=False)
    _delete_file_objects(db, "assessment", [assessment.id])
    db.query(Job).filter_by(assessment_id=assessment.id).delete(synchronize_session=False)
    # tâches d'impression des connecteurs (FK vers assessments) + leur PDF
    for pj in db.query(ConnectorPrintJob).filter_by(assessment_id=assessment.id).all():
        path = _job_document_path(pj) if pj.document_relpath else None
        if path:
            _unlink_after_commit(db, path)
    db.query(ConnectorPrintJob).filter_by(assessment_id=assessment.id).delete(synchronize_session=False)

    n_copies, n_batches = len(copy_ids), len(batch_ids)
    db.delete(assessment)
    _rmtree_after_commit(db, settings.data_dir / "assessments" / assessment.id)
    return {"copies": n_copies, "scan_batches": n_batches}


def delete_student(db: Session, student: Student) -> dict:
    """Supprime définitivement un élève : copies (et leurs corrections),
    historique pédagogique (compétences, niveaux, comptes rendus)."""
    copy_ids = [c.id for c in db.query(Copy.id).filter_by(student_id=student.id).all()]
    _delete_copies(db, copy_ids)
    db.query(StudentCompetencyState).filter_by(student_id=student.id).delete(synchronize_session=False)
    db.query(CompetencyEvidence).filter_by(student_id=student.id).delete(synchronize_session=False)
    db.query(CompetencyStateHistory).filter_by(student_id=student.id).delete(synchronize_session=False)
    db.query(StudentLevel).filter_by(student_id=student.id).delete(synchronize_session=False)
    db.query(StudentReport).filter_by(student_id=student.id).delete(synchronize_session=False)
    db.query(StudentLearningEvent).filter_by(student_id=student.id).delete(synchronize_session=False)
    n_copies = len(copy_ids)
    db.delete(student)
    return {"copies": n_copies}


def delete_class(db: Session, cls: SchoolClass) -> dict:
    """Supprime une classe : tous ses sujets (et leurs corrections) puis
    tous ses élèves (y compris ceux déjà désactivés)."""
    assessments = db.query(Assessment).filter_by(class_id=cls.id).all()
    n_copies = n_batches = 0
    for a in assessments:
        r = delete_assessment(db, a)
        n_copies += r["copies"]
        n_batches += r["scan_batches"]
    students = db.query(Student).filter_by(class_id=cls.id).all()
    for s in students:
        delete_student(db, s)
    n_students = len(students)
    db.delete(cls)
    return {"assessments": len(assessments), "students": n_students,
            "copies": n_copies, "scan_batches": n_batches}


def purge_correction_tracking(db: Session, assessment: Assessment) -> dict:
    """Retire du SUIVI DES ÉLÈVES tout ce que la validation de ce sujet y a
    propagé (pipeline.finalize_batch) : preuves de compétence et leur
    historique, niveaux posés par ce sujet, appréciations des copies. Les états
    de compétence des élèves touchés sont RECONSTRUITS en rejouant, dans
    l'ordre, leurs preuves restantes (autres sujets) — supprimés s'il n'en
    reste aucune. Le sujet et ses copies générées sont conservés."""
    from .forgetting import apply_evidence

    copies = db.query(Copy).filter_by(assessment_id=assessment.id).all()
    copy_ids = [c.id for c in copies]
    item_ids = ([i for (i,) in db.query(CopyItem.id).filter(CopyItem.copy_id.in_(copy_ids)).all()]
                if copy_ids else [])
    evidence = (db.query(CompetencyEvidence).filter(CompetencyEvidence.item_id.in_(item_ids)).all()
                if item_ids else [])
    ev_ids = [e.id for e in evidence]
    if copy_ids:
        db.query(StudentLearningEvent).filter(
            StudentLearningEvent.copy_id.in_(copy_ids)).delete(synchronize_session=False)
    student_ids = sorted({e.student_id for e in evidence})
    if ev_ids:
        db.query(CompetencyEvidence).filter(
            CompetencyEvidence.id.in_(ev_ids)).delete(synchronize_session=False)
    rebuilt = 0
    if student_ids:
        # reconstruction complète des élèves touchés : état + historique
        # repartent de zéro, puis leurs preuves RESTANTES sont rejouées
        db.query(CompetencyStateHistory).filter(
            CompetencyStateHistory.student_id.in_(student_ids)).delete(synchronize_session=False)
        db.query(StudentCompetencyState).filter(
            StudentCompetencyState.student_id.in_(student_ids)).delete(synchronize_session=False)
        db.flush()
        remaining = (db.query(CompetencyEvidence)
                     .filter(CompetencyEvidence.student_id.in_(student_ids))
                     .order_by(CompetencyEvidence.observed_at, CompetencyEvidence.id).all())
        for ev in remaining:
            apply_evidence(db, ev)
            db.flush()
            rebuilt += 1
    levels = (db.query(StudentLevel).filter_by(assessment_id=assessment.id)
              .delete(synchronize_session=False))
    for c in copies:
        c.appreciation_json = None
    return {"evidence": len(ev_ids), "students": len(student_ids),
            "evidence_replayed": rebuilt, "levels": levels}


def delete_scan_batch(db: Session, batch: ScanBatch, purge_tracking: bool = False) -> dict:
    """Supprime un seul lot de scans (une « correction ») sans toucher au
    sujet ni aux autres lots : réponses, décisions, revues et fichiers
    (scan original + recadrages) de ce lot uniquement. Les copies
    concernées repassent au statut "generated".

    `purge_tracking` : quand le sujet n'a plus aucun lot, retire aussi du suivi
    des élèves ce que sa validation y avait propagé (purge_correction_tracking)
    — sans cela, preuves de compétence, courbe d'oubli et niveaux survivent à
    la correction supprimée."""
    assessment = db.get(Assessment, batch.assessment_id)
    scanned_pages = db.query(ScannedPage).filter_by(batch_id=batch.id).all()
    page_ids = [sp.page_id for sp in scanned_pages if sp.page_id]

    zone_ids = [z.id for z in db.query(ResponseZone.id).filter(ResponseZone.page_id.in_(page_ids)).all()]
    response_ids = [r.id for r in
                    db.query(StudentResponse.id).filter(StudentResponse.zone_id.in_(zone_ids)).all()]
    decision_ids = [d.id for d in
                    db.query(GradingDecision.id).filter(GradingDecision.response_id.in_(response_ids)).all()]

    db.query(ManualReview).filter(ManualReview.decision_id.in_(decision_ids)).delete(synchronize_session=False)
    db.query(GradingDecision).filter(GradingDecision.id.in_(decision_ids)).delete(synchronize_session=False)
    db.query(StudentResponse).filter(StudentResponse.id.in_(response_ids)).delete(synchronize_session=False)
    db.query(OcrAttempt).filter(OcrAttempt.zone_id.in_(zone_ids)).delete(synchronize_session=False)
    db.query(Annotation).filter(Annotation.zone_id.in_(zone_ids)).delete(synchronize_session=False)
    _delete_ocr_cascade(db, batch_ids=[batch.id], zone_ids=zone_ids)

    affected_copy_ids: set[str] = set()
    for dp in (db.query(DocumentPage).filter(DocumentPage.id.in_(page_ids)).all() if page_ids else []):
        copy = db.get(Copy, dp.copy_id)
        if copy and copy.status in ("read", "graded", "finalized"):
            copy.status = "generated"
            copy.appreciation_json = None
            affected_copy_ids.add(copy.id)

    # résultats consolidés de ces copies : ils faisaient partie de la correction
    # supprimée, ils repartiront à la prochaine finalisation (dérivés, jamais
    # corrigés à la main) — les garder laisserait un suivi fantôme.
    if affected_copy_ids:
        cids = list(affected_copy_ids)
        result_ids = [r.id for r in db.query(CopyResult.id).filter(CopyResult.copy_id.in_(cids)).all()]
        db.query(CopyItemResult).filter(
            CopyItemResult.copy_result_id.in_(result_ids)).delete(synchronize_session=False)
        db.query(CopyResult).filter(CopyResult.copy_id.in_(cids)).delete(synchronize_session=False)

    db.query(ScannedPage).filter_by(batch_id=batch.id).delete(synchronize_session=False)
    _delete_file_objects(db, "scan_batch", [batch.id])

    if assessment:
        derived_dir = settings.data_dir / "assessments" / assessment.id / "scans" / "derived"
        for zid in zone_ids:
            _unlink_after_commit(db, derived_dir / f"{zid}.png")
        # fonds « copie + overlay » recadrés (une image par page scannée) —
        # sinon ils survivent à la correction supprimée
        for pid in page_ids:
            _unlink_after_commit(db, derived_dir / f"page-{pid}.png")
        remaining = (db.query(ScanBatch)
                     .filter(ScanBatch.assessment_id == assessment.id, ScanBatch.id != batch.id)
                     .count())
        if remaining == 0:
            # plus aucun lot : le sujet n'a plus de correction. On retire les
            # overlays (copies corrigées, toujours régénérables) et on ramène le
            # sujet à « imprimé » pour qu'il réapparaisse « en attente de scan ».
            if assessment.status == "finalized":
                assessment.status = "printed"
            _rmtree_after_commit(db, settings.data_dir / "assessments" / assessment.id / "overlays")
            # images de pages par POSITION de scan (source-{i}.png, aperçu de la
            # page de sécurité) : ni zone ni page ne les nomme, elles
            # survivaient au lot supprimé — tout le dossier dérivé part avec lui
            _rmtree_after_commit(db, derived_dir)
            tracking = purge_correction_tracking(db, assessment) if purge_tracking else None
        else:
            tracking = None
    else:
        tracking = None

    db.delete(batch)
    out = {"pages": len(scanned_pages), "responses": len(response_ids)}
    if tracking is not None:
        out["tracking"] = tracking
    return out


# ============================================================ données orphelines

# Chaque entrée : (libellé, colonne FK enfant, colonne clé parent, FK nullable ?).
# Une ligne est orpheline quand sa FK non nulle ne pointe vers aucun parent
# existant. L'ordre va des feuilles vers les racines pour qu'une passe de purge
# nettoie un maximum d'un coup ; les orphelins transitifs restants (un parent
# supprimé rend ses enfants orphelins) sont rattrapés par une 2e passe.
_ORPHAN_CHECKS: list[tuple] = [
    ("Revues de correction sans décision", ManualReview.decision_id, GradingDecision.id, False),
    ("Décisions sans réponse élève", GradingDecision.response_id, StudentResponse.id, False),
    ("Réponses élève sans exercice de copie", StudentResponse.copy_item_id, CopyItem.id, False),
    ("Lectures OCR sans zone", OcrAttempt.zone_id, ResponseZone.id, False),
    ("Zones sans page", ResponseZone.page_id, DocumentPage.id, False),
    ("Zones sans exercice de copie", ResponseZone.item_id, CopyItem.id, False),
    ("Résultats d'exercice sans résultat de copie", CopyItemResult.copy_result_id, CopyResult.id, False),
    ("Résultats de copie sans copie", CopyResult.copy_id, Copy.id, False),
    ("Résultats de copie sans sujet", CopyResult.assessment_id, Assessment.id, False),
    ("Annotations sans copie", Annotation.copy_id, Copy.id, False),
    ("Pages scannées sans lot", ScannedPage.batch_id, ScanBatch.id, False),
    ("Pages de copie sans copie", DocumentPage.copy_id, Copy.id, False),
    ("Exercices de copie sans copie", CopyItem.copy_id, Copy.id, False),
    ("Lots de scan sans sujet", ScanBatch.assessment_id, Assessment.id, False),
    ("Copies sans sujet", Copy.assessment_id, Assessment.id, False),
    ("Copies sans élève", Copy.student_id, Student.id, False),
    ("Sujets sans classe", Assessment.class_id, SchoolClass.id, False),
    ("Élèves sans classe", Student.class_id, SchoolClass.id, True),
    ("Preuves de compétence sans élève", CompetencyEvidence.student_id, Student.id, False),
    ("Journal d'erreurs sans élève", StudentLearningEvent.student_id, Student.id, False),
    ("Historique de compétence sans élève", CompetencyStateHistory.student_id, Student.id, False),
    ("Niveaux sans élève", StudentLevel.student_id, Student.id, False),
    ("Comptes rendus sans élève", StudentReport.student_id, Student.id, False),
    ("Exercices de banque sans compétence", GeneratedExercise.competency_id, Competency.id, False),
    ("Jobs sans sujet", Job.assessment_id, Assessment.id, True),
]

# owner_type de FileObject dont l'owner_id EST une clé de table (donc vérifiable).
# "sesamaths_manual" est exclu : son owner_id est un niveau ("5e"), pas un id.
_FILE_OWNERS = {"assessment": Assessment, "scan_batch": ScanBatch}


def _orphan_query(db: Session, fk_col, parent_pk, nullable: bool):
    q = db.query(fk_col.class_).filter(fk_col.notin_(db.query(parent_pk)))
    if nullable:
        q = q.filter(fk_col.isnot(None))
    return q


def _orphan_file_query(db: Session, owner_type: str, parent_model):
    return (db.query(FileObject)
            .filter(FileObject.owner_type == owner_type,
                    FileObject.owner_id.notin_(db.query(parent_model.id))))


def find_orphans(db: Session) -> list[dict]:
    """Recense les lignes pointant vers un parent disparu, table par table —
    pour un ménage propre de la base sans deviner où sont les restes. Ne
    supprime rien : c'est purge_orphans qui agit."""
    out = []
    for label, fk_col, parent_pk, nullable in _ORPHAN_CHECKS:
        n = _orphan_query(db, fk_col, parent_pk, nullable).count()
        if n:
            out.append({"label": label, "count": n})
    files = sum(_orphan_file_query(db, ot, pm).count() for ot, pm in _FILE_OWNERS.items())
    if files:
        out.append({"label": "Fichiers sans propriétaire (PDF/images)", "count": files})
    return out


def purge_orphans(db: Session) -> dict:
    """Supprime toutes les lignes orphelines (et les fichiers orphelins sur le
    volume). Plusieurs passes : supprimer un orphelin peut en révéler d'autres
    (ses propres enfants). S'arrête dès qu'une passe ne supprime plus rien."""
    total = 0
    for _ in range(6):
        pass_deleted = 0
        for _label, fk_col, parent_pk, nullable in _ORPHAN_CHECKS:
            pass_deleted += _orphan_query(db, fk_col, parent_pk, nullable).delete(
                synchronize_session=False)
        for owner_type, parent_model in _FILE_OWNERS.items():
            for fo in _orphan_file_query(db, owner_type, parent_model).all():
                Path(fo.storage_path).unlink(missing_ok=True)
                db.delete(fo)
                pass_deleted += 1
        db.flush()
        total += pass_deleted
        if not pass_deleted:
            break
    return {"deleted": total}
