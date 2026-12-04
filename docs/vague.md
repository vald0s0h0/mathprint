# La commande `vague`

Décision du 2026-11-14 (plan forge2 §10) : aucune API de LLM ne corrige plus les copies.
Les réponses écrites ambiguës et la phrase de synthèse de l'appréciation sont rédigées
par une commande lancée à la main depuis le Mac, sur abonnement. Mathpix (lecture de
l'écriture) ne change pas.

## Ce que voit le professeur

Quand un lot arrive à l'étape LLM, les réponses à trancher restent **« Correction en
attente »** : revue ouverte (motif `llm_queued`), aucune note finale, finalisation
bloquée. La page Corrections l'indique sur la ligne du lot. Le professeur peut les noter
lui-même ou attendre la vague. Dès qu'il ne reste rien à trancher, la vague finalise le
lot (résultats, journal d'erreurs, copies corrigées), comme le pipeline.

Ce qui arrive à « Corriger les copies » (décision du 2026-11-19) : seulement les réponses
que le correcteur n'a pas su trancher (confiance sous le seuil), et les tracés. Le moteur
note seul le reste. Pour un choix unique, le barème se partage entre les cases cochées
et seule la bonne rapporte sa part. Dans un exercice à relier, chaque liaison attendue
vaut la même part du barème. Pour un point sur-relié, la part du bon trait diminue
selon le nombre de traits proposés. Une réponse vide ou illisible vaut zéro
(y compris un verdict « illisible » du correcteur). Une réponse courte que le comparateur n'a pas su analyser
(`parse_failed`, `text_mismatch`) part au correcteur, plus au professeur.

## Lancer

Depuis la racine du dépôt, sur le Mac :

```
backend/.venv/bin/python backend/scripts/vague.py [corriger] [apprecier] [tout]
    [--moteur haiku|luna|terra] [--devoir ID] [--classe ID] [--essai]
    [--nas [--hote UTILISATEUR@HOTE]]
```

- `corriger` : les réponses en attente, **par exercice** (énoncé et dossier du
  correcteur une fois, puis les réponses pseudonymisées, par paquets de
  `correction_batch_size`). Le moteur note et rédige la micro-correction imprimée
  (tutoiement, sans donner la réponse, dans le budget de lignes de la carte). Un message
  refusé (vide, trop long, sans tutoiement, qui cite une position ou la réponse) laisse
  imprimer le message prévu par la carte. Sous le seuil de confiance (Paramètres >
  Pédagogie), la réponse reste au professeur.
  Quand aucun message prévu ne décrit l'erreur, le moteur choisit un `code_erreur` dans
  les erreurs types des domaines de l'exercice : il entre au suivi de l'élève (un code
  hors de la liste est ignoré). `corriger` relève ensuite le **diagnostic** des réponses
  écrites fausses que l'exercice n'avait pas prévues : le moteur ne les note pas, il
  nomme seulement leur erreur type (`services/diagnostic.py`). En mode api, le pipeline
  le fait aussitôt.
- `apprecier` : la synthèse des copies finalisées qui l'attendent (seulement si la
  synthèse est activée dans Paramètres > Pédagogie). L'overlay est ensuite marqué « à
  régénérer ». Puis les **appréciations manuscrites** demandées depuis le menu du lot
  (voir ci-dessous), et le bilan de classe de chaque devoir dont toutes les copies sont
  écrites.
- `tout` (défaut) : les deux, dans cet ordre.
- `--essai` : liste les paquets sans appeler le moteur ni rien écrire. Commencer par là.

Chaque paquet est écrit dès sa réponse validée : une vague interrompue (Ctrl-C, fenêtre
d'usage épuisée, qui l'arrête proprement) se relance telle quelle, sans refaire un
paquet. Bilan final : paquets traités, réponses renvoyées au professeur, paquets en échec
(restés en attente).

## Moteurs et réglages (`backend/app/config.py`, variables `MATHPRINT_…`)

| Moteur | CLI | Modèle |
|---|---|---|
| `haiku` (défaut) | `claude -p` (ou `CLAUDE_BIN`) | `VAGUE_MODEL_HAIKU` = `haiku` |
| `terra` | `codex exec` (ou `CODEX_BIN`) | `VAGUE_MODEL_TERRA` = `gpt-6.1-terra` |
| `luna` | `codex exec` | `VAGUE_MODEL_LUNA` : **à renseigner** |
| `sol` | `codex exec` | `VAGUE_MODEL_SOL` = `gpt-6.1-sol` |

Les appels se font sans outil, depuis un dossier vide, clés d'API retirées de
l'environnement. `MATHPRINT_CORRECTION_MODE=api` rétablit l'ancien chemin DeepSeek /
Claude par API (désactivé par défaut).

## Sur le NAS : correction en fond (depuis le 2026-12-04)

Avec `MATHPRINT_VAGUE_LOCALE=true`, le NAS corrige lui-même avec `codex` (Terra) :
`services/correction_job.py` relève les réponses `llm_queued` de chaque lot dès la fin
de sa notation, puis toutes les 10 minutes ; les appréciations demandées sont rédigées
aussitôt (Terra). Mise en route : DEPLOIEMENT_NAS.md §12. La relève depuis le Mac
ci-dessous ne sert plus que si cette variable est fausse.

## Relever la file du NAS (ancien mode)

Sans `MATHPRINT_VAGUE_LOCALE`, le NAS n'a pas de moteur : ses réponses restent « en
attente » jusqu'à ce que le Mac les relève.

```
backend/.venv/bin/python backend/scripts/vague.py tout --nas --essai   # d'abord : liste seulement
backend/.venv/bin/python backend/scripts/vague.py tout --nas
```

`--nas` marche avec `tout`, `corriger` et `apprecier` ; `--hote` change l'hôte (défaut
`Etienne@fabre.tail428d1a.ts.net`) ; `--devoir`, `--classe` et `--moteur` s'appliquent.

