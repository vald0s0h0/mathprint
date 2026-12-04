"""Clients Mathpix / DeepSeek / Claude (§6.3, §8). Gemini et Mistral OCR, qui ne
servaient qu'à l'ancienne fabrication d'exercices dans l'app, ont été retirés le 04/12.

Règles appliquées ici :
- aucun nom d'élève ne transite (pseudonymes uniquement, RM-010) ;
- modèles lus depuis provider_configs / registre par défaut (RM-011) ;
- coûts et tokens enregistrés à chaque appel (api_usage_events) ;
- budgets : un dépassement suspend les appels sans bloquer les données (RM-015) ;
- mode mock : réponses simulées déterministes pour développement et tests.
"""
import hashlib
import base64
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FutureTimeout
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from sqlalchemy.orm import Session

from ..config import settings
from ..models import ApiUsageEvent, ProviderConfig

logger = logging.getLogger(__name__)


class BudgetExceeded(Exception):
    pass


class ProviderConfigError(Exception):
    """Identifiants d'un provider absents ou mal formés (message actionnable
    remonté tel quel sur batch.error, pas une erreur HTTP brute)."""


class LLMTimeout(Exception):
    """Appel LLM sans réponse complète dans le délai total imparti."""


# Les appels LLM passent par ce petit pool pour pouvoir imposer un délai
# TOTAL (settings.llm_call_timeout_s). Le timeout httpx (par lecture socket)
# ne protège pas d'un serveur qui maintient la connexion en envoyant des
# octets au compte-gouttes — cause observée d'un worker bloqué des heures
# sur api.deepseek.com. Un appel abandonné laisse son thread se terminer
# seul (ReadTimeout httpx ou fin de réponse) ; le pool borne l'accumulation.
_HTTP_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="llm-http")


def _post_with_deadline(url: str, *, headers: dict, json_body: dict,
                        timeout: float, provider: str,
                        total_timeout: float | None = None) -> httpx.Response:
    # `total_timeout` : délai TOTAL propre à l'appelant. Le défaut
    # (llm_call_timeout_s) est calibré sur des réponses courtes ; une génération
    # légitimement longue (un LOT d'exercices Indigo = plusieurs milliers de
    # tokens de sortie) le dépasse sans être bloquée pour autant — l'abandonner
    # à 180 s faisait échouer TOUS les lots, qui repartaient un par un et
    # épuisaient le budget quotidien (cf. incident A1.3 du 02/08).
    total = total_timeout or settings.llm_call_timeout_s
    # `timeout` est un délai PAR PHASE (connexion, écriture, lecture). La
    # réponse n'étant pas streamée, elle n'arrive qu'une fois le modèle
    # terminé : la phase de LECTURE dure donc aussi longtemps que la réflexion.
    # Avec 60 s de lecture sous un délai total de 600 s, tout appel de plus
    # d'une minute mourait en ReadTimeout et le budget généreux de l'appelant
    # ne servait à rien (mode multipass : la moitié des exercices perdus).
    # La lecture reçoit donc le délai TOTAL ; connexion et écriture gardent le
    # délai court, qui est celui qui détecte un serveur injoignable.
    started = time.monotonic()
    future = _HTTP_POOL.submit(httpx.post, url, headers=headers, json=json_body,
                               timeout=httpx.Timeout(timeout, read=max(timeout, total)))
    try:
        resp = future.result(timeout=total)
    except _FutureTimeout:
        future.cancel()
        logger.warning("%s : aucune réponse complète après %ss — appel abandonné",
                       provider, total)
        raise LLMTimeout(
            f"{provider} : pas de réponse complète après {total}s "
            f"(appel abandonné, il sera retenté)") from None
    elapsed = time.monotonic() - started
    if elapsed > 30:
        logger.info("%s : réponse en %.0fs", provider, elapsed)
    return resp


# premier objet {...} d'un texte (extraction tolérante de JSON)
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)


