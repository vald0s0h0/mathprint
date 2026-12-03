"""Moteurs d'IA de l'assistant, en ligne de commande sur l'abonnement (décisions 8 à 13 bis).

Trois moteurs, essayés dans l'ordre `settings.ia_ordre` :
  • opus  → `claude -p --model opus` (l'alias désigne toujours le dernier Opus) ;
  • sol   → `codex exec --model <settings.ia_model_sol>` ;
  • argon → `gemini --model <settings.ia_model_argon>`.

Un moteur dont la fenêtre d'usage est épuisée est mis en pause une heure et le suivant
prend la main. Si tous sont indisponibles, `IAUnavailable` dit quand réessayer : le
sujet passe « en pause » et le travail déjà fait est gardé (décision 13).
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from ...config import settings
from .. import cli_llm

logger = logging.getLogger(__name__)

ENGINES = {"opus": "claude", "sol": "codex", "argon": "gemini"}
ENGINE_LABELS = {"opus": "Opus", "sol": "Sol", "argon": "Argon"}
PAUSE = timedelta(hours=1)
_PAUSED: dict[str, datetime] = {}
_LOCK = threading.Lock()
# un seul appel à la fois par moteur : l'abonnement est partagé par tous (13 bis)
_ENGINE_LOCKS = {name: threading.Lock() for name in ENGINES}


class IAUnavailable(RuntimeError):
    def __init__(self, message: str, retry_at: datetime | None = None):
        super().__init__(message)
        self.retry_at = retry_at


def _now() -> datetime:
    return datetime.now(timezone.utc)


def order() -> list[str]:
    names = [n.strip() for n in (settings.ia_ordre or "").split(",") if n.strip()]
    return [n for n in names if n in ENGINES] or ["opus"]


def model_of(engine: str) -> str:
    return str(getattr(settings, f"ia_model_{engine}") or engine)


def binary_of(engine: str) -> str | None:
    cli = ENGINES[engine]
    return {"claude": cli_llm.claude_binary, "codex": cli_llm.codex_binary,
            "gemini": cli_llm.gemini_binary}[cli]()


def status() -> list[dict]:
    """État des moteurs, pour la page d'administration."""
    now = _now()
    out = []
    for name in order():
        paused = _PAUSED.get(name)
        out.append({"engine": name, "label": ENGINE_LABELS[name], "cli": ENGINES[name],
                    "model": model_of(name), "installed": bool(binary_of(name)),
                    "paused_until": paused.isoformat() if paused and paused > now else None})
    return out


def _pause(engine: str) -> None:
    with _LOCK:
        _PAUSED[engine] = _now() + PAUSE


def available() -> list[str]:
    now = _now()
    return [n for n in order() if binary_of(n) and not (_PAUSED.get(n) and _PAUSED[n] > now)]


def ask(system: str, text: str, *, usage: list | None = None, effort: str = "",
        engines: list[str] | None = None) -> tuple[object, str]:
    """Un appel neuf, sans outil. Rend (JSON reçu, moteur utilisé).

    `usage` reçoit une ligne par appel : moteur, modèle, tailles et consommation
    rapportée par la ligne de commande, pour l'estimation affichée au professeur."""
    tried = []
    for engine in engines or order():
        if engine not in available():
            continue
        cli = ENGINES[engine]
        model = model_of(engine)
        tried.append(engine)
        with _ENGINE_LOCKS[engine]:
            before = len(cli_llm.USAGE)
            started = _now()
            try:
                result = cli_llm.ask_cli(cli, model, system, text, effort=effort,
                                         timeout=settings.ia_timeout_s)
            except cli_llm.CliError as exc:
                if exc.stop:
                    logger.warning("IA %s indisponible : %s", engine, exc)
                    _pause(engine)
                    continue
                raise
        if usage is not None:
            line = cli_llm.USAGE[-1] if len(cli_llm.USAGE) > before else {}
            usage.append({"engine": engine, "model": model, "chars_in": len(system) + len(text),
                          "seconds": round((_now() - started).total_seconds(), 1),
                          "usage": line.get("usage") or {}, "cost_usd": line.get("cost_usd")})
        return result, engine
    paused = [d for n, d in _PAUSED.items() if d > _now()]
    retry = min(paused) if paused else None
    raise IAUnavailable("Aucun moteur d'IA disponible" + (f" (essayés : {', '.join(tried)})" if tried else ""),
                        retry)


def tokens_of(usage: list[dict]) -> int:
    """Tokens consommés d'après les relevés des lignes de commande (entrée, cache
    compris, et sortie) ; à défaut, une estimation à 4 caractères par token."""
    total = 0
    for line in usage or []:
        u = line.get("usage") or {}
        known = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                                  "cache_read_input_tokens", "cache_creation_input_tokens"))
        total += known or int(line.get("chars_in", 0) / 4)
    return total
