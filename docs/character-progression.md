# Progression et historique (ticket 05)

Le catalogue **1.2.0** est adopté explicitement avec son hash
`949fc17e475d821ac2d51e86c2465c4caeeffc92c7f40bec1fa8588b9d390390`.
Les fiches historiques de calcul en 1.0.0 gardent leur adaptateur ; aucune
migration implicite vers un format de progression n'est effectuée.
Les données et helpers de sélection issus de rules14 sont copiés dans
`core/progression*.py` : aucun import de rpg-rules ni lecture de Markdown au runtime.
Le client récupère le catalogue uniquement par REST/MCP versionné et borné.

```python
from rpg_characters.core.mechanics import PROGRESSION_VERSION, get_mechanics
from rpg_characters.core.progression_history import ProgressionHistory

catalog = get_mechanics(client, lang="fr", version=PROGRESSION_VERSION)
store = ProgressionHistory(engine)
character_id = store.create(verified_principal, creation_choices, catalog,
                            name="Personnage", universe_ref="codex:universe/demo")
current = store.get(verified_principal, character_id)
updated = store.level_up(verified_principal, character_id, {
    "expected_version": current["version"],
    "operation_id": operation_uuid,
    "change": {"class_ref": "class/fighter", "choices": {},
               "weapon_mastery": selected_masteries},
}, catalog)
```

Le principal est fourni par le serveur d'identité, jamais par le corps joueur.
Les droits sont ceux du propriétaire humain (`characters:read`/`characters:write`).
La fraîcheur identité et l'autorisation de campagne relèvent de la façade07 :
ce service privé refuse les fiches de campagne et les états de jeu non validés.
Aucune route n'est exposée par ce ticket.

`create` finalise les choix du ticket04 avec le catalogue1.2.0 et produit
l'état serveur initial. Pour les jets, `CreationGuide` utilise `store.rolls`
et le `sub` du principal authentifié. Les dés persistent ; une création
nouvelle exige un jet non expiré. La revalidation d'une révision historique
retrouve les dés serveur avec le même propriétaire/hash, même après expiration,
sans autoriser leur réutilisation pour créer un autre personnage.

`level_up` ajoute exactement un niveau de la classe demandée. `change` contient
les groupes accordés par cette classe à son nouveau niveau, notamment la
sous-classe à3, les sorts/grimoire, les dons/augmentations, expertise, maîtrise
d'arme, invocations, métamagie et formes animales. Les classes non concernées
restent dans l'état serveur. Les options, comptes et prérequis viennent de
`mechanics.rules.progression_choices`. Le corps ne contient pas un état complet,
un score final, ni des valeurs dérivées à accepter.

Le multiclassage vérifie les caractéristiques avant les augmentations du
nouveau niveau, pour la classe ajoutée et les classes déjà présentes. Les
maîtrises réduites, langues et outils automatiques sont accordés ; les sorts
restent limités au niveau de chaque classe malgré les emplacements partagés.
Les PV fixes, bonus de maîtrise, dés de vie, emplacements, Pact Magic et aptitudes
cumulées sont recalculés. Les effets arbitraires de combat ne sont pas exécutés :
la sortie porte `progression_choices_validated: true`,
`combat_effects_validated: false` et `complete_character_creation: false`.
Les formules de CA et les états de combat restent des opérations séparées.

La fiche conserve la création validée, les demandes de niveau acceptées et leur
état final. Avant une mutation ou un retour arrière, le service revalide la
création puis rejoue ces demandes depuis le niveau1 avec le catalogue épinglé.
Les changements non autorisés des scores, choix ou dérivés sont ainsi refusés,
même si le checksum de stockage d'une révision a été recalculé.

`expected_version` est la version monotone de la fiche, distincte du niveau et
de la version du catalogue. Le contrôle SQL atomique accepte un seul gagnant
concurrent. La modification et la nouvelle révision sont committées ensemble.
`operation_id` est un UUID canonique : rejouer la même opération retourne le
résultat original, mais un autre corps avec le même UUID est refusé. La propriété
et l'intégrité du résultat sont contrôlées avant chaque replay.

`list` retourne l'historique paginé avec auteur, date UTC, opération, type,
version, snapshot borné/checksum et cible éventuelle du rollback.
`rollback` reçoit `{expected_version, operation_id, target_version}` et ajoute
une nouvelle révision ; il ne supprime ni ne réécrit les événements précédents.
Restaurer le niveau2 depuis le niveau4 produit par exemple une fiche de version5,
toujours au niveau2. Les versions mécaniques restent épinglées.