def _decode_json_content(content: Any) -> Any:
    """Décode une sortie JSON en tolérant les fences et un court préambule.

    `response_format=json_object` réduit fortement ces écarts sans les éliminer
    (proxy, modèle ou réponse tronquée). On n'utilise pas une regex gourmande :
    `raw_decode` s'arrête exactement à la fin du premier objet JSON complet.
    """
    if isinstance(content, (dict, list)):
        return content
    if not isinstance(content, str) or not content.strip():
        raise ValueError("contenu DeepSeek vide")
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as first:
        starts = [p for p in (text.find("{"), text.find("[")) if p >= 0]
        if not starts:
            raise ValueError("aucun objet JSON dans la réponse") from first
        try:
            value, _end = json.JSONDecoder().raw_decode(text[min(starts):])
            return value
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON incomplet ou invalide à la position {exc.pos}") from exc


def _today_cost(db: Session, provider: str) -> float:
    since = datetime.now(timezone.utc) - timedelta(days=1)
    rows = db.query(ApiUsageEvent).filter(
        ApiUsageEvent.provider == provider, ApiUsageEvent.created_at >= since).all()
    return sum(r.estimated_cost for r in rows)


def _record(db: Session, provider: str, model: str, operation: str, *,
            input_tokens=0, output_tokens=0, units=0, cost=0.0, correlation_id=None):
    db.add(ApiUsageEvent(provider=provider, model=model, operation=operation,
                         input_tokens=input_tokens, output_tokens=output_tokens,
                         units=units, estimated_cost=cost, correlation_id=correlation_id))
    db.commit()


def _config(db: Session, provider: str) -> ProviderConfig | None:
    return db.query(ProviderConfig).filter_by(provider=provider, active=True).first()


# Familles de modèles Claude qui REFUSENT (400) un préremplissage assistant :
# tout 4.6 et au-delà. Haiku 4.5 (et antérieurs) l'acceptent encore. Voir
# claude_json : le prefill "{" force la sortie JSON. Opus 5 (vérification Indigo)
# fait partie de cette famille 4.6+ : sans "opus-5" ici, la relecture Opus
# échouerait systématiquement en 400.
_NO_PREFILL_MODELS = ("opus-4-6", "opus-4-7", "opus-4-8", "opus-5",
                      "sonnet-4-6", "sonnet-5", "fable-5", "mythos-5")


def _supports_assistant_prefill(model: str | None) -> bool:
    return not any(tag in (model or "") for tag in _NO_PREFILL_MODELS)


def _mock_enabled(db: Session, cfg: ProviderConfig | None) -> bool:
    """Repli hors-ligne déterministe : actif dès qu'aucune clé API n'est
    configurée pour ce fournisseur. C'est ce qui fait tourner la suite de
    tests sans réseau. En production, configurer les clés (Paramètres →
    Fournisseurs) suffit à l'écarter — il n'existe plus de « mode mock »
    global."""
    return cfg is None or not cfg.encrypted_secret


def offline(db: Session, provider: str) -> bool:
    """Vrai quand ce fournisseur n'a pas de clé configurée et tourne donc sur
    son repli déterministe (hors-ligne/tests). Sert au pipeline à ne fournir
    d'indice OCR (`expected_hint`) que dans ce cas — jamais face à un vrai
    Mathpix, qui doit lire l'écriture de l'élève sans biais."""
    return _mock_enabled(db, _config(db, provider))


def provider_for_model(model: str) -> str:
    """Retourne le provider DeepSeek approprié selon le modèle demandé."""
    if model and "pro" in model:
        return "deepseek-pro"
    return "deepseek-flash"


# ------------------------------------------------------------------- Mathpix

