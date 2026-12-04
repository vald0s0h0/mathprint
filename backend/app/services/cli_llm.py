"""Appel d'un LLM en ligne de commande, sur abonnement (plan forge2 §10.2).

Sert la commande `vague` (scripts/vague.py, ou en fond sur le NAS : services.correction_job
et appreciation_job) : Haiku ou Sonnet par `claude -p`, Luna, Terra ou Sol par `codex exec`. Même protocole que le lecteur Goldfish
(agents/forge/goldfish.py), sans image : aucun outil, aucun serveur MCP, un
dossier vide comme répertoire de travail, et les clés d'API retirées de
l'environnement pour que l'appel passe bien par l'abonnement.

Les identifiants de modèles viennent de la configuration (vague_model_*), jamais
d'ici.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import settings

ENGINES = ("haiku", "sonnet", "luna", "terra", "sol")
CLAUDE_ENGINES = ("haiku", "sonnet")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
_JSON_RE = re.compile(r"[\{\[]", re.DOTALL)
# fenêtre d'usage épuisée : la vague s'arrête au lieu d'échouer paquet par paquet
_LIMIT_RE = re.compile(r"usage limit|limit reached|hit your (usage )?limit|rate.?limit|quota", re.I)


# Consommation de chaque appel claude -p (coût au tarif de l'API, jetons) : relevée par
# les bancs d'essai (scripts/eval_appreciations.py) ; bornée pour ne pas grossir.
USAGE: list[dict] = []


class CliError(RuntimeError):
    """Le moteur n'a pas rendu de réponse exploitable. `stop` : inutile de
    continuer la vague (moteur absent, fenêtre d'usage épuisée)."""

    def __init__(self, message: str, *, stop: bool = False):
        super().__init__(message)
        self.stop = stop


def engine_cli(engine: str) -> tuple[str, str]:
    """(cli, modèle) d'un moteur de la commande."""
    if engine not in ENGINES:
        raise CliError(f"moteur inconnu : {engine} ({', '.join(ENGINES)})", stop=True)
    model = getattr(settings, f"vague_model_{engine}") or ""
    if not model:
        raise CliError(f"identifiant du modèle {engine} non réglé "
                       f"(MATHPRINT_VAGUE_MODEL_{engine.upper()})", stop=True)
    return ("claude" if engine in CLAUDE_ENGINES else "codex"), model


# Version de chaque binaire, par (chemin, date de modification) : `--version` ne tourne
# qu'une fois par binaire, alors que l'état des moteurs est lu à chaque requête Sujets.
# Une extension mise à jour change de chemin ou de date : elle est relue.
_VERSIONS: dict[tuple[str, int], tuple[int, ...]] = {}


def _version(path: str) -> tuple[int, ...]:
    try:
        key = (path, os.stat(path).st_mtime_ns)
    except OSError:
        return ()
    if key not in _VERSIONS:
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return ()          # échec passager (délai) : retenté au prochain appel
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        _VERSIONS[key] = tuple(int(x) for x in match.groups()) if match else ()
    return _VERSIONS[key]


def claude_binary() -> str | None:
    """Le `claude` le plus récent (celui du terminal peut être ancien)."""
    if os.environ.get("CLAUDE_BIN"):
        return os.environ["CLAUDE_BIN"]
    candidates = [shutil.which("claude")]
    candidates += sorted(str(p) for p in Path.home().glob(
        ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude"))
    found = [(v, c) for c in candidates if c and (v := _version(c))]
    return max(found)[1] if found else None


def codex_binary() -> str | None:
    binary = os.environ.get("CODEX_BIN") or shutil.which("codex")
    if binary or platform.system() != "Darwin":
        return binary
    # launchd n'hérite pas du PATH du terminal VS Code.
    arch = {"arm64": "aarch64", "x86_64": "x86_64"}.get(platform.machine())
    if not arch:
        return None
    candidates = Path.home().glob(f".vscode/extensions/openai.chatgpt-*/bin/macos-{arch}/codex")
    found = [(version, path) for path in candidates if (version := _version(str(path)))]
    return str(max(found)[1]) if found else None


def gemini_binary() -> str | None:
    return os.environ.get("GEMINI_BIN") or shutil.which("gemini")


def clean_env() -> dict:
    env = dict(os.environ)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY"):
        env.pop(name, None)
    return env


def parse(text: str):
    """Premier objet (ou tableau) JSON complet de la sortie : le modèle ajoute
    parfois une phrase ou une clôture de code autour."""
    match = _JSON_RE.search(text or "")
    if not match:
        raise CliError(f"réponse sans JSON : {(text or '')[:200]!r}")
    try:
        return json.JSONDecoder().raw_decode(text[match.start():])[0]
    except json.JSONDecodeError as exc:
        raise CliError(f"JSON illisible : {exc}") from exc


def _run(cmd: list[str], stdin: str, cwd: str, timeout: int | None = None, *,
         env: dict | None = None) -> subprocess.CompletedProcess:
    timeout = timeout or settings.vague_timeout_s
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                              env=clean_env() if env is None else env, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise CliError(f"délai dépassé ({timeout} s)") from exc
    except OSError as exc:
        raise CliError(f"lancement impossible : {exc}", stop=True) from exc


def _failed(name: str, proc: subprocess.CompletedProcess) -> CliError:
    tail = ((proc.stderr or "") + (proc.stdout or ""))[-400:]
    return CliError(f"{name} code {proc.returncode} : {tail}", stop=bool(_LIMIT_RE.search(tail)))


def _ask_claude(model: str, system: str, text: str, effort: str = "", timeout: int | None = None):
    binary = claude_binary()
    if not binary:
        raise CliError("`claude` introuvable.", stop=True)
    cmd = [binary, "-p", "--output-format", "json", "--model", model,
           "--system-prompt", system, "--tools", "",
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--setting-sources", "", "--no-session-persistence"]
    if effort:
        if effort not in EFFORTS:
            raise CliError(f"effort inconnu : {effort} ({', '.join(EFFORTS)})", stop=True)
        cmd += ["--effort", effort]
    with tempfile.TemporaryDirectory() as empty:
        proc = _run(cmd, text, empty, timeout)
    if proc.returncode != 0:
        raise _failed("claude", proc)
    for line in reversed((proc.stdout or "").splitlines()):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = str(event.get("result") or "")
            USAGE.append({"model": model, "effort": effort,
                          "cost_usd": event.get("total_cost_usd"),
                          "usage": event.get("usage") or {},
                          "duration_ms": event.get("duration_ms")})
            del USAGE[:-500]
            if event.get("is_error"):
                raise CliError(f"claude : {result[:400]}", stop=bool(_LIMIT_RE.search(result)))
            return parse(result)
    raise CliError("claude n'a rendu aucun résultat (version trop ancienne ?)")


# effort de réflexion de codex (model_reasoning_effort) : il ne connaît pas « max »
_CODEX_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}


def _ask_codex(model: str, system: str, text: str, timeout: int | None = None, effort: str = "",
               *, isolated: bool = False):
    binary = codex_binary()
    if not binary:
        raise CliError("`codex` introuvable.", stop=True)
    with tempfile.TemporaryDirectory() as empty:
        cmd = [binary, "exec", "--skip-git-repo-check", "-C", empty, "--model", model]
        env = None
        if isolated:
            # Les demandes proviennent de comptes applicatifs, pas de l'opérateur du NAS.
            cmd += ["--ephemeral", "--ignore-user-config", "--ignore-rules",
                    "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                    "-c", "project_doc_max_bytes=0",
                    "-c", 'default_permissions="teacher-assistant"',
                    "-c", 'permissions.teacher-assistant.filesystem={":root"="deny", ":workspace_roots"="read"}',
                    "-c", "permissions.teacher-assistant.network.enabled=false",
                    "-c", "developer_instructions=" + json.dumps(system, ensure_ascii=False)]
            for feature in ("shell_tool", "unified_exec", "view_image", "shell_snapshot",
                            "apps", "plugins", "hooks", "browser_use", "computer_use",
                            "image_generation", "multi_agent", "multi_agent_v2"):
                cmd += ["--disable", feature]
            env = {key: os.environ[key] for key in ("PATH", "HOME", "CODEX_HOME", "LANG", "TMPDIR")
                   if key in os.environ}
        else:
            cmd += ["--sandbox", "read-only"]
        if effort:
            if effort not in _CODEX_EFFORT:
                raise CliError(f"effort inconnu : {effort} ({', '.join(EFFORTS)})", stop=True)
            cmd += ["-c", f"model_reasoning_effort={_CODEX_EFFORT[effort]}"]
        cmd += ["--", "-"]
        proc = _run(cmd, text if isolated else f"{system}\n\n{text}", empty, timeout, env=env)
    if proc.returncode != 0:
        raise _failed("codex", proc)
    USAGE.append({"model": model, "usage": {}, "chars_in": len(system) + len(text),
                  "chars_out": len(proc.stdout or "")})
    del USAGE[:-500]
    return parse(proc.stdout)


def ask_terra_isolated(system: str, text: str, *, timeout: int):
    """Terra pour les demandes des professeurs, avec le contexte fourni sur stdin."""
    _, model = engine_cli("terra")
    return _ask_codex(model, system, text, timeout, "low", isolated=True)


def _ask_gemini(model: str, system: str, text: str, timeout: int | None = None):
    """Gemini en ligne de commande, sans outil : la consigne passe par l'entrée
    standard. Non essayé sur le Mac de développement (gemini n'y est pas installé)."""
    binary = gemini_binary()
    if not binary:
        raise CliError("`gemini` introuvable.", stop=True)
    with tempfile.TemporaryDirectory() as empty:
        cmd = [binary, "--model", model, "--output-format", "json",
               "--prompt", "Réponds à la demande reçue sur l'entrée standard."]
        proc = _run(cmd, f"{system}\n\n{text}", empty, timeout)
    if proc.returncode != 0:
        raise _failed("gemini", proc)
    out = proc.stdout or ""
    try:
        wrapper = json.loads(out)
        if isinstance(wrapper, dict) and "response" in wrapper:
            out = str(wrapper.get("response") or "")
            USAGE.append({"model": model, "usage": wrapper.get("stats") or {}})
            del USAGE[:-500]
    except json.JSONDecodeError:
        pass
    return parse(out)


def ask_cli(cli: str, model: str, system: str, text: str, *, effort: str = "",
            timeout: int | None = None):
    """Un appel neuf à un moteur donné par sa ligne de commande et son modèle."""
    if cli == "claude":
        return _ask_claude(model, system, text, effort, timeout)
    if cli == "codex":
        return _ask_codex(model, system, text, timeout, effort)
    if cli == "gemini":
        return _ask_gemini(model, system, text, timeout)
    raise CliError(f"ligne de commande inconnue : {cli}", stop=True)


def ask(engine: str, system: str, text: str, *, effort: str = ""):
    """Un appel neuf et court, sans outil. Rend le JSON reçu (non validé).
    `effort` : niveau de réflexion (`--effort` de claude, model_reasoning_effort de codex)."""
    cli, model = engine_cli(engine)
    if cli == "claude":
        return _ask_claude(model, system, text, effort)
    return _ask_codex(model, system, text, effort=effort)
