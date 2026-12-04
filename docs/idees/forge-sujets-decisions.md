# Assistant de création de sujets : les décisions

- **Statut** : **tout est décidé** (réponses d'Etienne du 2026-12-03), y compris l'interface (partie M). **Implémenté le 2026-12-03, derrière l'interrupteur** (Paramètres admin → Pédagogie → « Assistant de création de sujets »). Voir la section « Implémentation » à la fin, avec ce qui reste hors du code.
- **Date** : 2026-12-03
- **Point de départ** : l'audit [forge-sujets-audit.md](forge-sujets-audit.md) et ta demande du 3 décembre. L'assistant de création de sujets devient le seul point d'entrée, et la forge écrit des sujets, non plus des cartes isolées.
- **Maquette cliquable de l'assistant** : [assistant-sujets-maquette.html](assistant-sujets-maquette.html), à ouvrir dans un navigateur. La version 2 applique toutes les décisions, dont les remarques sur l'interface.
- **Lu dans le code pour ce document** :
  - l'assistant actuel (`SubjectWizard.tsx`) ;
  - la génération des copies (`generation.py`) ;
  - les fuites (`draw_rules.py`, `forge.leak_conflicts`) ;
  - les routes de correction (`forge_contract.py`) ;
  - le moteur en ligne de commande (`cli_llm.py`, `vague_distante.py`) ;
  - le semis de la banque (`indigo.seed_published`, `_read_dir`, `publish_rows`).
- **Comment lire** : sous chaque point, **Décidé** reprend ta réponse. Un point resté sans réponse prend ma proposition. **À noter** signale une conséquence de ta réponse ou une remarque de ma part.

Les points marqués ⚠️ sont des risques de casse ou des contraintes.

---

## A. Le principe

1 - **La fin des cartes isolées.** Aujourd'hui, `forge <programme> <cycle> <cible>` écrit des cartes une par une (avec `--suite`, `--complement`, `--traces` et `--problemes`), puis la génération remplit les pages avec elles. Plus aucun exercice ne naît hors d'un sujet.

**Décidé** : on retire les commandes de production de cartes. On garde `forge lecon`, qui écrit le dossier de leçon. Il n'y aura pas de commande `forge renover` (décision 20). La banque actuelle reste en place.


2 - **Le sujet devient un objet à part entière.** Aujourd'hui, un `Assessment` réunit une classe et un plan (`blueprint_json`), et le contenu du sujet n'existe pas en dehors de cette passation.

**Décidé** : une entité `Sujet` porte le contenu : plan, exercices, supports, paramètres des jumelles, barème, corrigé et version. Un `Assessment` devient la passation d'un sujet par une classe. Un sujet peut avoir plusieurs passations.

Un sujet existant qui remplit les mêmes critères, pour une autre classe ou une autre année, est **proposé sans être généré**. L'assistant peut proposer plusieurs sujets au professeur.

**À noter** :
- Comme la banque est commune (décision 21), ces propositions viennent de tous les professeurs.
- Je propose de les montrer en tête de l'écran Plan, sous la forme « Des sujets prêts correspondent ».
- Un sujet est proposé s'il remplit toutes ces conditions :
  - même programme, même niveau, même matière et même type ;
  - au moins 80 % des compétences cochées couvertes ;
  - le même nombre de pages ;
  - un mode de réponse sous le plafond ;
  - jamais passé par cette classe.
- Choisir un sujet prêt ne coûte aucun appel à l'IA : c'est la voie la plus économe pour ton abonnement.


3 - **Le lien entre un exercice et son sujet.**

**Décidé** : chaque exercice garde un `sujet_origine_id`. Il reste réutilisable seul dans d'autres sujets, sauf s'il est marqué indissociable de son support (partie I).


4 - **Ce que deviennent les modes « manuel » et « automatique ».**

**Décidé** :
- le mode manuel devient une action de l'écran Plan : remplacer, ajouter ou retirer un exercice de la banque ;
- le mode automatique devient le type **Remédiation**, et l'option « personnalisé » existe aussi pour le type **Flash**.

Il n'y a plus qu'un seul parcours.


5 - **L'IA est-elle obligatoire ?**

**Décidé** : oui, l'IA est obligatoire.

**À noter** : un sujet prêt (décision 2) se reprend sans appel à l'IA. Si tous les moteurs sont indisponibles, la création d'un nouveau sujet attend dans la file (décision 13 bis). Elle n'échoue pas.


6 - **Qui fait le plan du sujet : le script ou le modèle ?**

**Décidé** : le script fait le plan, à partir du gabarit et de la banque. Si le professeur a écrit une consigne, un appel court au modèle amende ce plan. Le professeur valide le plan **avant** toute rédaction.


7 - **L'aperçu avant impression.**

**Décidé** : l'aperçu est obligatoire dès que le sujet contient un exercice nouveau ou adapté. Il se lit en quatre vues :
1. le sujet tel qu'il sera imprimé ;
2. le même sujet avec les réponses attendues ;
3. avec les micro-corrections ;
4. avec la liste fermée des erreurs que chaque exercice sait reconnaître.

La maquette les montre sous forme d'onglets à l'écran 7.


---

## B. Le moteur d'IA

8 - **Les moteurs proposés.**

**Décidé** : trois fournisseurs, **Claude Code, Codex et Gemini**, derrière une même interface.

Les modèles (réponse du 3 décembre) :
- Claude : **Opus** ;
- OpenAI : **Sol** ;
- Gemini : **Argon** ;
- toujours la **dernière version** de chaque modèle, prise automatiquement.

Le même modèle sert à toutes les tâches de création (rédacteur, goldfish, relecteur). La correction garde ses modèles actuels (décision 12).

**À noter** :
- La ligne de commande de Gemini (`gemini -p`) répond sans interface, comme les deux autres. Elle n'a jamais été essayée dans le dépôt : `cli_llm.py` devra apprendre ce troisième moteur et sa façon de signaler un quota épuisé.
- **La dernière version automatiquement.** `claude --model opus` désigne déjà le dernier Opus, sans numéro de version. Pour Sol et Argon, je ne sais pas si les lignes de commande offrent un alias de ce genre : c'est à vérifier à l'implémentation. Sinon, un petit résolveur lit chaque jour la liste des modèles du fournisseur et retient la version la plus récente de la famille, avec l'identifiant de la configuration en repli.
- Un changement de version change un peu le style d'écriture, sans toucher aux contrôles. Le modèle exact utilisé est enregistré sur chaque exercice (`model`), comme aujourd'hui.


9 - ⚠️ **L'abonnement de qui ?**

**Décidé** : ton abonnement, dans tous les cas.
- Un sujet lancé par un professeur autonome tourne sur le **NAS**, parce que ton Mac peut être éteint.
- Un sujet lancé depuis le Mac (atelier, tes classes) tourne sur le **Mac**.

**À noter** : le risque sur les conditions d'utilisation des abonnements, signalé dans la première version, est noté et accepté. Il y a une conséquence pratique : **tous les professeurs partagent un seul abonnement par fournisseur**, donc une même fenêtre de 5 heures et un même plafond hebdomadaire. Voir la décision 13 bis.


10 - ⚠️ **Où tourne le moteur ?**

**Décidé** : les moteurs sont installés sur le NAS, et les sujets des professeurs autonomes s'y lancent. Tu m'as demandé de te prévenir si ce n'est pas possible.

**Mon avis : c'est possible, à une condition, la mémoire.**
- **Le processeur** : le DS224+ a un Intel Celeron J4125 en x86_64. Codex, Claude Code et Gemini publient tous les trois une version Linux x86_64. Je l'ai lu dans la mémoire du projet ; ma vérification par SSH n'a pas abouti aujourd'hui, car le NAS n'a pas répondu dans les 60 secondes.
- ⚠️ **La mémoire** : le NAS n'a que 1,75 Go visibles, et l'API a déjà été tuée faute de mémoire. Un processus `claude` ou `gemini` tourne sur Node et prend probablement 200 à 400 Mo (*estimé*, à mesurer). Lancé pendant une correction de scans, il peut faire tomber l'application.
- **L'authentification sans navigateur** :
  - Codex se connecte par `codex login --device-auth` ;
  - pour Claude Code, `claude setup-token` sur le Mac donne un jeton longue durée, à placer en secret sur le NAS ;
  - pour Gemini, on recopie les identifiants de connexion du Mac.

  Ces jetons expirent : l'administration doit afficher leur état et prévenir avant l'échéance.

**Je propose** :
- **ajouter une barrette de mémoire**. Le DS224+ a 2 Go soudés et un emplacement libre, soit 6 Go au total selon Synology, pour un coût modeste. C'est à mon avis indispensable ;
- un **conteneur `ia` séparé**, avec une limite de mémoire, qui ne lance **qu'un appel à la fois** et attend si un lot de scans est en cours ;
- d'installer les trois moteurs dans ce conteneur, et non dans l'API.

Sans mémoire supplémentaire, je déconseille de lancer les moteurs sur le NAS. Il faudrait alors une autre solution, par exemple un petit ordinateur toujours allumé à côté du NAS.


11 - **Le réglage dans Paramètres.**

**Décidé** : il n'y a pas de réglage côté professeur. C'est toi qui choisis le fournisseur, dans le code ou la configuration. Tu passeras peut-être un jour chez Google.

**À noter** : je propose une variable de configuration qui donne l'ordre des fournisseurs, par exemple `MATHPRINT_IA_ORDRE=opus,sol,argon`. La page d'administration affiche seulement l'état de chaque moteur : connecté, quota restant si connu, date d'expiration du jeton.


12 - **La correction suit-elle le même moteur ?**

**Décidé** : on garde la vague actuelle. Si les moteurs tournent sur le NAS, la correction des professeurs autonomes passe aussi par eux, ce qui est encore mieux : elle ne dépend plus du Mac allumé.

**À noter** : la correction et la création de sujets se partagent alors le même conteneur `ia` et le même quota. Je propose que **la correction passe avant la création** : un professeur qui attend ses notes est plus pressé qu'un sujet pour la semaine prochaine.


13 - **Le quota épuisé en cours de route.**

**Décidé** : le travail est reprenable étape par étape. Le sujet passe en « En pause : quota atteint » et reprend seul. Une estimation est affichée avant le lancement.


13 bis - **Un abonnement pour tous : file d'attente et bascule** *(retenu : pas de remarque de ta part)*. Avec un seul abonnement par fournisseur, dix professeurs qui créent un sujet le dimanche soir épuisent la fenêtre ensemble.

Je propose :
- une **file commune**, un sujet à la fois par moteur ;
- la **bascule automatique** vers le fournisseur suivant quand la fenêtre de l'un est épuisée (Opus, puis Sol, puis Argon, dans l'ordre de la décision 11). Le style d'écriture varie un peu d'un modèle à l'autre, mais les contrôles (SymPy, goldfish, relecteur) restent les mêmes ;
- un **plafond par professeur**, par exemple 5 sujets générés par semaine, pour qu'un seul compte ne vide pas l'abonnement. Les sujets prêts (décision 2) ne comptent pas dans ce plafond ;
- l'affichage de la place dans la file (« 2 sujets avant le vôtre »).


