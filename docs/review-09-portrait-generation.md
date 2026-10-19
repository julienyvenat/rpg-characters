# Revue indépendante UI 09 — génération de portrait (2026-10-19)

Périmètre : commit Characters `b6830a4` et contrat Media `3dfe675`,
`602df17`, `98fbcf6`. **PASS des deltas de génération, suivi et affichage
privé** après correction de deux défauts Media ; **pas de PASS global du
ticket 09**.

Characters déduit le propriétaire et la campagne de la fiche et vérifie les
droits avant et après chaque appel Media. Le formulaire impose Origin/CSRF et
ne donne aucun jeton Media au navigateur. Media contrôle la propriété humaine,
les droits Hub courants du propriétaire et du service, le job terminé et le
type du fichier. Le worker revérifie la délégation avant l'appel au fournisseur.
La route d'image privée est bornée, sans cache et limitée aux MIME PNG/JPEG.

Revue Characters indépendante : 4 tests UI dont Chromium, 1 intégration
Hub/Media réelle et 5 tests du contrat Media passent. Validation de l'auteur :
97 tests UI, 1 test SSO Hub réel et 1 intégration complète
Characters/Media/Hub passent. Revue Media indépendante : 45 tests ciblés
passent après correction, dont l'intégration Hub réelle ; la suite Media
complète avait passé 244 tests avant la correction. Aucun appel OpenRouter réel
n'a été effectué : le fournisseur gratuit est simulé dans l'intégration.

La projection publique demandée par `docs/spec-v1.md` comprend un « portrait
révélé ». `CharacterRepository.public` ne retourne pas encore de référence de
portrait et la route d'image ajoutée est réservée au propriétaire. Exposer ce
portrait demande un contrat de visibilité vérifié côté Media ; la lisibilité
d'un asset ne prouve pas sa propriété. Le ticket 09 reste donc en cours jusqu'à
ce que la projection publique et son affichage soient définis, livrés et revus.

L'ancienne case « assistant de création avancé » du ticket est satisfaite par
`4a97dc1` et doit être réconciliée avec le suivi. Le fichier `.aiderignore`
non suivi préexistant n'est pas inclus dans ces commits.
