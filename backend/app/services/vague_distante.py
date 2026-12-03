"""Relever la file du NAS depuis le Mac : `vague.py --nas` (docs/vague.md).

Aucun port, aucun secret, aucune route : le Mac joint déjà le NAS par SSH (clé)
et exécute du Python dans le conteneur par `docker exec -i … python -`. Le script
passe par l'entrée standard, données comprises (littéral Python produit par
repr) : aucune commande shell n'est construite avec du texte de la base ou du
modèle.

Côté conteneur (`main`) :
    exporter [--devoir ID] [--classe ID] [corriger|apprecier|tout]
    importer   (paquets et réponses du moteur en JSON)
Côté Mac (`run`) : exporter, demander au moteur localement, importer par lots.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, fields

from . import cli_llm, vague

HOTE = "Etienne@fabre.tail428d1a.ts.net"
COMMANDE = "sudo -n /usr/local/bin/docker exec -i mathprint-api-1 python -"
MARQUE = "VAGUE-JSON:"
LOT = 5                      # paquets par import : une coupure ne perd que le lot en cours


class NasError(RuntimeError):
    pass


def _session():
    from ..db import SessionLocal
    return SessionLocal()


def main(argv: list[str], entree: str | None = None) -> None:
    """Point d'entrée dans le conteneur : une ligne `VAGUE-JSON:{…}` sur la sortie."""
    commande, args = argv[0], argv[1:]
    devoir = classe = None
    taches: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("--devoir", "--classe") and i + 1 < len(args):
            if args[i] == "--devoir":
                devoir = args[i + 1]
            else:
                classe = args[i + 1]
            i += 2
        elif args[i] in ("corriger", "apprecier", "tout"):
            taches.append(args[i])
            i += 1
        else:
            raise SystemExit(f"argument inconnu : {args[i]}")
    db = _session()
    try:
        if commande == "exporter":
            sortie = vague.exporter(db, taches, devoir=devoir, classe=classe)
        elif commande == "importer":
            sortie = _importer(db, json.loads(entree if entree is not None else sys.stdin.read()))
        else:
            raise SystemExit(f"commande inconnue : {commande}")
    finally:
        db.rollback()
        db.close()
    print(MARQUE + json.dumps(sortie, ensure_ascii=False))


def _importer(db, donnees: dict) -> dict:
    """`donnees` : {"moteur": str, "paquets": [{…paquet exporté, "reponse": JSON}]}.
    Chaque paquet est revalidé contre la base puis écrit seul (vague.importer_paquet)."""
    bilan = vague.Bilan()
    moteur = str(donnees.get("moteur") or "haiku")
    for p in donnees.get("paquets") or []:
        if not isinstance(p, dict):
            bilan.echecs += 1
            continue
        # pages écrites à la main sur le Mac (l'API manuscrite n'y écoute que là).
        # Un Mac d'une version précédente les envoyait à la place de `manuscrit`.
        blocs = p.pop("blocs_manuscrits", None)
        if isinstance(p.get("manuscrit"), dict):
            blocs = p.pop("manuscrit") or blocs
        if blocs:
            from . import handwritten
            handwritten.import_blocks(blocs)
        try:
            vague.importer_paquet(db, p, p.get("reponse"), moteur=moteur,
                                  log=bilan.lignes.append, bilan=bilan)
        except Exception as e:   # un paquet défaillant ne bloque pas les autres
            db.rollback()
            bilan.echecs += 1
            bilan.lignes.append(f"{p.get('id')} : erreur ({type(e).__name__})")
    return asdict(bilan)


# ------------------------------------------------------------------- côté Mac

def ecrire_sur_le_mac(paquet: dict, raw, log: Callable[[str], None]) -> dict:
    """Appréciations rédigées pour le NAS : le Mac valide les paragraphes comme le fera
    l'import, les fait écrire par l'API manuscrite (qui n'écoute que sur ce Mac), et
    rend les blocs écrits, à joindre au paquet ({clé: {png, meta}}). Une page non
    écrite partira en police rouge : l'import n'attend jamais."""
    from . import appreciation, handwritten, vague
    pages: list[tuple[list[str], int]] = []
    if paquet.get("manuscrit") is False or paquet.get("type") != "apprecier_detail":
        return {}           # texte imprimé, ou compte rendu du professeur : rien à écrire
    if paquet.get("type") == "apprecier_detail":
        # même lecture de la réponse que l'import (vague.importer_detail)
        listed = (raw.get("copies") or raw.get("appreciations")) if isinstance(raw, dict) else None
        rows = {vague._row_key(r.get("id")): r for r in listed or [] if isinstance(r, dict)}
        for key, copy_id in (paquet.get("copies") or {}).items():
            paragraphs, _reason = appreciation.check_paragraphs(
                vague._row_paragraphs(rows.get(vague._row_key(key))),
                facts_text=str((paquet.get("faits") or {}).get(key) or ""))
            if paragraphs:
                pages.append((paragraphs, handwritten.seed_for(str(copy_id))))
    if not pages:
        return {}
    handwritten.write_paragraph_pages(pages, log=log)
    keys = [k for paragraphs, seed in pages for k in handwritten.page_keys(paragraphs, seed)]
    return handwritten.export_blocks(keys)


