# Audit de la plateforme Kiro & Nina, 4 décembre 2026

Périmètre : backend (`backend/app`, 64 700 lignes, 272 routes, 68 tables), frontend
(`frontend/src`, 20 300 lignes), scripts (`backend/scripts`, `scripts/`, `ocr_worker/`,
`agents/`), configuration de déploiement et documentation.

Méthode : graphe d'imports Python et TypeScript, `vulture` et `ruff` (dans un environnement
à part, rien d'installé dans le projet), croisement des 272 routes avec tous leurs appelants
(frontend, connecteur, ClassMap, worker OCR, agents, scripts), inventaire des index de la
base, mesure des boucles de fond et des rafraîchissements de l'interface, mesure du démarrage
et du bundle. Suite de tests avant et après : 2 279 réussis, 1 ignoré, aucune régression.

Les fichiers que tu avais en cours de modification (`sujets/*`, `routers/sujets.py`,
`SujetWizard`, `SujetPreview`…) n'ont pas été touchés, sauf `routers/assessments.py`, où j'ai
modifié uniquement `list_assessments`. Ton diff (`sans_indigo`) est intact.


## 1. Ce qui a été corrigé

### Backend

- **27 index posés sur les clés étrangères des chemins chauds** (`db.py`, `_ADDED_INDEXES`) :
  `copies.assessment_id`, `copy_items.copy_id`, `student_responses.copy_item_id`,
  `response_zones.item_id/page_id`, `scanned_pages.batch_id`, `grading_decisions.response_id`,
  `ocr_attempts.zone_id`, `ocr_crops.status`, etc. Postgres n'indexe jamais une clé étrangère
  de lui-même. Or le cloisonnement par professeur (`access.scope_session`) ajoute à **chaque**
  requête des sous-requêtes `IN` imbriquées copies → questions → réponses → décisions, qui
  balayaient ces tables en entier. C'est probablement l'une des causes de la saturation du NAS
  du 03/12. Les index sont posés au démarrage (`CREATE INDEX IF NOT EXISTS`). Ils sont ignorés
  sur une base trop ancienne pour avoir la colonne (cas couvert par `test_db_migrations`).
  Leurs noms suivent la convention SQLAlchemy, pour qu'un futur `index=True` ne crée pas de
  doublon.
- **`GET /api/assessments`** (interrogée toutes les 4 s par Sujets, toutes les 10 s par le
  Dashboard) : 2 requêtes par sujet ramenées à 3 requêtes au total.
- **`GET /api/dashboard`** : chargeait **tous** les sujets, avec leurs gros JSON, toutes les
  10 s, uniquement pour titrer les 6 derniers lots. Elle ne charge plus que ces 6 sujets.
- **Version** : `/api/health` et le titre OpenAPI annonçaient « 0.9.0 ». Ils lisent maintenant
  `version.py` (2.17.7). `ship.sh` interroge cette route.
- **Code mort supprimé** (aucun appelant dans le dépôt, tests et agents compris) :
  `aides.codes_with_aide`, `appreciation._unreadable_fact / _overlinked_fact / _reading_hint /
  _public`, `figlint.render_debug`, `handwriting.row_count`, `handwritten.free_in_pile`,
  `indigo._draft_dir`, `ocr_analysis._percentile`, `pdfgen._difficulty_color`,
  `sesamaths.chapter_pool`, `tikzfig.compile_png`, `worker_cv.sample_dropout_target`.
- **23 imports inutilisés et 4 variables mortes** retirés. L'une d'elles coûtait une lecture de
  réglage en base pour chaque zone finie par la cascade OCR (`ocr_cascade.finish_zone`).
- **Marque** : deux messages 403 des imprimantes disaient « l'équipe Kironina ».

### Frontend

- **Rafraîchissements** : le correctif NAS du 03/12 (pas de requête si l'onglet est masqué,
  jamais deux appels en vol) n'avait été appliqué qu'à Corrections et à l'en-tête. Il est
  maintenant factorisé dans `utils/usePolling.ts` et appliqué à Sujets (3 requêtes / 4 s), au
  Dashboard (3 requêtes / 10 s), aux Établissements (5 s) et aux Imprimantes Atelier (10 s).
  La Banque (5 s) saute désormais les tours quand l'onglet est masqué ou qu'un appel est en vol.
- **Sujets** : la liste des classes n'est plus relue toutes les 4 s. Elle est relue à
  l'ouverture et après chaque action.
