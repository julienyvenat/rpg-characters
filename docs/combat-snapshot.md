# Paramètres de combat — contrat 1

`GET /api/v1/characters/{uuid}` et MCP `get_character(ident=uuid)` exposent
`combat` dans la fiche complète. La projection publique des autres joueurs ne
l'expose jamais. Les droits et vérifications courantes de campagne restent ceux
de la fiche : propriétaire, MJ humain, service MJ alloué et `characters:read`.

`schema_version` est la chaîne `"1"`. `initiative_bonus` est un entier signé,
`walk_speed_ft` un nombre fini positif ou nul, en pieds. `armor_class` (ajout
YVE-537, même version : un champ de plus) est la CA de `armor.py` (YVE-325) :
armure et bouclier portés, sinon la meilleure formule sans armure ; `null` avec
`unavailable.armor_class` (`game_state_not_initialized`,
`unsupported_equipped_item`…). Elle ne dépend pas de la couverture de classes
ci-dessous. Chaque champ peut être
`null` ; `unavailable.<champ>` contient alors son code. Aucun zéro de secours.
`character_version` est la version de la fiche lue ; `edition_id` son édition.
`catalog.version`, `catalog.sha256` et `catalog.source_hashes` identifient le
catalogue immuable effectivement adopté par cette fiche. `sources` contient
les références rules et pages anglaises, les chemins numériques consommés, la
licence et l'attribution originale. Les noms traduits ne participent au calcul.

