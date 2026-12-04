"""Préchargement des paquets LaTeX de la charte TikZ (build de l'image api).

Tectonic télécharge les fichiers LaTeX à la première compilation. Ce script compile une
figure minimale qui charge la charte et tous ses kits, pour que l'image les contienne
déjà. Autonome (aucun import de l'application) : le Dockerfile le lance avant de copier
le code, avec seulement `app/assets`, pour que la couche reste en cache d'un build à
l'autre.

    python tikz_warm.py <tectonic> <dossier assets>
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

KITS = ("kn-supports.tex", "kn-pc.tex", "kn-svt.tex", "kn-hg.tex")


def warm(binary: str, assets: Path) -> int:
    assets = assets.resolve()      # fontspec veut un chemin absolu (Path=)
    charte = assets / "tikz"
    with tempfile.TemporaryDirectory(prefix="kn-tikz-warm-") as tmp:
        work = Path(tmp)
        names = [n for n in KITS if (charte / n).exists()]
        for name in ["kn-figures.tex", *names]:
            text = ((charte / name).read_text(encoding="utf-8")
                    .replace("@FONTS@", str(assets / "fonts")).replace("@MASCOTTE@", str(assets / "mascotte")))
            (work / name).write_text(text, encoding="utf-8")
        inputs = "".join(f"\\input{{{n}}}\n" for n in names)
        (work / "figure.tex").write_text(
            "\\documentclass[border=1mm]{standalone}\n\\input{kn-figures.tex}\n" + inputs
            + "\\begin{document}\n\\begin{tikzpicture}\\draw (0,0) -- (1,1) "
              "node[right]{$\\sqrt{2} \\approx 1{,}41$ é \\textbf{A}};\\end{tikzpicture}\n"
              "\\end{document}\n", encoding="utf-8")
        proc = subprocess.run([binary, "-X", "compile", "--untrusted", "figure.tex"], cwd=work,
                              capture_output=True, text=True, timeout=1200)
        pdf = work / "figure.pdf"
        if proc.returncode != 0 or not pdf.exists():
            raise RuntimeError((proc.stderr + proc.stdout)[-2000:])
        return pdf.stat().st_size


if __name__ == "__main__":
    print("figure de préchargement :", warm(sys.argv[1], Path(sys.argv[2])), "octets")
