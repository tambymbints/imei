# IMEI Control

Application locale de gestion des équipements GPS et des cartes SIM. Elle permet
de préparer des lots, retrouver un équipement à la douchette, gérer le stock de
SIM et suivre l’activité depuis le tableau de bord.

## Démarrage

Prérequis : Python 3.10 ou supérieur.

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python main.py
```

L’application écoute sur le port `8080` par défaut. La variable d’environnement
`PORT` permet de le modifier. Ouvrir ensuite `http://localhost:8080/`.

La base SQLite utilisée par défaut est `data/produits.db`. Pour choisir un autre
fichier de base, définir `IMEI_DB_PATH` avant le démarrage.

```bash
IMEI_DB_PATH=/chemin/vers/produits.db PORT=8080 venv/bin/python main.py
```

Les dépendances Python sont déclarées dans [requirements.txt](./requirements.txt).
Le contrôle de syntaxe peut être exécuté avec :

```bash
venv/bin/python -m py_compile app.py main.py utils.py
```

## Règles métier

### Identifiants des équipements

- Un identifiant d’équipement est accepté s’il contient exactement **10 chiffres
  (numéro de série / S/N)** ou **15 chiffres (IMEI)** après normalisation.
- Les zéros initiaux sont conservés : les identifiants sont stockés et comparés
  comme du texte, jamais comme des nombres. Pour compatibilité avec les
  anciennes données, la colonne de base s’appelle `imei`, y compris pour un S/N.