- **Code mort supprimé** : `components/FigureEditor.tsx`, `components/FigurePreview.tsx`,
  `utils/families.ts` (inatteignables depuis `main.tsx`), et les fonctions `stripGuides`,
  `splitLeadingGuides` et `lateJobDate`, qui n'étaient utilisées nulle part.
- **Chargement à la demande** des pages admin et Atelier (Exercices, Établissements, Lecture
  OCR, Forge, Utilisateurs, Imprimantes, Calibration). Un professeur ne télécharge plus ce code
  (−84 Ko sur le paquet principal).
- **Page Forge** : elle générait encore `forge fr 3e C2.1` et `forge reprendre`, deux commandes
  retirées le 03/12 (décision 1). Il ne reste que « Leçon » et « Écartés », avec un renvoi vers
  l'assistant Sujets.
- **Libellés** : « Kironina » → « Kiro & Nina » (page d'inscription, éditeur de classe) ;
  « disliké(s) », « likes / dislikes » → « écarté(s) », « pouce levé » ; les 4 notifications de
  succès en sarcelle passent au vert, comme les 28 autres.
- **`api.ts`** : `download()` et `openFile()` envoient désormais l'en-tête de zone, comme toutes
  les autres requêtes (nouvelle fonction `authHeaders()`). `download()` révoquait l'URL du
  fichier aussitôt après le clic, ce qui peut annuler le téléchargement sous Safari ; la
  révocation est maintenant différée.

### Documentation

- `agents/README.md` annonçait encore `forge fr 3e A1.2` comme commande de la forge.


## 2. Constats sans action (pour mémoire)

- `ruff` B008 (353 cas) : ce sont les `Depends(...)` de FastAPI, du bruit. B023 (76 cas, dans
  `generation.py`) : des fermetures utilisées dans la même itération, donc de faux positifs.
- Duplications mineures : `_utc` dans 4 services, `_student_level` dans 2, `_note_line` dans 2.
- Très gros fichiers : `pdfgen.py` (4 400 lignes), `indigo.py` (3 050), `scans.py` (2 290),
  `RefineCorrectionModal.tsx` (1 510), `Corrections.tsx` (1 390). Dans `generation.py`, la
  génération d'une copie est une boucle de 450 lignes avec 10 fonctions imbriquées.
- Sécurité des routes : seules les routes publiques attendues sont ouvertes (connexion,
  inscription, installation initiale, `GET /api/sujets/enabled`).
- Démarrage : migrations et semis en moins de 0,2 s, sauf `indigo.seed_published` (5,3 s sur le
  Mac pour 1 310 cartes ; voir la décision 3).
- Bundle principal : 1,35 Mo (414 Ko gzip). L'essentiel vient de Mantine, KaTeX et des grandes
  pages des professeurs.


## 3. Décisions

Chaque décision se termine par une ligne « Recommandation », ce que j'aurais fait.
Tu as tranché en modifiant cette ligne (7 et 16). Tout a été appliqué le 04/12 (ligne « Fait »),
sans commit.

Vérification après application : 1 919 tests backend réussis, 1 ignoré, aucun échec ;
`tsc` sans erreur ; build Vite réussi (paquet principal 631 Ko, 197 Ko gzip).



### 1. `/api/scans/batches` : recalcul complet de tous les lots toutes les 4 s

`_batch_view` lance, pour **chaque** lot jamais créé, 4 jointures sur 5 tables, lit le disque
(appréciations, bilans) et calcule les vagues tardives. Corrections l'appelle toutes les 4 s,
le Dashboard toutes les 10 s, sans pagination. Ce GET peut aussi **écrire** : il finalise
d'office un lot « corrigé sans revue » (l'auto-réparation du 02/09).

**Recommandation :** ne recalculer à chaque appel que les lots non terminés. Pour les lots
terminés, mettre la vue en cache et l'invalider quand `refine_rev`, `overlay_rev` ou une vague
change. Déplacer l'auto-finalisation dans la boucle de fond de la cascade OCR, pour qu'un GET
n'écrive plus jamais.

**Fait (04/12) :** Vue de chaque lot mise en cache, avec une signature (statut, erreur, pages, `refine_rev`, `overlay_rev`, vagues, progression, état du sujet). Un lot en cours, en erreur, à overlay périmé ou en rédaction d'appréciations est toujours recalculé. Le GET n'écrit plus : `pipeline.finalize_reviewed_batches` tourne à chaque tour de la cascade OCR.



