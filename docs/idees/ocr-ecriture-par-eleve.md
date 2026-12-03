# OCR : apprendre l'écriture des élèves (copie de référence, modèle commun, adaptateurs par élève)

- **Statut** : proposition, à revoir. Rien n'est implémenté, aucun code n'a été modifié.
- **Date** : 2026-12-03 (essai du 2026-12-01)
- **Périmètre** : lecture OCR multicouche (`ocr_worker/`, `backend/app/services/ocr_*.py`), affinage (`ocr_worker/scripts/finetune_trocr.py`, `backend/scripts/ocr_export_dataset.py`), collecte d'écritures auprès d'environ 10 000 élèves.
- **Fiabilité des chiffres** : chaque chiffre est **mesuré** (essai du 2026-12-01, une seule page), **lu** dans le dépôt, ou **estimé**, et il est marqué comme tel.

---

## 0. L'essentiel

- Sur une copie libre de maths (une page manuscrite, 22 lignes), **la fusion actuelle ne valide aucune ligne** : les 22 sortent en `no_majority` (mesuré). Les moteurs ne s'accordent jamais caractère pour caractère sur des phrases entières.
- Le meilleur moteur, LightOnOCR-2 sur la page entière, rend un texte lisible mais **remplace « 96 » par « 36 » partout** et invente des contenus plausibles (mesuré). Inutilisable pour noter sans relecture.
- Idée : faire recopier à chaque élève une **page de référence** (texte connu d'avance) pour entraîner les modèles sur l'écriture réelle des élèves.
- Recommandation : d'abord **un modèle commun affiné** sur tous les élèves ; ensuite seulement, si un gain net est mesuré, **un petit adaptateur LoRA par élève**. Jamais un modèle complet par élève.
- Avant toute collecte : cadre RGPD (écritures de mineurs), puis **pilote de 30 à 50 élèves**.

---

## 1. Essai du 2026-12-01 : quatre moteurs locaux sur une copie entière

Copie : page de lycée (arithmétique, puis exercice sur une aire `A(n) = 3n² + 96n + 1280`), photo de 905 × 1280 px (environ 110 dpi), annotations rouges du professeur. Mathpix volontairement exclu ; rien n'a quitté le Mac.

Préparation : `dropout_filter` de l'application (il efface bien l'encre rouge du professeur), 22 lignes découpées **à la main** (la découpe automatique suppose un sujet K&N), agrandies ×2. Moteurs lancés avec le code du worker (`build_engine`, `config.toml`), puis décision avec `ocr_fusion.decide_local` et le plan par défaut. Référence : transcription de Claude, **non validée par un humain**.

Taux d'erreur par caractère (0 % = parfait), après normalisation des espaces, de la casse et d'une partie du LaTeX (mesuré) :

| Moteur | Page entière | Lignes : tout | Texte (17) | Formules (5) | Lignes exactes | Nombres retrouvés (sur 75) |
|---|---|---|---|---|---|---|
| LightOnOCR-2 | **17,6 %** | **25,8 %** | **24,1 %** | 37,6 % | 2 | 56 |
| Apple Vision | 62,6 % | 38,9 % | 39,0 % | 38,5 % | 0 | 45 |
| Uni-MuMER | 96,8 % | 53,3 % | 58,7 % | **16,5 %** | 0 | 55 |
| TrOCR | 99,4 % | 55,0 % | 53,5 % | 65,1 % | 0 | 13 |

Constats (mesurés) :

- **LightOn, page entière** (37 s) : seule sortie vraiment lisible, mais 0 « 96 » lu et 8 « 36 » écrits pour 8 « 96 » dans la copie. Il invente `S = {(a;a) : (a;a) ∈ ℤ}` au lieu de `S = {(1;1); (2;4)}`, lit « nombres entiers » pour « premier carré », « conjugué » pour « congru », `m` pour `n`. Le résultat est cohérent et crédible : c'est le risque le plus grave pour une correction automatique.
- **Uni-MuMER** : le meilleur sur les formules isolées ; sur du texte il boucle (`d e d e d e…`) ; sur la page entière il ne rend qu'une formule.
- **Apple Vision** : très rapide (0,06 s par ligne), mais déforme les mots et bascule parfois en cyrillique.
- **TrOCR** : invente des phrases françaises (« un municipal », « Après 3 ans ») ; il n'est prévu que pour une ligne.
- **Fusion** : 22 lignes sur 22 en `no_majority`, aucune n'atteint l'étape des scores. Le plan est conçu pour des réponses courtes de sujets K&N ; cet essai ne dit rien de ses performances sur ces réponses-là.

Limites de l'essai : une seule page, basse résolution (un scan à 300 dpi pourrait faire mieux), référence non validée, pas de passage avec contexte (pas d'énoncé ni de réponses attendues). Les fichiers de l'essai étaient dans le dossier temporaire de la session et ne sont pas conservés.

---

## 2. Trois niveaux d'apprentissage