- Les scans sont normalisés selon la disposition choisie pour la douchette.
  Le mode QWERTY applique le mapping clavier intégré ci-dessous ; le mode AZERTY
  lit les chiffres directement. Les espaces en début et fin de scan sont ignorés.
  Le mapping transforme les caractères suivants en chiffres :

  | Caractères scannés | Chiffre |
  | --- | --- |
  | `!` | `1` |
  | `@`, `"`, `{`, `é` | `2` |
  | `#`, `[` | `3` |
  | `$` | `4` |
  | `%` | `5` |
  | `^`, `-` | `6` |
  | `&`, `'`, `è` | `7` |
  | `*`, `_` | `8` |
  | `(`, `ç` | `9` |
  | `)`, `~`, `` ` ``, `°`, `à` | `0` |
- Un identifiant ne peut apparaître qu’une seule fois dans l’inventaire.
  Un doublon dans un lot ou dans l’inventaire est refusé.
- Dans **Scanner**, un IMEI ou un S/N affiche son numéro d’étiquette, sa SIM
  associée (numéro et ICCID si connu), son lot et son compteur de vérifications.
  Chaque scan réussi d’équipement met à jour la date du dernier scan et
  incrémente ce compteur.
- Scanner un ICCID affiche le numéro de téléphone et, si la SIM est associée, le
  GPS correspondant. Une carte sans GPS affiche clairement qu’elle n’est pas
  associée. La recherche d’un ICCID ne modifie aucune fiche et ne crée pas de
  lien.
- Un identifiant inconnu n’est pas ajouté automatiquement à l’inventaire :
  il faut d’abord l’ajouter à un lot.
- La normalisation ne vérifie pas le chiffre de contrôle IMEI ; elle contrôle
  uniquement le nombre de chiffres après normalisation.
- L’import de l’ancienne base produits est tenté au démarrage uniquement si
  l’inventaire courant est vide et si le fichier historique attendu est présent.
  Seuls les identifiants de 10 ou 15 chiffres sont importés.

### Lots d’équipements GPS

- Un lot peut recevoir un nom ; à défaut, le nom « Lot sans nom » est utilisé.
- Le code de départ doit contenir au moins une séquence de chiffres, par exemple
  `GPS0001`. Cette séquence est incrémentée pour attribuer les numéros
  d’étiquette en conservant le remplissage par zéros.
- Les équipements du lot sont triés par identifiant avant attribution des
  étiquettes. Le premier reçoit le code de départ, le suivant le code incrémenté.
- Les identifiants peuvent être scannés un à un dans la zone de scan. Le champ
  reste prêt pour le scan suivant ; un identifiant invalide, déjà présent dans
  le lot ou déjà enregistré est signalé et n’est pas ajouté.
- Les SIM sont facultatives pendant la préparation du lot. Si des numéros de
  SIM sont renseignés, ils doivent être uniques dans le lot et ne pas être déjà
  attribués à un autre équipement.

### Gestion du stock de SIM

- Une carte SIM peut être enregistrée avec son **ICCID**, son **numéro de
  téléphone**, ou les deux. Au moins l’un de ces deux identifiants est requis.
- L’ICCID est composé uniquement de chiffres. Le programme ne fixe pas de
  longueur particulière pour l’ICCID.
- Les ICCID connus sont ajoutés dans **Gestion SIM** en scannant les cartes
  l’une après l’autre. Chaque scan rejoint une liste temporaire ; le bouton
  **Enregistrer le lot de SIM** enregistre ensuite le lot complet sans numéro
  de téléphone.
- Les ICCID répétés dans le lot sont ajoutés une seule fois. Les ICCID déjà
  présents sont ignorés et comptés parmi les doublons signalés.
- Les numéros de téléphone et les ICCID sont uniques dans le stock SIM.
- Le compteur **SIM en stock** du tableau de bord ouvre directement la vue
  **En stock** de Gestion SIM : cartes non liées à un GPS et non réservées à un
  swap en attente. Le tableau de bord détaille ce total en cartes vierges, lignes
  à remplacer et lignes actives sans GPS. Les cartes vierges sont incluses ;
  les archives ne le sont pas.
- Toutes les cartes du tableau de bord sont des raccourcis : elles ouvrent
  l’inventaire filtré, la liste SIM, ou le détail des lots selon l’indicateur.
- Dans la liste SIM, plusieurs cartes peuvent être sélectionnées pour appliquer
  un même état. L’état doit être valide pour toutes les cartes sélectionnées :
  Active/À remplacer exige un numéro ; Carte vierge exige un ICCID et aucun
  numéro. La suppression groupée est atomique et refusée si une SIM est liée à
  un GPS ou impliquée dans une demande opérateur en attente.
- Pour modifier plusieurs fiches SIM, changez leurs numéros, ICCID ou états
  directement dans les lignes. À partir de deux fiches modifiées, les boutons
  **Enregistrer** de ces lignes sont remplacés par **Enregistrer les N SIM** ;
  aucune case à cocher n’est requise. L’aperçu précède une validation atomique
  qui conserve les mêmes règles métier et ajoute une entrée d’historique pour
  chaque fiche modifiée.
- Dans l’inventaire, choisissez une SIM dans la ligne de chaque GPS sans
  association. Dans Gestion SIM, choisissez plutôt un GPS dans la ligne de
  chaque SIM active sans GPS. Dès deux paires GPS/SIM préparées, les boutons
  par ligne sont remplacés par une action groupée avec aperçu ; aucune case à
  cocher n’est requise. Chaque SIM et chaque GPS choisi est retiré des menus
  des autres lignes. Le serveur revalide tout le lot dans une transaction avant
  d’enregistrer la moindre association ; les GPS déjà associés, SIM
  indisponibles, répétées, réservées ou déjà liées font échouer le lot entier.
- Quand le numéro de téléphone d’une SIM est disponible, il peut être saisi ou
  modifié dans la liste de **Gestion SIM**. Le numéro peut rester vide tant que
  la SIM n’est pas connue ou attribuée.
- Le cycle de vie est : **Carte vierge** → **Active** → éventuellement
  **Ligne à remplacer** → **En attente opérateur** (état temporaire affiché tant
  qu’une demande existe) → **Active** sur la nouvelle carte après confirmation.
  Après confirmation, le numéro reste actif sur le nouvel ICCID ; seule
  l’ancienne carte physique est retirée et apparaît dans **Archives**.
- Une **Carte vierge** a obligatoirement un ICCID, aucun numéro et aucun GPS.
  Une ligne **Active** a un numéro ; son ICCID peut être inconnu. **Ligne à
  remplacer** exige aussi un numéro et peut rester associée à son GPS pendant
  la validation opérateur.
- Une ancienne carte archivée ne peut pas être réactivée, associée à un GPS,
  modifiée ou supprimée. Après un swap, la liste indique que son numéro a été
  transféré à la nouvelle carte. Elle est masquée de la vue **En stock** pour
  éviter de confondre la ligne active avec son ancienne carte. Dans **Archives**,
  l’ancien numéro et l’ICCID connu restent visibles ; si l’ICCID n’était pas
  renseigné, la fiche l’indique clairement.
- L’ICCID peut être renseigné plus tard s’il était inconnu. Une carte déjà
  identifiée par un ICCID ne peut être remplacée que par l’action de swap.
- Les ICCID d’un CSV opérateur peuvent compléter les SIM dont le numéro est
  connu mais l’ICCID manquant. L’import attend les colonnes `phone` et `iccid`,
  ignore espaces et signes de ponctuation des numéros, et commence par
  présenter les correspondances. Seules les SIM sans ICCID sont modifiées ;
  les ICCID déjà présents, doublons, conflits et lignes sans correspondance
  sont exclus. L’application du lot revalide l’aperçu et enregistre toutes les
  modifications avec leur historique dans une transaction atomique.
- Un remplacement se fait en deux temps : choisir une carte vierge pour une
  ligne marquée **À remplacer** prépare une paire téléphone + nouvel ICCID,
  sans modifier la SIM active ni son GPS. Les paires en attente peuvent être
  copiées pour l’opérateur, dans l’ordre ICCID/téléphone ou téléphone/ICCID,
  avec une tabulation entre les deux valeurs.
- Plusieurs swaps peuvent être préparés ensemble : sélectionnez uniquement des
  lignes **À remplacer**, choisissez une carte vierge distincte pour chacune,
  puis vérifiez l’aperçu avant une confirmation unique. Le serveur valide et
  crée toutes les demandes en attente dans une transaction atomique ; la
  préparation ne confirme jamais le swap opérateur.
- Pendant l’attente, la liste affiche les valeurs futures dans les champs
  grisés : le nouvel ICCID sur la fiche de la ligne, et le numéro sur la fiche
  de la carte vierge. C’est une prévisualisation uniquement, clairement
  indiquée comme telle ; les fiches en base ne changent pas avant confirmation.
- La nouvelle carte ne remplace l’ancienne qu’après confirmation manuelle de
  la validation opérateur. À la confirmation, l’ancienne fiche est conservée
  **Hors service** et la fiche de la carte vierge devient **Active** avec le
  même numéro ; l’association au GPS reste liée à ce numéro. Une demande
  erronée peut être annulée : l’aperçu disparaît et les deux fiches reviennent
  aux valeurs d’avant la préparation.
- Une SIM sans numéro est enregistrée dans le stock, mais ne peut pas encore
  être liée à un équipement : l’association équipement-SIM s’effectue par le
  numéro de téléphone dans l’inventaire.
- Un numéro de SIM ne peut être associé qu’à un seul équipement à la fois.
  Modifier le numéro d’une SIM met à jour son association existante.
- Dans **Gestion SIM**, seuls les GPS sans SIM sont proposés pour une nouvelle
  association. Le GPS déjà associé reste affiché sur sa ligne et peut être
  désassocié depuis celle-ci.
- Dans **Inventaire**, seuls les numéros de ligne actifs non attribués, ainsi
  que la ligne active déjà attribuée à ce GPS, apparaissent dans le menu SIM.
  Les cartes vierges ICCID-seul et les SIM hors service ne sont jamais des
  choix d’association. Une ancienne association incohérente est signalée et
  doit être retirée avant de choisir une ligne active.
- Si un numéro de SIM est saisi directement dans l’inventaire et n’existe pas
  encore dans le stock, une fiche SIM est créée automatiquement. Retirer la SIM
  d’un équipement la rend disponible dans le stock ; supprimer l’équipement ne
  supprime pas sa fiche SIM.
- Une SIM associée à un équipement ne peut pas être déclarée vierge ou hors
  service avant d’avoir été retirée du GPS. Il faut d’abord retirer
  explicitement l’association.
- Toute création, modification, changement d’état, association/retrait GPS,
  préparation/annulation/confirmation de swap et mise hors service ajoute un
  événement au journal de la SIM avec la date, les valeurs avant/après, le GPS
  concerné et le nom d’opérateur saisi dans l’interface. Le nom est enregistré
  dans ce navigateur et n’est pas une authentification ; l’application ne
  vérifie pas l’identité de l’opérateur.
- Les événements de swap déjà présents sont importés dans le journal lors de
  la migration. Les autres opérations antérieures à l’activation du journal ne
  peuvent pas être reconstituées.
- Une SIM qui possède un historique ne peut plus être supprimée physiquement :
  utilisez **Retirer** pour la passer **Hors service**. La suppression reste
  possible uniquement pour une fiche sans historique, non liée et sans demande
  opérateur en attente.
- Au démarrage, les numéros SIM déjà renseignés dans l’inventaire sont ajoutés
  au stock SIM s’ils n’y figurent pas encore. Les anciennes bases où le numéro
  était obligatoire sont migrées vers un schéma qui accepte les cartes sans
  numéro.
- Dans la gestion du stock, le numéro de téléphone et l’ICCID peuvent être
  modifiés, mais au moins l’un des deux doit rester renseigné pour une carte
  non retirée. Un ICCID non vide doit contenir uniquement des chiffres.

### Inventaire et tableau de bord

- L’inventaire affiche les équipements, les étiquettes, les numéros de SIM, les
  lots et le dernier scan. La recherche couvre l’identifiant, le numéro
  d’étiquette et le numéro de SIM.
- L’écran demande jusqu’à 500 équipements par requête ; l’API accepte une limite
  comprise entre 1 et 500 (100 par défaut).
- Les indicateurs du tableau de bord sont calculés depuis la base :
  - équipements enregistrés et lots préparés ;
  - équipements avec SIM associée et équipements sans SIM ;
  - SIM enregistrées au total, SIM disponibles (non affectées, hors service
    exclues) et SIM en stock sans numéro (hors service exclues) ;
  - équipements ayant déjà été scannés et dernier équipement vérifié.
- Le fichier Excel exporte les équipements, leurs étiquettes, leur numéro de
  SIM, leur lot, leur modèle, leur remarque et leurs dates. L’ICCID n’est pas
  inclus dans cet export.

## Principales adresses

- `/` : interface Scanner, Préparer un lot, Inventaire et Gestion SIM.
- `/sim` : accès direct à l’écran de gestion des SIM.
- `/swaps` : demandes de remplacement SIM en attente et historique confirmé.
- `/api/healthz` : contrôle de disponibilité du service.
- `/api/dashboard` : indicateurs du tableau de bord.
- `/api/inventory` : inventaire et recherche.
- `/api/lots` (`GET`, `POST`) et `/api/lots/scan` (`POST`) : consultation,
  création et contrôle des lots d’équipements GPS.
- `/api/equipment` (`POST`) : ajout direct d’un équipement avec un identifiant
  valide ; `/api/equipment/<id>` (`DELETE`) supprime un équipement.
- `/api/scan` : vérification d’un identifiant d’équipement.
- `/api/sim` : liste ou ajout d’une SIM ; `PATCH` sur `/api/sim/<id>` modifie
  ou met hors service une SIM. `GET /api/sim/<id>/history` retourne son journal.
  `DELETE` n’est accepté que pour une fiche sans historique, non liée et sans
  demande en attente.
- `/api/sim/bulk` : enregistrement en lot d’ICCID seuls.
- `/api/sim/bulk/status` applique un état à plusieurs SIM sélectionnées ;
  `/api/sim/bulk/delete` supprime plusieurs SIM disponibles en une fois.
- `/api/sim/bulk/update` enregistre atomiquement plusieurs fiches SIM après
  validation complète.
- `/api/sim/swaps/bulk` prépare plusieurs paires de remplacement en une
  transaction atomique après validation opérateur manuelle.
- `/api/sim/<id>/swap` prépare une paire sans remplacer la SIM active ;
  `/api/sim/swap-requests` liste les paires à envoyer à l’opérateur.
- `/api/sim/swap-requests/<id>/confirm` finalise un remplacement après la
  validation opérateur ; `DELETE /api/sim/swap-requests/<id>` annule une
  préparation en attente.
- `/api/equipment/<id>/sim` : association ou retrait d’une SIM sur un
  équipement.
- `/api/equipment/sims/bulk` : associe un lot de paires GPS/SIM après
  validation complète et atomique.
- `/api/export.xlsx` : export de l’inventaire.

## Données et sauvegardes

La base active et la sauvegarde présentes dans `data/` sont des fichiers de
données, pas des artefacts de compilation ; elles ne doivent pas être supprimées
lors d’un nettoyage de fichiers temporaires. Faire une copie de la base avant
toute opération manuelle de maintenance.

Les fichiers `__pycache__/`, les fichiers Python compilés et `.tsbuildinfo` sont
des artefacts générés et ne sont pas nécessaires à l’exécution de l’application.
