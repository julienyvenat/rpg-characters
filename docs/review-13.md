# Revue indépendante et conception — tâche 13

Verdict : **PASS**, le 2026-10-16, commit `ea9e680`.
Reviewer indépendant du développeur.

La fiche complète REST/MCP expose une projection combat calculée depuis la
fiche validée et son catalogue adopté, avec version/hash, édition, capacités,
références et attribution. La vue publique d'un tiers n'expose pas cette
projection. Aucune valeur combat n'est modifiable par le client ni stockée
comme second état ; lectures après progression, état, rollback et redémarrage
recalculent les paramètres depuis la même source.

Le périmètre initial est volontairement borné aux mono-classes fighter/wizard
niveaux1–2. DEX, Alert, espèce et choix de vitesse utilisent le catalogue ;
conditions, classes/dons inconnus et armure lourde sans règle de mouvement
produisent une indisponibilité explicite. L'épuisement n'est calculé qu'avec
le catalogue épinglé qui le décrit. Aucun bonus0 ni vitesse30ft de secours,
aucun lancer d'initiative, budget de tour ou conformité D&D exhaustive.

Vérification indépendante : `pytest -q tests/test_combat.py
tests/test_combat_real_services.py` : **10 PASS, zéro skip, en23,83s**.
Oracles DEX négative/positive, Alert, vitesses distinctes, progression et
restauration, conditions/PV, épuisement, armure, projection privée et deux
campagnes. Le vrai hub et rules fournissent identité, catalogue et révocation ;
la création API puis la lecture service/table REST/MCP prouvent +4 et35ft
sans injection d'initiative/vitesse. `git show --check ea9e680` PASS et arbre
propre avant rapport. Suite développeur195PASS puis cas armure supplémentaire
PASS ; pas de répétition de cette suite globale par le reviewer.

La validation d'existence d'univers reste doublée dans cette preuve dédiée,
et la campagne est associée administrativement : ces seams sont explicités,
ne remplacent pas le futur parcours characters14/table10. La dépendance
de snapshot sourcé de table06 est satisfaite pour les capacités déclarées ;
table doit refuser un champ unavailable avant lancer ou budget.