| Approche | Principe | Avis |
|---|---|---|
| **A. Modèle commun affiné** | Un seul modèle apprend sur les écritures de tous les élèves | À faire en premier : probablement le gain le plus net (écriture scolaire française, maths). |
| **B. Adaptateur par élève** (LoRA) | Le modèle commun, plus quelques Mo propres à chaque élève | Seulement si un gain net sur A est mesuré ; peut-être réservé aux écritures difficiles. |
| **C. Modèle complet par élève** | 10 000 copies du modèle | À écarter : plusieurs Go par élève, soit des dizaines de To (estimé). |

Coût de B (estimé, non mesuré) : 5 à 15 minutes de calcul par élève, soit **800 à 2 500 heures de GPU** par campagne pour 10 000 élèves, plus le suivi de 10 000 adaptateurs. Avec une seule page par élève, l'adaptateur risque d'apprendre les phrases par cœur plutôt que l'écriture.

Ce qui existe déjà (lu dans le dépôt) : `finetune_trocr.py` affine **TrOCR seulement**, sur la vérité du professeur (`teacher_ocr`, `audit`), refuse sous 2 000 paires, sépare apprentissage et évaluation par élève, surpondère virgules, fractions et exposants ; la boucle n'a été vérifiée que sur du synthétique. `ocr_export_dataset.py` exporte les paires en local, élèves hachés. TrOCR étant le plus faible sur les formules, il faudrait adapter l'outillage à LightOnOCR-2 ou à Uni-MuMER. Règle du dépôt à garder : **jamais d'entraînement sur des sorties de moteurs**.

---

## 3. La page de référence

- **Copie d'un texte imprimé plutôt que dictée orale** : une dictée introduit fautes d'orthographe et mots mal entendus, qui faussent la vérité.
- Volume (estimé) : 25 lignes × 10 000 élèves ≈ **250 000 lignes** de vérité connue, très au-delà du minimum de 2 000 paires.
- **Des maths fausses et des nombres au hasard** : point le plus important. Si tous les calculs sont justes, le modèle apprend à deviner et **corrige les erreurs de l'élève**. Il faut des lignes comme `3 × 4 = 13` et des réponses fausses mais plausibles.
- **Couvrir les confusions connues** : 9 et 3 (le « 96 » lu « 36 »), 1 et 7, 2 et z, n, m et u, exposants, virgules décimales, parenthèses, fractions.
- **Feuille K&N** : une zone par ligne et un DataMatrix pour identifier l'élève et découper automatiquement avec la chaîne existante (à adapter).
- **Contrôle de la copie** : un élève peut sauter, ajouter ou changer un mot. Écarter ou faire vérifier les lignes suspectes, et ne pas limiter la relecture humaine aux désaccords du modèle.

---

## 4. Limites et risques

- **Écriture appliquée contre écriture de contrôle** : une page soignée ne ressemble pas à une copie faite sous pression. Il faut compléter avec les vraies réponses validées par le professeur.
- **Évolution de l'écriture** au fil de l'année, surtout chez les plus jeunes : un adaptateur peut se dégrader.
- **Qualité d'image** : l'affinage ne rend pas les détails perdus par un scan flou.
- **Données personnelles** : écritures de mineurs. Avant la collecte : base légale, information des familles, durée de conservation, suppression ; une AIPD est probablement nécessaire (à confirmer avec un DPO), et la loi locale pour les élèves hors de France (Côte d'Ivoire). Un adaptateur par élève se supprime facilement ; **retirer les données d'un élève d'un modèle commun déjà entraîné est bien plus difficile**. Tout reste local (pas de Hugging Face, pas de service externe).

---

## 5. Pilote proposé

1. **30 à 50 élèves** aux écritures variées, cadre RGPD réglé au préalable.
2. Pour chacun : **deux pages de copie de référence**, puis de **vraies réponses de contrôle tenues hors de l'entraînement**, scannées à 300 dpi.
3. Comparer sur ces réponses : modèles actuels, modèle commun affiné (testé sur des élèves **absents de son entraînement**), puis modèle commun + adaptateur par élève.
4. Mesurer d'abord les **lectures fausses acceptées automatiquement**, les nombres faux et les erreurs d'élèves « corrigées » par le modèle ; le taux moyen par caractère ensuite.

Un groupe si petit suffit à tester la boucle et à comparer les adaptateurs, pas forcément à juger tout le potentiel du modèle commun. N'ajouter les adaptateurs que si leur gain sur le modèle commun est net.

---

## 6. Questions ouvertes

- Quel moteur affiner : LightOnOCR-2 (texte), Uni-MuMER (formules), ou les deux ?
- La lecture de copies libres (rédactions entières) est-elle un objectif, ou seulement les réponses courtes des sujets K&N ? Pour les copies libres, la fusion par accord exact ne fonctionne pas (section 1) ; il faudrait une autre règle de décision, ou un usage en brouillon à relire.
- Quand faire la collecte (rentrée, une fois par an, à chaque trimestre) et sur quel matériel entraîner (Mac M3, RTX 3070 de 6 Go) ?
- Qui relit les lignes suspectes de la page de référence ?

Premier pas possible quand on y reviendra : préparer la **feuille de copie du pilote** (lignes pièges, maths fausses, texte de référence).
