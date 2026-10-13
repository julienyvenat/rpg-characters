# MCP personnages — ticket 08

MCP HTTP stateless `/mcp`, JSON responses, et stdio :

```sh
RPG_TOKEN_FILE=/chemin/prive/characters.token rpg-characters mcp
```

HTTP exige `Authorization: Bearer` pour chaque outil privé. Le cookie SSO
n'est pas une identité MCP. Stdio relit le fichier pour chaque invocation :
fichier régulier, propriétaire du processus, permissions privées, sans symlink,
sans blocage FIFO et <=16 Kio. JWT vérifié par le même validateur hub/JWKS que
REST : issuer/audience `rpg-characters`, signature, expiration et scopes.
Aucun token dans les arguments CLI, stdout, résultat ou logs.

Les outils délèguent par ASGI en mémoire aux routes REST du même processus.
Ils réutilisent directement leurs DTO, repository, validation, projections,
contrôle hub live avant toute mutation/retry et receipts atomiques. Aucun
appel réseau HTTP vers characters ni transfert de token à hub/rules/codex.
Les clients de destination REST conservent leurs propres identités serveur.
Les outils ne possèdent aucune politique d'autorisation alternative.

## Outils disponibles

- `service_info` : public, aucune donnée privée.
- `list_systems`, `get_character_schema` : capacités/schema/attribution.
- `create_character`, `list_characters`, `list_party`, `get_character`.
- `update_choices`, `level_up`, `update_state` : body identique à REST.
- `apply_damage`, `heal`, `spend_slot`, `add_condition`, `rest` : opérations
  d'état avec UUID de fiche, expected_version et operation_id UUID explicites.
- `equip_item`, `get_inventory`, `get_history`, `export_character`.
- `check_bonus` : refus contrôlé après vérification de lecture complète ; le
  core n'expose pas encore de contrat pour le bonus d'un jet donné.

Tous les outils privés exigent les scopes REST correspondants. La campagne
est un filtre, jamais une preuve de droit. Joueur tiers : projection publique,
aucun inventaire/journal/export/état. L'admin global n'élargit pas les droits.
Les dégâts/soins sont des quantités déjà arbitrées ; aucun calcul de combat,
résistance, sort, position ou initiative n'est effectué ici.

En campagne, les mutations d'état exigent `characters:state` et le rôle courant
de propriétaire, MJ humain ou service MJ vérifié auprès du hub. Ces contrôles
sont refaits avant chaque opération, y compris un replay idempotent. Le scope
`characters:write` reste réservé aux mutations du propriétaire.

`rest` délègue au core : catalogue compatible et preuve serveur de durée,
temps de jeu et activité requis. Aucune preuve fournie par un agent n'est
acceptée implicitement. En l'absence de ces données, erreur sans mutation.
L'API demeure épinglée à son catalogue explicitement adopté ; une nouvelle
version rules n'est jamais choisie silencieusement par MCP.

Les succès ont le même structuredContent que REST. Les erreurs ont isError,
structuredContent `{error:{code,message,details},request_id}` et un TextContent
JSON identique, FR/EN. Les erreurs de validation SDK sont normalisées sans
reproduire les valeurs entrantes ou le texte d'exception. X-Request-ID HTTP
canonique est conservé ; chaque invocation stdio reçoit un UUID. Logs JSON
stderr : uniquement outil connu, statut, durée, identifiant de corrélation.

Protection DNS rebinding SDK activée : localhost/loopback admis par défaut.
Configurer explicitement `CHARACTERS_ALLOWED_HOSTS` et
`CHARACTERS_ALLOWED_ORIGINS` pour l'hébergement HTTP ; pas de wildcard global.

## Vérification et dépendances

Tests : `python -m pytest tests/test_mcp_server.py -q` (environnement du dépôt).
Protocole SDK HTTP réel par socket et stdio par sous-processus ; concordance
REST, receipts partagés, fresh hub/revocation, scopes, masquage, FR/EN, absence
de secret, tokenfile relu/FIFO refusé et logs corrélés.

Blocages du ticket 07 maintenus : création production sans endpoint univers
codex refusée, choix et progression de campagne indisponibles,
portrait media/grant/use/session non exposés. `check_bonus` nécessite un contrat
mécanique validé avant implémentation. Le ticket 08 complet n'est pas PASS
avant résolution de ces dépendances et revue indépendante du commit MCP.