14 - **Le temps d'attente.**

**Décidé** : la rédaction tourne en tâche de fond, avec une barre d'étapes et une notification dans l'application. Le professeur peut fermer la fenêtre.


---

## C. La banque d'abord

15 - **L'ordre de choix dans la banque.**

**Décidé**, dans l'ordre :
1. les compétences du plan ;
2. un rôle et un format permis par le mode de réponse ;
3. la difficulté du niveau ;
4. un exercice pas encore fait par la classe ;
5. pas de pouce baissé ;
6. la forge récente avant l'ancienne forge.

**Les cartes Indigo sont exclues** (décision 20). Le modèle n'écrit que ce que la banque ne couvre pas, ou ce que la consigne exige.


16 - **Ne pas redonner un exercice déjà fait.**

**Décidé** : une famille déjà servie à la classe dans l'année est exclue. La remédiation fait exception : elle redonne volontairement une autre jumelle de la famille ratée.


17 - **Ce que le modèle voit de la banque.**

**Décidé** : le script présélectionne au plus 3 candidats par emplacement. Le modèle n'en voit qu'un résumé d'une ligne et répond « garder », « adapter » ou « écrire ».


18 - ⚠️ **L'adaptation d'un exercice de la banque.**

**Décidé** : un exercice n'est jamais modifié sur place. Une adaptation crée une nouvelle version, avec un nouvel identifiant, un lien vers son parent et la même lignée de famille.

