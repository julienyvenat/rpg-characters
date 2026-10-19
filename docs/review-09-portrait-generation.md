# Revue indépendante UI 09 — génération de portrait (2026-10-19)

Périmètre : génération privée Characters `b6830a4`, contrat Media `3dfe675`,
`602df17`, `98fbcf6`, puis visibilité de campagne Characters `7475f73`,
`83e81e8`, `dd096cb` et Media `522c760`, `e1f9ef3`. **PASS indépendant global
du ticket 09** après correction et nouvelle revue de chaque finding.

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

La projection publique demandée par `docs/spec-v1.md` contient désormais
`portrait_asset` seulement après preuve Media de révélation et d'appartenance
actuelle du lecteur à la campagne. Une route distincte sert les octets au
lecteur autorisé ; la lisibilité d'un asset ne prouve toujours pas sa propriété
pour l'association. Le MJ voit aussi le portrait révélé. Une page de liste
vérifie jusqu'à 200 portraits en un seul appel Media, et une panne Media laisse
les fiches lisibles sans image. Le rattachement d'une fiche privée à une
campagne retire atomiquement son portrait privé, illisible sous la nouvelle
campagne.

Première revue publique : P2 d'affichage MJ et de disponibilité des listes,
corrigés dans `83e81e8` et `e1f9ef3`. Deuxième revue : P2 de portrait privé
cassé après rattachement, corrigé dans `dd096cb`. Revue finale indépendante :
PASS, aucun finding certain restant. Tests finaux auteur : 110 tests UI/API
élargis et 1 intégration Characters/Media/Hub réelle passent ; reviewer :
12 tests ciblés Characters et 23 tests Media sur les derniers correctifs.

L'ancienne case « assistant de création avancé » du ticket est satisfaite par
`4a97dc1` et doit être réconciliée avec le suivi. Le fichier `.aiderignore`
non suivi préexistant n'est pas inclus dans ces commits.
