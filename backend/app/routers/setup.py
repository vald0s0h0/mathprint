"""Écran de démarrage (premier lancement) : crée l'unique compte
administrateur tant qu'aucun utilisateur n'existe. Volontairement SANS
dépendance d'authentification (il n'y a encore personne à authentifier) —
la sécurité tient au verrou "un seul appel possible, tant que la table
`users` est vide", vérifié à chaque requête.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import ProviderConfig, TeacherProfile, User
from ..services.security import hash_password, make_token

router = APIRouter(prefix="/api/setup", tags=["setup"])

# Mistral OCR et Gemini ne servaient qu'à l'ancienne fabrication d'exercices dans
# l'app, retirée le 04/12 : plus de clé à configurer.
ALLOWED_PROVIDERS = {"mathpix", "deepseek-flash", "deepseek-pro", "anthropic"}


class ProviderSetupIn(BaseModel):
    model: str = ""
    secret: str = ""


class SetupIn(BaseModel):
    email: str
    display_name: str = ""
    password: str
    # clés optionnelles parmi ALLOWED_PROVIDERS ; toute absente/vide laisse le
    # fournisseur sur son repli déterministe hors-ligne
    providers: dict[str, ProviderSetupIn] = {}


def _already_configured(db: Session) -> bool:
    return db.query(User).first() is not None


@router.get("/status")
def setup_status(db: Session = Depends(get_db)):
    return {"needs_setup": not _already_configured(db)}


@router.post("")
def create_first_admin(body: SetupIn, db: Session = Depends(get_db)):
    if _already_configured(db):
        raise HTTPException(409, "Kiro & Nina est déjà configuré")
    email = body.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(422, "E-mail invalide")
    if len(body.password) < 8:
        raise HTTPException(422, "Le mot de passe doit compter au moins 8 caractères")

    user = User(email=email, password_hash=hash_password(body.password),
               display_name=body.display_name.strip() or "Professeur", role="admin")
    db.add(user)
    db.flush()
    # Le premier compte est un professeur autonome : il crée ses classes sans
    # établissement, après avoir choisi son programme et sa matière (Paramètres).
    db.add(TeacherProfile(name=user.display_name, service_mode="autonomous",
                          user_id=user.id, email=email))

    for provider, cfg in body.providers.items():
        if provider not in ALLOWED_PROVIDERS or not cfg.secret.strip():
            continue
        db.add(ProviderConfig(provider=provider, model=cfg.model.strip(),
                              encrypted_secret=cfg.secret.strip(), active=True))

    db.commit()
    return {"token": make_token(user),
            "user": {"id": user.id, "email": user.email,
                     "display_name": user.display_name, "role": user.role}}