### 2. Cascade OCR : 500 découpes réévaluées toutes les 20 s, même Mac éteint

`ocr_cascade.tick` reprend jusqu'à 500 découpes en attente toutes les 20 s. Pour chacune, il
relit le plan des moteurs, les seuils et les jobs. Quand le Mac est éteint, rien n'avance et
les mêmes découpes sont relues indéfiniment (environ 1 500 requêtes toutes les 20 s).

**Recommandation :** lire plan et seuils une fois par tour et les passer à `advance_crop`. Ne
réévaluer que les découpes dont un job a changé depuis le tour précédent : l'arrivée des
résultats est déjà traitée par `advance_after_results`. Garder un balayage complet toutes les
10 minutes comme filet de sécurité.

**Fait (04/12) :** Plan, seuils et marge lus une fois par tour. Chaque découpe a une signature (statut, zone, contexte, jobs) et n'est réévaluée que si elle a changé (`skipped` dans le compte rendu du tour). Balayage complet toutes les 10 minutes, ou dès que la configuration change.



### 3. Semis de la banque à chaque démarrage

`indigo.seed_published` supprime puis réinsère les 1 310 cartes publiées à chaque lancement
(5,3 s sur le Mac, davantage sur le NAS). C'est fait même quand le fichier n'a pas changé.

**Recommandation :** enregistrer une empreinte du fichier publié et des référentiels dans
`SystemSetting`, et ne resemer que si elle change.

**Fait (04/12) :** Empreinte du fichier publié et des référentiels dans `SystemSetting` ; le démarrage ne resème que si elle change (`seed_published(only_if_changed=True)`).



### 4. Ancienne extraction Indigo « dans l'app » : environ 6 700 lignes sans écran

L'onglet d'extraction a disparu (la production passe par Astra et la forge), mais il reste :
- 41 routes `/api/indigo/*`, dont environ 25 sans aucun appelant (extractions, vision,
  auto, annulation, heures creuses, pack import/export, fournisseur LLM, édition de figures,
  régénération, validation, export) ;
- les modules `indigo_multipass`, `indigo_vision`, `indigo_segment`, `indigo_offpeak`,
  `indigo_gemini`, `indigo_llm`, `indigo_verify`, `indigo_pack`, `sesamaths`, `sesamaths_pdf`
  et `gemini_gen` ;
- un thread de fond qui interroge la base toutes les 5 s ;
- le manuel Sésamath 5e (`app/data/manuals/5.pdf`, 42 Mo) embarqué dans l'image Docker.

**Recommandation :** supprimer en deux temps. D'abord les routes sans appelant, le thread et
Sésamath. Ensuite les modules LLM, après avoir vérifié qu'Astra n'importe plus que
`indigo_fields`, `indigo_check` et `exercise_gen`. Garder la publication, `review-verdict`, et
le résumé et la liste des exercices utilisés par la Banque admin.

