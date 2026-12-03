# Forge : audit complet, et passage des lots d'exercices aux sujets d'évaluation

- **Statut** : proposition, à revoir. Rien n'est implémenté, aucun code n'a été modifié.
- **Date** : 2026-11-27
- **Périmètre** : forge (`agents/forge/`), micro-corrections, appréciations, sources d'exercices et annales. Le programme ivoirien est au centre.
- **Méthode** : lecture des consignes, des contextes, des prompts et des scripts de la forge, de la leçon `ci-3e-E1` et des 16 runs `ci-3e-E1.*-20261116-190118`. Lecture du code des micro-corrections (`microcorrection.py`, `pdfgen.py`, `pipeline.py`) et des appréciations (`appreciation.py`, `fiche.py`, `bilan_prof.py`). Recherche web sur les formats officiels ivoiriens (DPFC), les annales et les banques d'exercices.
- **Fiabilité des chiffres** : chaque chiffre est soit **mesuré** (lu dans le dépôt ou un run), soit **lu** dans une source citée, soit **estimé**, et il est marqué comme tel. Les sources que je n'ai pas pu ouvrir sont signalées.

---

## 0. L'essentiel

1. **La forge produit des cartes isolées, alors que l'élève reçoit un sujet.** Les sujets sont ensuite assemblés en remplissant des pages (`generation.py`, jusqu'à 80 essais de remplissage par passe). Un tel sujet est une suite de cartes sans lien : pas de support commun, pas de progression, aucune vue d'ensemble au moment où le modèle écrit.
2. **Le format officiel ivoirien est un sujet structuré, pas un tirage de cartes.** Le BEPC de maths compte 6 exercices : 2 tests objectifs, 2 exercices de renforcement, 1 d'approfondissement et 1 situation d'évaluation, avec des règles précises (*lu* dans le format DPFC, CPN du 27/11/2019). La forge ne sait écrire que des cartes du type « test objectif ».
3. **La grille est la même pour chaque savoir-faire.** Sur E1.10 à E1.15, les 7 emplacements sont identiques : QCM CALC, réponse courte CALC, tableau REPR, QCM ESTIM, rédaction INVERSE, réponse courte DOC, rédaction DECIDE (*mesuré*). La variété est imposée par rang, pas par ce que le contenu permet. Elle force aussi une mise en contexte (DOC, DECIDE) que le format ivoirien **interdit** dans les exercices de renforcement et d'approfondissement.
4. **Le grain du référentiel gonfle la production.** CI 3e E1 compte 17 compétences (un contenu par compétence), d'où 69 familles et 235 brouillons pour une leçon de 11 h (*mesuré*). Or un sujet ivoirien évalue des habiletés, regroupées par leçon et par compétence.
5. **Plus de 97 % des tokens servent à relire le contexte.** Le run `ci 3e E1 --suite` a coûté 21,1 M tokens au rédacteur, dont 20,6 M lus en cache, pour seulement 0,19 M produits, en 103 appels. Le contexte du run pesait 98 Ko (*mesuré*). La boucle agentique de Claude Code fait relire l'historique entier à chaque appel d'outil : c'est le mauvais mode d'exécution pour un travail par lots.
6. **Le contrat est trop large, et les défauts du moteur sont reportés sur le modèle.** Une soixantaine de champs à maîtriser, dont une partie se déduit par script. S'y ajoutent une liste de « pièges du moteur » (`\cos` refusé, case décimale imprimée avec un point, goldfish qui coupe sur « et »…) relue à chaque run, alors qu'il suffirait de les corriger une fois dans le code.
7. **Proposition : une forge à sujets.** Pour une leçon, un seul run écrit :
   - le **dossier de leçon** : faits vérifiés, erreurs et aide-mémoires (ce que fait `forge lecon`), plus la **fiche de leçon de l'élève** et un exemple résolu par savoir-faire ;
   - puis **quelques sujets complets** suivant un **gabarit officiel** (interrogation, devoir, composition, BEPC blanc, bac blanc), avec leur corrigé et leur barème.

   Le modèle écrit **un sujet entier par appel**. Le script orchestre les appels hors session, avec un préfixe stable mis en cache et des réparations qui ne renvoient que l'erreur. Les exercices des sujets alimentent la banque au passage.
8. **Le moteur actuel est réutilisé.** Un exercice de sujet est un `composite` à parties, format qui existe déjà avec son rendu, sa correction et ses micro-corrections. Rien n'est à réécrire côté impression ni côté correction.
9. **Problèmes de maths à étayage progressif.** Le modèle écrit une seule situation, complète, avec ses étapes, ses résultats intermédiaires et un coup de pouce par étape. Le script en tire trois paliers : autonome, guidé, accompagné. Le palier est choisi par élève sur les sujets individuels, puis retiré peu à peu quand l'élève réussit. La notation suit la grille officielle CM1, CM2, CM3 et CP (*lu* dans les formats du bac C et D).
10. **Micro-corrections : quatre couches au lieu d'une bande.**
    - la valeur attendue écrite sur place, à côté de chaque case fausse ;
    - une seule phrase de cause dans la bande, réservée d'après le message prévu le plus long ;
    - une ligne par partie dans un composite ;
    - le **corrigé personnalisé** au verso, avec les valeurs de la jumelle de l'élève.

    Aujourd'hui, la bande fait 2 lignes (4 pour une rédaction). Un composite partage 4 lignes au plus, et ce qui ne tient pas n'est pas imprimé (`group_text`). Une réponse écrite fausse n'affiche que la marque de ligne, sans la valeur attendue (*mesuré*).
11. **Appréciations : trop de formats et trop de prose pour ce qu'elles apportent.** Environ 3 200 lignes et quatre formats, avec des prompts de plusieurs Ko et des refus par expressions régulières. Le contenu est presque entièrement déterministe, et il répète souvent la micro-correction. Proposition : une **fiche de remédiation** assemblée sans LLM, qui donne les 1 ou 2 erreurs prioritaires, leur règle, un exemple résolu et **une jumelle à refaire**. Une phrase personnelle reste possible, en option.
12. **Annales et sources.** Les formats d'épreuve officiels sont publiés par la DPFC. Aucune archive officielle de sujets n'a été trouvée : les annales circulent sur des sites privés (fomesoutra, ablanian, epreuvesetcorriges, examens-concours, groupe-reussite). Je propose une base `annales` interne : collecte, classement par examen, série, session et matière, découpage en exercices et rattachement aux leçons. Elle sert à caler les gabarits et à extraire des mécanismes, **jamais à réimprimer des énoncés**. La voie la plus propre est une convention avec la DECO ou la DPFC.

---

## 1. Audit de la forge actuelle

### 1.1 Ce qui marche, à garder

- **La justesse vérifiée par script.** SymPy recalcule les réponses et chaque distracteur (`calc`, `answer_expr`), `<<…>>` interdit au modèle d'écrire un résultat, le contrôle géométrique (`figlint`) vérifie les figures et l'anti-copie les énoncés. Les commentaires de reprise portent presque tous sur la mise en page, pas sur les maths (constat déjà fait le 14/11).
- **Les erreurs types en liste fermée.** Chaque distracteur porte un code de la taxonomie (234 codes en maths), avec son message. C'est ce qui rend possibles le journal des erreurs, la revanche, la fiche d'appréciation et le bilan du professeur. **C'est l'actif le plus précieux de la forge.**
- **La leçon écrite en amont, faits numérotés et vérificateur indépendant.** Une erreur est corrigée une fois, au niveau où elle naît.
- **Deux lecteurs neufs.** Le goldfish lit l'image comme un élève sans contexte, le relecteur juge sur une grille fermée (juste, utile, distracteurs, niveau, programme). Une carte bloquée est réécrite une fois puis écartée. Cette discipline est bonne.
- **Le musée des défauts** (`agents/forge/musee/`), rejoué en test.
- **Les jumelles contre la copie entre voisins.**
- **La cause obligatoire sur un pouce baissé**, renvoyée au niveau à corriger.

### 1.2 Les chiffres