def _script(argv: list[str], entree: str | None) -> str:
    return ("from app.services import vague_distante as v\n"
            f"v.main({argv!r}, {entree!r})\n")


def ssh_python(hote: str, argv: list[str], entree: str | None = None, timeout: int = 600):
    # un hôte qui commence par « - » serait lu par ssh comme une option
    if not hote or hote.startswith("-") or any(c.isspace() for c in hote):
        raise NasError(f"hôte SSH invalide : {hote!r}")
    """Exécute `main(argv, entree)` dans le conteneur du NAS ; rend le JSON."""
    try:
        proc = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", hote, COMMANDE],
                              input=_script(argv, entree), capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise NasError(f"NAS injoignable ({hote}) : {e}") from e
    if proc.returncode != 0:
        raise NasError(f"NAS injoignable ou refus ({hote}, code {proc.returncode}) : "
                       f"{(proc.stderr or proc.stdout).strip()[-300:]}")
    for line in reversed((proc.stdout or "").splitlines()):
        if line.startswith(MARQUE):
            try:
                return json.loads(line[len(MARQUE):])
            except json.JSONDecodeError as e:
                raise NasError(f"réponse du NAS illisible : {e}") from e
    raise NasError("le NAS n'a rien rendu : version sans vague_distante ? "
                   f"{(proc.stderr or proc.stdout).strip()[-300:]}")


def _ajouter(bilan: vague.Bilan, distant: dict) -> None:
    for f in fields(bilan):
        if f.name in ("arret", "lignes"):
            continue
        setattr(bilan, f.name, getattr(bilan, f.name) + int(distant.get(f.name) or 0))
    bilan.lignes += [str(x) for x in distant.get("lignes") or []]


def run(taches: list[str], *, hote: str = HOTE, moteur: str = "haiku", devoir: str | None = None,
        classe: str | None = None, essai: bool = False, ask: vague.Ask | None = None,
        log: Callable[[str], None] = print, lot: int = LOT, transport=None,
        _reprise: int = 0) -> vague.Bilan:
    bilan = vague.Bilan()
    transport = transport or ssh_python
    args = ["exporter", *(taches or ["tout"])]
    if devoir:
        args += ["--devoir", devoir]
    if classe:
        args += ["--classe", classe]
    try:
        paquets = transport(hote, args)
        if not isinstance(paquets, list):
            raise NasError("export du NAS inattendu")
        paquets = [p for p in paquets if isinstance(p, dict) and p.get("system") and p.get("text")]
        log(f"NAS : {len(paquets)} paquet(s) en attente.")
        if essai or not paquets:
            for n, p in enumerate(paquets, 1):
                log(f"[{n}/{len(paquets)}] {p.get('titre')}")
            return bilan
        if ask is None and not vague._verifier_moteur(moteur, bilan):
            return bilan
        call = vague._asker(moteur, ask)
        envoi: list[dict] = []

        def vider():
            if envoi:
                donnees = json.dumps({"moteur": moteur, "paquets": envoi}, ensure_ascii=False)
                _ajouter(bilan, transport(hote, ["importer"], donnees))
                envoi.clear()

        for n, p in enumerate(paquets, 1):
            head = f"[{n}/{len(paquets)}] {p.get('titre')}"
            try:
                raw = vague.demander(p, call)
            except cli_llm.CliError as e:
                if e.stop:
                    bilan.arret = str(e)
                    log(f"{head} : arrêt ({e})")
                    break
                bilan.echecs += 1
                log(f"{head} : échec ({e})")
                continue
            meta = {k: v for k, v in p.items() if k not in ("system", "text")}
            if p.get("type") in vague.REDACTION and not essai:
                # sous leur propre clé : `manuscrit` dit si le paquet est écrit à la main
                meta["blocs_manuscrits"] = ecrire_sur_le_mac(p, raw, log)
            envoi.append({**meta, "titre": head, "reponse": raw})
            if len(envoi) >= lot:
                vider()
        vider()
    except NasError as e:
        bilan.arret = str(e)
    for ligne in bilan.lignes:
        log(ligne)
    # Les fiches attendent la liste des erreurs de leur devoir, le bilan de classe
    # attend que toutes les copies soient écrites : on repasse (deux fois au plus).
    if (_reprise < 2 and not essai and not bilan.arret and (bilan.appreciations or bilan.listes)
            and any(t in (taches or ["tout"]) for t in ("apprecier", "tout"))):
        suite = run(["apprecier"], hote=hote, moteur=moteur, devoir=devoir, classe=classe,
                    ask=ask, log=log, lot=lot, transport=transport, _reprise=_reprise + 1)
        for f in fields(bilan):
            if f.name == "arret":
                bilan.arret = suite.arret
            elif f.name != "lignes":
                setattr(bilan, f.name, getattr(bilan, f.name) + getattr(suite, f.name))
    return bilan


if __name__ == "__main__":
    main(sys.argv[1:])
