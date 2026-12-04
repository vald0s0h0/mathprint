"""Figures TikZ : `{"type": "tikz", "params": {"tikz": "\\begin{tikzpicture}...\\end{tikzpicture}"}}`.

Le modèle n'écrit que le dessin. Tout ce qui rend les figures homogènes d'un
exercice à l'autre (épaisseurs, couleurs, police, codages, cotes, balance) vient
de la charte `assets/tikz/kn-figures.tex` (style « D5 »). Le contrôle ci-dessous
refuse donc ce qui la contournerait : épaisseur, police ou échelle imposées,
couleur hors palette, et toute commande qui lit, écrit ou redéfinit.

Où l'on compile. Le Mac et, depuis le 04/12, le NAS ont Tectonic (l'image api
l'embarque, paquets LaTeX préchargés). Sur le Mac, chaque figure compilée est
rangée dans `app/data/tikz/<clé>.png`, réserve livrée avec le code. Sur le NAS
(MATHPRINT_TIKZ_DIR=/data/tikz), les figures écrites par l'assistant Sujets vont
dans ce dossier persistant ; la réserve livrée reste lue en premier. La clé dépend
du dessin ET de la charte (`CHARTE_VERSION`) : changer la charte oblige à
recompiler (`scripts/tikz_prerender.py`), et un test refuse de livrer un exercice
du dépôt dont la figure manque dans la réserve. Une seule compilation à la fois :
le NAS n'a que 1,75 Go de mémoire.

Toute erreur lève figkit.FigureSpecError avec un message lisible par le modèle
(« tikz : ligne 4 : Undefined control sequence \\Ptt »).
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .figkit import FigureSpecError, fail

_APP_DIR = Path(__file__).resolve().parents[1]
CHARTE_PATH = _APP_DIR / "assets" / "tikz" / "kn-figures.tex"
FONTS_DIR = _APP_DIR / "assets" / "fonts"
STORE_DIR = _APP_DIR / "data" / "tikz"
# version du MOTEUR (gabarit du document, résolution) ; la charte a sa propre empreinte
ENGINE = "tikz-1"
RENDER_DPI = 300
MAX_LEN = 12_000
MAX_WIDTH_MM, MAX_HEIGHT_MM = 93.0, 90.0
COMPILE_TIMEOUT_S = 180       # le premier usage de Tectonic télécharge ses paquets


# Kits par matière : chargés seulement par les figures qui s'en servent, pour ne
# ralentir ni changer les autres (leur clé ne dépend que de la charte commune).
EXTENSIONS = {
    "kn-supports.tex": re.compile(r"\\(Calculatrice|Ticket|Copie|Bulle|BulleAuDessus|Fiche|Mascotte)\b"),
    # `to[` : un composant de circuitikz (R, battery, lamp…)
    "kn-pc.tex": re.compile(r"\bto\s*\[|\\(chemfig|chemmove|schemestart|ce|pu|ctikzset|Becher|Erlenmeyer|"
                            r"Eprouvette|TubeEssai|Burette|Ballon|Support|Force|PlanIncline|Solide)\b"),
    "kn-svt.tex": re.compile(r"\\(BrinADN|Echiquier|Legende)\b"),
    "kn-hg.tex": re.compile(r"\\(Frise|Evenement|Periode)\b"),
}
MASCOTTE_DIR = _APP_DIR / "assets" / "mascotte"


def extensions_for(body: str) -> list[str]:
    return [name for name, pattern in EXTENSIONS.items() if pattern.search(body)]


def _extensions_version(body: str) -> str:
    names = extensions_for(body)
    if not names:
        return ""
    digest = hashlib.sha256()
    for name in names:
        path = CHARTE_PATH.with_name(name)
        digest.update(name.encode() + (path.read_bytes() if path.exists() else b""))
    return digest.hexdigest()[:16]


def _charte_version() -> str:
    data = CHARTE_PATH.read_bytes() if CHARTE_PATH.exists() else b""
    return hashlib.sha256(ENGINE.encode() + data).hexdigest()[:16]


CHARTE_VERSION = _charte_version()

# Palette de la charte : seules couleurs nommables dans une figure.
PALETTE = {"ink", "nomc", "cotec", "accent", "fillA", "fillB", "angfill", "gridc",
           "repA", "repB", "repC", "repD", "repE", "white", "none"}

# Commandes refusées : lecture/écriture de fichiers, redéfinitions, réglages que
# seule la charte fixe (police, taille, couleurs, styles globaux).
_FORBIDDEN_CS = re.compile(
    r"\\(input|include|InputIfFileExists|openin|openout|read|write|immediate|newwrite|"
    r"newread|catcode|csname|endcsname|usepackage|RequirePackage|documentclass|directlua|"
    r"special|jobname|def|edef|gdef|xdef|let|futurelet|expandafter|newcommand|renewcommand|"
    r"providecommand|DeclareRobustCommand|setmainfont|setsansfont|setmathfont|fontspec|"
    r"fontsize|selectfont|tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|"
    r"huge|Huge|color|definecolor|colorlet|tikzset|pgfset|pgfkeys|pgfplotsset|"
    r"usetikzlibrary|usepgfplotslibrary|pgfsetlinewidth|makeatletter|makeatother|endinput|"
    r"includegraphics|pgfimage|tdplotsetdisplay|loop|repeat|shipout|output|everypar|"
    r"AtBeginDocument|AtEndDocument|tkzSetUpLine|tkzSetUpPoint|tkzSetUpColors|tkzSetUpStyle)"
    r"(?![A-Za-z])")
# Options refusées : épaisseur, échelle et police viennent de la charte.
_FORBIDDEN_OPT = re.compile(
    r"line\s+width|\bsemithick\b|\b(?:ultra\s+|very\s+)?(?:thin|thick)\b|\bscale\s*=|"
    r"transform\s+shape|\bfont\s*=")
_COLOR_KEYS = re.compile(
    r"\b(draw|fill|color|text|pattern color|left color|right color|middle color|top color|"
    r"bottom color|inner color|outer color|ball color|mark options|shading)\s*=\s*"
    r"([A-Za-z][A-Za-z0-9!.]*)")
_BARE_COLORS = re.compile(
    r"[\[,]\s*(red|green|blue|cyan|magenta|yellow|black|gray|grey|darkgray|lightgray|brown|"
    r"lime|olive|orange|pink|purple|teal|violet)\s*(?=[,\]!])")
_TEXTCOLOR = re.compile(r"\\textcolor\s*\{([^}]*)\}")
_COLOR_MODEL = re.compile(r"\{\s*(HTML|RGB|rgb|cmyk|gray|wave)\s*\}")


def _check_color(expr: str, where: str) -> None:
    for token in expr.split("!"):
        token = token.strip()
        if not token or re.fullmatch(r"[0-9.]+", token):
            continue
        if token not in PALETTE:
            fail(where, f"couleur {token!r} hors charte ; utilise {', '.join(sorted(PALETTE - {'none'}))}")


def lint(params) -> str:
    """Contrôle d'une figure TikZ AVANT toute compilation. Retourne le dessin."""
    if not isinstance(params, dict):
        fail("tikz", "objet {\"tikz\": \"...\"} attendu")
    unknown = set(params) - {"tikz"}
    if unknown:
        fail("tikz", f"clé(s) inconnue(s) {sorted(unknown)} : la taille vient du dessin "
                     "(unités en cm réels), jamais d'un width_mm")
    body = params.get("tikz")
    if not isinstance(body, str) or not body.strip():
        fail("tikz", "texte TikZ attendu")
    if len(body) > MAX_LEN:
        fail("tikz", f"{len(body)} caractères, maximum {MAX_LEN}")
    text = body.strip()
    if not text.startswith(r"\begin{tikzpicture}") or not text.endswith(r"\end{tikzpicture}"):
        fail("tikz", "une seule figure, de \\begin{tikzpicture} à \\end{tikzpicture}")
    if text.count(r"\begin{tikzpicture}") != 1 or text.count(r"\end{tikzpicture}") != 1:
        fail("tikz", "une seule tikzpicture par figure")
    if "^^" in text or "\\begin{document}" in text or "\\end{document}" in text:
        fail("tikz", "le document est fourni par la charte : seulement la tikzpicture")
    # commentaires retirés avant les contrôles de fond (un % peut masquer une ligne)
    code = re.sub(r"(?<!\\)%.*", "", text)
    m = _FORBIDDEN_CS.search(code)
    if m:
        fail("tikz", f"\\{m.group(1)} interdit : la charte fixe police, couleurs et styles ; "
                     "pour une valeur calculée, \\pgfmathsetmacro")
    m = _FORBIDDEN_OPT.search(code)
    if m:
        fail("tikz", f"« {m.group(0).strip()} » interdit : épaisseurs, échelle et police "
                     "viennent des styles de la charte (trait, fort, cache, constr, cote…)")
    if _COLOR_MODEL.search(code):
        fail("tikz", "couleur en code (HTML, RGB…) interdite : utilise la palette de la charte")
    for m in _COLOR_KEYS.finditer(code):
        _check_color(m.group(2), f"tikz : {m.group(1)}=")
    m = _BARE_COLORS.search(code)
    if m:
        fail("tikz", f"couleur {m.group(1)!r} hors charte ; utilise la palette (repA…repE, accent…)")
    for m in _TEXTCOLOR.finditer(code):
        _check_color(m.group(1), "tikz : \\textcolor")
    _check_mascotte(code)
    return text


