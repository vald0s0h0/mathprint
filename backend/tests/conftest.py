import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def _no_card_disk_cache(monkeypatch):
    """Le cache disque des cartes masquerait les rendus que certains tests
    espionnent, et écrirait dans le vrai dossier de données."""
    from app.services import card_preview
    monkeypatch.setattr(card_preview, "DISK_CACHE", False)


@pytest.fixture(autouse=True)
def _no_handwriting_api(monkeypatch):
    """L'API manuscrite (~/handwriting) peut tourner sur le Mac : aucun test ne doit
    l'appeler ni l'attendre. Les tests qui la simulent remettent `api` eux-mêmes."""
    from app.config import settings
    monkeypatch.setattr(settings, "handwriting_api_url", "")
    monkeypatch.setattr(settings, "handwriting_wait_s", 0)


@pytest.fixture(autouse=True)
def _no_appreciation_resume(monkeypatch):
    """Le démarrage de l'app reprend les rédactions interrompues (claude -p) :
    jamais pendant un test."""
    from app.services import appreciation_job
    monkeypatch.setattr(appreciation_job, "resume_interrupted", lambda db: [])


@pytest.fixture(autouse=True)
def _no_bank_sync(monkeypatch):
    """Le démarrage de l'app tire la banque git en fond : jamais la vraie pendant un test."""
    from app.config import settings
    monkeypatch.setattr(settings, "banque_sync_minutes", 0)
