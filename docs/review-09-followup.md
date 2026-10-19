# Revue indépendante UI 09 — 2026-10-19

Périmètre : commits `9ba10fc` (rejeu de progression) et `d1ba9c2`
(association d'un portrait existant). **PASS limité aux deux deltas** : aucun
finding bloquant. Le ticket09 reste en cours pour le déclenchement éventuel
de génération et l'affichage authentifié du fichier portrait.

## Progression

L'UI traduit un rejeu depuis la révision soumise, récupérée par la route REST
d'historique après vérification des droits actuels. REST garde les contrôles
sur les reçus, le contenu, le catalogue et la version. La sonde R09-01 n'est
plus xfail : rejeu immédiat et après une deuxième progression acceptés ; nouvel
operation_id périmé refusé 409, contenu conflictuel refusé, compte révoqué
refusé 403. Le reviewer a vérifié les deux chemins de progression : sur le
catalogue 1.3.1, le reçu reste rejouable après initialisation de l'état ; sur
1.2, la progression sur un état initialisé est déjà interdite par le core.

## Portrait

Le formulaire FR/EN appartient au propriétaire avec `characters:write`. Il
applique Origin/CSRF et une liste fermée de champs, puis délègue à PATCH REST.
REST dérive propriétaire/campagne de la fiche ; media vérifie côté serveur
appartenance, propriétaire, campagne, type portrait, MIME image et job terminé.
La vérification et les droits sont refaits avant tout rejeu. Le navigateur
ne reçoit pas de jeton service media et n'utilise pas l'URL d'asset comme image.

## Validation et limites

Tests ciblés initiaux : 31 PASS (progression), 17 PASS (portrait, progression,
Chromium). Revue indépendante : sonde de rejeu 1 PASS et tests UI portrait
2 PASS. Le test d'intégration Hub/media réel n'a pas pu être collecté par le
reviewer dans son venv sans Pillow (`PIL`) ; la suite dédiée du ticket15 était
précédemment PASS. Voir les résultats finaux de la suite UI dans le ticket09.

Le fichier `.aiderignore` non suivi préexistant n'est pas inclus dans ces
commits.
