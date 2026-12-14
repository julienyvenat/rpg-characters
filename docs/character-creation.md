# Création guidée (ticket 04)

`core.creation.CreationGuide(snapshot, lang)` vérifie des choix SRD au niveau 1,
mono-classe, sur le catalogue adopté explicitement en version **1.1.0**.
Aucun texte de règle ni dépôt rules adjacent n'est chargé au runtime.

```python
from rpg_characters.core.creation import CreationGuide
from rpg_characters.core.creation_rolls import AbilityRolls
from rpg_characters.core.mechanics import CREATION_VERSION, get_mechanics

snapshot = get_mechanics(client, lang="fr", version=CREATION_VERSION)
guide = CreationGuide(snapshot, "fr", rolls=AbilityRolls(engine), owner=authenticated_sub)
options = guide.options()
# Si le joueur choisit les jets : génération et sauvegarde côté serveur.
roll = guide.generate_rolls()
# Le joueur affecte roll["scores"] aux six caractéristiques et envoie roll_id.
result = guide.finalize(choices)
```

`owner` provient du contexte d'authentification du serveur. Il ne fait pas
partie du corps `choices`. Les jets utilisent `secrets`, persistent dans
`AbilityRoll`, expirent après 24 heures et restent liés au joueur et au hash
du catalogue. Une instance recréée du service retrouve le jet dans la même
base. Les dés fournis par le joueur sont refusés ; seule une permutation des
six totaux sauvegardés est admise. L'intégration aux routes et la persistance
de personnages appartiennent au ticket 07 ; ce ticket fournit les services.

`options()` expose les cinq étapes, `creation`, les paramètres de tableau
standard et achat de points, les libellés du snapshot, le périmètre et la
provenance. Chaque groupe de choix du catalogue contient les identifiants
admis, le nombre, les dépendances et les pages sources. Les choix ne sont pas
reconstruits depuis les libellés traduits.

`CompleteCreationChoices` définit le corps strict :

- `class_ref`, `species_ref`, `background_ref`, `size`, `class_skills` ;
- `ability_method`, `base_abilities`, `background_increases`, `roll_id` optionnel ;
- `languages` : deux langues standard distinctes, en plus du Commun accordé ;
- `species_choices`, `background_choices`, `class_choices` : dictionnaires de
  groupes vers listes d'identifiants, y compris les choix uniques ;
- `feats` : instances `{ref, choices, spells}`, avec listes et groupes du
  catalogue ; le don d'historique et le don humain doivent être présents ;
- `spells` : tous les groupes de classe, sauf `always_prepared` accordé par le
  serveur ; grimoire obligatoire pour le magicien ;
- `equipment_alternatives` : clés `class` et `background`, alternatives A/B/C
  autorisées par chaque source ; `equipment_choices` fournit les groupes
  requis du lot, par source ;
- `purchases` optionnel : `{ref, units}` en unités de vente du catalogue.

Le validateur contrôle les nombres et doublons, les listes de sorts, le
nombre de tours de magie dépendant de l'ordre, le sous-ensemble du grimoire,
l'expertise parmi les compétences réellement maîtrisées, les prérequis du
pacte du tome et les exclusions de sorts déjà préparés. Il vérifie aussi les
dons répétés, la liste d'Initiation à la magie imposée par l'historique, les
langues déjà accordées, les outils liés au lot, les variantes d'objets et
le budget d'achat en cuivre. Les variantes de symboles sacrés issues de deux
sources sont conservées séparément ; une unité d'achat de flèches contient
20 flèches. Le grimoire accordé est conservé dans `feature_items`.

`validate_choices(data)` renvoie les scores après augmentations, maîtrises,
langues, choix et avantages structurés, sorts, inventaire et monnaie restante,
ainsi que le corps validé et sa provenance. `finalize(data)` vérifie exactement
le même corps et ajoute `validation.finalized: true`. Cette sortie est un
résultat de création destiné au ticket 07, pas un DTO `DndSheet` accepté par
l'ancien calculateur. Les erreurs comportent un code stable, un chemin connu
et un message FR/EN ; aucune valeur rejetée ou clé inconnue n'est renvoyée.
Les types, listes et dictionnaires sont stricts et bornés.

La validation porte `creation_choices_validated: true` et son périmètre
explicite. `complete_character_creation` et `combat_effects_validated` restent
false : les effets arbitraires des dons, sorts, ressources et combats ne sont
pas exécutés par ce service. Le drapeau global du catalogue n'est pas modifié.

La version 1.0.0 reste épinglée pour `DndAdapter` et pour les appels historiques
à `get_mechanics` sans version. Les caches des deux versions sont séparés ;
une réponse d'une autre version est refusée. Un guide construit explicitement
avec 1.0.0 conserve les étapes partielles historiques et refuse `finalize`.
Aucune fiche existante n'est migrée automatiquement.

## Personnage prêt (démo de recette)

`POST /api/v1/characters/pregen` crée une fiche niveau 1 complète à partir d'un
seul profil, sans formulaire : le service calcule les choix sur son catalogue
épinglé (`core/pregens.py`), avec les premières options valides et le tableau
standard, puis suit exactement le chemin de `POST /api/v1/characters` (droits,
univers, campagne, reçu idempotent par `operation_id`).

```json
{"name": "Brunhild", "expected_version": 0, "operation_id": "<uuid>",
 "universe_ref": "codex:universe/cote-des-brumes", "campaign_ref": "campaign/…",
 "build": {"class_ref": "class/fighter", "species_ref": "species/dwarf",
           "background_ref": "background/soldier"}}
```

Une classe, une espèce ou un historique absent du catalogue donne 422. Les
choix sont recalculés à chaque appel : rejouer un `operation_id` après un
changement de catalogue épinglé donne 409 au lieu de la fiche déjà créée. Les
profils des personnages prêts de la démo viennent du paquet de démo du codex
(`GET /api/v1/demo`, champ `characters`) ; les quatre sont couverts par
`tests/test_pregens.py`. Le hub calcule encore lui-même ses choix
(`rpg_hub/core/pregens.py`) : il pourra appeler ce point d'entrée à la place.