**À noter** : la première version disait « privée jusqu'à promotion ». Avec la banque commune (décision 21), la nouvelle version devient publique dès que le professeur valide son sujet. Il en va de même pour les retouches faites par le professeur à l'aperçu (décision 19).


19 - ⚠️ **Où vivent les exercices écrits par l'assistant, et pourquoi la banque est effacée puis ressemée au démarrage.**

**Ta question : à quoi sert l'effacement suivi d'un nouveau semis ?**
- Le fichier `exercises.json`, versionné dans git, **est** la banque publiée. La table `generated_exercises` n'en est qu'une copie de travail, pratique pour les requêtes.
- À chaque démarrage, on vide cette copie, puis on la recharge depuis le fichier. Ainsi, la base ne s'écarte jamais du fichier, ni sur le Mac ni sur le NAS :
  - un exercice retiré ou corrigé dans le dépôt l'est partout, au déploiement suivant ;
  - il n'y a pas de migration de données à écrire.
- Sur le NAS, une publication faite sur place est écrite dans une copie du fichier, sur le volume. Elle survit au redémarrage. Mais **elle est écartée dès qu'une nouvelle image est livrée** (`_read_dir`) : c'est le dépôt qui reprend la main.
- Aujourd'hui, un sujet publié par un professeur sur le NAS **disparaîtrait donc au déploiement suivant**, sauf s'il est parti dans git avant. C'est ce que règle ta décision 22.

**Décidé** :
- Le pipeline Indigo n'est plus utilisé : il n'y a plus que la forge.
- Un exercice ou un sujet validé par un professeur est publié pour tous.
- Au moment de la fabrication, le professeur peut modifier et corriger les exercices, ou demander à l'IA de reprendre un point précis, comme aujourd'hui.
- L'interface doit être fluide. On clique sur un exercice, et une barre latérale s'ouvre avec toutes les options de modification, micro-corrections comprises. Tu m'as demandé d'innover sur ce point.

**Je propose, pour le stockage** :
- garder le principe « le fichier fait autorité, la base est une copie », qui protège de toute dérive ;
- mais passer d'**un seul gros fichier** à **un fichier par sujet** (`banque/sujets/<id>.json`, figures comprises). Avec un seul fichier, une publication sur le NAS et une autre sur le Mac entrent en conflit à chaque fusion. Avec un fichier par sujet, il n'y a jamais de conflit.

**Je propose, pour l'édition**, voir la maquette, écran 7 :
- un clic sur un exercice de l'aperçu ouvre une barre latérale à six onglets :
  - **Énoncé** : texte, valeurs et paramètres avec leurs bornes ;
  - **Réponses** : réponse attendue, distracteurs et leur code d'erreur choisi dans la liste fermée ;
  - **Micro-corrections** : message par erreur, avec un indicateur « tient sur une ligne » ;
  - **Guides** : liste des guides, et où chacun est dédoublonné ;
  - **Barème et format** ;
  - **IA** : une instruction libre et des boutons rapides (« plus court », « plus facile », « autre contexte », « sans contexte ») ;