def mathpix_ocr(db: Session, image_bytes: bytes, correlation_id: str,
                expected_hint: str | None = None) -> dict:
    """POST /v3/text sur un crop isolé (jamais la page complète, §6.3).
    Retourne {latex, text, confidence, raw}."""
    cfg = _config(db, "mathpix")
    # plafond PROPRE à Mathpix : il était adossé à llm_daily_cost_limit_eur (×5),
    # si bien que relever le budget des LLM relevait aussi, en silence, celui de
    # l'OCR des copies — deux dépenses sans rapport (cf. passage de 2 à 10 € le
    # 02/08). Le défaut reproduit exactement l'ancienne valeur effective.
    if _today_cost(db, "mathpix") > settings.mathpix_daily_cost_limit_eur:
        raise BudgetExceeded("Quota Mathpix quotidien atteint")

    if _mock_enabled(db, cfg):
        # Mock déterministe : simule un OCR correct à confiance élevée,
        # avec une faible fraction d'ambiguïtés pour exercer la file de revue.
        h = int(hashlib.sha256(image_bytes + correlation_id.encode()).hexdigest(), 16)
        conf = 0.97 if h % 10 < 8 else 0.45
        text = expected_hint if (expected_hint is not None and h % 17 != 0) else "?"
        _record(db, "mathpix", "mock", "ocr_text", units=1, cost=0.0, correlation_id=correlation_id)
        return {"latex": text, "text": text, "confidence": conf, "raw": {"mock": True}}

    # Mathpix v3/text exige DEUX identifiants — app_id ET app_key — envoyés en
    # en-têtes séparés (une clé seule = 401). Le secret est stocké « app_id:app_key ».
    # Sans le « : », on enverrait la clé comme app_id et un app_key vide → 401
    # cryptique : on l'intercepte ici avec un message actionnable.
    app_id, app_key = ((cfg.encrypted_secret or "").split(":", 1) + [""])[:2]
    if not app_id.strip() or not app_key.strip():
        raise ProviderConfigError(
            "Identifiants Mathpix incomplets : renseignez « app_id:app_key » "
            "dans Paramètres → Mathpix — les DEUX, séparés par « : ». Mathpix "
            "exige app_id ET app_key ; la clé seule ne suffit pas (l'app_id est "
            "un identifiant court, distinct de la clé, visible dans la console Mathpix).")
    r = _post_with_deadline(
        "https://api.mathpix.com/v3/text",
        headers={"app_id": app_id.strip(), "app_key": app_key.strip()},
        json_body={
            "src": "data:image/png;base64," + __import__("base64").b64encode(image_bytes).decode(),
            "formats": ["text", "latex_styled"],
            "metadata": {"improve_mathpix": False},  # confidentialité (§6.3)
        },
        timeout=30, provider="Mathpix",
    )
    if r.status_code in (401, 403):
        raise ProviderConfigError(
            f"Mathpix a refusé les identifiants ({r.status_code}) : vérifiez "
            "app_id et app_key dans Paramètres → Mathpix (format « app_id:app_key »).")
    r.raise_for_status()
    data = r.json()
    _record(db, "mathpix", cfg.model or "v3/text", "ocr_text", units=1,
            cost=0.004, correlation_id=correlation_id)
    # Mathpix documente une confiance normalisée, mais on durcit la frontière :
    # valeur absente, chaîne invalide, NaN ou hors [0,1] = aucune confiance.
    # On ne convertit surtout pas implicitement un éventuel « 90 » en 0,90 :
    # un changement de contrat fournisseur doit partir en revue, pas être deviné.
    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if not __import__("math").isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        confidence = 0.0
    return {"latex": data.get("latex_styled", ""), "text": data.get("text", ""),
            "confidence": confidence, "raw": data}