_MASCOTTE_CALL = re.compile(r"\\Mascotte\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}\s*\{([^}]*)\}")


def _check_mascotte(code: str) -> None:
    """\\Mascotte{nom}{pose} n'est accepté que si la planche des personnages le déclare."""
    import json
    calls = _MASCOTTE_CALL.findall(code)
    if not calls and "\\Mascotte" not in code:
        return
    path = MASCOTTE_DIR / "planche.json"
    try:
        poses = json.loads(path.read_text(encoding="utf-8")).get("personnages", {})
    except (OSError, ValueError, AttributeError):
        fail("tikz", "\\Mascotte indisponible : la planche des personnages n'est pas encore fournie "
                     "(assets/mascotte/planche.json) ; n'emploie pas de mascotte")
    for name, pose in calls:
        if pose.strip() not in (poses.get(name.strip()) or []):
            known = ", ".join(f"{n} ({'/'.join(p)})" for n, p in poses.items()) or "aucun"
            fail("tikz", f"\\Mascotte{{{name}}}{{{pose}}} : personnage ou pose absent de la planche ; "
                         f"disponibles : {known}")


def figure_key(body: str) -> str:
    extra = _extensions_version(body)
    return hashlib.sha256(f"{CHARTE_VERSION}{extra}\n{body}".encode()).hexdigest()


