"""Configuration centrale de Kiro & Nina (NAS).

Tout est surchargeable par variable d'environnement (préfixe MATHPRINT_).
Aucun identifiant de modèle LLM n'est codé en dur ailleurs que dans ce
registre par défaut, modifiable en base via system_settings / provider_configs.

SECRET_KEY/HMAC_KEY n'ont pas besoin d'être fournis : au premier démarrage
sur des valeurs par défaut, `services.bootstrap.ensure_strong_secrets()` en
génère de vrais et les persiste dans `_RUNTIME_ENV_FILE` (sur le volume
`/data`, donc stable d'un redémarrage/mise à jour à l'autre) — rechargé ici
via `env_file` à chaque démarrage du processus.
"""
import os
from pathlib import Path

from pydantic_settings import BaseSettings

_REPO_ROOT = Path(__file__).resolve().parents[2]
# Dossier du package `app` (…/backend/app en dev, /app/app dans l'image Docker).
# Les ressources LIVRÉES AVEC LE CODE (manuels Sésamath, etc.) doivent être
# référencées relativement à CE dossier — jamais à _REPO_ROOT, qui vaut « / »
# dans le conteneur (l'image ne copie que `app/`, cf. backend/Dockerfile).
_APP_DIR = Path(__file__).resolve().parent
_DATA_DIR = Path(os.environ.get(
    "MATHPRINT_DATA_DIR", str(_REPO_ROOT / "data")))
_RUNTIME_ENV_FILE = _DATA_DIR / "runtime_secrets.env"


