# Fiche calculée par le module de règles (Starfinder 2e, YVE-505)

CDC Systèmes de règles multiples (v1.0), SR-1 et SR-3. Code : `core/module_sheet.py`, `api/frontend_module.py`,
gabarits `new_module.html` et `module_sheet.html`.

La 5e garde son adaptateur et son catalogue épinglé (`character-mechanics`). Une autre édition dont le module de règles
fournit la facette `character_creation` (aujourd'hui Starfinder 2e, `sf2e-player-core`, module 1.1.0) reçoit une fiche
de **niveau 1** calculée par le service depuis cette facette et `abilities_skills`, lues à chaque création
(`RulesClient.creation_module`). Une édition sans cette facette garde la fiche en texte seul (R-4).

## Création

`POST /api/v1/characters` avec `edition_id` et `module_choices` (exclusif de `choices` et `text_sheet`) :

```json
{"ancestry_ref": "ancestry/human", "heritage_ref": "heritage/urbanite-human",
 "background_ref": "background/bounty-hunter", "class_ref": "class/soldier",
 "class_options": {"fightingStyle": "feature/bombard"}, "key_attribute": "con",
 "ancestry_boosts": ["con", "dex"], "background_boosts": ["con", "str"], "free_boosts": ["con", "dex", "wis", "str"],
 "skills": ["acrobatics", "athletics", "computers"], "ancestry_feat": "feat/adapted-augmentations",
 "class_feat": "feat/quick-swap", "armor_ref": "armor/carbon-skin", "weapons": []}
```

Le service refuse (422) tout choix que la facette ne permet pas : héritage d'une autre ascendance, une prime par groupe
et sans doublon dans une même source, attribut clé de la classe, quatre primes libres, maximum +4, options de classe,
nombre exact de compétences (supplémentaires de la classe + INT, plus une par compétence déjà qualifiée deux fois), dons
d'ascendance et de classe de la liste, prérequis `any_trained`. Une édition dont le module ne fournit pas la création :
422. La fiche est écrite avec `adapter_version = module-<version du module>` et `mechanics_sha256` = empreinte du module.

`POST /api/v1/characters/pregen` accepte pour ces éditions un profil `{class_ref, ancestry_ref, background_ref,
heritage_ref?}` : les choix sont les premiers permis, en préférant ce que le module calcule (`default_choices`).

Web : `/characters/new` d'une édition à module ouvre la création en deux étapes (ascendance, héritage, historique,
classe ; puis primes, options, compétences, dons, équipement, pré-remplis). Les noms viennent de la facette (anglais,
signalé), les libellés de la page de `abilities_skills` et `character_creation` dans la langue de la page.

## Fiche

`derived` : niveau, modificateurs de caractéristique, Perception, sauvegardes, PV, CA (armure portée, plafond de DEX,
rang de défense), vitesse (malus d'armure réduit de 5 pi si la FOR atteint celle de l'armure ; une armure sans valeur de
FOR n'allège rien), malus d'armure aux tests sur les compétences de FOR et de DEX tant que la FOR n'atteint pas celle de
l'armure (une armure flexible n'en donne pas en Acrobaties ni en Athlétisme ; un module qui ne le décrit pas rend les
compétences indisponibles), compétences et Connaissances (Lore) avec
rang et bonus, initiative (= la statistique que nomme la facette, Perception), aptitudes et dons accordés, noms anglais
(`names`), licence et attribution du module (`provenance`).

Une option dont l'effet n'est pas calculé par le module liste les statistiques qu'elle touche (`affects`). La valeur
touchée vaut alors `None` et `unavailable[statistique] = "uncomputed_effect"` (`*` : toutes) : la fiche affiche un tiret,
le MJ tranche à la table. Aucune valeur n'est inventée.

## Bloc `combat`

Format lu par la table (`schema_version` 1, voir `combat-snapshot.md`) : `initiative_bonus` et `walk_speed_ft` de la
fiche, `catalog` = version et empreinte du module, `sources` avec la licence ORC et l'attribution. Une initiative ou
une vitesse non calculée vaut `None`, avec `unavailable` : la table refuse alors de lancer le combat
(`insufficient_data`) au lieu de deviner.

## Ce qui reste à la 5e

État de jeu (PV courants, états, repos), jets (`/rolls`, `check-bonus`), contexte de règles, montée de niveau, retour
arrière, inventaire et effets de règles répondent 409 `module_sheet` sur ces fiches. Profil, portrait, campagne,
archivage, suite dans une autre campagne et PDF fonctionnent.
