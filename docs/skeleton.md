# Socle characters

Installation : `python3 -m venv .venv`, puis :

```sh
.venv/bin/pip install -e '.[dev]'
echo "f61960b7f0393721087d67074f41002c3f7770ec6dee3490384002ec7b16dfc9  vendor/rpg_kit-0.1.0-py3-none-any.whl" | sha256sum -c -
.venv/bin/pip install --no-index --no-deps --force-reinstall vendor/rpg_kit-0.1.0-py3-none-any.whl
```

La bibliothèque partagée [rpg-kit](../../rpg-kit/README.md) est vendue dans `vendor/`
et épinglée par sha256 ; `rpg-kit` n'est **jamais** déclaré dans les dépendances de
`pyproject.toml` (nom libre sur PyPI : risque de confusion de dépendances). Toujours
l'installer par son chemin exact comme ci-dessus, y compris après chaque
`pip install -e` ; `tests/test_rpg_kit_origin.py` vérifie que la distribution installée
est exactement cette roue. Mise à jour : `../rpg-kit/scripts/vendor.sh .` (nouvelle
version de rpg-kit), puis reporter le sha256 ici, dans le Dockerfile et dans ce test.
CLI : `.venv/bin/rpg-characters serve --host 127.0.0.1 --port 8002`.
Tests : `.venv/bin/python -m pytest -q`.

Configuration via .env.example (les variables doivent être exportées).
Healthz public, sans appel réseau ; OpenAPI /api/openapi.json et docs /api/docs.
Les routes techniques /api/v1/reference/editions/{edition}/entity-types et
/entities/{type}/{slug} vérifient un JWT aud rpg-characters et characters:read.
Elles servent des références publiques rules, jamais des fiches privées.
Le CRUD, les schémas systèmes et le serveur MCP characters suivent leurs tickets.

JWT RS256 selon la référence plateforme, JWKS configuré HTTPS, jamais une URL
issue du jeton. Cache JWKS 5 minutes, rotation bornée, expiration refusée.
Émetteur dev uniquement avec CHARACTERS_DEVELOPMENT=true et JWKS public local
CHARACTERS_JWKS_FILE ; aucune clé privée dans le service. Aucun compte créé.

Client rules : REST par défaut ; CHARACTERS_RULES_TRANSPORT=mcp choisit le SDK
MCP officiel Streamable HTTP /mcp, outils get_entity/list_entity_types. Origine
fixe HTTPS ; HTTP seulement sur loopback en développement explicite. Pas de
redirections ni proxies d'environnement. Corrélation UUID transmise, erreurs
amont filtrées. Timeout REST 5 s ; MCP total 10 s. Payloads acceptés au plus
256 KiB, JSON valide, édition, identifiant, langue et attribution vérifiés.
Le SDK MCP reçoit sa réponse avant cette borne de contenu ; la borne porte sur
le contenu conservé, pas sur le trafic protocolaire complet.

Cache local SQLModel/SQLite propre à characters : clé origine + édition +
langue + ressource, durée configurable 0..3600 s (300 par défaut), empreinte
SHA-256 vérifiée avant réutilisation. Une expiration entraîne une relecture ;
aucun fallback sur cache périmé ou édition implicite. refresh=True force une
relecture. Ce cache de références ne remplace pas les snapshots mécaniques
versionnés de rules12/characters03. Ne jamais calculer les règles depuis la
prose SRD ou le prompt AIGM. Sauvegarder le dossier local si nécessaire ;
aucun accès à la base de rules.