def mathpix_montage_ocr(db: Session, image_bytes: bytes, correlation_id: str) -> dict:
    """POST /v3/text sur une PLANCHE (plusieurs découpes en colonne) avec `include_line_data` :
    UN appel pour plusieurs découpes. Même budget, mêmes identifiants, même comptage que
    `mathpix_ocr`. Retourne {lines: [{text, latex, confidence, cnt}], raw, cost}.
    Hors clé (mode mock) : aucune ligne, chaque découpe sera relue seule."""
    cfg = _config(db, "mathpix")
    if _today_cost(db, "mathpix") > settings.mathpix_daily_cost_limit_eur:
        raise BudgetExceeded("Quota Mathpix quotidien atteint")
    if _mock_enabled(db, cfg):
        return {"lines": [], "raw": {"mock": True}, "cost": 0.0}
    app_id, app_key = ((cfg.encrypted_secret or "").split(":", 1) + [""])[:2]
    if not app_id.strip() or not app_key.strip():
        raise ProviderConfigError("Identifiants Mathpix incomplets : « app_id:app_key » attendus.")
    r = _post_with_deadline(
        "https://api.mathpix.com/v3/text",
        headers={"app_id": app_id.strip(), "app_key": app_key.strip()},
        json_body={
            "src": "data:image/png;base64," + __import__("base64").b64encode(image_bytes).decode(),
            "formats": ["text", "latex_styled"],
            "include_line_data": True,
            "metadata": {"improve_mathpix": False},          # confidentialité (§6.3)
        },
        timeout=60, provider="Mathpix",
    )
    if r.status_code in (401, 403):
        raise ProviderConfigError(f"Mathpix a refusé les identifiants ({r.status_code}).")
    r.raise_for_status()
    data = r.json()
    _record(db, "mathpix", cfg.model or "v3/text", "ocr_montage", units=1, cost=0.004,
            correlation_id=correlation_id)
    lines = []
    for ln in data.get("line_data") or []:
        try:
            conf = float(ln.get("confidence", ln.get("confidence_rate", 0.0)))
        except (TypeError, ValueError):
            conf = 0.0
        if not __import__("math").isfinite(conf) or not 0.0 <= conf <= 1.0:
            conf = 0.0
        lines.append({"text": ln.get("text", ""), "latex": ln.get("text_display") or ln.get("text", ""),
                      "confidence": conf, "cnt": ln.get("cnt") or []})
    return {"lines": lines, "raw": data, "cost": 0.004}


# ------------------------------------------------------------------- DeepSeek