| Mesure | Valeur | Source |
|---|---|---|
| Code Python de la forge (`agents/forge/*.py`) | 5 264 lignes, dont `forge.py` 129 Ko | *mesuré* |
| Contextes de la forge (exercice, formats, matière, pays, figures) | environ 60 Ko pour les maths | *mesuré* |
| Fichier de contexte unique du run `ci-3e-E1` | 98 146 octets | *mesuré* |
| Run `ci 3e E1 --suite`, un seul agent Opus | 69 familles, 235 brouillons, 0 écartée | *mesuré* (mémoire du 16/11) |
| Coût du rédacteur sur ce run | 21,1 M tokens, dont 20,6 M lus en cache, 0,30 M écrits en cache, 0,19 M produits, 103 appels | *mesuré* |
| Coût des lecteurs (goldfish et relecture) | 0,75 M tokens | *mesuré* |
| Run Codex précédent sur la même leçon | 59 M tokens pour 31 familles | *mesuré* |
| Runs 3e C de novembre | 170 000 à 190 000 tokens par compétence | *mesuré* |
| Compétences du référentiel ivoirien (6e à Tle) | 3 107 | *mesuré* |
| Leçon CI 3e E1 | 17 compétences, 11 h | *mesuré* |

**Ce que disent ces chiffres.** Le modèle a produit environ 2 750 tokens par famille, mais il en a relu 300 000. Le coût ne vient ni de la rédaction ni de la vérification : il vient du fait de relire, à chaque appel d'outil, tout ce qui a déjà été lu et écrit.

### 1.3 Défaut n°1 : l'unité de production est la carte, pas le sujet

**Le constat.**
- `plan.py` fixe un plan par nature de compétence (`PLANS`), dans un ordre fixe, et le tronque selon la durée. Tous les savoir-faire d'une durée voisine reçoivent donc **la même suite d'archétypes et de formats**. Sur les 16 runs de E1, les six savoir-faire E1.10 à E1.15 ont la même grille, à un élève fictif près.
- Le modèle n'écrit jamais deux exercices qui se répondent : il ne voit qu'un emplacement à la fois, sur une compétence.
- Le sujet est assemblé après coup par `generate_assessment_job`, qui remplit les pages (`MAX_FILL_ATTEMPTS = 80`). Le contenu dépend de la place qui reste, pas d'une intention.
- Les problèmes sont un mode à part (`--problemes`, `PROBLEMS_PER_LESSON = 4`), dont l'archétype alterne entre DOC et DECIDE. Ils ne sont jamais piochés comme des exercices : ils n'arrivent que par l'option « Problèmes ».

**Les conséquences.**
- **Une mise en contexte forcée.** Chaque savoir-faire doit avoir son DOC et son DECIDE : un ticket, une décision, même pour « Calculer le cosinus d'un angle ». Le format ivoirien dit l'inverse : « les exercices de renforcement et d'approfondissement ne doivent pas être contextualisés » ; le contexte est réservé à la situation d'évaluation, qui doit être réaliste et avoir du sens.
- **Aucune cohérence de sujet** : pas de support commun, pas de progression du facile au difficile, pas de garantie qu'un sujet couvre les compétences attendues, ni qu'il ne pose pas deux fois la même question sous deux formes.
- **Les matières littéraires sont hors de portée.** Le contexte de français limite un texte à une carte de 15 lignes au plus, sans rédaction. Or l'épreuve ivoirienne de français au premier cycle repose sur **un seul texte**, qui porte toutes les questions : compréhension (4 points), vocabulaire (4 points) et maniement de la langue (12 points) (*lu* dans le format DPFC de français). La carte isolée ne sait pas l'écrire.

### 1.4 Défaut n°2 : le grain du référentiel ivoirien

Une compétence de la plateforme correspond à un contenu officiel (décision du 13/11, pour le suivi des élèves). Ce choix vaut pour **suivre** l'élève, pas pour **produire** :

- E1 compte 17 compétences, qui donnent 69 familles et, avec les jumelles, 235 brouillons. Sur tout le référentiel, on dépasserait 10 000 familles (*estimé*).
- Les minutes par compétence sont une répartition égale des heures de la leçon : « Traiter une situation faisant appel aux applications affines » vaut ainsi 5 minutes (B1.31). Ce chiffre pilote pourtant le volume.
- Le format du BEPC raisonne par habiletés « de plusieurs leçons » (tests objectifs), « d'une même leçon » (renforcement) ou « de plusieurs leçons » (approfondissement).

**À retenir** : garder le grain fin pour le suivi (chaque question est étiquetée par ses contenus), mais **produire par leçon et par sujet**.

### 1.5 Défaut n°3 : la boucle agentique fait payer la relecture

La consigne dit elle-même : « Chaque appel d'outil renvoie tout ce que tu as lu : économise les tours. » C'est vrai, et c'est structurel. Sur le run E1, un contexte de 98 Ko, puis 103 appels où chacun relit l'historique, donnent 20,6 M tokens lus. Les remèdes tentés (lots de 5 familles, un seul appel d'outil par lot, pas de sous-agent) atténuent le problème sans le supprimer.

Les lecteurs, eux, sont déjà des appels CLI indépendants : un appel de relecture lit environ 900 tokens en cache, en écrit 5 000 à 10 000 et en produit 400 à 2 000 (*mesuré* dans `relecture.json`). **Le bon modèle d'exécution existe donc déjà dans le dépôt** : il faut l'appliquer au rédacteur.

### 1.6 Défaut n°4 : un contrat trop large, des défauts du moteur reportés sur le modèle

**Des champs que le script peut déduire.** Le modèle remplit `leak_keys`, `gives`, `family_id`, `estimated_seconds`, deux `dispositions` par carte, `mix`, `answer_form` (déjà vérifié par `check` d'après les mots de l'énoncé, donc déductible), `blank_feedback` et `fallback_feedback`. Les deux derniers sont souvent la règle de la leçon : l'aide-mémoire du code les fournit déjà.

Chaque champ déductible coûte deux fois :
- des tokens produits, puis relus ;
- des échecs de `check`, et donc des tours de réparation.

**Les pièges du moteur** (section « Pièges connus du moteur » de la consigne, et mémoire du 16/11) :
- `\cos`, `\sin` et `\tan` sont refusés par la liste blanche LaTeX ;
- une case `given` décimale s'imprime avec un point ;
- « au degré près » ne déclenche pas `exact_decimal` ;
- le goldfish coupe la réponse sur « et » et « ; », et ne lit pas « ≠ » ;
- `strip_math` efface `\alpha` ;
- `<<h>>` d'une valeur décimale se déplie sans parenthèses dans un calcul ;
- `|dec2` ne s'applique pas à un irrationnel ;
- la relecture n'est relancée que si l'image change ;
- `goldfish --slots` attend les clés de jumelles.

Chacun est une correction de code de quelques lignes. Tant qu'il n'est pas corrigé, il est relu à chaque run, et le modèle s'y heurte encore de temps en temps.

**Les dispositions écrites par le modèle** (décision du 14/11 : « aucun script ne mélange »). La raison était bonne : un script ne sait pas quelles lignes se suivent. Mais le modèle peut **déclarer** ce qui est mobile (des groupes, `ordre_impose`), et le script peut **calculer** les permutations qui respectent les contraintes : traits croisés, bonne réponse déplacée, deux dispositions différentes. On garde la même garantie, avec moins de tokens et moins d'échecs de `check`. C'est une décision à revoir avec toi (section 10).

### 1.7 Défaut n°5 : cinq générations empilées en un mois

Astra et Indigo (15 modules `indigo_*.py`), Forge 1, Forge 2 (14/11), puis la forge à niveaux (16/11). S'y ajoutent `melange_ancien.py`, `gemini_gen.py` et `sesamaths*.py`, un plan de 60 Ko (`forge-refonte-plan.md`), une proposition de 15 Ko et un journal.

Chaque génération a ajouté des règles sans en retirer beaucoup. Pour un développeur seul, c'est la première menace : une règle peut se contredire à deux niveaux, et chaque nouveau contexte se paie en tokens.

**Proposition** : la prochaine étape **retire** autant qu'elle ajoute, et ferme une génération (voir les lots, section 9).

### 1.8 Autres remarques

- **Guides obligatoires sur les faciles et les moyens.** Sur une carte isolée, le guide ne sait pas à quel élève il s'adresse. Dans un sujet, l'étayage relève du **sujet et de l'élève** (la génération automatique a déjà une dégradation des guides selon le niveau). Les guides deviennent alors la couche d'étayage des problèmes (section 4), et les tests objectifs n'en ont pas besoin.
- **Le goldfish lit toutes les jumelles.** Deux dispositions ne diffèrent que par l'ordre, que `check` contrôle déjà. Une lecture par jeu de valeurs suffit, plus une seconde quand la hauteur rendue change beaucoup.
- **ESTIM « sans poser le calcul » avec calculatrice autorisée.** Sur s04 de E1.10, l'élève peut taper le calcul. L'archétype ne vaut que s'il porte sur une impossibilité (un cosinus supérieur à 1) ou si l'énoncé est fait pour que le calcul ne serve à rien.
- **L'élève fictif QUI**, avec deux réponses dont une seule est juste : la réponse se devine à 50 %. Il ne vaut que si la justification est notée (c'est le cas sur une rédaction, pas sur un QCM).
- **Le relecteur lit carte par carte.** Il ne peut pas voir qu'un sujet pose deux fois la même chose, ni que sa progression est mauvaise.
- **Les minutes par compétence pilotent le volume** (section 1.4) : à remplacer par le gabarit des sujets.

