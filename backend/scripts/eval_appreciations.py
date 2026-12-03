"""Banc d'essai des rédacteurs d'appréciations (Haiku, Sonnet, niveaux d'effort).

    backend/.venv/bin/python backend/scripts/eval_appreciations.py \
        [--copies 12] [--configs haiku:,haiku:low,haiku:high,sonnet:low] [--juge opus] [--sortie DIR]

Les mêmes fiches (services.appreciation.detail_facts, copies finalisées de la base
locale, sans nom) sont envoyées à chaque configuration, par paquets comme en
production (vague.exporter_detail). Pour chaque texte : validation de l'import
(caractères du moteur manuscrit, longueur, formules), longueur, temps. Puis un juge
plus fort classe à l'aveugle les versions d'une même copie, sur une grille fixe.
Rien n'est écrit en base.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal  # noqa: E402
from app.models import Assessment, Copy  # noqa: E402
from app.services import appreciation, cli_llm, vague  # noqa: E402

JUGE_SYSTEM = (
    "Tu es professeur de mathématiques de collège et formateur. On te donne la fiche "
    "factuelle d'une copie corrigée, puis plusieurs appréciations candidates (A, B, C…) "
    "écrites à partir de cette fiche pour l'élève, au verso de sa copie. Note chaque "
    "candidate de 1 à 5 sur chaque critère, sans indulgence :\n"
    "- exactitude : rien d'inventé ni de faux (calcul, valeur, règle) par rapport à la "
    "fiche et aux mathématiques ; un calcul faux ou une affirmation inventée vaut 1 ;\n"
    "- pedagogie : l'élève sait précisément quoi faire ; la règle, l'astuce et la "
    "vérification de la fiche sont bien transmises ; un seul point travaillé à fond ;\n"
    "- clarte : un élève de collège comprend tout à la première lecture, phrases "
    "courtes, nombres en lettres lisibles ;\n"
    "- ton : bienveillant, motivant, sans reproche ni généralité creuse ;\n"
    "- francais : orthographe, grammaire, accords, naturel.\n"
    "Puis classe les candidates de la meilleure à la moins bonne. JSON strict : "
    "{\"notes\":{\"A\":{\"exactitude\":n,\"pedagogie\":n,\"clarte\":n,\"ton\":n,"
    "\"francais\":n,\"defaut\":\"le principal défaut, en une phrase\"},…},"
    "\"classement\":[\"B\",\"A\",…]}"
)
CRITERES = ("exactitude", "pedagogie", "clarte", "ton", "francais")


def parse_configs(text: str) -> list[tuple[str, str]]:
    out = []
    for part in text.split(","):
        engine, _, effort = part.strip().partition(":")
        out.append((engine, effort))
    return out


def label(cfg: tuple[str, str]) -> str:
    return f"{cfg[0]}/{cfg[1] or 'défaut'}"


def sample_copies(db, n: int, seed: int) -> list[tuple[Copy, Assessment]]:
    """Copies finalisées variées : réparties entre devoirs, priorité aux fiches riches."""
    rng = random.Random(seed)
    by_assessment: dict[str, list[Copy]] = {}
    for c in db.query(Copy).filter_by(status="finalized").all():
        by_assessment.setdefault(c.assessment_id, []).append(c)
    big = sorted(by_assessment.items(), key=lambda kv: -len(kv[1]))
    out: list[tuple[Copy, Assessment]] = []
    while len(out) < n and any(v for _k, v in big):
        for aid, copies in big:
            if copies and len(out) < n:
                out.append((copies.pop(rng.randrange(len(copies))), db.get(Assessment, aid)))
    return out


def run_config(cfg, packs, log) -> dict:
    engine, effort = cfg
    results: dict[str, dict] = {}
    for pack in packs:
        t0 = time.time()
        try:
            raw = cli_llm.ask(engine, pack["system"], pack["text"], effort=effort)
            error = ""
        except cli_llm.CliError as e:
            raw, error = None, str(e)
        dt = time.time() - t0
        rows = {str(r.get("id")): r for r in (raw or {}).get("appreciations") or []
                if isinstance(r, dict)} if isinstance(raw, dict) else {}
        for key, copy_id in pack["copies"].items():
            row = rows.get(key) or {}
            paragraphs, reason = appreciation.check_paragraphs(
                row.get("paragraphes"), facts_text=pack["faits"][key])
            results[copy_id] = {"raw": row.get("paragraphes"), "ok": paragraphs is not None,
                                "refus": reason or error, "paragraphes": paragraphs,
                                "secondes_paquet": round(dt, 1)}
        log(f"  {label(cfg)} : paquet de {len(pack['copies'])} en {dt:.0f} s")
    return results


def judge(juge: str, facts: str, candidates: dict[str, list[str] | None]) -> dict:
    letters = {}
    shown = []
    for i, (cfg, paras) in enumerate(candidates.items()):
        letter = chr(ord("A") + i)
        letters[letter] = cfg
        body = "\n\n".join(paras) if paras else "(aucun texte valide)"
        shown.append(f"### Candidate {letter}\n{body}")
    text = f"## Fiche\n{facts}\n\n" + "\n\n".join(shown)
    raw = cli_llm._ask_claude(juge, JUGE_SYSTEM, text)   # juge : un modèle de claude -p
    out = {}
    for letter, cfg in letters.items():
        note = (raw.get("notes") or {}).get(letter) or {}
        out[cfg] = {**{k: note.get(k) for k in CRITERES}, "defaut": note.get("defaut", ""),
                    "rang": (raw.get("classement") or []).index(letter) + 1
                    if letter in (raw.get("classement") or []) else None}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--copies", type=int, default=12)
    ap.add_argument("--configs", default="haiku:,haiku:low,haiku:high,sonnet:low,sonnet:medium")
    ap.add_argument("--juge", default="opus")
    ap.add_argument("--graine", type=int, default=7)
    ap.add_argument("--sortie", default="")
    args = ap.parse_args()
    configs = parse_configs(args.configs)
    out_dir = Path(args.sortie or Path(__file__).resolve().parents[2] / "data" / "eval" / "appreciations"
                   / datetime.now().strftime("%Y%m%d-%H%M"))
    out_dir.mkdir(parents=True, exist_ok=True)

    db = SessionLocal()
    chosen = sample_copies(db, args.copies, args.graine)
    facts = {c.id: appreciation.detail_facts(db, c, a) for c, a in chosen}
    ids = [c.id for c, _a in chosen]
    db.rollback()
    db.close()
    packs = []
    for i in range(0, len(ids), vague.DETAIL_BATCH):
        part = ids[i:i + vague.DETAIL_BATCH]
        keys = {f"c{j + 1}": cid for j, cid in enumerate(part)}
        payload = {"copies": [{"id": k, **facts[cid]} for k, cid in keys.items()]}
        packs.append({"system": appreciation.SYSTEM_DETAIL + vague._DETAIL,
                      "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                      "copies": keys,
                      "faits": {k: json.dumps(facts[cid], ensure_ascii=False) for k, cid in keys.items()}})
    print(f"{len(ids)} copies, {len(packs)} paquet(s), {len(configs)} configuration(s) → {out_dir}")

    with ThreadPoolExecutor(max_workers=min(4, len(configs))) as pool:
        futures = {label(cfg): pool.submit(run_config, cfg, packs, print) for cfg in configs}
        texts = {name: f.result() for name, f in futures.items()}

    print("Jugement à l'aveugle…")

    def judge_one(cid):
        names = list(texts)
        rng_local = random.Random(f"{args.graine}-{cid}")
        rng_local.shuffle(names)
        cands = {n: texts[n][cid]["paragraphes"] or texts[n][cid]["raw"] for n in names}
        try:
            return cid, judge(args.juge, json.dumps(facts[cid], ensure_ascii=False), cands)
        except cli_llm.CliError as e:
            print(f"  juge en échec sur {cid[:8]} : {e}")
            return cid, {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        verdicts = dict(pool.map(judge_one, ids))

    summary = {}
    for name in texts:
        rows = [texts[name][cid] for cid in ids]
        notes = [verdicts[cid].get(name) or {} for cid in ids]
        lens = [sum(len(p) for p in r["paragraphes"]) for r in rows if r["paragraphes"]]
        summary[name] = {
            "valides": f"{sum(r['ok'] for r in rows)}/{len(rows)}",
            "refus": [r["refus"] for r in rows if not r["ok"]],
            "caracteres_moyens": round(statistics.mean(lens)) if lens else 0,
            "secondes_par_paquet": round(statistics.mean(
                [r["secondes_paquet"] for r in rows]), 1),
            **{k: round(statistics.mean([n[k] for n in notes if isinstance(n.get(k), (int, float))]), 2)
               if any(isinstance(n.get(k), (int, float)) for n in notes) else None for k in CRITERES},
            "rang_moyen": round(statistics.mean([n["rang"] for n in notes if n.get("rang")]), 2)
            if any(n.get("rang") for n in notes) else None,
        }
    (out_dir / "resultats.json").write_text(json.dumps(
        {"configs": [label(c) for c in configs], "resume": summary,
         "copies": [{"id": cid, "fiche": facts[cid],
                     "textes": {n: texts[n][cid] for n in texts}, "juge": verdicts[cid]}
                    for cid in ids]}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
