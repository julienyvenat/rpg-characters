# Image et lancement local

L'image installe le wheel et ses dépendances dans une étape finale sans accès
à l'index Python. L'étape builder effectue les téléchargements. La roue rpg-kit
vendue (`vendor/rpg_kit-0.1.1-py3-none-any.whl`) est contrôlée par `sha256sum -c` puis installée par son chemin
exact (`--no-index --no-deps --force-reinstall`) ; `/wheels` et `/vendor` sont supprimés. Le processus
utilise l'utilisateur `characters` (UID/GID 10001 par défaut) et un umask 077.
`/healthz` est contrôlé par le HEALTHCHECK ; le port interne est 8002.

Page santé (lot 1, contrat dans rpg-platform `docs/conventions-inter-services.md`) :
`/healthz` rend `status`, `service`, `version` (argument de construction
`RPG_VERSION`, `null` si absent), `started_at` et `dependencies.database`
(`SELECT 1` sur SQLite, résultat gardé 10 s ; base en panne = `down` et statut
global `degraded`, toujours HTTP 200). Avec l'en-tête `X-Sante-Token` égal à
`RPG_SANTE_TOKEN` (variable vide = jamais), la réponse ajoute `metrics` (`{}`
pour ce service) et `GET /healthz/journaux?after=<seq>&limit=<n>` rend les
5 000 dernières lignes de log déjà filtrées (sans les accès à `/healthz`) ;
sans le bon jeton, cette route répond 404.

Le Compose est uniquement local : publication sur `127.0.0.1`, réseau de projet
Docker privé, aucun label Traefik et aucun réseau externe. Il ne déploie rien
sur le NAS. Le système de fichiers racine est en lecture seule ; seuls `/tmp`
et le volume dédié `/var/lib/characters` sont accessibles en écriture.

```sh
cp .env.example .env
docker compose config --quiet
docker compose build
docker compose up -d
curl --fail http://127.0.0.1:8002/healthz
```

Le volume `characters_data` est préfixé par le nom du projet Compose et persiste
les fiches, l'historique, les preuves, le cache rules et les sessions SSO. Docker
initialise un volume neuf à partir du répertoire de l'image, possédé par l'UID/GID
de construction avec des permissions 0700. Conserver les mêmes UID/GID lors des
reconstructions ; un volume existant n'est pas automatiquement réattribué.

Pour un bind mount choisi dans un fichier de surcharge local, créer un répertoire
privé possédé par les UID/GID indiqués dans `.env`, puis monter ce seul répertoire
sur `/var/lib/characters`. Éviter tout répertoire partagé avec un autre service.
Aucun changement de permissions global n'est nécessaire. Les arguments UID/GID
strictement positifs sont obligatoires ; l'image refuse une identité root.

Le mode développement reste désactivé. Les JWT sont vérifiés pour l'émetteur hub
configuré, l'audience characters et leurs scopes ; aucun JWKS local, token ou clé
privée n'est incorporé. Les routes privées refusent une identité absente ou invalide.
Les origines HTTPS de hub/rules/codex/media et le callback SSO se configurent dans `.env`.
L'authentification SSO avec cookies Secure exige un accès HTTPS cohérent avec
`CHARACTERS_UI_ORIGIN` ; le contrôle local HTTP de santé ne nécessite pas de login.
Une éventuelle intégration HTTPS/Traefik relève d'une configuration distincte.

Le secret du client de service hub `characters` (`CHARACTERS_HUB_SECRET_FILE`, voir
[service-tokens.md](service-tokens.md)) est la voie recommandée : sans lui, aucun jeton de
service n'est émis. Pour le `compose.yaml` racine (non modifié ici), ajouter au service
`rpg-characters` :

```yaml
    volumes:
      - type: bind
        source: ${CHARACTERS_HUB_SECRET_DIRECTORY:-./.local/hub-identity/characters}
        target: /run/hub-identity
        read_only: true
        bind:
          create_host_path: false
    environment:
      CHARACTERS_HUB_SECRET_FILE: /run/hub-identity/hub.secret
      CHARACTERS_ALLOWED_HOSTS: characters.${PLATFORM_DOMAIN},characters.${PLATFORM_DOMAIN}:*
```

(dossier 700 / fichier 600 appartenant à `CHARACTERS_UID`). `CHARACTERS_ALLOWED_HOSTS` est
la liste d'hôtes de la protection anti DNS rebinding du MCP (`rpg_characters/api/app.py`) :
absente, seuls localhost/127.0.0.1/[::1] passent et `POST /mcp` répond 421 pour
`characters.<domaine>`.

Les secrets de service optionnels doivent rester dans des fichiers privés montés
en lecture seule, lisibles par l’UID du conteneur avec des permissions 0600,
et référencés (repli historique, sans renouvellement) par les paramètres `CHARACTERS_HUB_TOKEN_FILE` et
`CHARACTERS_CODEX_TOKEN_FILE` et `CHARACTERS_MEDIA_TOKEN_FILE` via une surcharge locale. Ils ne figurent ni dans
l'image ni dans le Compose de base. Sans eux, les autorisations externes
correspondantes restent refusées.

Pour vérifier une image sans toucher les services existants, utiliser un nom de
projet temporaire et une étiquette dédiés, un port libre et son propre volume.
Tester l'UID non nul, le HEALTHCHECK, `/healthz`, le refus des routes privées sans
identité, les assets du wheel, puis un redémarrage conservant ce volume. Supprimer
uniquement les conteneurs/volumes de ce projet temporaire après le test. Une
validation du wheel hors Docker ne remplace pas ces vérifications de conteneur.

## Validation de la préparation

Le 2026-10-13, après le commit UI `59411d1`, le wheel et ses dépendances ont été
construits puis installés sans index dans un environnement Python temporaire,
hors du checkout. Templates/assets inclus, rendu français échappé, démarrage CLI,
`/healthz`, refus REST/MCP sans authentification, MCP HTTP/stdio et fichiers
SQLite privés ont passé le smoke test. Le Compose passe `config --quiet` et
les contrôles de réseau, publication locale, volume et configuration SSO.

Le 2026-10-14, l'accès déjà accordé au groupe Docker a été appliqué par
`sg docker` (moteur 29.4.0). Construction sur le code applicatif `fd7bcee` :
image `sha256:89675d23ba418ca2302d11206dd2e51d70aa63a8f2817d7c3d89af8e5fb530b5`.
Le smoke reproductible a validé le Compose réellement démarré : UID/GID10001,
volume0700, SQLite0600, rootfs readonly, `/healthz`, templates/profil et assets,
refus REST/MCP sans identité, persistance après restart et HEALTHCHECK healthy.
Les conteneurs, volume et réseau du projet temporaire ont été nettoyés.

```sh
sg docker -c 'docker build --tag rpg-characters:task10-local .'
sg docker -c '.venv/bin/python scripts/docker-smoke.py --image rpg-characters:task10-local'
```

Le script impose un nom de projet unique, un port libre sur loopback, son propre
volume et un environnement sans secrets. Il nettoie uniquement ces ressources
même en cas d'échec. L'image locale reste disponible pour la revue. Si la session
possède déjà le groupe Docker, `sg docker` peut être omis. Aucun service ou volume
existant, permission globale, service NAS ni fournisseur distant n'a été modifié.
La configuration Traefik/HTTPS de production reste une opération distincte.