---

## 2. Ce que demande le programme ivoirien

Les formats d'épreuve sont publiés par la DPFC, page « Format d'évaluations » ([dpfc-ci.net/documents/format-devaluations](https://dpfc-ci.net/documents/format-devaluations/)). J'ai lu les quatre premiers documents ci-dessous en entier.

### 2.1 BEPC, mathématiques ([PDF](https://dpfc-ci.net/formats_evaluations/maths/Format%20de%20l%27%C3%A9preuve%20du%20BEPC%20en%20maths.pdf), CPN du 27 novembre 2019)

| Exercice | Nature | Contenu |
|---|---|---|
| 1 | Test objectif | habiletés de plusieurs leçons des compétences 1 (calcul, fonctions) et 2 (données) ; niveaux taxonomiques 1 ou 2 |
| 2 | Test objectif | habiletés de plusieurs leçons de la compétence 3 (géométrie) ; niveaux 1, 2 ou 3 |
| 3 | Renforcement | compétence 1 ou 2 : plusieurs habiletés d'une même leçon |
| 4 | Renforcement | compétence 3 |
| 5 | Approfondissement | plusieurs habiletés de plusieurs leçons |
| 6 | Situation d'évaluation | niveau « traiter une situation » |

Règles : 2 h, qu'un professeur doit faire en 1 h au plus. Barème : 5 points pour les exercices 1 et 2, 11 pour les exercices 3 à 5, 4 pour l'exercice 6. Renforcement et approfondissement **non contextualisés**. Les exercices 5 et 6 portent sur des compétences différentes. Les tests objectifs portent sur des leçons que les exercices 3 à 6 ne prennent pas. Le sujet est équilibré entre les trois compétences, dans cet ordre.

### 2.2 Baccalauréat, séries C et D ([C](https://dpfc-ci.net/formats_evaluations/maths/Format%20du%20Bac%20s%C3%A9rie%20C.pdf), [D](https://dpfc-ci.net/formats_evaluations/maths/Format%20du%20Bac%20s%C3%A9rie%20D.pdf))

- 6 exercices : 2 tests objectifs (vrai-faux, QCM à quatre réponses), 1 renforcement, 2 approfondissements, 1 situation complexe.
- 4 h. Coefficient 5 en C, 4 en D. Barème : 4 points, puis 11, puis 5.
- La situation complexe se corrige avec une **grille par critères** :
  - **CM1, pertinence** : les outils mathématiques en rapport avec le contexte sont utilisés ;
  - **CM2, utilisation correcte des outils** ;
  - **CM3, cohérence de la réponse** ;
  - **CP, critère de perfectionnement** : concision, originalité, présentation (« 1 indice sur 3 → 0,25 »).
- Le format demande de « faire apparaître sur la copie de chaque apprenant le détail des notes par critère ».
- Exemple de situation (bac C) : un procédé de codage $5n + 2$ modulo 26, avec deux « préoccupations » du personnage.

### 2.3 BEPC, physique-chimie ([DOCX](https://dpfc-ci.net/wp-content/uploads/dpfc_fichiers/Formats-Evaluations/Secondaire/Format%20Physique-Chimie.docx), exemple de la session 2014)

- 2 h, 20 points (12 en physique, 8 en chimie), trois exercices.
- **Exercice 1** (8 points) : des items objectifs. Le format cite le QCM, le vrai-faux, l'appariement, le réarrangement, le test de closure, la phrase à compléter et la question à réponse directe.
- **Exercice 2** (7 points) : une situation de physique.
- **Exercice 3** (5 points) : une situation de chimie.

### 2.4 Français, premier cycle : l'épreuve d'orthographe ([DOCX](https://dpfc-ci.net/wp-content/uploads/dpfc_fichiers/Formats-Evaluations/Secondaire/Format%20Fran%C3%A7ais.docx), texte de 2014)

- **Un texte** de 90 à 100 mots en 4e et 3e, choisi pour « sa qualité littéraire ».
- Une dictée, ou en alternance un **texte lacunaire ou à trous**, suivi de questions classiques ou de QCM.
- **Toutes les questions portent sur ce texte** : compréhension (4 points), vocabulaire (4), maniement de la langue (12).
- L'exemple officiel est tiré de Seydou Badian, *Sous l'orage* (Présence Africaine), une œuvre protégée : l'examen peut citer un auteur vivant ou récent, nous non (section 7.4).

### 2.5 Ce que cela implique pour Kiro & Nina

- **Un sujet a une architecture.** Elle se décrit dans un gabarit que le script lit : rôle des exercices, compétences couvertes, contextualisation permise ou non, barème, durée.
- **Le contexte se concentre sur la situation d'évaluation.** Le reste est volontairement décontextualisé : c'est plus simple à écrire, plus juste et plus rapide à lire.
- **Les tests objectifs sont exactement ce que la forge sait déjà faire** : QCM, vrai-faux en grille, relier, phrase à trous manuscrite. Rien à changer ici.
- **Le texte lacunaire du français existe déjà** chez nous : c'est la phrase à trous manuscrite (`style: "phrase"`).
- **Une différence voulue** : les examens ivoiriens se rédigent sur feuille de copie, nos sujets impriment les zones de réponse. Les gabarits gardent la structure et le barème officiels, avec nos formats de réponse.
- **Pas encore lus** : le PDF « Formats des évaluations en maths au Collège », qui fixe sans doute les devoirs de classe, ainsi que ceux du second cycle et des autres matières. **Ils sont à lire avant d'écrire les gabarits de devoir et d'interrogation.**

---

## 3. Proposition : la forge à sujets

### 3.1 Le principe

```
forge dossier ci 3e E1      ─►  dossier de leçon (faits, erreurs, aides, fiche élève, exemples résolus)
                                 └─ vérificateur de faits (inchangé)
forge sujets  ci 3e E1      ─►  N sujets d'après les gabarits demandés
                                 chacun : exercices + corrigé + barème + jeux de valeurs
                                 └─ check, rendu, goldfish (1 jumelle), relecteur de SUJET
                                 └─ brouillons : le sujet, et ses exercices en banque
```

Un **script** pilote les appels. Le modèle ne mène plus de session : il reçoit un préfixe stable (contexte de matière, de pays et de leçon) puis la commande d'**un** sujet, et rend **un** JSON. En cas d'échec, le script renvoie seulement le sujet et la liste des erreurs, jamais l'historique.

### 3.2 Le gabarit : le script décide de l'architecture

Le gabarit remplace la grille par compétence. Il est **déclaratif**, écrit une fois par type d'évaluation, par matière et par cycle, d'après les formats DPFC. Exemple pour un BEPC blanc, d'après le format officiel lu en 2.1 :

```yaml
# agents/forge/gabarits/ci/math/bepc.yaml
id: ci-math-bepc
duree_min: 120
points: 20
exercices:
  - {role: test_objectif, competences: [C1, C2], taxonomie: [1, 2], points: 2.5,
     formats: [qcm_single, checkbox_grid, matching], items: [4, 6], contexte: interdit,
     lecons: hors_exercices_3_a_6}
  - {role: test_objectif, competences: [C3], taxonomie: [1, 3], points: 2.5,
     formats: [qcm_single, checkbox_grid, matching], items: [4, 6], contexte: interdit,
     lecons: hors_exercices_3_a_6}
  - {role: renforcement, competences: [C1, C2], lecons: 1, parties: [3, 4], points: 4, contexte: interdit}
  - {role: renforcement, competences: [C3], lecons: 1, parties: [3, 4], points: 3.5, contexte: interdit}
  - {role: approfondissement, lecons: [2, 3], parties: [3, 5], points: 3.5, contexte: interdit,
     competence_differente_de: situation}
  - {role: situation, parties: [2, 3], points: 4, contexte: obligatoire, grille: [CM1, CM2, CM3, CP],
     paliers: true}
```

Un **devoir de classe** porte sur une ou deux leçons récentes : un test objectif, un ou deux renforcements, une situation, en 55 minutes. Une **interrogation** de 15 à 20 minutes : un test objectif, ou un renforcement court. Ce sont des **propositions**, à caler sur le PDF « Formats des évaluations en maths au Collège » (non lu).

C'est le script qui choisit quelles habiletés vont dans quel exercice. Il s'appuie sur la progression (rien de « pas encore vu »), le gabarit et ce que la banque contient déjà. Le modèle reçoit un plan précis :

> Exercice 3, renforcement, leçon E1, habiletés E1.10, E1.12 et E1.14, 4 points, trois ou quatre parties, sans contexte.

### 3.3 Le dossier de leçon : la fiche se fait en même temps

**Ta remarque est juste** : la fiche de leçon et les sujets partent des mêmes faits. Il faut les produire dans le **même run**, dans un ordre qui garde la sécurité d'aujourd'hui (les faits sont vérifiés avant tout exercice).

1. **Faits, erreurs et aide-mémoires** : comme `forge lecon` aujourd'hui (faits `F…`, 2 à 5 codes d'erreur par compétence, aide-mémoire de chaque code), en plus court encore.
2. **Vérificateur de faits** : inchangé. C'est la barrière.
3. **La fiche de l'élève**, écrite par le même appel ou par le suivant, à partir **des seuls faits vérifiés** :
   - une page : définitions, propriétés, méthodes ;
   - un exemple résolu par savoir-faire ;
   - les erreurs à éviter, qui sont les aides de la leçon.

   Elle s'imprime avec la typographie de l'application et peut se distribuer avant le devoir. Comme elle et les sujets citent les mêmes faits, **ce qui est évalué est exactement ce qui est sur la fiche**.
4. **Un exemple résolu par erreur type**, à partir des valeurs d'une jumelle. La fiche d'appréciation et le corrigé personnalisé s'en servent (sections 5 et 6).
5. **Les sujets**, qui lisent le dossier en préfixe mis en cache.

Ce que cela change pour l'utilisateur : une seule commande par leçon, dont le résultat est un paquet complet (fiche, sujets, corrigés). Le chemin pour une leçon déjà écrite reste ouvert : `forge sujets` relit le dossier existant.

### 3.4 L'écriture d'un sujet : un appel, un sujet entier

Le modèle voit tout le sujet à la fois, et c'est ce qui donne la cohérence : pas de doublon, une progression, un support commun quand le gabarit le prévoit. Le JSON reprend le contrat actuel, sans rien inventer de nouveau pour les questions :

```json
{"sujet": {
  "gabarit": "ci-math-devoir-55",
  "lecons": ["E1"],
  "params": {"a": {"type": "dec1", "min": 1.0, "max": 2.0},
             "h": {"type": "int", "min": 4, "max": 6},
             "contraintes": ["h > 2*a"]},
  "exercices": [
    {"id": "ex1", "role": "test_objectif", "habiletes": ["E1.2", "E1.5", "E1.7"],
     "items": [ { "...": "une carte qcm_single au contrat actuel" } ]},
    {"id": "ex2", "role": "renforcement", "habiletes": ["E1.10", "E1.12"],
     "composite": {"statement": "...", "parts": [ { "...": "parties au contrat actuel" } ]},
     "corrige": [ {"partie": "a", "etapes": ["$BC^2=<<h>>^2-<<a>>^2$", "..."]} ]},
    {"id": "ex3", "role": "situation", "...": "voir section 4"}
  ],
  "verification": {"temps_estime_min": 50, "faits_cites": ["F1", "F4", "F6"]}}}
```

- **Les questions restent des cartes et des composites au contrat actuel** : `check`, SymPy, le rendu, la correction et les micro-corrections servent tels quels. C'est ce qui rend la proposition réaliste.
- **Un champ `corrige` par question**, avec ses étapes écrites avec `<<…>>`. Le corrigé est donc juste pour chaque jumelle. C'est le « corrigé par jeu de valeurs pour le professeur » resté non construit dans le journal de Forge 2, et il nourrit aussi le corrigé personnalisé de l'élève (section 5).
- **Les paramètres et leurs contraintes** remplacent les 2 ou 3 jeux écrits à la main. Le script tire autant de jeux que nécessaire, en respectant :
  - les contraintes déclarées ;
  - des nombres « ronds » au sens du niveau ;
  - des réponses différentes d'un jeu à l'autre ;
  - la même nature des résultats (entier, décimal ou fraction).

  Le modèle peut aussi donner une **liste de jeux** quand les contraintes sont difficiles à écrire (triplets pythagoriciens, phrases en français) : c'est le mode actuel, gardé comme repli.
- **Les dispositions** sont calculées par le script, d'après ce que le modèle déclare mobile (section 1.6).

### 3.5 Les contrôles, au niveau du sujet

On garde la chaîne actuelle et on lui ajoute ce qu'un sujet permet de vérifier :

- **par script** :
  - la couverture du gabarit : rôles, compétences, barème, contextualisation permise ou interdite ;
  - le temps total (`estimated_seconds` additionnés et comparés à la durée) ;
  - pas deux fois le même savoir-faire dans le même rôle ;
  - les tests objectifs hors des leçons des exercices de renforcement et de situation ;
- **goldfish** : une jumelle par sujet, toutes les pages. Il répond à toutes les questions, ce qui fait de lui un solveur indépendant ;
- **relecteur de sujet**, un appel par sujet. Il garde la grille d'aujourd'hui, appliquée à chaque exercice, et ajoute quatre critères de sujet :
  - progression du facile au difficile ;
  - indépendance des questions (une erreur ne doit pas se propager : « On admet que… ») ;
  - équilibre entre les compétences ;
  - longueur et temps réalistes.

  La règle « bloqué, réécrit une fois, puis écarté » s'applique à l'**exercice**, pas au sujet : le script redemande cet exercice seul, dans le contexte du sujet.

### 3.6 La banque devient un sous-produit

Chaque exercice d'un sujet est écrit en banque avec `sujet_id`, son rôle et ses habiletés. Le professeur peut alors :
- imprimer le sujet tel quel, avec ses jumelles par élève, comme aujourd'hui ;
- recomposer un sujet à partir des exercices de plusieurs sujets ;
- laisser la création automatique piocher dans la banque comme avant : le remplissage de pages continue de fonctionner sur ces exercices.

Le volume se décide par **nombre de sujets par leçon**, et plus par une formule par compétence. Par exemple : 2 interrogations, 3 devoirs, 1 sujet d'entraînement, et une part de composition. Les compléments se font sujet par sujet quand la banque s'épuise.

### 3.7 Les matières littéraires : un texte, tout le sujet

En français, le sujet porte sur **un support unique** :
- un texte du domaine public, recopié exactement, ou un texte écrit pour l'exercice et signalé comme tel ;
- 90 à 100 mots en 4e et 3e (format DPFC), lignes numérotées.

Toutes les questions s'y rattachent :
- **compréhension** : QCM, vrai-faux, « à quelle ligne » ;
- **vocabulaire** : relier, synonyme à choisir ;
- **maniement de la langue** : transformation d'une phrase du texte, nature et fonction en tableau à cocher, conjugaison d'un verbe du texte à choisir ;
- **texte lacunaire** : phrase à trous manuscrite, qui existe déjà.

Le texte est le même pour toutes les jumelles. Seuls changent l'ordre des propositions et, quand elles ne suivent pas le texte, l'ordre des questions (règle déjà écrite dans `francais.md`).

Il faut un **format « support »** au niveau du sujet : un bloc de texte imprimé une fois, en tête ou sur la page de gauche, que les questions référencent par numéro de ligne. C'est le seul ajout de rendu vraiment nouveau de la proposition. Le même support sert en histoire-géographie (document, carte), en SVT (expérience, graphique) et en physique-chimie (protocole, montage).

### 3.8 Ce que l'on retire

- La grille par compétence (`PLANS`, `family_grid`), les minutes par compétence comme moteur du volume, et `--complement`, `--difficile` et `--suite` sous leur forme actuelle.
- La section « Pièges connus du moteur » de la consigne, une fois chaque piège corrigé dans le code (lot 0).
- Les champs que le script déduit : `leak_keys`, `gives`, `family_id`, `dispositions`, `mix` (avec une valeur par défaut), `answer_form` (déduit de l'énoncé et seulement vérifié), et `blank_feedback` (tiré du guide ou de l'aide-mémoire).
- Les guides obligatoires par carte (section 4).
- Le mode `--problemes` à part : la situation est un rôle du gabarit.
- Après validation : les modules Indigo et Astra qui ne servent plus qu'à l'anti-copie, `melange_ancien.py` une fois les anciennes cartes traitées, et le plan de 60 Ko, résumé en un document court.

---

## 4. Problèmes de maths à étayage progressif

### 4.1 La forme : la situation d'évaluation ivoirienne

Une situation d'évaluation, c'est :
- un **contexte** réel, qui a du sens ;
- un personnage qui a une ou deux **préoccupations** ;
- une consigne qui demande d'y répondre ;
- une correction par critères (CM1, CM2, CM3, CP).

C'est la forme officielle du BEPC (exercice 6) et du bac (exercice 6), et le profil `ci.md` la demande déjà (« un contexte, puis trois ou quatre consignes »). Ce qui manque aujourd'hui, c'est l'**accompagnement**.

### 4.2 Trois paliers d'un même problème

| Palier | Ce que l'élève reçoit | Pour qui |
|---|---|---|
| **0, autonome** | La situation et la consigne finale : « Aide Mariam à répondre à ses deux préoccupations. » C'est la forme de l'examen | l'élève qui réussit les situations |
| **1, guidé** | La même situation, découpée en questions intermédiaires (calcule…, déduis…, conclus…). Un résultat intermédiaire est donné quand il le faut (« On admet que… ») | l'élève qui maîtrise les savoir-faire mais ne sait pas les enchaîner |
| **2, accompagné** | Le palier 1, plus un **coup de pouce** par question : la propriété à utiliser, un tableau à moitié rempli, la formule rappelée | l'élève qui bloque |

**Exemple** (3e, leçon E1, triangle rectangle ; valeurs vérifiées : $1{,}4^2 + 4{,}8^2 = 25$, $\cos\theta = 0{,}28$, $\cos 75° \approx 0{,}26$, $\cos 70° \approx 0{,}34$) :

> Mariam est électricienne à Yamoussoukro. Elle doit réparer un boîtier fixé à 4,5 m de hauteur sur une façade. Elle pose le pied de son échelle de 5 m à 1,4 m du mur, sur un sol horizontal. Pour être en sécurité, une échelle doit faire avec le sol un angle compris entre 70° et 80°. Mariam se demande si le haut de l'échelle atteindra le boîtier, et si l'échelle est posée en sécurité.
> Extrait de table : $\cos 70° \approx 0{,}34$ ; $\cos 75° \approx 0{,}26$ ; $\cos 80° \approx 0{,}17$.

- **Palier 0** : « Réponds aux deux préoccupations de Mariam. »
- **Palier 1** :
  1. calcule la hauteur atteinte par le haut de l'échelle ;
  2. calcule le cosinus de l'angle entre l'échelle et le sol ;
  3. à l'aide de la table, encadre la mesure de cet angle ;
  4. conclus.
- **Palier 2** : le palier 1, plus un coup de pouce par question :
  1. « Le mur et le sol forment un angle droit : l'échelle est l'hypoténuse. » ;
  2. « Le cosinus, c'est le côté adjacent divisé par l'hypoténuse. » ;
  3. « Compare ton cosinus aux valeurs de la table. » ;
  4. aucun coup de pouce.

  Si la leçon contient le fait « le cosinus diminue quand l'angle augmente », le coup de pouce de la question 3 le rappelle.

Résultats attendus : une hauteur de 4,8 m, donc le boîtier est atteint ; un cosinus de 0,28, compris entre $\cos 75°$ et $\cos 70°$, donc un angle compris entre 70° et 75° : l'échelle est en sécurité.

### 4.3 Le modèle écrit une version, le script en tire trois

Le modèle écrit **une seule** situation, complète :
- le contexte et les préoccupations ;
- les étapes, chacune avec son résultat attendu (`<<…>>`), son format de réponse, son coup de pouce, et la valeur admise qui casse la propagation d'erreur ;
- la grille par critères, rattachée aux étapes.

Le script assemble les paliers :
- **palier 0** : contexte et préoccupations, avec une zone de rédaction ;
- **palier 1** : les étapes comme parties d'un composite ;
- **palier 2** : les étapes et leurs coups de pouce, qui deviennent des guides.

Le contrôle porte sur la version complète. Le goldfish lit le palier 0 (le plus exigeant à comprendre) et le palier 2 (pour vérifier qu'aucun coup de pouce ne donne la réponse, critère qu'il juge déjà : `guide_donne_reponse`).

### 4.4 Quel palier pour quel élève

Les sujets sont déjà individuels. Le palier se choisit comme les guides le sont aujourd'hui :
- d'après l'historique de l'élève sur les situations et sur les savoir-faire de la situation ;
- un palier plus autonome dès qu'une situation est réussie au palier courant ;
- l'examen blanc toujours au palier 0.

C'est l'**étayage qui s'efface** : on aide, puis on retire l'aide. Le palier est imprimé discrètement sur la copie, et le professeur voit les paliers dans le bilan.

**Variante papier : le coup de pouce à la demande.** Les coups de pouce sont imprimés à part (en bas de page tête-bêche, ou au verso), avec une case « J'ai utilisé le coup de pouce n° 2 ». La CV lit déjà les cases. L'élève choisit son aide, et le professeur mesure l'autonomie sans pénaliser la réussite.

### 4.5 La notation par critères

La grille officielle se relie aux étapes :
- **CM1, pertinence** : les bons outils sont choisis (Pythagore, puis cosinus) ;
- **CM2, utilisation correcte** : les calculs des étapes sont justes ;
- **CM3, cohérence** : les conclusions répondent aux préoccupations ;
- **CP, perfectionnement** : présentation, unités, concision.

Barème proposé sur 4 points, comme au BEPC : CM1 1 point, CM2 1,5 point, CM3 1 point, CP 0,5 point. Ce barème est une proposition, à caler sur la grille officielle de collège.

Au palier 0, le correcteur LLM (déjà là pour `multiline_text`) reçoit un `llm_brief` construit à partir des étapes. Aux paliers 1 et 2, chaque partie se corrige avec ses propres règles. La copie corrigée affiche le détail par critère, comme le demande le format officiel.

---

## 5. Micro-corrections dans les cartes

### 5.1 Pourquoi elles sont coupées et incomplètes (*mesuré* dans le code)

- La géométrie du sujet est figée **avant** la correction. La place réservée sous une carte vient du contrat : 2 lignes pour une réponse cochée ou courte, 4 pour une rédaction (`forge_contract.FEEDBACK_LINES`). Une carte ne réserve jamais plus de 4 lignes (`pdfgen.FEEDBACK_MAX_LINES`).
- Un message qui ne tient pas n'est pas coupé au milieu : il est **remplacé** ou **abandonné**.
  - `_combine` n'ajoute l'explication au message de comptage que si les deux tiennent.
  - Un message rédigé par le correcteur LLM n'est pris que s'il tient (`_fits`).
- Dans un composite, les parties **partagent** une bande de 4 lignes au plus. `group_text` empile leurs messages tant qu'ils tiennent, puis s'arrête : « Ceux qui restent ne sont pas imprimés, mais vont au journal. » D'où des corrections qui ne couvrent pas tout l'exercice.
- Sur la carte elle-même :
  - un QCM entoure et remplit la bonne réponse, et barre la mauvaise ;
  - un relier trace le lien attendu en pointillés ;
  - un tableau, une réponse courte ou une rédaction n'ont **que la marque de ligne**, sans la valeur attendue (`pipeline.py`, marques de l'overlay).