**Fait (04/12) :** Fait en une fois. `services/indigo.py` passe de 3 089 à environ 770 lignes : il garde la publication (`publish_rows`, `publish_competency`, sélection affichée), `review-verdict`, le résumé, la liste et le semis. Supprimés : les routes sans appelant, le thread de fond, les 15 modules listés et `indigo_qcm`, `indigo_index`, `indigo_cv`, `indigo_manual`, le manuel 5e (42 Mo), `build_sesamaths_map`. Les aides encore utilisées par Astra sont dans `indigo_check`. **En plus :** le dossier `prompts/`, `services/prompts.py`, les fournisseurs Mistral et Gemini, leurs réglages et leurs clés dans Paramètres. Les modèles et tables Sésamath restent (la purge de la banque s'en sert).



### 5. Routes de génération IA hors sujet

`POST /api/content/exercises/generate`, `POST /api/assessments/exercises/ai-prepare`,
`GET /api/assessments/exercises/ai-bank/{id}`, `GET /api/assessments/exercises`,
`POST /api/content/figures/render` et `GET /api/content/sesamaths/raw` n'ont aucun appelant.
Les trois premières font naître des exercices hors d'un sujet, ce qui contredit la décision 1
du 03/12.

**Recommandation :** les supprimer, avec leurs règles d'accès dans `access.py`.

**Fait (04/12) :** Les six routes et leurs règles d'accès sont supprimées.



### 6. Autres routes sans appelant

- `POST /api/assessments/{id}/copies/{copy_id}/absent` (les absents sont posés à la
  finalisation) ;
- `GET /api/competencies/frameworks/{id}/pdf` ;
- `GET /api/scans/batches/{id}/reviews`, `GET /api/scans/reviews/{id}/scan` et
  `POST /api/scans/reviews/{id}/resolve` (l'ancienne revue, remplacée par la revue dans
  « Affiner ») ;
- `POST /api/scans/batches/{id}/overlays`.

Vérifié : aucune n'est atteinte par une URL que le serveur renvoie dans ses réponses (contrairement à `…/figure.png`, `…/crop.png`, `scanned-pages/{id}/image` ou `connectors/jobs/{id}/file`, bien vivantes).

**Recommandation :** supprimer toutes ces routes, sauf le PDF du référentiel, à remettre dans
l'écran Compétences s'il était voulu (sinon le supprimer aussi).

**Fait (04/12) :** Les routes sont supprimées, y compris le PDF du référentiel : l'écran Compétences l'imprime déjà (`CompetencyPrintButton`).



### 7. Ancien assistant de création de sujets

`pages/subjects/SubjectWizard.tsx` (951 lignes) vit à côté du nouvel assistant, derrière
l'interrupteur. Il sert aussi aux Établissements (Atelier) pour créer les sujets des
professeurs accompagnés.

**Recommandation :** une fois le nouvel assistant validé sur le NAS, l'activer par défaut,
brancher l'Atelier dessus, ne pas supprimer l'ancien assistant, ni `ExercisePicker`, ni `packEngine` et ni
l'interrupteur.

**Fait (04/12) :** En partie. L'Atelier (Établissements) suit maintenant l'interrupteur : nouvel assistant s'il est activé, ancien sinon. **Reste à faire :** l'activer par défaut une fois validé sur le NAS. Rien n'est supprimé.



### 8. Scripts ponctuels et pipeline `agents/cli-exos`

`agents/cli-exos` n'a pas bougé depuis le 02/08 et fait le même travail qu'Astra. Scripts
ponctuels déjà exécutés : `agents/forge/melange_ancien.py`,
`backend/scripts/backfill_forge_reviews.py`, `apply_typography.py`,
`repair_figure_legibility.py`, `build_sesamaths_map.py`, `extract_competencies.py`. Certains
ont encore un test qui les importe.

**Recommandation :** supprimer `cli-exos` (et son test), `melange_ancien`, `backfill_forge_reviews`
et `apply_typography`. Garder `repair_figure_legibility` et `extract_competencies`, qui peuvent
resservir. Supprimer `build_sesamaths_map` avec la décision 4. Garder les bancs de calibration
(`matching_bench`, `calibrate_*`, `construction_bench`, `geo_grid_test`, `mock_correction`,
`ocr_*`).

**Fait (04/12) :** Supprimés : `cli-exos` et son test, `melange_ancien`, `backfill_forge_reviews`, `apply_typography`, `build_sesamaths_map`. Gardés : `repair_figure_legibility`, `extract_competencies` et les bancs de calibration.



### 9. Fonctions testées mais jamais appelées en production

`worker_cv.detect_qcm` et `detect_grid` (remplacées par `decide_boxes`), `pdfgen.pages_needed`
et `pack_reading_order`, `scan_intake.page_already_registered`, `indigo_index.correction_blocks`.
Seuls leurs tests les font vivre.

**Recommandation :** les supprimer avec leurs tests. Pour `pages_needed`, vérifier d'abord que
la simulation de pagination n'est plus le garde-fou de `render_copy` : un commentaire de
`pdfgen` dit encore le contraire.

**Fait (04/12) :** Supprimés : `detect_qcm`, `detect_grid`, `page_already_registered`, `correction_blocks` (avec `indigo_index`). **Écart :** `pages_needed` et `pack_reading_order` sont gardés. Ce sont les oracles des tests de pagination, et le commentaire de `pdfgen` a été corrigé.



### 10. Fonctions du module Sujets non branchées

`sujets/writer.cleanup_run` n'est jamais appelée : les dossiers `runs/sujet-*` de la forge ne
sont jamais nettoyés et le disque du Mac se remplit. `sujets/ia.tokens_of` et
`sujets/service.plan_summary` ne sont appelées nulle part. `sujets/planner.py` importe
`generation` sans s'en servir.

**Recommandation :** appeler `cleanup_run` 7 jours après qu'un sujet est prêt (le temps d'un
diagnostic). Brancher `tokens_of` sur l'affichage du coût si c'était prévu, sinon la supprimer,
ainsi que `plan_summary`.

