# UI personnages — ticket 09

Pages métier serveur Jinja2 sur `/characters`, accessibles depuis la landing
SSO existante. La session locale opaque reste la seule identité navigateur.
Aucun JWT dans une page, URL, stockage navigateur ou script. Toutes les lectures
et mutations passent par les routes REST ASGI du même processus : mêmes DTO,
projections, comptes/memberships courants, contrôles de version et receipts.
Les mutations exigent Origin exact et le CSRF lié au cookie opaque ; corps et
nombre de champs bornés. Champs inconnus refusés, HTML Jinja échappé.

## Pages livrées

- Liste paginée des fiches visibles et projection publique des joueurs tiers.
- Fiche FR/EN lisible à 390 px, liens vers les règles, caractéristiques,
  niveau/PV/maîtrise calculés par le core ; CSS d'impression avec attribution.
- Inventaire paginé et équipement/déséquipement validés pour le propriétaire.
- Historique privé append-only paginé.
- Modification du nom et des descriptions privée/publique par le propriétaire,
  y compris en campagne, via PATCH REST avec contrôle de version et replay.
- Assistant de création : classe/espèce/historique, choix structurés,
  tableau standard ou achat de points, compétences/langues/sorts/dons.
  Les choix initiaux affichés sont explicites et revérifiés par le core.
- Progression du guerrier mono-classe : maîtrise d'armes, sous-classe au niveau
  requis, augmentations +2 via un don de caractéristique validé.
- Initialisation d'état, dégâts et soins de quantités déjà arbitrées.

Les formulaires n'acceptent ni JSON d'état libre ni propriétaire/derived/
provenance fournis par le navigateur. Un retry UI/REST partage son receipt.
Campagne : lecture autorisée complète ou publique selon les droits actuels.
Le propriétaire peut modifier son profil ; les commandes d'état de campagne
disponibles dans REST restent à intégrer dans ces écrans.

## Ressources et configuration

Templates, CSS et scripts locaux inclus dans la wheel via package-data.
htmx est copié du service rules avec sa licence MIT ; aucun CDN ou ressource
externe n'est chargé par les pages métier. CSP sans unsafe-inline/unsafe-eval ;
htmx désactive eval, scripts de réponse et injection de CSS. Le formulaire
htmx d'origine conserve le contexte lors du changement FR/EN.

Configurer le client SSO characters avec une origine UI exacte et son URI
`/auth/callback` enregistrée dans hub. Les identités serveur hub/codex restent
celles du ticket 07 ; le cookie navigateur n'est jamais transmis à ces services.
API `/api/docs` reste la documentation technique préexistante et n'est pas une
page métier de cette UI.

## Validation

```sh
python -m pip install -e '.[dev,browser,integration]'
python -m playwright install chromium
python -m pytest tests/test_frontend.py tests/test_frontend_browser.py tests/test_frontend_sso_integration.py -q
```

Tests HTTP : session/expiration, scopes, Origin/CSRF, autorisation avant retry,
projection de campagne, exclusion et HTML échappé ; pré-sélections des 12
classes validées contre le catalogue SRD réel ; équipement contrôlé.
Chromium réel : 390 px, FR/EN, mise à jour htmx, création/progression/état,
impression avec attribution, deux utilisateurs, logout, absence de JWT/secret,
de ressource externe et d'erreur console. Capture : `/tmp/rpg-characters-mobile.png`.
Hub réel : Authorization Code PKCE/JWKS jusqu'à la session UI opaque,
création métier (univers factice explicite uniquement dans ce test), logout,
autre utilisateur exclu et expiration. Ce test HTTP et le test Chromium sont
distincts ; aucun navigateur hub de production n'est utilisé.

## Périmètre restant

Création réelle bloquée tant que codex n'expose pas le contrat d'univers autorisé.
Le champ d'identifiant sera remplacé par un sélecteur lorsque le catalogue
univers sera disponible. Une erreur de dépendance n'enregistre aucune fiche.

Création avancée encore à compléter dans l'UI : jets serveur, achats/alternatives
d'équipement, don d'origine humain autre que Skilled et dépendances entre choix
expertise/grimoire/options conditionnelles. La richesse de départ est affichée
explicitement ; aucun équipement ou don non validé n'est supposé accordé.

Progression des autres classes, autres dons/augmentations, portraits asynchrones,
repos/preuves serveur et ressources de classe ne sont pas exposés par ces
écrans. Les fiches déjà initialisées sur l'ancien catalogue 1.2 n'offrent pas
la progression, refusée par le core ; aucune migration silencieuse vers 1.3.
Les versions compatibles adoptées explicitement restent gouvernées par le core.
Ces limites et les dépendances 07/08 empêchent un PASS du ticket 09 complet.
