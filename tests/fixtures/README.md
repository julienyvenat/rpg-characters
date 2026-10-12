Cette fixture gzip reproduit sans changement le catalogue mécanique rules12
(version 1.0.0, empreinte 9675b3eeb41f657c199a0bd12895b9371a57658d1d44d4cab669a0e455892335).
Elle permet d'exécuter les calculs de référence sans un dépôt rules adjacent.

Contenu issu du System Reference Document 5.2.1 de Wizards of the Coast LLC,
sous [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
[Source officielle](https://www.dndbeyond.com/srd).
Les paramètres déclaratifs sont ceux de l'adaptateur mécanique rpg-rules,
revus dans le commit a96a9a9. Aucun texte de règle n'est interprété au runtime.

La fixture `srd-mechanics-1.1.0.json.gz` reproduit le catalogue de création
rules13, commit `71eff11`, sous la même licence et attribution.
Empreinte : `308d1457986fc538180353f1976e9d91396ea136fa73dce5d36d6e9d65e0e45f`.
Elle conserve les labels/pages bilingues ; les tests projettent la langue.
Les validations génériques ont été adoptées depuis `rpg_rules/core/choices.py`
dans `core/creation_selections.py`, puis adaptées aux variantes d'inventaire.
Aucun import runtime de rpg-rules n'est nécessaire.

La fixture `srd-mechanics-1.2.0.json.gz` adopte rules14, registre/core `68a9472`,
sous les mêmes licence et attribution. Empreinte :
`949fc17e475d821ac2d51e86c2465c4caeeffc92c7f40bec1fa8588b9d390390`.
Les helpers purs de progression sont adoptés sans dépendance runtime à rules ;
les entrées d'état restent exclusivement celles des révisions serveur validées.

Catalogue de jeu 1.3.1 (rules15, commits c6ccb8b/253841e), conservé sous gzip sans modifier les données : hash mécanique `6ad959c9e078b6221bee590b688ab3114fcd5100c51bd2707844d0eaf18542b4`. Source SRD5.2.1 Wizards of the Coast LLC, CC BY4.0 et PDF EN/FR identifiés dans le catalogue. Les versions antérieures restent inchangées.