class Settings(BaseSettings):
    # `extra: ignore` : une clé retirée du code mais restée dans le fichier d'environnement
    # d'une instance ne doit pas empêcher le démarrage.
    model_config = {"env_prefix": "MATHPRINT_", "env_file": str(_RUNTIME_ENV_FILE),
                    "env_file_encoding": "utf-8", "extra": "ignore"}

    # --- Base ---
    database_url: str = "sqlite:///./mathprint.db"
    data_dir: Path = _DATA_DIR
    secret_key: str = "change-me-on-nas"          # JWT — voir bootstrap.py
    hmac_key: str = "change-me-hmac-key"          # signature des QR pages — idem
    session_hours: int = 24 * 30  # 30 jours : le professeur ne ressaisit pas son mot de passe chaque jour
    # Édition de l'instance (un seul code pour les deux) :
    #   • centre   : centre de service local (Mac) — établissements accompagnés,
    #     Atelier (logistique, impression, scans), administration complète ;
    #   • autonome : app.kironina.com (NAS) — profs autonomes seulement, sans
    #     établissements, Atelier ni comptes Atelier.
    # Les deux bases sont indépendantes : rien n'est synchronisé de l'une à l'autre.
    edition: str = "centre"

    # --- Registre de modèles par défaut (RM-011 : jamais codé en dur ailleurs) ---
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_reasoning_model: str = "deepseek-v4-flash-thinking"
    # plafond de tokens de SORTIE d'un appel DeepSeek JSON. Bien plus bas que les
    # budgets Claude (16k-48k) : les modèles DeepSeek coupent la sortie autour de
    # 8k. Un lot dont la sortie dépasse ce plafond échoue au parsing JSON et
    # retombe proprement (adaptation en solo, vérification = version adaptée
    # gardée) ; il pilote donc AUSSI les tailles de lot de la pipeline Indigo.
    deepseek_max_output_tokens: int = 8192
    # Correcteur des réponses écrites (services.llm_grader) : DeepSeek Flash v4,
    # PAS la variante "thinking" — la tâche est courte et cadrée (un barème, une
    # réponse attendue, une réponse d'élève), et elle tourne sur toutes les
    # copies d'une classe : la latence et le coût priment sur la réflexion.
    correction_model: str = "deepseek-v4-flash"
    # nombre de réponses envoyées dans le MÊME appel. Elles viennent d'un seul
    # exercice tant qu'il y en a (l'énoncé n'est alors écrit qu'une fois) ; au-delà
    # d'une dizaine, la sortie JSON s'allonge assez pour risquer la troncature.
    correction_batch_size: int = 8
    # En dessous, même une réponse structurellement valide reste à confirmer par
    # le professeur. Au-dessus, un verdict/points cohérent est appliqué sans
    # encombrer l'assistant manuel.
    correction_confidence_min: float = 0.90
    # Décision du 14/11 (plan forge2 §10) : plus d'API de LLM pour corriger.
    #   • commande : les réponses à faire trancher restent « correction en
    #     attente » ; la commande `vague` (scripts/vague.py), lancée à la main
    #     depuis le Mac sur abonnement, les corrige ensuite ;
    #   • api : l'ancien chemin DeepSeek (correction_model), gardé en repli.
    # Vaut aussi pour la synthèse de l'appréciation (Claude Haiku par API).
    correction_mode: str = "commande"
    # Le moteur de la vague tourne-t-il sur cette instance ? Vrai sur le NAS depuis le
    # 04/12 (`codex` installé dans l'image, connecté à l'abonnement) : la correction
    # part seule en fond (services.correction_job) et les appréciations demandées sont
    # rédigées aussitôt (services.appreciation_job). Faux : la vague reste lancée à la
    # main (scripts/vague.py). Le Mac (édition centre) rédige toujours ses appréciations.
    vague_locale: bool = False
    # Moteur de la correction automatique (moteurs de cli_llm : haiku, sonnet, terra, sol…)
    correction_engine: str = "haiku"
    # Appréciations manuscrites (services.handwritten) : « api » (service
    # d'écriture manuscrite du dossier ~/handwriting, sur ce Mac seulement) ou
    # « police » (texte imprimé en rouge). Sans l'API, on l'attend
    # handwriting_wait_s, puis on retombe sur la police.
    handwriting_engine: str = "api"
    handwriting_api_url: str = "http://127.0.0.1:5180"
    handwriting_style: str = "bic rouge"
    handwriting_wait_s: int = 900
    # Rédacteur des appréciations (moteur de cli_llm, effort de `claude -p`). Bancs du
    # 2026-11-22 (scripts/eval_appreciations.py, juge à l'aveugle) : Haiku en effort high
    # est au niveau de Sonnet high en texte imprimé, pour environ 5 fois moins cher
    # (lot de 41 copies : 0,15 $ contre 0,82 $). Haiku sans effort réglé invente : à éviter.
    appreciation_engine: str = "haiku"
    appreciation_effort: str = "high"
    # Secours : une copie (ou un compte rendu) refusée `appreciation_secours_after` fois
    # est redemandée à ce moteur, au même effort, pour qu'aucune ne reste sans texte.
    appreciation_secours_engine: str = "sonnet"
    appreciation_secours_after: int = 2
    # Moteurs de la commande `vague` : modèle passé à `claude -p` (haiku) ou à
    # `codex exec` (luna, terra, sol). L'identifiant de Luna n'est pas encore connu :
    # à régler par MATHPRINT_VAGUE_MODEL_LUNA avant de choisir ce moteur.
    vague_model_haiku: str = "haiku"
    vague_model_sonnet: str = "sonnet"
    vague_model_luna: str = ""
    vague_model_terra: str = "gpt-6.1-terra"
    vague_model_sol: str = "gpt-6.1-sol"
    vague_timeout_s: int = 300
    # Assistant de création de sujets (docs/idees/forge-sujets-decisions.md, décisions 8
    # à 13 bis). Moteurs essayés dans cet ordre ; un moteur dont la fenêtre d'usage est
    # épuisée passe la main au suivant. Modèles : toujours la dernière version, d'où des
    # alias de famille (« opus ») plutôt que des identifiants datés.
    ia_ordre: str = "opus,sol,argon"
    ia_model_opus: str = "opus"
    ia_model_sol: str = "gpt-6.1-sol"
    ia_model_argon: str = "gemini-argon"
    ia_timeout_s: int = 900
    # sujets générés par l'IA, par professeur et par semaine (les sujets prêts ne comptent pas)
    ia_sujets_par_semaine: int = 5
    # Banque des sujets : un fichier par sujet. Si ce dossier est un dépôt git avec un
    # dépôt distant, chaque publication y est commitée puis poussée (décision 22).
    banque_dir: Path | None = None
    # Dans un dépôt git : tirer la banque toutes les N minutes et semer les sujets publiés
    # ailleurs (le NAS ou le Mac), au démarrage compris. 0 = jamais (sujets/bank.start_sync).
    banque_sync_minutes: int = 15
    # Figures TikZ compilées sur cette instance, hors de la réserve livrée avec le code
    # (services.tikzfig). Vide : la réserve elle-même (le Mac). NAS : /data/tikz.
    tikz_dir: Path | None = None
    claude_model: str = "claude-haiku-4-5-20251001"
    # Modèle vision DeepSeek, aujourd'hui lu par l'avis en ombre de l'OCR
    # (services.ocr_shadow) ; hérité de l'ancienne extraction Indigo (retirée le 04/12).
    indigo_multipass_vision_model: str = "deepseek-v4-flash-vision-exp"

    # --- Budgets / quotas par défaut ---
    # Avis du LLM avec image sur les écritures incertaines, enregistré sans effet sur
    # les notes, pour décider sur preuves de le faire passer avant le professeur.
    ocr_llm_shadow: bool = False
    # Jeton du worker OCR (Mac) pour /api/ocr-worker/*, distinct de l'authentification
    # des utilisateurs. Vide = API fermée. Variable MATHPRINT_OCR_WORKER_TOKEN.
    ocr_worker_token: str = ""
    # plafond de dépense Mathpix sur 24 h glissantes (OCR des copies élèves).
    # Réglage PROPRE depuis le 02/08 : il valait llm_daily_cost_limit_eur × 5,
    # donc relever le budget des LLM relevait aussi celui de l'OCR sans le dire.
    # 10 € = exactement l'ancienne valeur effective (2 × 5).
    mathpix_daily_cost_limit_eur: float = 10.0
    # Plafond de dépense PAR FOURNISSEUR sur 24 h GLISSANTES (pas par jour
    # calendaire, cf. providers._today_cost). Porté de 2 à 10 € le 02/08 sur
    # décision de l'utilisateur : une extraction Indigo d'UNE compétence coûte
    # 0,3 à 0,5 € côté Anthropic (découpage Sonnet + adaptation Sonnet +
    # relecture Opus), donc 2 € ne couvraient que 4 à 6 compétences — le plafond
    # tombait au milieu d'une extraction et les exercices restants finissaient
    # en repli OCR brut (incident A1.3). Surchargeable par
    # MATHPRINT_LLM_DAILY_COST_LIMIT_EUR.
    llm_daily_cost_limit_eur: float = 10.0
    # délai TOTAL maximal d'un appel LLM (connexion + réponse complète) :
    # le read-timeout httpx est par lecture socket, pas global — un serveur
    # qui répond au compte-gouttes peut sinon bloquer le worker indéfiniment
    llm_call_timeout_s: int = 180
    # délai TOTAL maximal d'un job de génération de sujet : filet de sécurité
    # au-dessus de llm_call_timeout_s — protège contre un blocage hors appel
    # LLM (verrou DB, appel sans garde-fou) qui laisserait le job "running"
    # indéfiniment, invisible dans les logs (cf. incidents Sésamaths)
    job_generation_timeout_s: int = 900

    # --- Pédagogie ---
    forgetting_threshold: float = 0.80   # probabilité de rappel sous laquelle une compétence est "due"
    # Mélange visé des types d'exercices DANS une copie (cf. services.
    # distribution.pick_balanced_exercise). Ce réglage n'est pas seulement
    # pédagogique : il fixe la répartition de la CHARGE DE CORRECTION entre les
    # deux moteurs automatiques. Le bucket "qcm" (tout response_type qcm_*) est
    # corrigé par vision par ordinateur — gratuit, local, fiable ; tout le reste
    # (application/probleme = cases manuscrites) part en OCR Mathpix — payant, et
    # borné par le plafond de dépense sur 24 h glissantes. Cible : ~50 % CV / ~50 % Mathpix.
    # Le ratio application/probleme historique (55/35) est conservé à
    # l'intérieur de la moitié Mathpix.
    exercise_kind_mix: dict = {"qcm": 0.50, "application": 0.30, "probleme": 0.20}
    # --- sujets individuels : choix des exercices sur l'historique réel
    # (services.student_history, aucun LLM) ---
    # Un exercice RATÉ redevient un bon candidat passé ce délai : assez tard
    # pour ne pas le resservir de mémoire, assez tôt pour rattraper la lacune.
    history_replay_min_days: int = 21
    # Au-dessus, un exercice compte comme réussi (donc à ne resservir qu'en
    # dernier recours, banque épuisée).
    history_success_threshold: float = 0.5

    # --- Indigo : manuels sources d'Astra (agents/astra). Deux PDF par niveau :
    # "eleve" (énoncés, badges) et "prof" (corrigés). TROP GROS pour être versionnés :
    # ils restent LOCAUX (dossier context/), jamais livrés dans l'image. Seuls les
    # exercices publiés (backend/app/data/indigo/) partent avec le code.
    # Le manuel élève 6e n'existe qu'en liseuse : on le reconstruit depuis des
    # captures d'écran (backend/scripts/indigo_screenshots_to_pdf.py), au même
    # format double page que le 3e. Son « prof » est le guide pédagogique.
    indigo_manuals: dict[str, dict[str, str]] = {
        "6e": {"eleve": str(_REPO_ROOT / "context" / "6_indigo.pdf"),
               "prof": str(_REPO_ROOT / "context" / "6_indigo_prof.pdf")},
        "3e": {"eleve": str(_REPO_ROOT / "context" / "3_indigo.pdf"),
               "prof": str(_REPO_ROOT / "context" / "3_indigo_prof.pdf")},
    }
    indigo_schema_version: str = "2"   # 2 = difficulté sur 3 niveaux (cf. indigo._published_level)
    # Publier écrit AUSSI dans le dépôt (backend/app/data/indigo), pour que les
    # exercices publiés partent avec le prochain commit vers tous les serveurs.
    # None = automatique : oui sur un clone git (poste du professeur), non dans
    # une image Docker (où ce dossier est jetable).
    indigo_publish_to_repo: bool | None = None

    # --- Divers ---
    # renseignés par la CI au build de l'image (Dockerfile ARG GIT_SHA/BUILD_TIME) ;
    # affichés dans Paramètres → Système pour vérifier qu'une mise à jour a bien
    # été appliquée sur le NAS.
    build_sha: str = "dev"
    build_time: str = ""
    correction_color: str = "#C62828"
    dropout_color: str = "#F5B7A8"       # rouge saumon clair


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