### 5.2 La proposition : quatre couches

| Couche | Où | Contenu | Pour quels formats |
|---|---|---|---|
| **1. Sur place** | dans la carte, à côté du champ faux, en rouge et en petit | la valeur attendue (« → 4,8 m »), ou la bonne forme (« → $3/4$ irréductible ») | réponse courte, cases à trous, tableau. Pour une rédaction : une pastille d'étape dans la marge, ① juste, ② fausse |
| **2. La bande** | sous la carte, comme aujourd'hui | **une phrase** : la cause (« Tu as pris le côté opposé : c'est le sinus. »), et rien de plus | tous |
| **3. Une ligne par partie** | sous chaque partie d'un composite, et non plus en bande commune | la cause, partie par partie | composites, problèmes |
| **4. Le corrigé personnalisé** | au verso ou sur la fiche de remédiation | les étapes complètes, **avec les valeurs de la jumelle de l'élève**, pour les seules questions fausses | toutes les questions fausses, surtout les rédactions et les problèmes |

**Le placement sur place tient compte de l'encre.** L'overlay s'imprime sur la copie déjà écrite. Or la CV sait où est l'encre de l'élève (repères des cases, couverture de l'encre). La valeur attendue se place dans la zone libre la plus grande à côté du champ : à droite d'une case centrée, dans le coin d'une cellule de tableau (6 à 7 pt). Sans place sûre, elle passe à la couche 4. **À tester sur de vraies copies avant de généraliser**, comme toute marque imprimée.