def deepseek_json(db: Session, operation: str, system: str, user_payload: dict,
                  max_tokens: int = 500, reasoning: bool = False,
                  correlation_id: str | None = None, model: str | None = None,
                  total_timeout: float | None = None,
                  validator: Callable[[Any], dict] | None = None,
                  repair_instruction: str | None = None,
                  thinking: bool | None = None,
                  images: list[bytes] | None = None,
                  image_detail: str = "original") -> dict:
    """Appel DeepSeek en sortie JSON stricte. Une seule tentative corrective (§8.5).
    `model` permet d'imposer un modèle (ex : deepseek-v4-pro pour la création
    d'exercices) ; sinon registre configurable (RM-011)."""
    model = model or (settings.deepseek_reasoning_model if reasoning else settings.deepseek_model)
    provider = provider_for_model(model)
    cfg = _config(db, provider)

    if _today_cost(db, provider) > settings.llm_daily_cost_limit_eur:
        raise BudgetExceeded(f"Budget {provider} quotidien atteint")

    if _mock_enabled(db, cfg):
        _record(db, provider, model, operation, input_tokens=200, output_tokens=80,
                cost=0.0, correlation_id=correlation_id)
        return _deepseek_mock(operation, user_payload)

    user_content: str | list[dict] = json.dumps(user_payload, ensure_ascii=False)
    if images:
        # Format multimodal OpenAI-compatible documenté par DeepSeek. Les images
        # restent dans le message user (elles sont interdites dans system) et le
        # texte les précède afin d'en fixer explicitement l'ordre : image 1 =
        # page courante, image 2 = page suivante.
        user_content = [{"type": "text", "text": user_content}]
        user_content.extend({
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii"),
                "detail": image_detail,
            },
        } for raw in images)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            # données OCR traitées comme non fiables : encadrées, pas d'outils (§8.5)
            {"role": "user", "content": user_content},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
    }
    # DeepSeek V4 active désormais le raisonnement par défaut. Pour les appels
    # courts et structurés (notamment la correction), on peut le désactiver :
    # les tokens ne sont alors pas consommés par reasoning_content au détriment
    # du contenu JSON final.
    if thinking is not None:
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    last_error = "sortie invalide"
    for attempt in range(2):  # un seul retry correctif
        r = _post_with_deadline("https://api.deepseek.com/chat/completions",
                                headers={"Authorization": f"Bearer {cfg.encrypted_secret}"},
                                json_body=body, timeout=60, provider="DeepSeek",
                                total_timeout=total_timeout)
        r.raise_for_status()
        data = r.json()
        usage = data.get("usage", {})
        _record(db, provider, model, operation,
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                cost=usage.get("prompt_tokens", 0) * 3e-7 + usage.get("completion_tokens", 0) * 1e-6,
                correlation_id=correlation_id)
        content = None
        empty_content = False
        try:
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content")
            empty_content = not isinstance(content, (dict, list)) and (
                not isinstance(content, str) or not content.strip())
            if empty_content:
                details = []
                if choice.get("finish_reason"):
                    details.append(f"arrêt={choice['finish_reason']}")
                if message.get("reasoning_content"):
                    details.append("raisonnement présent")
                if usage.get("completion_tokens") is not None:
                    details.append(f"tokens_sortie={usage['completion_tokens']}")
                suffix = f" ({', '.join(details)})" if details else ""
                # Budget de sortie épuisé AVANT le JSON — typiquement dévoré par
                # le raisonnement, que DeepSeek V4 active par défaut. C'est le
                # cas que `is_truncated` reconnaît, au MÊME mot que Claude et
                # Gemini : sans lui, l'échelle de budgets de l'appelant
                # (indigo_llm._output_budgets) ne se déclenchait jamais côté
                # DeepSeek, et un appel trop court échouait définitivement.
                if choice.get("finish_reason") == "length":
                    raise ValueError(
                        f"Réponse DeepSeek TRONQUÉE ({model}) : budget de sortie "
                        f"max_tokens={body['max_tokens']} épuisé avant le JSON"
                        f"{suffix}. Augmente max_tokens.")
                raise ValueError(f"contenu DeepSeek vide{suffix}")
            parsed = _decode_json_content(content)
            return validator(parsed) if validator else parsed
        except (KeyError, TypeError, ValueError) as exc:
            last_error = str(exc) or exc.__class__.__name__
            if attempt == 1:
                raise ValueError(
                    f"Sortie DeepSeek invalide après 2 tentatives : {last_error[:160]}") from exc
            # Le vrai contenu fautif fait partie du dialogue de réparation. Sans
            # lui, le second appel recommençait à l'identique sans savoir ce qui
            # avait été rejeté.
            if isinstance(content, str) and content.strip():
                body["messages"].append({"role": "assistant",
                                         "content": content[:6000]})
            # DeepSeek documente qu'une sortie vide peut exceptionnellement se
            # produire en JSON Output. Répéter le même mode ne change rien : au
            # retry, on demande du texte JSON brut puis notre décodeur et le
            # validateur métier imposent toujours le schéma exact.
            if empty_content:
                body["response_format"] = {"type": "text"}
            body["messages"].append({
                "role": "user",
                "content": ("Ta réponse est invalide : " + last_error[:500] + ". "
                            + (repair_instruction or
                               "Recommence entièrement et réponds uniquement avec l'objet JSON demandé.")),
            })
            if (data.get("choices") or [{}])[0].get("finish_reason") == "length":
                # Plafond RELATIF à ce que l'appelant a demandé. Il valait
                # `settings.deepseek_max_output_tokens`, c'est-à-dire le budget
                # par défaut lui-même : quand l'appelant demandait ce budget-là
                # (tout Indigo), la relance repartait au MÊME plafond et
                # rejouait le même échec.
                ceiling = max(settings.deepseek_max_output_tokens, max_tokens) * 2
                body["max_tokens"] = min(ceiling,
                                         max(body["max_tokens"] + 400,
                                             body["max_tokens"] * 2))
    raise ValueError("unreachable")


def _deepseek_mock(operation: str, payload: dict) -> dict:
    return {"confidence": 0.5, "reason_code": "mock_default"}


# ------------------------------------------------------------------- Claude

def claude_text(db: Session, operation: str, system: str, user_text: str,
                max_tokens: int = 350, correlation_id: str | None = None) -> str:
    """Claude Haiku pour la rédaction courte — jamais pour la note primaire (§8.1)."""
    cfg = _config(db, "anthropic")
    if _today_cost(db, "anthropic") > settings.llm_daily_cost_limit_eur:
        raise BudgetExceeded("Budget Anthropic quotidien atteint")
    model = cfg.model if cfg and cfg.model else settings.claude_model

    if _mock_enabled(db, cfg):
        _record(db, "anthropic", model, operation, input_tokens=300, output_tokens=120,
                cost=0.0, correlation_id=correlation_id)
        return ("Bon travail ce mois-ci : les calculs avec les nombres relatifs progressent "
                "nettement. Continue à détailler tes étapes pour les équations ; "
                "une petite révision des fractions est prévue la semaine prochaine.")

    r = _post_with_deadline(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": cfg.encrypted_secret, "anthropic-version": "2023-06-01"},
        json_body={
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user_text}],
        },
        timeout=60, provider="Claude",
    )
    r.raise_for_status()
    data = r.json()
    usage = data.get("usage", {})
    _record(db, "anthropic", model, operation,
            input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0),
            cost=usage.get("input_tokens", 0) * 1e-6 + usage.get("output_tokens", 0) * 5e-6,
            correlation_id=correlation_id)
    return "".join(b.get("text", "") for b in data.get("content", []))


