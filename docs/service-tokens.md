# Jetons de service characters (CHARACTERS_HUB_SECRET_FILE)

Characters appelle trois dépendances avec un jeton de service Hub (JWT de 300 s
maximum, sans refresh) : le hub, le codex et media. Avant, ces jetons étaient lus
dans des fichiers (`CHARACTERS_*_TOKEN_FILE`) que rien ne renouvelait. Avec
`CHARACTERS_HUB_SECRET_FILE`, characters obtient et renouvelle lui-même un jeton
par audience, comme media, codex et table (`rpg_characters/core/service_token.py`).

## Variable et format du fichier

- `CHARACTERS_HUB_SECRET_FILE` : chemin du secret du client de service hub
  `characters`. Fichier régulier appartenant à l'UID du processus, mode 600 ou 400,
  dossier contenant non lien symbolique et sans écriture groupe/autres
  (`rpg_kit.secrets.read_private_file`), 256 octets au plus, **un seul secret** ASCII
  imprimable de 32 à 128 caractères (retour à la ligne final toléré). Le fichier est
  relu à chaque émission (rotation possible sans redémarrage).
- Création du client et du fichier (hub, opérateur) : voir
  `rpg-hub/docs/identity.md` section « Clients machine ».
- Si la variable est définie, elle **l'emporte** sur `CHARACTERS_HUB_TOKEN_FILE`,
  `CHARACTERS_CODEX_TOKEN_FILE` et `CHARACTERS_MEDIA_TOKEN_FILE`, même si ceux-ci sont
  aussi définis, et il n'y a jamais de repli silencieux sur eux : un secret illisible,
  refusé ou un hub indisponible donne 503 (`DependencyUnavailable`), sans fuite.
- Absente : comportement historique, les trois fichiers de jeton sont relus à chaque
  appel (rétrocompatibilité, dev/tests ; le jeton expire en 5 min sans renouvellement).

## Audiences et scopes demandés

`POST {CHARACTERS_HUB_ORIGIN}/api/v1/auth/service-token`
`{service: "characters", secret, audience, scopes}`. Un jeton (et un cache) par couple
(audience, scopes) ; chaque jeton ne porte que ce que l'appel suivant exige.

| Audience | Scopes | Usage |
| --- | --- | --- |
| `rpg-hub` | `hub:membership` | `GET /api/v1/identity/check` (appartenance du compte ou de la campagne) |
| `rpg-hub` | `hub:read` | fiche de campagne, roster `/members`, `/character-engagement` |
| `rpg-codex` | `codex:read` | `GET /api/v1/universes/{id}` et `/entities/{ability,item}/{slug}` |
| `rpg-media` | `media:read` | vérification d'attestation, statut de tâche, fichiers de portrait, visibilité des portraits révélés |
| `rpg-media` | `media:generate` | création de tâche de portrait `POST /api/v1/character-portraits/jobs` |

## Grants à enregistrer côté hub pour le client `characters`

Grants exacts (aucun autre scope n'est demandé ; le hub refuse en 403 tout scope hors grant) :

```json
{"rpg-hub": ["hub:membership", "hub:read"],
 "rpg-codex": ["codex:read"],
 "rpg-media": ["media:read", "media:generate"]}
```

Le client doit aussi avoir `--global-membership` (contrôle du compte hors campagne et
portraits privés) et une allocation gm des campagnes concernées (`--campaigns
campaign/<uuid>` ou `--all-campaigns`) : ces droits voyagent dans les claims de chaque
jeton émis. Côté codex, l'`UniverseServiceGrant` de lecture des univers reste nécessaire.
Exemple :

```
docker exec $HUB rpg-hub register-service-client characters \
  --grants '{"rpg-hub":["hub:membership","hub:read"],"rpg-codex":["codex:read"],"rpg-media":["media:read","media:generate"]}' \
  --global-membership --all-campaigns --secret-file /chemin/hote/characters-hub.secret
```

(`--all-campaigns` est un choix d'opérateur ; sinon lister les campagnes.)

## Comportement et garde-fous

- Cache jusqu'à `expires_in - 30 s` (moitié de vie si `expires_in` <= 60 s) ; une seule
  émission concurrente par couple (verrou par couple, `threading.Lock`) ; au plus
  5 émissions toutes les ~270 s, loin du plafond hub de 128 émissions / 15 min.
- Échec : aucune nouvelle requête pour ce couple pendant 5 s. 401/403 : 300 s, sauf si
  le fichier de secret change (mtime, inode, taille). 429 : `Retry-After` borné à
  [5 s, 900 s]. Un refus sur une audience (grant manquant) ne bloque pas les autres.
- Le secret n'est jamais journalisé ni placé dans une exception ou un `repr` ; chaque
  appel bloqué lève une nouvelle exception sans cause ni traceback croissant.
- Réponse du hub bornée à 16 Kio, sans redirection ni proxy d'environnement ; jeton reçu
  validé (ASCII imprimable, <= 16 Kio, `expires_in` entier de 1 à 300) ; sinon refus.
- Un seul émetteur est partagé par l'accès hub/codex et les clients media.