**La bande réservée selon le message le plus long.** Au moment du placement, la réserve se calcule d'après le plus long des messages prévus de la carte, au lieu d'un nombre fixe de lignes. `check` vérifie à la forge que chaque message tient dans la bande. Le texte imprimé est alors toujours entier, et l'on n'a plus besoin de prévoir large partout.

### 5.3 Ce que la forge doit produire

- Un **`corrige`** par question : les étapes avec `<<…>>`, juste pour chaque jumelle. Il est déjà demandé par la forme « solution avant l'énoncé » de `exercice.md`, mais il n'est pas stocké.
- Une **cause courte** par mauvaise réponse prévue, une ligne au plus : c'est le `feedback` d'aujourd'hui, plus court.
- Le **geste** et la **règle**, qui viennent de l'aide-mémoire du code d'erreur : la forge n'a plus à les écrire carte par carte.

Coût : le corrigé ajoute environ 10 à 20 % de sortie par question (*estimé*). En contrepartie, `fallback_feedback` et une partie des messages ne sont plus à écrire.

---

## 6. Critique du système d'appréciation

### 6.1 Ce qui est bien

- **Le dossier par erreur type** (`_error_groups`). Il distingue la **cause certaine**, quand la réponse est exactement une mauvaise réponse prévue, de l'**analyse du correcteur**. Il refuse « peut-être » et ne parle de points perdus qu'aux bons élèves : ce sont de bonnes règles.
- **Les aide-mémoires** (règle, astuce, vérifier) rangés avec la taxonomie.
- **La revanche et l'objectif par devoir** (`revenge.py`), **sans LLM** : une erreur active fait revenir la famille avec un autre jeu de valeurs. C'est la meilleure remédiation de l'application.
- **Le bilan du professeur en état des lieux**, sans conseil plaqué.