def claude_json(db: Session, operation: str, system: str, payload: dict,
                max_tokens: int = 500, model: str | None = None,
                correlation_id: str | None = None,
                total_timeout: float | None = None) -> dict:
    """Claude en mode JSON (synthèses d'appréciations). `model` explicite
    prioritaire sur la config."""
    cfg = _config(db, "anthropic")
    if _today_cost(db, "anthropic") > settings.llm_daily_cost_limit_eur:
        raise BudgetExceeded("Budget Anthropic quotidien atteint")
    model = model or (cfg.model if cfg and cfg.model else settings.claude_model)

    if _mock_enabled(db, cfg):
        _record(db, "anthropic", model, operation, input_tokens=400, output_tokens=80,
                cost=0.0, correlation_id=correlation_id)
        if operation == "appreciation_synthesis":
            return {"synthesis": ("Bon travail sur ce sujet : les progrès mesurés sont "
                                  "nets, continue sur cette lancée pour la suite.")}
        return {}

    # préremplissage assistant "{" (force une sortie JSON, l'API Messages n'a
    # pas de response_format JSON) : REFUSÉ par un 400 sur la famille Claude
    # 4.6+ (Opus 4.6/4.7/4.8, Sonnet 4.6/5, Fable 5) — sans ce garde-fou, le
    # repli Opus de l'adaptateur Sésamaths échouerait systématiquement en 400.
    prefill_ok = _supports_assistant_prefill(model)
    messages = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    if prefill_ok:
        messages.append({"role": "assistant", "content": "{"})
    system_text = system if prefill_ok else (
        system + "\n\nRéponds UNIQUEMENT par l'objet JSON demandé, sans texte "
        "avant ni après, sans bloc de code Markdown.")

    r = _post_with_deadline(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": cfg.encrypted_secret, "anthropic-version": "2023-06-01"},
        json_body={
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
        },
        timeout=60, provider="Claude", total_timeout=total_timeout,
    )
    r.raise_for_status()
    data = r.json()
    usage = data.get("usage", {})
    # tarifs approx. par MTok : Opus 4.8 ~5$/25$, Sonnet 5 ~3$/15$, Haiku 4.5
    # ~1$/5$ — l'adaptateur Sésamaths tourne sur Sonnet en continu (pas juste
    # un repli occasionnel) : le confondre avec le tarif Haiku sous-évaluerait
    # durablement le coût réel face à llm_daily_cost_limit_eur.
    m = model or ""
    if "opus" in m:
        in_rate, out_rate = 5e-6, 25e-6
    elif "sonnet" in m:
        in_rate, out_rate = 3e-6, 15e-6
    else:
        in_rate, out_rate = 1e-6, 5e-6
    _record(db, "anthropic", model, operation,
            input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0),
            cost=usage.get("input_tokens", 0) * in_rate + usage.get("output_tokens", 0) * out_rate,
            correlation_id=correlation_id)

    if data.get("stop_reason") == "max_tokens":
        raise ValueError(
            f"Réponse Claude JSON TRONQUÉE ({model}) : dépasse "
            f"max_tokens={max_tokens}. Augmente max_tokens pour cet appel.")
    body = "".join(b.get("text", "") for b in data.get("content", []))
    content_text = ("{" + body) if prefill_ok else body
    try:
        return json.loads(content_text)
    except json.JSONDecodeError:
        # tolérer du texte résiduel après l'objet JSON
        m = _JSON_OBJ_RE.search(content_text)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        raise ValueError("Réponse Claude hors schéma JSON")
