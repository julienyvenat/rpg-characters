# Associer un portrait media

`PATCH /api/v1/characters/{uuid}/portrait` (ou MCP `set_character_portrait`) reçoit uniquement :

```json
{"asset_ref":"media:asset/00000000-0000-0000-0000-000000000000","expected_version":1,"operation_id":"11111111-1111-1111-1111-111111111111"}
```

Le demandeur doit être le propriétaire humain de la fiche avec `characters:write` et un compte/une appartenance courants. Characters déduit `owner_sub` et `campaign_ref` de la fiche, puis appelle `POST /api/v1/assets/{uuid}/verify-character-portrait` avec un jeton de service Hub dédié à media. Le jeton navigateur n'est jamais transmis. Toute erreur media, réponse inattendue ou preuve négative refuse l'association (503). Après cet appel, Characters revérifie les droits et la fiche ; l'écriture est conditionnée par propriétaire, campagne et `expected_version`. Le résultat et la référence du portrait sont journalisés sous `operation_id` ; un rejeu exact exige une nouvelle preuve media.

Configuration : `CHARACTERS_MEDIA_ORIGIN` est l'origine fixe du service media (HTTPS en production, défaut `https://media.jdr.yvenat.eu`). Avec `CHARACTERS_HUB_SECRET_FILE`, characters émet lui-même ses jetons `rpg-media` (`media:read`, et `media:generate` pour créer une tâche ; voir [service-tokens.md](service-tokens.md)) et ignore `CHARACTERS_MEDIA_TOKEN_FILE`, repli historique : fichier privé relu à chaque appel. Son jeton Hub doit porter `sub=service/characters`, `token_use=service`, `aud=rpg-media` et `media:read` ; pour les portraits de campagne, il doit porter le claim `gm` et être alloué à cette campagne. Sans configuration ou si le jeton devient invalide, l'opération refuse l'association. La requête media expire sous 5 s, ne suit pas les redirections et lit au plus 8 Kio de réponse.