Cette version couvre les mono-classes fighter/wizard niveaux 1 et 2 et toutes
les autres classes du SRD au niveau 1 (YVE-537 : aucune capacité de niveau 1 ne
change l'initiative ni la vitesse de marche), sans sous-classe. Il s'agit d'une limite de couverture revue, pas d'une règle de jeu.
Les scores sont les scores effectifs de la progression validée, avec les
increases réellement choisis ; les modificateurs et la maîtrise proviennent du
catalogue épinglé. Alert ajoute la maîtrise seulement si ce don est réellement
présent et si son effet est déclaré par le catalogue. La vitesse vient de
l'espèce du catalogue ; les choix déclarés, par exemple wood_elf, s'y appliquent.
Les dons d'origine et les effets numériques déjà revus de `feat_effects` sont
couverts pour ces deux paramètres. Les autres dons, classes, niveaux,
multiclasses et sous-classes rendent les paramètres indisponibles plutôt que de
présumer l'absence d'effets passifs.

Les conditions actives ne sont pas interprétées : présence de condition =>
`unsupported_condition_effects`. Une armure lourde équipée dont la Force
demandée (`strength_requirement`) dépasse la Force du personnage rend seulement
la vitesse indisponible (`unsupported_armor_movement_effects`), car le catalogue
n'exprime pas sa pénalité de mouvement ; assez fort, la vitesse ne change pas. HP à zéro =>
`character_incapacitated`. L'épuisement est calculable avec le catalogue 1.3.1 :
pénalité d20 et vitesse par niveau, bornage de la vitesse à zéro, mort =>
`character_dead`. Sans règle épinglée, `missing_exhaustion_rule`.

Le paramètre est effectif dans ce périmètre déclaré : aucun effet actif de
sort/objet, transformation, encombrement contextuel ou mode de déplacement autre
que la marche n'est exécuté. Aucun avantage d'initiative, échange Alert, lancer,
budget de déplacement, position ou tour n'est calculé. Un consommateur ne peut
pas annoncer une conformité exhaustive D&D à partir de ces paramètres. Il doit
valider les capacités et refuser un paramètre `null` avant tout lancer.

La projection est recalculée à chaque lecture complète depuis l'unique fiche
persistée ; aucun deuxième état `combat` n'est enregistré ni modifiable par le
client. Création, modification des choix, progression, état, métadonnées et
restauration se reflètent à la lecture suivante. La restauration de fiche
conserve les dettes d'état de jeu conformément au contrat existant ; elle ne
soigne pas l'épuisement. La réouverture du service relit les mêmes données et le
même catalogue épinglé en cache.

`CHARACTERS_MECHANICS_VERSION=1.2.0` reste le défaut. La valeur explicite
`1.3.1` adopte les règles d'état/épuisement pour les nouvelles créations. Aucune
fiche existante ne change de version ou de hash lors d'un changement de config.

Autres codes d'indisponibilité : `unsupported_character_adapter`,
`unsupported_class_effects`, `unsupported_feat_effects`,
`missing_initiative_rule`, `missing_alert_rule`, `missing_walk_speed_rule`.
Une incohérence de catalogue adopté produit une erreur contrôlée de la façade,
pas un calcul avec un autre catalogue.

## Preuve reproductible

`.venv/bin/pytest -q tests/test_combat.py tests/test_combat_real_services.py`

Le second test lance le vrai service rules dans son environnement, avec son
catalogue livré, et utilise le vrai hub : émission JWT, JWKS, compte actif,
appartenance courante, allocation de `service/table` et révocation. Le personnage
est créé via POST puis lu via REST et le vrai endpoint MCP. L'oracle attendu est
indépendant : DEX14 => +2, Alert => maîtrise +2, initiative +4 ; Goliath => 35ft.
Aucune initiative, vitesse ou donnée dérivée n'est injectée.

Une frontière reste explicite dans cette preuve initiale : existence de l'univers
codex remplacée par un validateur de test (hors périmètre hub/rules). Depuis le
ticket14, le rattachement est réalisé par la création API avec `campaign_ref`,
sans seed SQL. La preuve complémentaire `tests/test_campaigns_real.py` couvre
le vrai codex, ses grants, le rattachement, l'assignation hub et la présence.

## DTO réel pour table06

L'objet ci-dessous provient du GET réel du test, sans identifiant privé. Le
hash du catalogue et les attributions sont conservés à l'identique.

```json
{
  "schema_version": "1",
  "initiative_bonus": 4,
  "walk_speed_ft": 35,
  "armor_class": null,
  "unavailable": {
    "initiative_bonus": null,
    "walk_speed_ft": null,
    "armor_class": "game_state_not_initialized"
  },
  "edition_id": "dnd5e-srd-5.2.1",
  "character_version": 1,
  "catalog": {
    "version": "1.2.0",
    "sha256": "949fc17e475d821ac2d51e86c2465c4caeeffc92c7f40bec1fa8588b9d390390",
    "source_hashes": {
      "en": "8974902d109d6e63672d7c490bde9ccf052410503d9cfa768237154fbc5e3d87",
      "fr": "480604d949a3bb77f639cf31c1e9e1e7ebb04ae481d943db662ba546828d94bf"
    }
  },
  "capabilities": {
    "scope": "effective_passive_parameters_within_reviewed_coverage",
    "class_levels": {
      "class/barbarian": [1],
      "class/bard": [1],
      "class/cleric": [1],
      "class/druid": [1],
      "class/monk": [1],
      "class/paladin": [1],
      "class/ranger": [1],
      "class/rogue": [1],
      "class/sorcerer": [1],
      "class/warlock": [1],
      "class/fighter": [1, 2],
      "class/wizard": [1, 2]
    },
    "multiclass": false,
    "subclass_effects": false,
    "active_spell_item_effects": false,
    "conditions": false,
    "exhaustion": false,
    "initiative_roll": false,
    "initiative_advantage": false,
    "movement_budget": false
  },
  "sources": {
    "references": [
      {
        "ref": "species/goliath",
        "page": 85
      },
      {
        "ref": "class/fighter",
        "page": 47
      },
      {
        "ref": "feat/alert",
        "page": 87
      },
      {
        "ref": "feat/archery",
        "page": 87
      }
    ],
    "rules": [
      "rules.ability_modifiers",
      "rules.feat_effects.feat/alert",
      "rules.proficiency_by_level",
      "entities.species/goliath.data.speed"
    ],
    "license": "CC-BY-4.0",
    "attribution": "This work includes material from the System Reference Document 5.2.1 (\u201cSRD 5.2.1\u201d) by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License, available at https://creativecommons.org/licenses/by/4.0/legalcode."
  }
}
```
