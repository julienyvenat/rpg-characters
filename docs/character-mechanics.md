# Fiches et calculs D&D SRD 5.2.1

`core.character.DndSheet` décrit les entrées strictes d'une fiche mono-classe :
six caractéristiques, classe et niveau 1–20, espèce et taille, historique,
sous-classe éventuelle, dons, maîtrises, sorts et inventaire. Les caractéristiques
saisies représentent les scores après les choix d'origine et augmentations,
avant les capstones de niveau 20. Le calculateur applique les capstones une seule
fois et ne réécrit pas les entrées. Les doublons, booléens à la place d'entiers,
champs inconnus et références étrangères sont refusés.

`Character` réserve les champs privés et persistants : propriétaire, campagne,
univers, édition, versions, description publique/privée, portrait asset media,
entrées, valeurs dérivées, état et dates UTC. L'API de mutation et son contrôle
d'autorisation restent dans les tickets suivants ; aucun CRUD n'est exposé ici.

`DndAdapter.compute` produit modificateurs, maîtrise, CA, initiative, PV fixes,
DD/attaque de sort, charge en livres, poids connu de l'inventaire et capacités
des tables de classe. Il applique les PV nains/draconiques, la charge goliath,
les défenses sans armure et les capstones. La CA ne cumule pas plusieurs formules
sans armure ; une armure intermédiaire conserve un malus de Dextérité ; Defense
exige une vraie armure, un bouclier seul ne suffit pas. Les PV utilisent le
modificateur de Constitution actuel pour tous les niveaux, avec minimum 1 par
niveau. Aucun lancer de PV ni effet de sort n'est exécuté.

Le catalogue immuable est épinglé à version 1.0.0 et SHA-256
`9675b3eeb41f657c199a0bd12895b9371a57658d1d44d4cab669a0e455892335`.
`core.mechanics.get_mechanics` vérifie enveloppe, édition, langue, structure,
version et hash mécanique, par REST ou MCP réel, avec une limite distincte de
2 Mio (les autres références restent limitées à 256 Kio). Le snapshot vérifié
est conservé dans le cache local, par origine et langue ; son usage hors ligne
ne change jamais la version d'une fiche. Un rafraîchissement demandé et échoué
échoue explicitement. Une corruption locale impose une nouvelle récupération.
Une nouvelle version nécessite une adoption explicite de l'adaptateur.

La sortie indique toujours `complete_character_creation: false` et
`scope: derived_values_only`. Ce ticket calcule des valeurs à partir des choix
fournis ; la validation du budget, des augmentations et des maîtrises d'origine
relève du ticket04. Les références de sorts ne prouvent pas leur accessibilité
à la classe. Les dons et sous-classes aux effets non pris en charge sont refusés
explicitement ; aucun résultat partiel n'est présenté comme une validation
complète. Multiclassage, homebrew et exécution d'effets restent indisponibles.

Les tests contiennent cinq personnages calculés à la main : magicien humain1,
guerrier humain1 en cotte de mailles et bouclier, clerc nain5, moine humain5 et
barbare goliath20. Ils vérifient aussi Defense, Alert, Dextérité négative,
sorcellerie draconique, snapshots altérés et échanges REST/MCP de plus de256Kio.
La fixture compressée et sa licence sont conservées dans `tests/fixtures`.
