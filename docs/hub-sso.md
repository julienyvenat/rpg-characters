# Client SSO hub

Entrée automatique : GET `/auth/login` crée le state/PKCE et redirige vers le Hub, callback
`/auth/callback`, session opaque HttpOnly et `POST /auth/logout` protégé Origin/CSRF.
Les JWT sont conservés côté serveur dans `sso.sqlite` privé mode600, jamais
dans URL/HTML/JSON public/stockage navigateur. State et PKCE sont aléatoires
et liés au cookie local ; callback consommé avant échange backend, donc un
échec requiert un nouveau login. Expiration locale au plus900s et vérification
du JWT à chaque lecture. Aucun refresh token.

Configuration : `CHARACTERS_UI_ORIGIN` origine HTTPS exacte de cette UI ;
`CHARACTERS_HUB_ORIGIN`, `CHARACTERS_JWT_ISSUER` et
`CHARACTERS_JWKS_URL` ciblent le hub. HTTP loopback autorisé seulement
en développement explicite. Cookie de production `__Host-rpg-session`,
Secure/HttpOnly/SameSite=Lax/Path=/ et sans Domain, indépendant par hôte.
Cookie dev propre au service pour les tests localhost multiports.

Administrateur hub : enregistrer le client `characters` avec URI exacte
`<UI_ORIGIN>/auth/callback` via `/api/v1/admin/ui-clients`. Générer les clés
hub explicitement avant utilisation. Le logout local ne déconnecte pas le hub ;
le logout global hub bloque les codes en attente, les JWT déjà émis restent
valides jusqu’à expiration. Sans session Hub, un seul formulaire Hub est demandé ; la page métier est retrouvée après connexion.

La landing minimale permet la connexion et déconnexion. Les pages métier
restent dans le ticket Web UI existant. Les futures mutations par cookie
doivent réutiliser les contrôles Origin/CSRF avant toute écriture.

Validation locale : tests `tests/test_sso.py`, intégration véritable dans
`rpg-hub/tests/test_identity_integration.py` et Playwright multi-origines dans
`rpg-hub/frontend/tests/sso.spec.ts`.

Depuis la racine, une session locale valide ouvre directement /characters. Les pages protégées conservent leur chemin et leurs paramètres autorisés via `return_to`, validé contre les seules pages UI locales. Le retour est stocké dans `pending_destinations`, lié au state consommé ; les quatre colonnes de `pending` restent inchangées et les anciennes demandes reviennent à la page métier par défaut. Aucun chemin auth/API, URL externe ou chemin encodé ambigu n’est accepté. Venue du hub (« Rejoindre la partie »), l’adresse de création garde aussi `edition_id` et `return_to`, ce dernier seulement s’il désigne une place du hub (`/games/<uuid>/seat`) ; sinon 422. Une erreur sur une page ouverte dans le navigateur (`Accept: text/html`, hors `/api/` et `/mcp`) s’affiche en page de l’interface, en français sauf `lang=en`, jamais en JSON.

Le Hub émet automatiquement le code des seuls clients enregistrés actifs, avec callback exact et PKCE/state. Aucun scope ni délai ne change. POST `/auth/start` reste une entrée manuelle protégée Origin/CSRF ; `/auth/manual` sert de page stable après déconnexion locale, afin de ne pas relancer immédiatement SSO. Une erreur de callback arrête la navigation sur une page réessayable ; les routes API gardent leurs401JSON.