Déroulement, en trois temps : (1) le Mac **exporte** par SSH les paquets du NAS (prompt
composé, réponses pseudonymisées : aucun nom d'élève) ; (2) le moteur local répond, paquet
par paquet ; (3) le Mac **importe** par SSH, par lots de 5 paquets, donc une coupure ne
perd que le lot en cours. Le NAS revalide tout (champs retrouvés en base et inchangés,
barème, longueur et forme des messages, seuil de confiance) et n'écrit que sur des
réponses encore « en attente » : une réponse notée entre-temps par le professeur n'est
jamais écrasée. Une vague coupée se relance telle quelle. Si le NAS est injoignable, le
message l'indique et la commande sort en erreur.

Aucun port, secret ni route nouveaux : le Mac exécute `docker exec -i mathprint-api-1
python -` sur le NAS, le script (`app.services.vague_distante`) et les données passant par
l'entrée standard, jamais dans une ligne de commande.

Prérequis :

- le NAS tourne une version qui contient `app/services/vague_distante.py` (sinon l'export
  répond « version sans vague_distante ») ;
- la clé SSH du Mac est acceptée par `Etienne@fabre.tail428d1a.ts.net` (Tailscale actif) ;
- la règle sudo du NAS autorise `sudo -n /usr/local/bin/docker` sans mot de passe.

## Appréciations (verso) et bilan du professeur

**Options** (fenêtre Appréciations, enregistrées dans `class_appreciation_json.options`) :

- par défaut, la **fiche imprimée** (`services/fiche.py`). Le rédacteur écrit d'abord,
  une fois par devoir, la **liste des erreurs du devoir** (paquet `erreurs_lot`) : les
  erreurs types de la taxonomie fermée que les cartes permettent d'observer
  (`microcorrection.error_targets`), rangées par nombre d'élèves qui les font, au plus
  cinq, chacune avec un titre et une règle en langage simple. Elle est gardée dans
  `class_appreciation_json.erreurs_lot`, et refaite seulement par « Tout réécrire ». Puis
  chaque copie : le statut de chaque erreur (faite, en partie, évitée, pas observée) avec
  les numéros d'exercice DE CETTE COPIE (l'ordre des cartes change d'une copie à
  l'autre), les autres exercices faux, les consignes mal lues. Le rédacteur n'écrit que
  des textes courts : introduction, une phrase par erreur faite et par autre exercice
  faux, consignes, conclusion. `check_copy` refuse un numéro d'exercice absent de la
  copie, une hésitation, des points perdus, du LaTeX, un « bravo » sous la moyenne. La
  fiche est gardée dans `appreciation_json.detail.fiche` et mise en page en cartes ;
  `detail.paragraphs` en est la version texte, lue dans Affiner ;
- « Lettre manuscrite » : la lettre en paragraphes, écrite par l'API `~/handwriting`
  (bic rouge), décrite ci-dessous ;
- « Bilan de l'évaluation pour le professeur » (`services/bilan_prof.py`), quelle que
  soit l'option des élèves. Il reprend la même liste d'erreurs, avec les effectifs (faite,
  en partie, évitée, pas observée), les exercices où chaque erreur est faite (désignés
  par leur sujet), les élèves concernés et une piste pour la classe. Viennent ensuite les
  exercices à reprendre en classe, avec leur carte, leurs causes prouvées par les
  micro-corrections prévues et leurs réponses fausses, chacune avec l'attendu de sa
  variante, puis les consignes et la prochaine séance. Aucun nom ne part au rédacteur :
  les élèves sont gardés par identifiant et nommés à la mise en page. Le rédacteur
  n'écrit pas de chiffres en conclusion, pas d'identifiant, pas de position d'exercice.

Changer d'option réécrit les appréciations. Sur le NAS, la relève repasse deux fois au
plus : la liste du devoir, puis les fiches, puis le bilan.

**Dossier et registre** (`detail_facts`) : profil (note sur vingt, tendance, registre
`simple` sous 8, `standard`, `precis` à partir de 14 ; `felicitations` faux sous 10 : aucun
« bravo », refusé à l'import), exercices où l'élève a perdu des points avec la
micro-correction IMPRIMÉE sur sa copie (`microcorrection.select`), le diagnostic du
correcteur, les lectures possibles d'une réponse aux chiffres séparés (« 4 0 m »), les
erreurs prévues par l'exercice. Registre précis : tout le texte sur l'exercice raté ;
simple : une seule règle de base, ancrée dans son propre exercice.

**Recto** : quand une appréciation est imprimée au verso d'une feuille, son recto porte en
bas, entre le code de page et la plage de couleur, « Ton appréciation est au verso »
(`overlay_queue.stamp_appreciation_notice`).


Rien n'est rédigé sans le professeur : menu ⋮ du lot (onglets Correction et Atelier) >
**Appréciations…** > « Rédiger les appréciations ». Sur le Mac (édition `centre`), la
rédaction puis l'écriture à la main partent aussitôt en tâche de fond. Sur le NAS, la
demande est relevée automatiquement par le Mac toutes les cinq minutes (agent
`scripts/launchd/com.kironina.appreciations.plist`, soit `vague apprecier --nas`).

- **Fiche** (`services/appreciation.py`, `detail_facts`), sans LLM ni nom d'élève : les
  réussites (le progrès n'est dit que pour une compétence réussie après des échecs), **un
  seul point à travailler** (`priorite`) : l'erreur type la plus répétée du journal, à
  défaut l'indice de vraisemblance le plus fréquent (`services/answer_hints.py`), une
  habitude de réponse ou une carte fausse. Il porte l'exemple de la copie (énoncé, lu,
  attendu), la micro-correction, la répétition (« trois fois en tout, depuis cinq
  semaines »), le retour de l'exercice au prochain devoir, et son **aide-mémoire**.
  Puis une autre erreur en une demi-phrase (`aussi`), les erreurs vaincues ou évitées,
  et une compétence ancienne à revoir seulement si elle est du même chapitre.
- **Aide-mémoires** (`backend/app/data/misconceptions/aides/<matière>.json`, au code de
  la taxonomie fermée ; `aides/commun.json` pour `comptage.*` et `indice.*`) : `regle`,
  `astuce`, `verifier`, concis, déjà écrits avec les caractères du moteur manuscrit.
  L'aide monte avec la répétition : la vérification seule la première fois, la règle en
  plus la deuxième, l'astuce à partir de la troisième. `forge lecon` ajoute ceux des codes
  qu'une nouvelle leçon cite (`run.py lecon` refuse sinon). Rangés à part pour ne pas
  alourdir la taxonomie que lit l'agent d'exercices.
- **Rédaction** (`SYSTEM_DETAIL`, `SYSTEM_CLASS`, forme `HAND_FORM` reprise du prompt de
  `~/handwriting/prompts`) : trois ou quatre paragraphes au tutoiement, sans titre ni date,
  deux tiers de la feuille au plus (24 lignes manuscrites estimées, 950 caractères ; un
  texte plus long est refusé et redemandé, jamais coupé). Seuls les caractères du moteur : lettres,
  accents en minuscule, `. , ! ' " ( ) -` ; nombres en lettres ; ni `?`, ni majuscule
  accentuée. Deux-points et point-virgule deviennent des virgules, guillemets et
  apostrophes courbes sont redressés. Une formule seulement si indispensable, en
  paragraphe seul `$$…$$`. Refusé à l'import (et laissé en attente) : un autre caractère,
  une formule dont un nombre n'est pas dans la fiche, le nom de l'élève.
- **Moteur de rédaction** : `MATHPRINT_APPRECIATION_ENGINE` (`haiku` ou `sonnet`) et
  `MATHPRINT_APPRECIATION_EFFORT` (`low` … `max`, passé à `claude -p --effort`) ; défaut `haiku` + `high`
  (bancs du 2026-11-22 : au niveau de Sonnet high, environ 5 fois moins cher), lus sur la
  machine qui appelle le moteur (le Mac). **Secours** : une copie refusée
  `MATHPRINT_APPRECIATION_SECOURS_AFTER` fois (2) part seule, dans un paquet marqué
  `secours`, à `MATHPRINT_APPRECIATION_SECOURS_ENGINE` (`sonnet`) ; de même pour le compte
  rendu. Le nombre de refus et le dernier motif restent sur la copie (`detail_refus`,
  `detail_motif`) jusqu'à ce qu'un texte soit accepté. Une fiche absente de la réponse est
  refusée avec le motif « fiche oubliée par le rédacteur » ; une fiche rendue sous
  `paragraphs` ou `texte` au lieu de `paragraphes` est acceptée. En texte imprimé, aucune
  limite de nombre de paragraphes : le texte doit tenir sur la page à la plus petite taille
  (`handwritten.printed_fits`). Banc de comparaison :
  `backend/scripts/eval_appreciations.py` (mêmes fiches pour chaque configuration, juge à
  l'aveugle), résultats dans `data/eval/appreciations/`.
- **Écriture à la main** (`services/handwritten.py`) : API de `~/handwriting`
  (`API-IMPRESSION.md`, agent `com.kironina.handwriting-api.plist`), style
  `MATHPRINT_HANDWRITING_STYLE` (`bic rouge`). Les paragraphes de texte qui se suivent
  forment un bloc écrit d'un coup ; une formule coupe le bloc et sort en LaTeX, en rouge,
  centrée. Les blocs sont écrits à l'avance (10 à 30 s chacun) et gardés dans
  `data/cache/handwritten` ; le rendu des PDF ne fait qu'assembler. Pour le NAS, le Mac
  écrit les blocs et les joint à l'import. API absente : on l'attend
  `MATHPRINT_HANDWRITING_WAIT_S` (900 s), puis la page sort en police imprimée rouge
  (« Réécrire à la main » dans la fenêtre la relance). **Une page A4 au plus** : un bloc
  trop long perd ses derniers paragraphes.
- **Impression** : la page va au verso de la DERNIÈRE feuille de la copie si cette face
  est libre dans la pile scannée (`free_in_pile`) : sujet recto seul, ou sujet
  recto-verso à nombre impair de faces dont la dernière page est bien dans la pile (un
  verso blanc scanné sans identité compte comme libre). Le lot passe alors en
  recto-verso. Sinon, feuille séparée (PDF dans la fenêtre Appréciations) : aucune
  appréciation ne se perd. Demandées après l'impression d'un overlay recto seul, elles
  sortent toutes en feuilles séparées. Le compte rendu sort à la fin de la pile, une feuille par page. L'overlay ne s'imprime pas pendant la rédaction et l'écriture.
  Écrire les appréciations ne touche pas à l'overlay : un lot déjà imprimé le reste.
