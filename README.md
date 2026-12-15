# rpg-characters

[![tests](https://github.com/julienyvenat/rpg-characters/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/julienyvenat/rpg-characters/actions/workflows/tests.yml) [![verifications](https://github.com/julienyvenat/rpg-characters/actions/workflows/verifications.yml/badge.svg?branch=main)](https://github.com/julienyvenat/rpg-characters/actions/workflows/verifications.yml)

Fiches et état persistant des personnages de la plateforme RPG.

Contrat v1 : [spec](docs/spec-v1.md), [conventions plateforme](../docs/conventions-inter-services.md),
[identité et autorisation](../docs/identity-v1.md).

Socle exécutable : [installation et configuration](docs/skeleton.md).
JWT et client rules REST/MCP avec cache local ; mécanique et fiches suivent
les tickets du vault liés par `.ai/project_memory`. Dépôt local sans remote.

Paramètres d’initiative et de marche privés, couverture et indisponibilités : [contrat combat](docs/combat-snapshot.md).

Propositions du MJ confirmées par le joueur, informations d’histoire et jets de d20 (auto ou vrais dés) : [flux de table](docs/character-table-flow.md).

Création privée sans univers, création/rattachement en campagne et grants serveur : [contrat campagne](docs/campaign-binding.md).

## Identité (rpg-kit)

La vérification d'identité vient de la bibliothèque partagée
[rpg-kit](../rpg-kit/README.md) : `rpg_kit.identity` (référence), cache JWKS
`rpg_kit.jwks.JwksCache`, client identity-check `rpg_kit.hub.HubClient`, fichiers de
jeton `rpg_kit.secrets.read_token_file`. Characters garde ses dépendances FastAPI,
scopes, politiques d'accès, enveloppes d'erreur, SSO et logs. Roue vendue dans
`vendor/`, épinglée par sha256 et installée par son chemin exact, jamais déclarée
dans `pyproject.toml` : voir [installation](docs/skeleton.md).

Comportements changés par la migration (codes et messages clients inchangés :
401 `unauthorized`, 403, 404, 503 `service_unavailable`) :

- JWKS : rafraîchissement **seulement** pour un jeton bien formé au `kid` inconnu
  (avant : sur tout échec de vérification, jeton expiré ou mauvaise audience
  compris), au plus un téléchargement par 30 s ; TTL strict de 300 s compté depuis
  le début du téléchargement ; document JWKS contrôlé en entier (`kid` distincts,
  aucune partie privée), statut 200 seul, réponse compressée refusée ; jeton mal
  formé refusé sans appel réseau.
- `CHARACTERS_HUB_SECRET_FILE` (nouveau) : secret du client de service `characters` du
  hub (fichier privé 600, un secret de 32 à 128 caractères ASCII). Characters obtient et
  renouvelle seul un jeton par audience (`rpg-hub` : `hub:membership`, `hub:read` ;
  `rpg-codex` : `codex:read` ; `rpg-media` : `media:read`, `media:generate`). Il l'emporte
  sur les trois fichiers de jeton ci-dessous, conservés comme repli. Grants, format et
  garde-fous dans [docs/service-tokens.md](docs/service-tokens.md).
- Fichiers de jeton (`CHARACTERS_HUB_TOKEN_FILE`, `CHARACTERS_CODEX_TOKEN_FILE`,
  `CHARACTERS_MEDIA_TOKEN_FILE`,
  `RPG_TOKEN_FILE` du MCP stdio) : en plus des contrôles existants, dossier contenant
  non lien symbolique, appartenant à l'UID du processus ou à root, sans écriture
  groupe/autres ; chemins avec composant `.`, `..` ou vide (`./t`) refusés ; jeton
  ASCII imprimable uniquement.
- identity-check hub : réponse bornée à 16 Kio (avant 256 Kio), réponse compressée
  refusée ; `role` exigé exactement pour une appartenance active à une campagne et
  absent sinon : une réponse active sans rôle (avant : traitée comme non membre,
  404/403) ou inactive avec rôle (avant : non membre) donne désormais 503 ;
  `subject`/`campaign_ref` au format plateforme vérifiés avant l'appel (sinon 503
  sans appel). La cause rpg-kit (`hub_forbidden` pour un 403, `token_insecure`…)
  n'est pas exposée : tout échec reste 503 `service_unavailable`.
- SSO : un en-tête `Authorization` présent mais vide ou mal formé donne 401 sans
  repli sur le cookie (correctif, voir docs/characters-rest.md).

Les autres lectures hub (`/api/v1/campaigns/…`) et codex (`/api/v1/universes/…`)
gardent le client borné de characters (`core/access.py`, 256 Kio) : rpg-kit v0.1 ne
couvre que identity-check.