- un **bouton « Essayer comme un élève »**. On choisit une mauvaise réponse (« l'élève a pris le sinus ») et la carte s'affiche **telle que l'élève la recevra corrigée**, avec la marque rouge et la micro-correction imprimée. Le professeur voit tout de suite si le message est juste, lisible et entier. C'est l'innovation que je propose ;
- un **sélecteur de jumelle** (J1 à J4) dans la barre : on vérifie qu'aucun jeu de valeurs ne donne un résultat bizarre ou une carte trop haute ;
- **une vérification après chaque retouche**, en moins d'une seconde :
  - SymPy recalcule les réponses ;
  - la carte est rendue de nouveau ;
  - un badge vert ou rouge s'affiche pour la justesse, la hauteur et les messages qui tiennent.

  Une retouche qui casse la justesse ne peut pas être validée. Le goldfish n'est relancé qu'à la validation du sujet, et seulement sur les exercices retouchés ;
- un **historique** avec un bouton d'annulation.


20 - **Les anciennes cartes Indigo.**

**Décidé** : elles ne servent plus aux prochains sujets et restent dans la banque en attendant. On verra plus tard.

**À noter** :
- Pas de rénovation, donc pas de `forge renover`.
- Les cartes de l'ancienne forge, sans paramètres, restent utilisables.
- Pour le dédoublonnage des guides, leurs clés seront déduites par script (décision 49).


21 - **Banque privée ou banque commune ?**

**Décidé** : banque commune.


21 bis - **La qualité d'une banque où tout le monde publie** *(retenu : pas de remarque de ta part)*. Avec la publication immédiate et sans relecture de ta part, un exercice médiocre validé à la hâte part chez tous les professeurs.

Je propose, sans ajouter de file de relecture :
- un badge **« relu par Kiro & Nina »** sur ce que tu as relu, et **« publié par un professeur »** sur le reste ;
- un **signalement** par tout professeur (pouce baissé avec une cause, comme aujourd'hui). Un exercice signalé deux fois sort du choix automatique jusqu'à ta décision ;
- un exercice relu passe avant un exercice non relu dans l'ordre de la décision 15.


22 - ⚠️ **Les deux bases séparées.**

**Décidé** : git est la source de vérité. Sur le NAS, un sujet validé et publié par un professeur autonome part **automatiquement dans git**. Côté centre, la publication part au commit. La vitesse de synchronisation n'a pas d'importance.

**À noter : trois points à régler avant de coder.**
1. ⚠️ **Le dépôt `mathprint` est public**, vérifié aujourd'hui : l'API GitHub le lit sans authentification. Les sujets des professeurs y seraient donc publics. Leur contenu n'est pas sensible, mais la consigne libre ne doit jamais y être écrite, ni aucun nom de professeur.
2. ⚠️ **Le droit d'écriture du NAS.** Une clé qui écrit dans le dépôt du code permet aussi de pousser du code, que la CI construit puis déploie. Si le NAS est compromis, l'application l'est aussi.
3. **Une publication non poussée est perdue au déploiement suivant** (décision 19). Si le réseau coupe au moment de pousser, le sujet doit rester dans une file « à pousser », réessayée régulièrement. `ship.sh` doit refuser de déployer tant que cette file n'est pas vide.

**Je propose** :
- un **dépôt de données séparé et privé**, `kironina-banque`, avec un fichier par sujet. Le NAS n'a qu'une clé d'écriture limitée à ce dépôt. Le Mac et le NAS le tirent (`git pull`) au démarrage et à intervalles réguliers. L'image de l'application ne contient plus la banque ;
- un commit signé « NAS » avec l'identifiant interne du sujet, sans nom ni courriel de professeur.


---

## D. Les types de sujets

23 - **Les types proposés.**

**Décidé** : cinq types, **Flash, Varié, Problème, Remédiation et Examen**. Chacun a ses réglages par défaut (guides, modes de réponse, différenciation). Pour tous : **1 page** et **Contrôle noté** par défaut (remarques sur l'interface).

**À noter** : la Remédiation reste un **entraînement** par défaut, comme le dit la décision 33. Dis-moi si « Contrôle » doit l'emporter là aussi.


24 - **Flash.**

**Décidé** :
- des exercices rapides et courts, nombreux sur la page, chacun avec une micro-correction très ciblée ;
- l'option des guides selon le niveau, comme dans le code actuel. Sans guides, il tient plus de cartes par page ;
- les modes de réponse (Computer Vision, OCR simple, OCR multiligne) sont un réglage du niveau au-dessus. Pour Flash, **OCR multiligne est grisé**.


25 - **Varié.** Du plus simple au plus difficile, avec un problème à la fin.

**Décidé** :
- le gabarit « devoir » ;
- le barème imprimé par exercice, à la place où il l'est aujourd'hui ;
- à la correction, l'overlay n'imprime que le score obtenu.


26 - **Problème.**

**Décidé** :
- 3 paliers : accompagné, guidé et autonome ;
- les niveaux 1 à 4 reçoivent le palier accompagné, les niveaux 5 à 7 le palier guidé, les niveaux 8 à 10 le palier autonome ;
- le professeur peut forcer le palier d'un élève.

**À noter** : le curseur des guides (décision 51) règle aussi les coups de pouce du palier accompagné. Guides désactivés, le palier accompagné garde les étapes mais perd ses coups de pouce.


27 - **La note d'un problème à paliers.**

**Décidé** : plus tard. Tu as conscience des différences.


28 - **Examen : quand l'afficher ?**

**Décidé** : dès qu'un gabarit d'examen existe pour ce pays, ce niveau et cette série. Aucune règle « 3e ou Terminale » n'est écrite dans le code.


29 - **Examen dans une heure de cours.**

**Décidé** : seulement **« Exercices type examen »**. Le script garde les rôles du gabarit qui tiennent dans le sujet. Il n'y a pas de sujet blanc complet.


30 - **Le périmètre d'un Examen.**

**Décidé** : on coche d'avance les chapitres déjà évalués par la classe, plus la progression officielle jusqu'à la date du jour. Le professeur corrige ensuite.


31 - **Remédiation : le périmètre.**

**Décidé** : pour chaque élève, dans l'ordre :
1. les erreurs actives au journal ;
2. les compétences peu maîtrisées ;
3. les compétences oubliées ;
4. de l'approfondissement pour un élève sans lacune.

Le périmètre court depuis le début de l'année scolaire de la classe.


32 - **Remédiation : combien de besoins par copie ?**

**Décidé** : 3 à 5 besoins par copie. La remédiation suivante reprend où celle-ci s'arrête. Un élève sans historique reçoit les besoins communs de la classe.


33 - **Remédiation : notée ou non, et qui écrit ?**

**Décidé** :
- un entraînement par défaut ;
- les jumelles de la banque d'abord ;
- le modèle n'écrit que pour un groupe de besoins, jamais élève par élève.


34 - **D'autres types de sujets.**

**Décidé** : aucun de ces types n'est fait. Ils sont rangés dans [sujets-types-futurs.md](sujets-types-futurs.md).


---

## E. Le mode de réponse, donc la correction

35 - **Les modes de réponse.**

**Décidé** (remarques sur l'interface) : ce n'est plus un plafond à choix unique, mais **trois cases à cocher, cumulables** :
- **Computer Vision** : QCM, grilles, relier. La correction est immédiate et gratuite.
- **OCR simple** : réponse courte, cases à trous, tableau à remplir, phrase à trous. L'écriture est lue sur une ligne.
- **OCR multiligne** : rédaction sur plusieurs lignes, notée par le LLM, avec une revue des cas douteux.

La répartition entre les modes cochés suit la répartition existante.

**À noter : la répartition mesurée.** Tu pensais que la Computer Vision couvre 50 % des champs quand les trois modes sont cochés. Dans la banque forge locale (542 cartes), c'est plutôt :
- Computer Vision : 65 % (QCM 180, relier 106, grilles 69) ;
- OCR simple : 20 % (tableau 53, réponse courte 41, cases à trous 16) ;
- OCR multiligne : 11 % (59) ;
- tracés : 3 %.

La grille par savoir-faire de l'ancienne forge donnait, elle, 2 cartes sur 7 en Computer Vision.

Je propose :
- de partir de la banque : environ **60 % de Computer Vision, 25 % d'OCR simple et 15 % d'OCR multiligne**, les trois cases cochées ;
- de répartir les parts entre les seuls modes cochés, à proportion. Par exemple, Computer Vision et OCR simple seuls donnent environ 70 % et 30 %.

L'écran affiche cette répartition dans une barre. Dis-moi si tu préfères 50 % de Computer Vision.


36 - **Les tracés géométriques.**

**Décidé** : hors des trois modes tant que le test papier n'est pas passé.

**Révisé le 2026-12-04** : les figures à compléter et les tracés libres (`geo_construction`,
lus par la CV) entrent dans le mode Computer Vision et comptent dans sa part de 60 %. Une
carte CV à écrire sur une compétence où construire est le savoir-faire évalué devient un
tracé une fois sur deux (`planner._new_item`). Les figures d'énoncé (illustrations, dessins,
figures géométriques), elles, ne changent pas le mode : l'assistant les écrit en TikZ, et sa
consigne les encourage dès qu'elles servent la leçon, le chapitre ou l'exercice. TikZ
compile sur le NAS (Tectonic dans l'image, DEPLOIEMENT_NAS.md §12).


37 - ⚠️ **Les combinaisons impossibles.**

**Décidé** : l'assistant grise, ou explique ce qu'il va faire. Exemples :
- Problème sans OCR multiligne : tout le monde reçoit le palier accompagné ou guidé ;
- Examen sans OCR multiligne : seuls les tests objectifs et les exercices courts du gabarit sont gardés ;
- Flash : OCR multiligne est grisé ;
- au moins un mode doit rester coché.


38 - **Un mode différent selon le palier.**

**Décidé** : dans un Problème et dans les sujets par niveau, les paliers bas reçoivent plus de Computer Vision et moins de rédaction, mais seulement parmi les modes cochés.


39 - **Les réponses que l'OCR ne lit pas.**

**Décidé** : `check` refuse les radicaux et les fractions négatives à écrire en OCR simple.


---

## F. Différenciation, jumelles et anti-triche

40 - **Les trois façons de différencier.**

**Décidé** :
- le sujet commun et le sujet par niveau sont ouverts à tous les types ;
- le sujet personnalisé est réservé à Flash et Remédiation.


41 - **Combien de niveaux ?**

**Décidé** :
- 3 niveaux par défaut, de 2 à 5 au choix ;
- des bandes égales sur l'échelle de 1 à 10, avec leur effectif affiché ;
- un élève peut être déplacé d'une bande à l'autre.

En Remédiation, les copies se regroupent selon les besoins des élèves pour économiser les appels au modèle.


42 - **Un socle commun ?**

**Décidé** : non, pas de socle commun.


43 - **Afficher le niveau sur la copie ?**

**Décidé** : non. Le niveau n'est connu que par le DataMatrix et la liste du professeur.


44 - **Une classe sans historique.**

**Décidé** : sans historique, « Par niveau » ouvre un écran de répartition, où le professeur range ses élèves dans les bandes, ou choisit « tous au niveau moyen ».


45 - **Les aménagements individuels.**

**Décidé** : non.


46 - **Comment naissent les jumelles.**

**Décidé** :
- des paramètres et leurs contraintes, avec au moins 4 jeux tirés par script ;
- la liste de jeux écrite à la main reste en repli ;
- les dispositions sont calculées par script ;
- pour un texte, seul l'ordre change.


47 - **Des valeurs différentes d'une classe à l'autre.**

**Décidé** : plus tard. Pour l'instant, deux classes peuvent recevoir les mêmes jeux de valeurs.


48 - **Le corrigé du professeur.**

**Décidé** : un corrigé unique, suivi d'un tableau des réponses par jumelle.


---

## G. Les guides

49 - **Le même guide répété sur plusieurs cartes.**

**Décidé** : chaque guide porte une clé (le fait de la leçon ou le code de l'aide-mémoire), et il n'est imprimé qu'une fois par copie.

**À noter** : sans rénovation (décision 20), les guides des cartes existantes reçoivent leur clé **par script**. Deux guides au texte identique ou presque identique reçoivent la même clé. Il n'y a pas d'appel à l'IA.


50 - **Qui écrit les guides ?**

**Décidé** : le modèle, au niveau du sujet, avec leur clé. Un guide ne donne jamais la réponse : le goldfish le vérifie. Les guides sont **permis sur tous les formats**, QCM compris (tu as retiré l'exception que je proposais).


51 - **Le dosage des guides.**

**Décidé** :
- le curseur « jusqu'à quel niveau aider » est gardé, comme réglage du niveau au-dessus. **Le bloc actuel revient tel quel** (remarques sur l'interface) : grand format, case « Donner les guides à tous les élèves », curseur gradué de 0 à 100 %, dix barres par niveau avec l'effectif de chaque niveau, et la même formule de répartition (`guideCurve.ts` et `student_history.guide_ratio`, 25 % par défaut) ;
- les guides peuvent être désactivés ;
- activés, ils s'appliquent à tous les types de sujets ;
- un élève en difficulté reçoit plus de guides, et un ou deux exercices peuvent alors sauter de sa copie. C'est accepté.


52 - **Le coup de pouce à la demande.**

**Décidé** : non, on ne l'implémente pas.


---

## H. Les fuites

53 - **Ne plus déclarer les fuites.**

**Décidé** :
- `leak_keys` et `gives` sortent du contrat ;
- un contrôle automatique vérifie, à l'assemblage de chaque copie, qu'aucune réponse attendue ne figure dans l'énoncé d'un autre exercice ;
- le relecteur reçoit le critère « une question en trahit une autre » ;
- l'exclusion des familles est calculée ;
- les anciennes clés sont encore lues.


54 - **Les dépendances voulues.**

**Décidé** : le contrôle ne compare que des exercices indépendants. Il ignore les questions d'un même composite ou d'un même support.


---

## I. Les exercices liés à un support

55 - **Un support commun à toutes les matières.**

**Décidé** : un support au niveau du sujet (texte, document, figure ou situation). Les exercices s'y rattachent par `support_id`, et ils peuvent être marqués `indissociable`.


56 - **L'exercice indissociable dans la banque.**

**Décidé** : la banque et le plan montrent un **bloc** (le support et ses questions), avec un badge « lié à un texte ». Une question indissociable ne sort jamais sans son support.


57 - **Reprendre une partie d'un bloc.**

**Décidé** : c'est permis. Le support suit toujours les questions, et celles-ci sont renumérotées.


58 - ⚠️ **Où imprimer le support.**

**Décidé** : un support court s'imprime en tête de page. Un support long va sur une feuille annexe non scannée.

**À noter** : il faut vérifier que l'arrivée des scans ignore cette feuille. C'est à tester sur papier.


59 - ⚠️ **Les droits sur les textes.**

**Décidé** :
- deux sources seulement : un texte du domaine public recopié exactement, ou un texte écrit pour l'exercice ;
- un champ `provenance` est obligatoire ;
- une demande de texte protégé reçoit un texte écrit « à la manière de ».


60 - **La vérification hors des maths.**

**Décidé** : le goldfish doit trouver la même réponse que le rédacteur. Sinon, l'exercice est réécrit une fois, puis écarté.


61 - **L'anti-triche sur un texte.**

**Décidé** : seuls changent l'ordre des propositions et l'ordre des questions qui ne suivent pas le texte. Un second texte est possible en option dans un sujet par niveau.


---

## J. Plusieurs classes en même temps

62 - **Quelles classes ensemble ?**

**Décidé** :
- plusieurs classes du même niveau, de la même matière et du même programme, ainsi que les groupes d'enseignement ;
- des niveaux différents passent par des parcours séparés ;
- un bouton « Faire la même chose pour mes 4e » relance l'assistant prérempli.


63 - **Un sujet, plusieurs passations.**

**Décidé** :
- un sujet, une passation par classe, avec une date facultative pour chacune ;
- le niveau de chaque élève est calculé pour lui, quelle que soit sa classe.


---

## K. Le contrat et ce que reçoit le modèle

64 - **Le préfixe envoyé au modèle.** Le contexte du run E1 pesait 98 Ko (*mesuré*).

**Décidé** : un préfixe mis en cache de 25 Ko au plus. Il contient :
- le contexte de la matière et du pays, 3 Ko au plus ;
- les seuls formats du plan ;
- le dossier de leçon, filtré sur les compétences du plan ;
- les codes d'erreur de ces seules compétences ;
- le gabarit et le plan.

Il ne contient ni les pièges du moteur, ni les exemples, ni la banque entière. Sa taille est mesurée à chaque appel.


65 - **Ce que le modèle écrit, et ce que le script déduit.**

**Décidé** : le modèle n'écrit que l'énoncé et les parties, les réponses en `<<…>>`, les distracteurs avec leur code d'erreur et une cause d'une ligne, les guides avec leur clé, les paramètres et leurs contraintes, et le corrigé par étapes.

Le script déduit ou retire `leak_keys`, `gives`, `family_id`, `dispositions`, `mix`, `answer_form`, `blank_feedback`, `fallback_feedback` et `estimated_seconds`.


66 - **Le corrigé par question.**

**Décidé** : il est obligatoire.


67 - **Un appel par sujet.**

**Décidé** : le modèle écrit tous les exercices nouveaux ou adaptés en voyant tout le sujet. Les exercices gardés de la banque lui sont résumés en une ligne, et une réparation ne renvoie que l'exercice fautif et ses erreurs.

**À noter** : avec ta réponse au 81, il faut **deux appels** par sujet, et non un seul. Le premier écrit les grandes cartes, le second les petites, d'après la place qui reste (voir le 81). Les deux appels partagent le même préfixe en cache, donc le surcoût reste faible.


68 - **La consigne libre du professeur.**

**Décidé** :
- 1 000 caractères au plus, dans un champ délimité du message ;
- les réglages l'emportent sur la consigne ;
- le modèle rend la liste des demandes qu'il n'a pas suivies, avec leur raison, et l'écran Plan l'affiche ;
- la consigne n'est jamais écrite dans la banque ni dans git.


69 - **Corriger d'abord les pièges du moteur.**

**Décidé** : chaque piège est corrigé dans le code, puis la section correspondante est retirée de la consigne.


---

## L. Tous les pays, tous les programmes, toutes les classes, toutes les matières

70 - **Un catalogue de gabarits.**

**Décidé** :
- des gabarits déclaratifs par pays, matière, niveau et type ;
- un gabarit générique pour Flash, Varié, Problème et Remédiation, valable partout ;
- seul le type Examen demande un gabarit propre au pays.


71 - ⚠️ **Le dossier de leçon à la demande.**

**Décidé** : au premier sujet sur une leçon sans dossier, l'assistant écrit d'abord un dossier minimal, vérifié par le vérificateur de faits. Ce dossier est partagé par git, comme la banque. Le professeur est prévenu (« première fois sur cette leçon : un peu plus long »).


72 - **Les codes d'erreur par matière.**

**Décidé** : une matière sans taxonomie reste fermée. La première étape de son ouverture est d'écrire une taxonomie de 20 à 40 codes.


73 - **Ouvrir les matières une par une.**

**Décidé** : l'activation se fait par matière (stable, bêta ou fermée). Les maths sont stables, le français est en bêta.


74 - **Les pays.**

**Décidé** : un pays ne s'ouvre qu'avec son fichier pays et son référentiel.


75 - **Les langues et les niveaux.**

**Décidé** : les langues qui s'écrivent de gauche à droite seulement, de la 6e à la Terminale. Le primaire viendra plus tard.


---

## M. L'interface

76 - **Le parcours.**

**Décidé**, d'après tes remarques sur la première maquette :
- Plus de choix de matière ni de groupe d'enseignement : le professeur autonome est déjà associé à sa matière.
- **Contrôle noté** et **1 page** sont choisis par défaut.
- Les modes de réponse se cochent, et plusieurs peuvent l'être à la fois : Computer Vision, OCR simple, OCR multiligne (décision 35).
- L'anti-triche est toujours coché par défaut.
- Le bloc des guides de l'assistant actuel revient, en grand, avec la même formule (décision 51).

**Ma proposition pour la version 2**, à voir dans la maquette :
- **5 étapes au lieu de 8** : Classes et type, Contenu, Réglages, Plan, Aperçu.
  - La rédaction n'est plus une étape : elle se déroule sur l'écran d'aperçu, page par page, pendant que le professeur attend ou ferme la fenêtre.
  - « C'est prêt » devient le panneau qui s'ouvre après la validation.
- **Un récapitulatif toujours visible** à droite des étapes 1 à 4 :
  - classes et élèves ;
  - type ;
  - compétences ;
  - pages et durée ;
  - répartition des modes de réponse ;
  - guides ;
  - et surtout « **2 sujets prêts correspondent** », mis à jour dès qu'une compétence est cochée.

  Le professeur voit à tout moment ce qu'il va obtenir, et qu'un sujet existe peut-être déjà, sans appel à l'IA.
- **Une barre de répartition** sous les trois modes de réponse : on voit tout de suite la part de chaque mode.
- **Le type sur le même écran que les classes**, avec un petit schéma de la page de chaque type.


77 - **Des réglages par défaut selon le type.**

**Décidé** : le type préremplit les réglages. Pour tous les types, la page et le contrôle sont choisis par défaut (décision 23).


78 - **Retoucher un exercice à l'aperçu.**

**Décidé** : par l'édition directe dans la barre latérale (décision 19). Chaque retouche est revérifiée aussitôt, et l'IA ne sert que sur demande, exercice par exercice.


79 - **La liste des sujets.**

**Décidé** : la page Sujets liste des sujets, avec leurs passations par classe en dessous.


80 - **L'ancien assistant.**

**Décidé** : le nouvel assistant passe derrière un interrupteur. L'ancien est retiré en une fois, avec `ExercisePicker`, `packEngine` et `deriveSelection`.


---

## N. Les limites et les risques de casse

81 - ⚠️ **Tenir dans les pages.**

**Décidé** : le nombre de pages fixe le plan, et la durée en découle. Le modèle écrit d'abord les cartes encombrantes, les plus hautes, puis les petites cartes en dernier, d'après la place qui reste. Ainsi, aucune place n'est perdue, et aucun exercice n'est réécrit seulement pour la mise en page.

**À noter : le modèle ne connaît pas la hauteur imprimée d'une carte. C'est le rendu qui la donne.** D'où ce déroulé :
1. **Premier appel** : les grandes cartes, par exemple la situation et les composites.
2. Le script les **rend** et mesure la place restante, page par page, en millimètres.
3. Le script comble d'abord ce qui reste avec de petites cartes de la **banque**, dans l'ordre de la décision 15.
4. **Second appel**, seulement si la place restante le justifie : de petites cartes écrites pour cette place, par exemple « 38 mm sur la page 1, 2 cartes de Computer Vision ». Le script donne la hauteur en lignes, que le modèle sait estimer.
5. Un petit dépassement se règle par le script, en resserrant les zones de réponse, sans aucun appel.

Avec des guides et des niveaux, la place restante change d'un élève à l'autre. On la calcule sur la copie la plus chargée : l'élève le plus guidé du niveau le plus bas. Chez les autres, les petites cartes de la banque comblent le reste.


82 - **Recréer et réutiliser.**

**Décidé** : le sujet, ses paramètres et son plan sont enregistrés. Recréer un sujet tire de nouveaux jeux de valeurs, sans appel au modèle.


83 - **Absents et copies tardives.**

**Décidé** : on ne fait rien de plus. La copie tardive existante suffit.


84 - **Un exercice qui échoue.**

**Décidé** : il est remplacé par le meilleur candidat de la banque, ou son emplacement est retiré, et l'aperçu le signale. Le sujet n'est jamais bloqué. L'IA peut aussi écrire un autre exercice à la place.

**À noter** : je propose une seule tentative de remplacement par l'IA. Si elle échoue encore, on applique la banque ou le retrait, pour qu'un exercice difficile ne vide pas le quota.


85 - **Les contrôles de qualité, et leur coût.**

**Décidé** : le goldfish (une jumelle par sujet) et le relecteur portent **seulement sur les exercices nouveaux, adaptés ou retouchés**, en un passage par sujet, sur ton abonnement.


86 - **La continuité du suivi des élèves.**

**Décidé** : les nouvelles versions gardent leur lignée de famille, et l'étiquetage par compétence fine ne change pas.


87 - **Le code de la forge dans l'application.**

**Décidé** :
- le cœur de `agents/forge/` passe dans `backend/app/services/forge/`, appelé par un orchestrateur sans boucle agentique, sur le Mac comme dans le conteneur `ia` du NAS ;
- `agents/forge/` ne garde que les consignes et `forge lecon` ;
- `AGENTS.md` est mis à jour.


88 - **Le pilote.**

**Décidé** : tout implémenter d'un coup.

**À noter** : « d'un coup » vaut pour la livraison, pas pour l'ordre du travail. Je propose de coder dans cet ordre, sans livrer entre les étapes :
1. les pièges du moteur ;
2. l'entité Sujet et le stockage, un fichier par sujet ;
3. l'orchestrateur et les trois moteurs ;
4. l'assistant ;
5. les types ;
6. les supports ;
7. la publication dans git ;
8. le conteneur `ia` du NAS.

Les tests doivent passer à chaque étape. Le tout reste derrière l'interrupteur de la décision 80 jusqu'à ton feu vert. Le NAS ne peut recevoir le conteneur `ia` qu'après l'ajout de mémoire (décision 10).


---

## Ce qui reste à régler hors du code

- **10** : ajouter une barrette de mémoire au NAS. Sans elle, les moteurs ne doivent pas tourner sur le NAS.
- **22** : créer le dépôt de données privé (`kironina-banque`) et une clé d'écriture limitée à ce dépôt pour le NAS.
- **9** : se connecter aux trois fournisseurs (Opus, Sol, Argon) sur le Mac et sur le NAS, et noter la date d'expiration de chaque jeton.
- **23** et **33** : faut-il « Contrôle » par défaut pour la Remédiation aussi ?
- **35** : la répartition entre les modes, 60 % de Computer Vision (mesuré dans la banque) ou 50 % ?


---

## Implémentation (2026-12-03)

**Où est le code.**
- `backend/app/services/sujets/` :
  - `catalog.py` : types, modes, gabarits ;
  - `planner.py` : plan par script, banque d'abord ;
  - `ia.py` : Opus, Sol, Argon, bascule et pause de quota ;
  - `writer.py` : écriture par la forge en un appel, réparations ciblées, check, rendu, goldfish, relecture, brouillons ;
  - `worker.py` : file commune, deux passes, reprise ;
  - `service.py` : aperçu, retouches revérifiées, fuites, sujets prêts, validation ;
  - `bank.py` : un fichier par sujet, semis au démarrage, poussée git ;
  - `assemble.py` : une passation par classe.
- `backend/app/routers/sujets.py` : routes `/api/sujets`.
- `backend/app/data/gabarits/` : BEPC et bac ivoiriens, brevet et bac français.
- `frontend/src/pages/sujets/` : l'assistant en 5 étapes, l'aperçu avec sa barre latérale, le bloc des guides.
- `frontend/src/components/SujetsAdminSection.tsx` : l'interrupteur et l'état des moteurs.
- Le modèle `Sujet` et `Assessment.sujet_id`.

**Ce qui change hors de l'assistant.**
- La génération accepte 2 à 5 niveaux (bandes 1-10), les répartitions faites à la main et l'anti-triche coupé.
- Pour les sujets de l'assistant seulement, un même guide n'est imprimé qu'une fois par copie.
- La forge range les quotas de lot en réserves quand le run vient d'un sujet.
- `AGENTS.md` : la commande de production de cartes est retirée.

**Vérifié.**
- 18 tests dédiés (`backend/tests/test_sujets.py`), et toute la suite du backend.
- Le parcours de l'interface dans un navigateur, sur une copie de la base.
- Deux sujets réels écrits par Opus sur une copie de la base (CI 3e, leçon E1). Premier appel : 65 s, 30 700 tokens de contexte mis en cache, 7 000 tokens produits.
- La reprise après coupure, la réparation ciblée, et l'écart d'une carte bloquée deux fois par le relecteur, remplacée par la banque.

**Pas fait, ou pas vérifiable ici.**
- **NAS** (décision 10) :
  - la barrette de mémoire ;
  - le conteneur `ia` ;
  - l'installation et la connexion des trois lignes de commande ;
  - la forge dans l'image Docker : l'image ne contient que `backend/`, et `MATHPRINT_FORGE_DIR` doit pointer vers une copie de `agents/forge`.
- **Codex (Sol) et Gemini (Argon)** : codés, mais non installés sur le Mac, donc jamais essayés. L'identifiant « gemini-argon » est à confirmer.
- **Dépôt de données git** (décision 22) : le code pousse si `MATHPRINT_BANQUE_DIR` est un dépôt git. Le dépôt privé `kironina-banque` reste à créer. `ship.sh` ne vérifie pas encore la file « à pousser ».
- **Supports longs sur feuille annexe** (décision 58) : non faits. Un support court passe par l'énoncé d'un composite.
- **Figures** : l'assistant demande des cartes sans nouvelle figure.
- **« Essayer comme un élève »** : il montre la réponse attendue et le message prévu sous la carte, pas encore la surimpression exacte de la correction.
- **Retouches** : elles relancent le rendu de toutes les cartes du run, ce qui prend quelques secondes, pas « moins d'une seconde ».

**Revue du 2026-12-04.**
- Corrigé :
  - le barème bouclait sans fin quand la base était trop petite pour le nombre de cartes (12 cartes sur 5) ;
  - une situation (composite) pouvait remplir un petit emplacement et faire déborder la page ;
  - une réécriture « Demander à l'IA » qui échouait, ou qu'un redémarrage interrompait, laissait la carte vide : la carte d'avant revient désormais ;
  - à la reprise après une coupure, le comblement était ajouté une seconde fois au plan ;
  - la validation publiait le sujet avant de vérifier les classes, et un sujet sans enseignement restait publié sans copie, puis n'était plus validable ;
  - un sujet en échec ne pouvait plus être relancé : route `POST /api/sujets/{id}/retry` et bouton « Relancer la rédaction » ;
  - la matière du sujet est celle que le professeur enseigne dans la classe, et non la première trouvée ;
  - la colonne « Banque » de l'étape Contenu ne compte plus Indigo, que l'assistant n'utilise pas ;
  - les dates de passation (décision 63) sont demandées à la validation et enregistrées ;
  - un sujet prêt repris garde la forme de son plan (pages, modes, versions).
- Interface : chaque étape tient dans la fenêtre, sans faire défiler la page. Seules les listes longues par nature (compétences, cartes de l'aperçu) défilent dans leur cadre. La barre des étapes passe dans l'en-tête, chaque type a son schéma de page, le plan a sa colonne « Ce que vous obtiendrez », et l'aperçu range les cartes en colonnes, comme sur la feuille imprimée. Les formats et les points sont écrits pour le professeur (« Tableau à remplir », « 2,5 »).