**Fait (04/12) :** `cleanup_run` est appelé 7 jours après la **publication** du sujet. `tokens_of` et `plan_summary` sont supprimés, ainsi que l'import inutile de `generation`.



### 11. Dossier `work/` versionné

`work/` contient 110 fichiers (planches PNG, zips de prérendus, propositions HTML) et pèse
85 Mo dans le dépôt.

**Recommandation :** l'ajouter à `.gitignore`, le retirer de l'index (`git rm -r --cached work`)
et l'archiver hors du dépôt.

**Fait (04/12) :** `work/` est ajouté au `.gitignore` et retiré de l'index (125 fichiers). Il est archivé dans `~/Archives/MathPrint-work`.



### 12. ClassMap dans ce dépôt

ClassMap est une application Windows indépendante (« aucun code, aucune API en commun ») avec
son propre workflow CI.

**Recommandation :** la sortir dans un dépôt séparé, comme pour `~/KiroNina`.

**Fait (04/12) :** Sorti dans `~/ClassMap`, un dépôt local qui garde les 3 commits d'historique (`git subtree split`). Le workflow a été adapté au dépôt racine, il reste à commiter. `bin/`, `obj/` et `donnees/` ont été copiés. `ClassMap/` et `.github/workflows/classmap.yml` sont retirés d'ici. **Reste à faire :** créer le dépôt distant, puis y pousser le code.



### 13. Redis et `MOCK_MODE` dans le déploiement NAS

Le conteneur `queue` (Redis) tourne sur le NAS, mais aucun code ne s'en sert. `MOCK_MODE`
(par défaut `true` dans `docker-compose.yml`) n'est lu nulle part ; `DEPLOIEMENT_NAS.md` lui
prête encore un effet (« classe fictive 5e Mock »).

**Recommandation :** retirer les deux du compose, de `.env.example` et de la documentation au
prochain déploiement.

**Fait (04/12) :** Redis et `MOCK_MODE` sont retirés du compose, de `.env.example` et de `DEPLOIEMENT_NAS.md`. Effet au prochain déploiement.



### 14. Réglages de configuration jamais lus