def _runtime_dir() -> Path | None:
    """Dossier des figures compilées sur cette instance, hors du code (NAS : /data/tikz)."""
    from ..config import settings
    return Path(settings.tikz_dir) if settings.tikz_dir else None


def store_path(body: str) -> Path:
    """La réserve livrée avec le code (celle que remplit le Mac)."""
    return STORE_DIR / f"{figure_key(body)}.png"


def cached_path(body: str) -> Path | None:
    """La figure déjà compilée : réserve livrée, sinon dossier de l'instance."""
    name = f"{figure_key(body)}.png"
    runtime = _runtime_dir()
    for folder in (STORE_DIR, runtime):
        if folder is not None and (folder / name).exists():
            return folder / name
    return None


def _write_path(body: str) -> Path:
    runtime = _runtime_dir()
    return (runtime if runtime is not None else STORE_DIR) / f"{figure_key(body)}.png"


_COMPILE_LOCK = threading.Lock()


def tectonic_binary() -> str | None:
    """Tectonic de cette machine : Homebrew sur le Mac, /usr/local/bin dans l'image du
    NAS ; None s'il manque (une instance sans Tectonic ne lit que la réserve)."""
    for cand in (os.environ.get("MATHPRINT_TECTONIC"), shutil.which("tectonic"),
                 "/opt/homebrew/bin/tectonic", "/usr/local/bin/tectonic"):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


_HEADER = "\\documentclass[border=1mm]{standalone}\n\\input{kn-figures.tex}\n\\begin{document}\n"


def _compile_error(log: str, header: str = _HEADER) -> str:
    offset = header.count("\n")   # lignes ajoutées avant la figure (kits compris)
    for line in log.splitlines():
        m = re.match(r"error: (?:.*/)?([\w.-]+\.tex):(\d+): (.+)", line)
        if m:
            name, num, msg = m.group(1), int(m.group(2)), m.group(3).strip()
            msg = msg.lstrip("! ").strip()
            if name == "figure.tex":
                return f"ligne {max(1, num - offset)} : {msg}"
            return msg
    for line in log.splitlines():
        if line.startswith("! "):
            return line[2:].strip()
    tail = [l for l in log.splitlines() if l.strip()][-3:]
    return " / ".join(tail)[:300] or "compilation impossible"


