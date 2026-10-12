# Client SSO hub

Client backend minimal : page de connexion locale, POST `/auth/start`, callback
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
valides jusqu’à expiration. Le consentement hub gère une reconnexion au besoin.

La landing minimale permet la connexion et déconnexion. Les pages métier
restent dans le ticket Web UI existant. Les futures mutations par cookie
doivent réutiliser les contrôles Origin/CSRF avant toute écriture.

Validation locale : tests `tests/test_sso.py`, intégration véritable dans
`rpg-hub/tests/test_identity_integration.py` et Playwright multi-origines dans
`rpg-hub/frontend/tests/sso.spec.ts`.
