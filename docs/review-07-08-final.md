# Revue indépendante finale — REST 07 et MCP 08

**Verdict : PASS 07, PASS 08** sur le commit `cc8fd77` (2026-10-21). Aucun défaut P1/P2 restant identifié.

La façade REST couvre création, lecture et projection publique, progression, état et historique, rattachement/détachement, archive/restauration, portraits attestés par Media et opérations d'objets/capacités de la tâche 16. Les droits propriétaire/MJ/joueur tiers passent par le validateur Hub courant. MCP délègue aux mêmes routes et préserve leurs contrôles et reçus. Ses descriptions reflètent les opérations disponibles.

Le reviewer a exécuté **97 tests PASS en 268,69 s** sur `tests/test_archive_detach07.py`, `tests/test_archive_detach_guards07.py`, `tests/test_restore_detach07.py`, `tests/test_restore07.py`, `tests/test_mcp_server.py` et `tests/test_progression_rest_mcp_07_08.py`. Une exécution antérieure de 94 tests, comprenant l'intégration Hub réelle, avait donné **94 PASS en 330,10 s**. Le nouveau test de parcours crée une fiche de niveau 1, progresse jusqu'au niveau 20 via REST et MCP, rejoue les reçus REST et vérifie la lecture finale et les 20 révisions. Le cas de roster Hub incomplet échoue désormais en 503, sans mutation.

L'archivage refuse désormais les actifs Codex et les objets marqués qui empêcheraient une restauration détachée si la campagne disparaît. Les archives créées **avant** cette garde peuvent encore nécessiter une récupération opérateur contrôlée ; le contrat est documenté dans `docs/characters-rest.md`. `check_bonus` prend en charge initiative, caractéristiques et sauvegardes ; les compétences restent explicitement indisponibles faute de correspondance épinglée dans rules.

Cette revue clôt les tâches 07 et 08. La validation de l'objectif entier relève de la revue 11.
