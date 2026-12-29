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
- Création en une phrase (`/characters/describe`) : rpg-gm-agents propose un
  profil de niveau 1, ouvert dans l'assistant ci-dessus pour être vérifié et
  modifié avant la création. Depuis le parcours du hub (PRS-10), la place du
  joueur ouvre `/characters/describe` ou `/characters/new` avec
  `campaign_ref` (prérempli seulement si la campagne est déjà disponible,
  sinon fiche privée que le hub rattache), `universe_ref`, `edition_id` et
  `return_to=/games/<uuid>/seat`. Une édition dont le module de règles fournit
  la création (Starfinder 2e) ouvre la création en deux étapes de
  `module-sheet.md` ; une autre édition absente des règles ouvre la fiche
  en texte seul (R-4). Après la création vient l'étape portrait
  (`/characters/<id>/portrait-step`, R-3 : générer ou continuer sans), puis le
  navigateur revient sur `<hub>/games/<uuid>/seat?character=<ref>` avec le
  personnage présélectionné. Tout autre `return_to` est refusé (422) : pas de
  redirection ouverte.
- Progression des 12 classes et multiclasse : sous-classes, sorts, invocations,
  dons et augmentations réparties, avec actualisation des choix dépendants.
  La validation REST conserve les prérequis et budgets du catalogue épinglé.
- Ressources : PV temporaires, emplacements, états, épuisement, ressources de
  classe et dés de vie après repos court. Les actions exigeant un contexte de
  combat restent signalées sans commande dépourvue de preuve serveur.
- Repos déclaré par le MJ de campagne ; rattachement d'une fiche à une campagne.
- Portrait FR/EN : génération gratuite best effort par Media pour le propriétaire,
  suivi du job, association REST de l'asset terminé et affichage privé depuis
  une route Characters authentifiée. Media revalide propriétaire, campagne, type
  et job terminé ; le navigateur ne reçoit ni jeton media ni URL de fichier media.
  En campagne, un membre tiers voit sur la fiche le portrait révélé par Media ;
  le retrait de la révélation supprime l'image et sa référence de la projection
  publique. La preuve de lecture ne permet pas d'associer l'asset à une fiche.

Les formulaires n'acceptent ni JSON d'état libre ni propriétaire/derived/
provenance fournis par le navigateur. Un retry UI/REST partage son receipt.
Campagne : lecture autorisée complète ou publique selon les droits actuels.
Le propriétaire peut modifier son profil et progresser en campagne. Les commandes
d'état suivent les droits propriétaire/MJ ; seul le MJ non propriétaire déclare
un repos, conformément à la classification des acteurs par REST.

## Fiche mobile (lot 2 JDR 4.0, FP-1 à FP-9)

- En-tête collant sur tous les onglets : initiale à la place du portrait, nom,
  espèce, classe, niveau, barre d'XP, PV (barre), CA, initiative, vitesse. Les
  valeurs non calculées par le core (CA) restent « — » plutôt qu'estimées. En
  campagne, la barre d'XP montre l'XP et le seuil du niveau suivant publiés par
  le moteur ; « Tu peux monter de niveau » apparaît quand une montée est en
  attente (voir `docs/character-experience.md`).
- Onglets Stats, Inventaire, Sorts, Histoire ; Ressources, Journal et Progression
  restent accessibles sous les onglets. Zones tactiles ≥ 44 px, conçu pour 390 px.
- Stats : modificateurs en gros, valeur en petit, bonus de maîtrise, compétences
  maîtrisées avec bouton de jet ; sauvegardes et autres compétences repliées.
- Inventaire : équipé, sac filtrable (`?q=`), équiper/déséquiper, examiner
  (règles), bourse de départ. Utiliser/donner restent à faire (voir plus bas).
- Sorts : emplacements, magie de pacte et ressources de classe en pastilles,
  sorts mineurs et préparés par niveau, capacités et dons.
- Histoire : background connu (historique d'origine, description publique),
  description privée et informations du MJ ; le privé est en violet avec cadenas
  et « Visible par toi seul ». Le MJ humain dispose du formulaire d'ajout.
- Propositions du MJ en bandeau violet sur chaque onglet : Accepter, Déjà fait,
  Refuser. Le MJ humain propose depuis l'onglet Stats.
- Dés : mode Automatique (tirage serveur, un tap) ou Vrais dés (écran de saisie
  du d20) ; le modificateur est toujours ajouté par le serveur. Le mode choisi
  est mémorisé dans le cookie `characters_dice_mode` (HttpOnly, SameSite=Strict,
  chemin `/characters`, un an) pour les jets suivants sur l'appareil.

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

La création privée ne requiert pas d'univers. Le rattachement en campagne
utilise l'univers fourni par le hub et les autorisations courantes ; une
erreur de dépendance n'enregistre aucune mutation.

L'assistant expose les jets serveur, achats, dons d'origine et choix dépendants
(livraison `4a97dc1`). Les opérations de ressources exigeant un contexte de combat attesté ne sont
pas encore proposées par ces écrans. Sans modèle image gratuit approuvé, la
génération échoue sans dépense ; l'association d'un portrait existant reste possible. Les fiches déjà initialisées sur l'ancien catalogue 1.2 n'offrent pas
la progression, refusée par le core ; aucune migration silencieuse vers 1.3.
Les versions compatibles adoptées explicitement restent gouvernées par le core.
Ces limites ne modifient pas les contrôles de création ou de progression.

Lot 2 : « utiliser » un objet n'a pas de validateur d'effets ; « donner » à un
autre personnage existe en REST/MCP (transferts audités, `docs/characters-rest.md`)
mais pas encore dans ces écrans ; hors campagne l'XP n'est pas suivie et la CA
n'est pas calculée par l'adaptateur de progression. L'en-tête montre l'initiale
du personnage ; le portrait associé (route Characters authentifiée, CSP
`img-src 'self'`) s'affiche en bas de l'onglet Stats.

## Noms lus dans le module de règles (CDC Systèmes de règles multiples, lot 2)

La fiche, le PDF, les repos, les jets et le formulaire de création n'ont plus de copie des noms de la 5e : ils lisent
le module de règles de l'édition du personnage (`character.edition_id`), dans la langue de la page, par
`RulesClient.module` (`GET /api/v1/editions/{e}/module/{facette}` ou MCP `get_rules_module`, facettes `resolution`,
`abilities_skills`, `currency`, `action_economy`). La lecture est gardée en mémoire par édition et langue pendant
`cache_ttl` ; si rpg-rules ne répond pas, elle est retentée après 30 s et la page s'affiche avec les identifiants
bruts (`strength`, `stealth`, `gp`), sans erreur.

| Affichage | Lu dans |
|---|---|
| noms et abréviations des caractéristiques, compétences | `abilities_skills` (`labels`, `abbreviations`, `skills`) |
| modes de jet (Avantage…), dé du test | `resolution` (`kernel.modes`, `kernel.dice`, `labels`) |
| bourse (po / pa / pc) | `currency` (`trade.change`, `coin_labels`) |
| repos court / long | `action_economy` (`rests`) |

La fiche garde ses identifiants longs (`strength`) ; la correspondance avec ceux du module (`str`) suit l'ordre de
`abilities` du module, apparié à `core.character.ABILITIES` à un seul endroit (`rules_module.ability_ids`). Le modèle
de fiche (six caractéristiques, modificateur, maîtrise, emplacements, dés de vie, classes, création) n'a pas changé.