def compile_pdf(body: str, binary: str) -> bytes:
    """Le PDF vectoriel de la figure, à sa taille réelle."""
    with tempfile.TemporaryDirectory(prefix="kn-tikz-") as tmp:
        work = Path(tmp)
        charte = CHARTE_PATH.read_text(encoding="utf-8").replace("@FONTS@", str(FONTS_DIR))
        (work / "kn-figures.tex").write_text(charte, encoding="utf-8")
        header = _HEADER
        for name in extensions_for(body):
            kit = (CHARTE_PATH.with_name(name).read_text(encoding="utf-8")
                   .replace("@FONTS@", str(FONTS_DIR)).replace("@MASCOTTE@", str(MASCOTTE_DIR)))
            (work / name).write_text(kit, encoding="utf-8")
            header = header.replace("\\begin{document}", f"\\input{{{name}}}\n\\begin{{document}}")
        (work / "figure.tex").write_text(header + body + "\n\\end{document}\n", encoding="utf-8")
        try:
            with _COMPILE_LOCK:
                proc = subprocess.run(
                    [binary, "-X", "compile", "--untrusted", "figure.tex"], cwd=work,
                    capture_output=True, text=True, timeout=COMPILE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            fail("tikz", f"compilation de plus de {COMPILE_TIMEOUT_S} s : figure trop lourde")
        pdf = work / "figure.pdf"
        if proc.returncode != 0 or not pdf.exists():
            fail("tikz", _compile_error(proc.stderr + "\n" + proc.stdout, header))
        return pdf.read_bytes()


def warm(binary: str | None = None) -> int:
    """Précharge les paquets LaTeX de la charte et de ses kits (services.tikz_warm)."""
    from . import tikz_warm
    binary = binary or tectonic_binary()
    if binary is None:
        raise RuntimeError("tectonic introuvable")
    return tikz_warm.warm(binary, _APP_DIR / "assets")


def rasterize(data: bytes) -> bytes:
    import fitz
    from PIL import Image

    with fitz.open(stream=data, filetype="pdf") as doc:
        page = doc[0]
        w_mm, h_mm = page.rect.width / 72 * 25.4, page.rect.height / 72 * 25.4
        if w_mm > MAX_WIDTH_MM + 2 or h_mm > MAX_HEIGHT_MM + 2:
            fail("tikz", f"figure de {w_mm - 2:.0f} × {h_mm - 2:.0f} mm, maximum "
                         f"{MAX_WIDTH_MM:.0f} × {MAX_HEIGHT_MM:.0f} mm : réduis l'unité (x=, y=)")
        pix = page.get_pixmap(dpi=RENDER_DPI)
        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        out = io.BytesIO()
        im.save(out, format="PNG", dpi=(RENDER_DPI, RENDER_DPI), optimize=True)
        return out.getvalue()


def render(params: dict, *, dry: bool = False) -> bytes:
    body = lint(params)
    cached = cached_path(body)
    if cached is not None:
        return cached.read_bytes()
    binary = tectonic_binary()
    if binary is None:
        fail("tikz", "figure absente de la réserve pré-rendue et TeX indisponible ici : "
                     "installez Tectonic (l'image du NAS l'embarque) ou compilez sur le Mac "
                     "(scripts/tikz_prerender.py)")
    pdf = compile_pdf(body, binary)
    png = rasterize(pdf)
    _store_inspection(body, pdf)
    cached = _write_path(body)
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        tmp.write_bytes(png)
        tmp.replace(cached)
    except OSError:
        pass  # dossier en lecture seule : la figure reste servie depuis le cache disque
    return png


def _inspection_path(body: str) -> Path:
    from ..config import settings
    return Path(settings.data_dir) / "tikzlint" / f"{figure_key(body)}.json"


def _store_inspection(body: str, pdf: bytes) -> list[str]:
    import json

    from . import figlint
    problems = figlint.inspect_pdf(pdf)
    try:
        path = _inspection_path(body)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(problems, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return problems


def inspect(params: dict) -> list[str]:
    """Défauts géométriques de la figure compilée (texte sur un trait, textes qui se
    recouvrent), en phrases pour l'auteur. Résultat gardé par figure ; sans TeX et sans
    résultat gardé, rien n'est signalé : le contrôle se fait là où l'on génère."""
    import json
    body = lint(params)
    path = _inspection_path(body)
    try:
        return list(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    binary = tectonic_binary()
    if binary is None:
        return []
    return _store_inspection(body, compile_pdf(body, binary))


def validate(params: dict) -> dict:
    render(params)
    return params


def iter_bodies(obj):
    """Toutes les figures TikZ d'un JSON quelconque (exercice, publication, slot) :
    forme banque {"type": "tikz", "params": …} ou forme forge {"kind": "tikz", "spec": …},
    y compris dans les parties d'un problème."""
    if isinstance(obj, dict):
        for kind_key, spec_key in (("type", "params"), ("kind", "spec")):
            if obj.get(kind_key) == "tikz" and isinstance(obj.get(spec_key), dict):
                body = obj[spec_key].get("tikz")
                if isinstance(body, str):
                    yield body.strip()
        for value in obj.values():
            yield from iter_bodies(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_bodies(value)


__all__ = ["render", "warm", "validate", "lint", "inspect", "compile_pdf", "rasterize", "store_path", "cached_path", "figure_key", "tectonic_binary",
           "iter_bodies", "CHARTE_VERSION", "FigureSpecError", "PALETTE"]