### 6.2 Les problèmes

1. **Trop de formats** : lettre manuscrite, fiche imprimée (par défaut), compte rendu pour le professeur, bilan du professeur, synthèse. Cela fait environ 3 200 lignes (`appreciation.py` 1 123, `bilan_prof.py` 803, `fiche.py` 643, `compte_rendu.py` 271, `answer_hints.py` 189, `aides.py` 133), sans compter les tâches de fond.
2. **Des prompts de plusieurs Ko, des dizaines de règles et des refus par expressions régulières.** Chaque refus provoque un nouvel essai, puis un secours vers Sonnet. Les causes de refus observées le 22/11 tenaient à la forme (champ manquant, trop de paragraphes), pas au fond. Le système corrige le modèle au lieu de s'en passer.
3. **Le contenu est déjà presque entièrement connu sans LLM** :
   - les erreurs du lot et leur statut par copie (faite, en partie, évitée) ;
   - les numéros d'exercice, la règle et le geste.

   Sur la fiche, le LLM n'écrit plus qu'une phrase par erreur (« À l'exercice 6, tu… »), qui **redit la micro-correction déjà imprimée sur la carte**.
4. **La forme manuscrite appauvrit le fond.** Une appréciation de maths sans chiffres ni symboles, avec « quatre virgule huit » écrit en lettres, est moins claire que la carte corrigée.
5. **Elle ne fait rien faire à l'élève.** Lire un conseil change peu ; refaire l'exercice change beaucoup. La revanche existe, mais au devoir suivant, et à part de l'appréciation.
6. **Un coût et une attente** : un appel par copie, ou par paquet, une file sur le NAS, l'API d'écriture manuscrite du Mac et ses délais de repli.

### 6.3 La proposition : une fiche de remédiation sans LLM

Une demi-page, assemblée par script :

1. **La note et une ligne de bilan**, choisie parmi quelques phrases fixes selon le profil : « Huit exercices sur douze réussis. »
2. **Les 1 ou 2 erreurs prioritaires**, au plus. Priorité :
   - l'erreur faite au moins deux fois ;
   - puis l'erreur qui porte sur une compétence du prochain devoir ;
   - puis une erreur non vaincue au journal.

   Pour chacune : son titre en mots simples, la règle de l'aide-mémoire, et **l'exemple résolu** écrit et vérifié avec la leçon (section 3.3).
3. **Une jumelle à refaire**, imprimée avec sa zone de réponse : un autre jeu de valeurs de l'exercice raté, choisi par la revanche. L'élève la fait chez lui. Deux usages possibles :
   - la jumelle est rescannée avec le devoir suivant, et elle compte dans le journal (« Erreur vaincue ») ;
   - la réponse est imprimée tête-bêche pour qu'il se corrige seul.
4. Les **consignes mal lues**, par des phrases fixes qui existent déjà (« Tu as tracé deux liens de trop. »).

**Le LLM devient facultatif** : au plus une phrase personnelle d'encouragement, en option. Ce qui reste : `revenge`, `error_journal`, `aides`, `microcorrection.diagnoses` et la mise en page de `fiche.py`. Ce qui part : les prompts par copie, les contrôles de forme et le secours Sonnet. La lettre manuscrite peut rester comme option, réservée à un mot court.

**À mesurer avant de trancher** : le journal sait déjà si une erreur revient. On peut comparer sur deux classes la fiche actuelle et la fiche de remédiation, avec un seul critère : l'erreur revient-elle au devoir suivant ?

---

## 7. Sources

### 7.1 Annales ivoiriennes (BEPC, baccalauréat)

| Source | Contenu | Classement | Corrigés | Statut | Vérifié |
|---|---|---|---|---|---|
| **DECO**, Direction des examens et concours ([men-deco.org](http://www.men-deco.org), cité par [servicepublic.gouv.ci](https://www.servicepublic.gouv.ci/accueil/detaildemarcheparticulier/1./394/142)) | organisateur officiel du BEPC et du bac | ? | ? | officiel | aucune archive publique de sujets trouvée |
| **DPFC**, [formats d'évaluation](https://dpfc-ci.net/documents/format-devaluations/) | formats d'épreuve et **épreuves exemples corrigées** : BEPC de maths, bac A1, A2, C et D, formats de collège et du second cycle, formats par matière au premier cycle (allemand, anglais, arts plastiques, EDHC, éducation musicale, français, histoire-géographie, physique-chimie, SVT, espagnol) | par matière et examen | oui, pour les exemples (bac C : grille de la situation) | officiel | **oui, lu** (BEPC et bac C et D en maths, PC et français au premier cycle) |
| **DPFC**, [programmes éducatifs et guides d'exécution](https://dpfc-ci.net/) | 14 disciplines du secondaire, de la 6e à la terminale, et progressions 2026-2027 | par discipline et niveau | sans objet | officiel | oui, page d'accueil et page du secondaire lues |
| **fomesoutra.com** | banque de sujets du bac par série et par année (par exemple [série D 2025](https://www.fomesoutra.com/bac/banque-de-sujets-du-bac-cote-divoire-series-acd/serie-d/2025-4) : maths, PC, SVT, philosophie, avec barèmes) ; compilation des sujets de SVT du bac D de 2012 à 2020, corrigés depuis 2005 ([page](https://www.fomesoutra.com/sujets/secondaire-1/terminale-1/sujets-de-terminale-d/sujets-de-svt-niveau-terminale-d/anciens-sujets-de-svt-du-bac-d)) | examen, série, année, matière | souvent (barèmes) | privé | **non lu** : le site renvoie une erreur 429 aux robots. Contenu connu par les extraits de recherche. BEPC à vérifier |
| **ablanian.com** ([sujets bac gratuits](https://ablanian.com/sujetsbacgratuits/)) | environ 40 fiches : bac 2019, 2025 et 2026, toutes séries. Maths (A1, A2, B, C, D, G1, H), PC, SVT, histoire-géographie, philosophie, français, langues, arts plastiques | filtre par matière, série dans le titre | 2025 : sujet, barème et corrigé ; 2026 : sujet et corrigé ; 2019 : sujets officiels seuls | privé, « Tous droits réservés », aucune mention de la DECO | **oui, lu** |
| **epreuvesetcorriges.com** ([bac Côte d'Ivoire](https://epreuvesetcorriges.com/categories/cote-d-ivoire/examens/bac)) | par année et matière ; bac C et D 2026 en maths et SVT, bacs blancs des DRENA | année, matière | oui (annoncés) | privé | non : vérification anti-robot. Connu par les extraits |
| **examens-concours.net** ([filtre CIV](https://www.examens-concours.net/sujets_corriges_examen.php?pays1=CIV)) | environ 500 sujets ivoiriens : bac D, BEPC par zone | pays, examen, série, année, discipline | partiels | privé | non : échec DNS. Connu par les extraits |
| **groupe-reussite.fr** ([bac maths CI](https://groupe-reussite.fr/ressources/annales-bac-maths-cote-d-ivoire/)) | maths, séries C et D, 2019 à 2023 | année, série | oui | privé (soutien scolaire) | extraits |
| **Mon école à la maison** (ecole-ci.online, MENA et UNICEF) | environ 4 000 fiches de leçons et 5 000 exercices du préscolaire au lycée, d'après le communiqué de lancement de 2023 ([UNICEF](https://www.unicef.org/cotedivoire/recits/%C2%AB-mon-ecole-%C3%A0-la-maison-%C2%BB-pour-une-%C3%A9ducation-digitale-de-qualit%C3%A9-en-c%C3%B4te-divoire), [Abidjan.net](https://news.abidjan.net/articles/716969/la-cote-divoire-renove-son-offre-educationnelle-avec-la-plateforme-numerique-mon-ecole-a-la-maison)) | par classe | ? | officiel | extraits ; conditions d'usage à lire |
| **AUF, IFADEM** ([apprendre.auf.org](https://apprendre.auf.org/wp-content/uploads/2021/08/27-Canevas-des-épreuves-danglais-BEPC.pdf)) | canevas des épreuves d'anglais du BEPC, livrets IFADEM pour la Côte d'Ivoire | par document | sans objet | institutionnel | extraits |
| À **écarter** | fasoeducation.bf (Burkina Faso), copies anonymes sur Scribd, sujetexa.com (surtout le Cameroun ; quelques BEPC blancs d'établissements ivoiriens) | | | | |

**Constat** : il n'existe pas, à ma connaissance, d'archive officielle et propre des sujets. Les sites privés en tiennent, avec un classement correct, mais sans garantie d'origine ni de droits.

**La voie la plus sûre** est une **demande écrite à la DECO, ou à la DPFC**, pour obtenir les sujets et barèmes des sessions passées au titre d'un usage pédagogique, avec si possible une convention. Elle vaut aussi pour les formats de collège et les situations d'évaluation des modules de formation.

### 7.2 Récupérer et répertorier les annales dans notre base

**Le modèle de données** (proposition) :

```
annale_document : id, pays, examen (BEPC|BAC|blanc), session, serie, matiere, epreuve,
                  zone, source_url, source_nom, fichier, sha256, type (sujet|corrige|bareme),
                  officiel (oui|non|inconnu), droits (inconnu|libre|reserve), ajoute_le
annale_exercice : id, document_id, rang, role (test_objectif|renforcement|approfondissement|
                  situation), points, texte_extrait, lecons[], habiletes[], codes_erreur[],
                  corrige_id
```

**La chaîne** :
1. **Collecte**, à la main et aidée : téléchargement poli, une page à la fois, en respectant les refus des sites (429, anti-robot). Pas d'aspiration en masse. Les sites refusent les robots, et ce n'est pas notre droit de passer outre.
2. **Dédoublonnage** par `sha256`, puis par texte normalisé : un même sujet circule sur plusieurs sites.
3. **Extraction** : `pdftotext` pour les PDF textuels ; pour les scans, l'OCR multicouche qui existe déjà dans l'application.
4. **Découpage en exercices et étiquetage**, par un petit modèle et contrôlé par script : rôle DPFC, points, leçons et habiletés du référentiel (`competencies_ci.json`), erreurs visées quand le corrigé les montre.
5. **Statistiques** :
   - quelles leçons tombent, et à quelle fréquence, par examen et par série ;
   - quels formats de test objectif reviennent ;
   - quels contextes et quels ordres de grandeur sont utilisés.

**Les usages** :
- caler les **gabarits** et le poids des leçons dans les sujets d'entraînement à l'examen ;
- écrire la ligne « Examen : » des leçons d'après des données, et non de mémoire ;
- extraire des **mécanismes** (idées en deux phrases, sans valeurs ni contexte, comme `forge lecon` le fait déjà pour les manuels) ;
- proposer au professeur un « sujet type BEPC » **écrit par la forge** d'après le gabarit, et jamais un sujet recopié.

**Ce qu'on ne fait pas** : réimprimer un énoncé d'annale. Le statut des sujets d'examen n'est pas établi (section 7.4).

### 7.3 Banques d'exercices fiables, par matière

« Vérifié » veut dire que la page a été lue ou trouvée aujourd'hui ; « connu » veut dire une référence établie, non rouverte pour ce rapport. Toutes servent de **source d'idées et de calibrage**, pas de texte.

| Matière | Source | Pourquoi elle est bonne | Droits | État |
|---|---|---|---|---|
| Maths | **APMEP, annales** ([brevet](https://www.apmep.fr/Annales-du-brevet), [terminale](https://www.apmep.fr/Annales-Terminale-Generale)) | 2 591 sujets du brevet depuis 1951, presque tous corrigés depuis 2008, en PDF ou LaTeX. Bac de spécialité 2021-2026, terminale S 1995-2020, **terminale C avant 1995** : nombres complexes, similitudes, arithmétique, coniques, très proche du programme ivoirien de terminale C | droits réservés, copie encadrée par le CFC | vérifié |
| Maths | **MathALÉA**, CoopMaths ([dépôt](https://forge.apps.education.fr/coopmaths/mathalea)) | générateur d'exercices à données aléatoires. Les exercices du brevet APMEP y sont découpés et indexés. Bon modèle de paramètres et contraintes (section 3.4) | code sous AGPLv3, licence des exercices à vérifier | vérifié |
| Maths | **Évaluations nationales de la DEPP** (6e, 4e, 2nde), [Eduscol](https://eduscol.education.fr) | items calibrés, avec les **erreurs fréquentes** observées sur de grands effectifs | droits réservés | connu |
| Maths | **TIMSS et PISA, items libérés** | items testés à l'échelle internationale, avec le **pourcentage de choix de chaque distracteur** et des guides de codage : les meilleures données sur les vraies erreurs. Exemples d'items PISA : [Nantes](https://www.pedagogie.ac-nantes.fr/medias/fichier/items_liberes_1392557010577.pdf), [Amiens](https://maths.ac-amiens.fr/IMG/pdf/items_liberes_2011.pdf) | droits réservés, OCDE et IEA | trouvé |
| Maths | **Rallye mathématique transalpin (ARMT), banque de problèmes** (armtint.org) | environ 1 200 problèmes avec **analyse a priori** (tâche de l'élève, critères de points) et analyse des copies : le meilleur modèle pour les problèmes à paliers ([présentation](https://irem.univ-lille.fr/panoramath/panoramath7/Rallye_Mathematique_Transalpin.pdf)) | droits réservés | trouvé |
| Maths | **Eduscol, tâches complexes et coups de pouce** ; « [Rendre les énoncés d'évaluation accessibles](https://eduscol.education.gouv.fr/sites/default/files/document/rendre-les-enonces-devaluation-accessibles-exemples-130075.pdf) » | aides qui lèvent un blocage sans donner la réponse ; règles d'écriture d'énoncés accessibles, valables dans toutes les matières | droits réservés | trouvé |
| Maths | **Eedi**, « Diagnostic Questions » | QCM dont **chaque distracteur porte une erreur type**, avec des taux de réponse. Jeu de données public sur Kaggle (2024), proche de notre taxonomie | à vérifier | connu |
| Maths | **Sésamath**, manuels et exercices | manuels de collège complets | CC BY-SA | connu |
| Maths | **IREM**, brochures, [Publimath](https://bibnum.publimath.fr) | problèmes ouverts, analyses didactiques | variable | connu |
| Français | **Annales du DNB**, [sujets officiels](https://www.education.gouv.fr/reussir-au-lycee/brevet-bac-et-cap-les-sujets-des-examens-2024-414462) ; **[BNS](https://www.education.gouv.fr/reussir-au-lycee/bns)** au lycée | un texte, puis des questions de compréhension, de langue et de réécriture : la structure du format ivoirien | droits réservés | vérifié |
| Français | **Wikisource, Gallica** | textes du domaine public, recopiés exactement | domaine public, voir 7.4 | connu |
| PC | **Labolycée** (labolycee.org) | annales du bac **classées par thème** | droits réservés | extraits |
| PC | **PhET** (université du Colorado) | simulations pour imaginer des situations et des protocoles | CC BY | connu |
| SVT | **Planet-Vie** (ENS), **fomesoutra**, compilation des sujets du bac D | ressources scientifiques sûres ; annales ivoiriennes de SVT | variable | connu ou extraits |
| HG, EDHC | **BNS**, Eduscol ; **Natural Earth** pour les fonds de carte | documents, croquis, études de cas | Natural Earth : domaine public | connu |
| Anglais | **Canevas des épreuves du BEPC** (AUF) ; épreuves exemples de Cambridge English (KET, PET) | format ivoirien, items de lecture calibrés | droits réservés | trouvé ou connu |
| Toutes | **Formats DPFC** | la référence pour le format d'un sujet ivoirien | officiel | vérifié |

### 7.4 Droits : ce qu'on peut faire

D'après le résumé de Wikimedia Commons sur le droit ivoirien ([page](https://commons.wikimedia.org/wiki/Commons:Copyright_rules_by_territory/Ivory_Coast)), **à faire confirmer par un juriste** :

- **Durée.** Loi 2016-555 (art. 47) : 70 ans après l'année du décès. La loi de 1996 prévoyait 99 ans, et ses durées continuent de s'appliquer aux œuvres publiées avant 2016 qui n'étaient pas encore dans le domaine public. **La règle prudente de `francais.md` (auteur mort depuis plus de cent ans) reste donc la bonne.**
- **Textes officiels.** Les textes législatifs, administratifs et judiciaires ne sont pas protégés (art. 10). Le statut des **sujets d'examen** n'est pas établi par cette source : on les traite comme protégés.
- **Domaine public payant** (art. 124 et 125) : même un texte du domaine public demanderait l'autorisation de l'organisme de gestion collective, avec une redevance en cas d'usage lucratif. **C'est à vérifier avant d'imprimer des extraits du domaine public dans un produit vendu.** En attendant, le texte écrit pour l'exercice et signalé comme tel est la voie sûre.
- **Les idées et les mécanismes** ne sont pas protégés, seule l'expression l'est : c'est le principe déjà appliqué aux manuels.

---

## 8. Tokens : ce que l'on peut gagner

**Aujourd'hui** (*mesuré*, leçon CI 3e E1) : 21,1 M tokens pour le rédacteur et 0,75 M pour les lecteurs, soit 21,9 M pour 69 familles et 235 brouillons.

**Avec la forge à sujets** (*estimé*, à mesurer sur un pilote), pour la même leçon :

| Étape | Appels | Entrée par appel | Sortie par appel | Total |
|---|---|---|---|---|
| Dossier de leçon (faits, fiche, exemples) | 2 | 20 k | 12 k | ~65 k |
| Vérificateur de faits | 1 à 2 | 10 k | 3 k | ~25 k |
| Sujets (8 : 2 interrogations, 3 devoirs, 2 entraînements, 1 composition) | 8 | 25 k de préfixe, lu en cache après le premier | 10 k | ~280 k |
| Réparations (une pour deux sujets, sujet et erreurs seulement) | ~4 | 12 k | 4 k | ~65 k |
| Goldfish (une jumelle par sujet) | 8 | 15 k | 3 k | ~145 k |
| Relecteur de sujet | 8 | 20 k | 3 k | ~185 k |
| **Total** | | | | **~0,8 M** |

Soit **environ 25 fois moins** que le run mesuré, pour une production qui, grâce aux paramètres, n'est plus limitée à 2 ou 3 jeux par famille. Ces 8 sujets contiennent environ 40 exercices et 120 questions (*estimé*).

Les gains viennent, dans l'ordre :
1. **sortir de la boucle agentique** : plus d'historique relu ;
2. **un préfixe plus court** : environ 25 Ko au lieu de 98 Ko, sans les pièges du moteur ni les champs déduits ;
3. **moins d'échecs de `check`**, parce que les champs déduits ne sont plus écrits ;
4. **un goldfish et un relecteur par sujet**, au lieu d'une lecture par carte et par disposition.

Ce que le pilote doit mesurer : le cache réel des appels `claude -p` sur abonnement (les relectures actuelles lisent déjà environ 900 tokens en cache par appel), le taux de réparation, et la qualité perçue à la relecture humaine.

---

## 9. Mise en œuvre, par lots

| Lot | Contenu | Réutilise | Nouveau |
|---|---|---|---|
| **0** | Corriger dans le code chaque piège du moteur listé (`\cos` en liste blanche, case décimale, « au degré près », découpage du goldfish, `\alpha`, parenthèses de `<<h>>`, `|dec2`, relance de la relecture), puis supprimer la section de la consigne | musée des défauts, tests | rien |
| **1** | Lire les formats DPFC de collège et du second cycle, puis écrire les gabarits de maths ivoiriens : interrogation, devoir, composition, BEPC blanc, bac blanc C et D | référentiel, progression | `agents/forge/gabarits/`, plan de sujet |
| **2** | Orchestrateur : appels `claude -p` (ou Codex), un sujet par appel, préfixe stable, sortie JSON, réparation avec le sujet et ses erreurs seulement, mesure des tokens | `cli_llm.py`, `relecture.py`, `goldfish.py`, `check`, `render`, `persist` | `run.py sujets` |
| **3** | Dossier de leçon : faits, erreurs, aides (comme aujourd'hui), fiche de l'élève imprimable, exemples résolus par savoir-faire et par erreur | `lecon.py`, vérificateur | rendu de la fiche, `forge dossier` |
| **4** | Sujet de maths : composites au contrat actuel, `corrige` par question, paramètres et contraintes, dispositions par script, relecteur de sujet, `sujet_id` en banque | moteur de cartes entier | champs de sujet, tirage des jeux |
| **5** | Situation à paliers : version complète, puis paliers 0, 1 et 2 dérivés, grille CM1 à CP, choix du palier par élève, coup de pouce à cocher (option) | composites, guides, `llm_grader`, historique de l'élève | assemblage des paliers |
| **6** | Micro-corrections en quatre couches : valeur attendue sur place (placement selon l'encre), bande réservée d'après le message le plus long, une ligne par partie, corrigé personnalisé au verso | overlay, `microcorrection`, CV | marques de l'overlay, verso |
| **7** | Fiche de remédiation sans LLM, avec une jumelle à refaire ; comparaison sur deux classes | `revenge`, `error_journal`, `aides`, `fiche.py` | assemblage |
| **8** | Base d'annales : table, collecte aidée, extraction, découpage, étiquetage, statistiques ; demande à la DECO et à la DPFC | OCR multicouche, référentiel | `annale_*` |
| **9** | Français : format « support » (un texte, toutes les questions), gabarit d'après le format DPFC | phrase à trous, QCM, tableau à cocher | bloc support |
| **10** | Fermer l'ancienne génération : grille par compétence, `--problemes`, modules Indigo inutiles, plan de 60 Ko résumé | | suppression |

**Ordre conseillé** : 0, puis 2 et 4 sur une seule leçon pilote. Le pilote doit mesurer les tokens et la qualité avant d'écrire le reste. Les lots 6 et 7 sont indépendants de la forge et peuvent avancer en parallèle.

---

## 10. Décisions à prendre

1. **Produire par sujet** plutôt que par compétence, la banque devenant un sous-produit ?
2. **Le grain** : le suivi reste par contenu, la production passe par leçon et par sujet ?
3. **Les dispositions calculées par script**, d'après ce que le modèle déclare mobile (cela revient sur la décision du 14/11) ?
4. **Des paramètres et contraintes** à la place des 2 ou 3 jeux écrits, avec la liste de jeux en repli ?
5. **Sortir le rédacteur de la session Claude Code** (appels `claude -p` pilotés par script, sur abonnement) ?
6. **La fiche de leçon de l'élève** dans le même run que les sujets ?
7. **Les guides** : retirés des cartes isolées et déplacés dans l'étayage des situations ?
8. **L'appréciation** : passer à la fiche de remédiation sans LLM, après une comparaison sur deux classes ?
9. **Les annales** : demander à la DECO et à la DPFC, et monter la base interne sans réimpression ?
10. **La matière suivante** après les maths : le français (un texte, tout le sujet) est la plus naturelle, et elle réutilise la phrase à trous.