`mathpix_daily_limit` : un quota de 500 appels décrit en commentaire (« sous quota ») mais
**appliqué nulle part** ; seul le plafond en euros sur 24 h protège. Également jamais lus :
`mathpix_concurrency`, `level_max_auto_delta` (une variation maximale du niveau élève, elle
aussi non appliquée), `printing_enabled` (l'impression ne peut pas être coupée) et
`deepseek_pro_model`.

**Recommandation :** le plafond en euros suffit. Supprimer les cinq réglages et corriger le
commentaire de `config.py`. Si une variation maximale du niveau est souhaitée, en faire une
décision pédagogique à part.

**Fait (04/12) :** Les cinq réglages sont supprimés et le commentaire est corrigé.



### 15. Erreurs 500 renvoyées telles quelles au navigateur

Le gestionnaire global renvoie `TypeException: message` au client. Le message peut contenir du
SQL ou des chemins du serveur.

**Recommandation :** garder le détail sur l'édition centre (Mac, toi seul). Sur l'édition
autonome (NAS, professeurs), renvoyer « Erreur interne (réf. XXXX) » et garder le détail dans
le journal.

**Fait (04/12) :** Sur l'édition autonome, la réponse est « Erreur interne (réf. XXXX) » ; le détail reste au journal. Sur l'édition centre, le détail est inchangé.



### 16. Vocabulaire de l'interface

« Dashboard » est le seul onglet en anglais. « Overlay » apparaît dans une vingtaine de
libellés visibles par les professeurs, « Scoré » dans les infobulles de barème.

**Recommandation :** ne rien faire

**Fait (04/12) :** Rien n'a été fait, comme décidé.



### 17. Pluriels et typographie de l'interface

On compte 93 « (s) » et 59 accords calculés, avec des écritures différentes selon les écrans.
Côté apostrophes, 778 droites (') contre 188 typographiques (’). Les points de suspension sont
déjà homogènes (…).

**Recommandation :** un utilitaire `plural()` commun, et l'apostrophe typographique partout
dans l'interface, appliqués en un seul passage mécanique.

**Fait (04/12) :** Nouvel utilitaire `utils/plural.ts`, avec `plural(n, 'copie(s) corrigée(s)')` et `count(n, …)`. Il gère les marques (s), (x) et (es), au singulier pour 0 et 1. Les 50 « (s) » qui suivaient un nombre ont été convertis, et l'accord isolé des Établissements (`=== 1`, qui écrivait « 0 jours ») est corrigé. 271 apostrophes droites sont devenues typographiques, dans le texte affiché uniquement (chaînes, gabarits, texte JSX, jamais les commentaires ni le code). Les accords calculés `> 1 ? 's' : ''` étaient déjà justes : ils sont gardés.



### 18. Appels `fetch` bruts dupliqués

Une dizaine de composants (`AuthImg`, `RefineCorrectionModal`, `OcrAssistant`, `Corrections`,
`SlideshowOverlay`, `TemplateEditor`, `CalibrationPanel`, `ExercisePrintPreview`…) refont leur
propre `fetch` avec le jeton. Aucun ne gère la session expirée (401) ni le renouvellement du
jeton.

**Recommandation :** une fonction `authFetch` unique dans `api.ts` (en-têtes, 401,
renouvellement), utilisée partout.

**Fait (04/12) :** `authFetch`, `authBlob` et `apiError` sont dans `api.ts` : en-têtes, déconnexion sur 401, renouvellement du jeton, message d'erreur lisible. Ils sont utilisés par les dix composants et par `download` et `openFile`.



### 19. Poids du paquet chargé par les professeurs

Le paquet principal pèse 1,35 Mo (414 Ko gzip), chargé d'un bloc.

**Recommandation :** charger à la demande les grandes modales (`RefineCorrectionModal`,
`OcrAssistant`, `AppreciationsModal`), les deux assistants de sujet et KaTeX. On peut
attendre un paquet principal d'environ 800 Ko.

**Fait (04/12) :** KaTeX est chargé à la demande (le LaTeX brut s'affiche le temps du chargement). Les cinq grandes modales (dont les deux assistants) se montent à leur première ouverture. **En plus :** les onglets Banque, Élèves, Notes, Compétences et Paramètres sont chargés à la demande. Le paquet principal passe de 1 353 à 631 Ko (197 Ko gzip).



### 20. Bloc « classes » du Dashboard

Toutes les 10 s, `/api/dashboard` charge tous les états élève × compétence de toutes les
classes pour calculer une maîtrise moyenne et les rappels dus.

**Recommandation :** calculer ce bloc dans une route à part, rafraîchie toutes les 5 minutes ou
au retour sur l'onglet. Il ne change qu'après une correction.

**Fait (04/12) :** Nouvelle route `/api/dashboard/classes`, rafraîchie toutes les 5 minutes et au retour sur l'onglet.



### 21. Page Forge (admin)

En dehors des commandes déjà corrigées, la page présente toujours la production d'exercices
par la forge : l'étape « 3. Écrire les exercices », les runs `--suite` et `--complement`, les
plans de familles.

**Recommandation :** la réécrire autour du circuit actuel (leçon → assistant Sujets → cartes
écartées), en gardant la documentation des contrôles.

**Fait (04/12) :** La page est réécrite autour du circuit actuel : leçon, cartes d'un sujet par l'assistant, cartes écartées. La documentation des contrôles et les commandes sont gardées.



### 22. URL `/exercices`

Elle est réservée à l'admin mais se trouve hors du schéma `/admin/…` (cas particulier dans
`zoneOf`).

**Recommandation :** la déplacer en `/admin/exercices`, avec une redirection depuis l'ancienne
adresse.

**Fait (04/12) :** L'URL devient `/admin/exercices`, avec une redirection depuis `/exercices`. Le cas particulier de `zoneOf` est retiré.



### 23. Dette technique mécanique

`@app.on_event("startup")` est déprécié par FastAPI (utiliser `lifespan`).
`datetime.utcnow()` est déprécié en Python 3.12 (16 occurrences). Les écritures de dates sont
mélangées : 85 avec fuseau, 16 naïves.

**Recommandation :** migrer vers `lifespan` et `datetime.now(timezone.utc)` en un seul commit,
sans changement de comportement.

**Fait (04/12) :** Le démarrage passe par `lifespan` et toutes les dates par `datetime.now(timezone.utc)`. Le comportement est inchangé.
