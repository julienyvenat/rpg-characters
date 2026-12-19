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
- `detach_character_campaign`, `archive_character` : détachement de campagne et
  archivage (suppression douce), propriétaire seul, gardes Hub (engagement en
  session, affectation) fail closed ; voir `characters-rest.md`.
- `restore_character` : annule l'archivage (REST `POST /characters/{id}/restore`),
  propriétaire humain seul, version + UUID idempotent ; une fiche de campagne est
  revalidée auprès du Hub (membre courant, campagne existante, fiche non
  engagée/affectée) sinon 409/503. Option du corps
  `detach_if_campaign_invalid: true` (explicite, `false` par défaut) : si le Hub
  prouve explicitement que la campagne est inutilisable (propriétaire exclu,
  campagne absente, édition/univers changés), la fiche est restaurée détachée
  (`detached: true`, `previous_campaign_ref`) ; jamais sur simple panne (503),
  ni si engagée/affectée ou chargée d'objets/capacités Codex (409). Même réponse
  et même reçu que REST. La fiche à restaurer se trouve avec
  `list_characters` et `archived: "only"` (ses seules fiches archivées, résumé
  avec `version`) ; voir `characters-rest.md`.
- `apply_damage`, `heal`, `spend_slot`, `add_condition`, `rest` : opérations
  d'état avec UUID de fiche, expected_version et operation_id UUID explicites.
- `equip_item`, `get_inventory`, `get_history`, `export_character`.
- `check_bonus` : initiative, `ability/<a>`, `save/<a>`, `skill/<compétence>`
  (REST `/check-bonus`).
- `get_rules_context`, `apply_rules_effects` : moteur de règles (lot 9), voir
  [contexte de règles](rules-context.md).
- `propose_change`, `list_proposals`, `decide_proposal` : le MJ propose, le joueur
  accepte, répond « déjà fait » ou refuse ([flux de table](character-table-flow.md)).
- `add_character_note`, `list_character_notes` : informations du MJ (onglet Histoire).
- `get_campaign_progression`, `award_xp`, `award_milestone`, `decide_milestone`,
  `cancel_award` : XP et jalons du groupe (voir `docs/character-experience.md`).
- `get_party_inventory`, `prepare_loot`, `set_loot_found`, `share_loot`, `move_party_item`,
  `change_party_purse`, `set_bag_carrier`, `identify_party_item`, `use_party_item`, `get_character_load`,
  `trade_with_merchant` : butin, sac commun, caisse commune, identification, achat et vente chez un marchand
  (voir `docs/party-inventory.md`).
- `list_notebook`, `read_group_notebook`, `get_notebook_entry`, `add_notebook_entry`, `record_notebook_entry`,
  `update_notebook_entry`, `delete_notebook_entry`, `save_notebook_draft`, `get_notebook_drafts` : carnet du joueur,
  privé par défaut, carnet de groupe, partage, recherche (voir `docs/notebook.md`).
- `roll_check` : jet de d20 automatique ou saisi, avec avantage ou désavantage (deux dés), modificateur
  ajouté par le serveur ; `list_roll_options` : jets disponibles de la fiche, attaques d'arme et de sort comprises
  (voir `docs/character-table-flow.md`).
- `rest` : repos déclaré par le MJ (REST `/rest`) ; refusé au joueur.
- `grant_item`, `transfer_item`, `approve_quest_gift` : octroi/confiscation,
  don immédiat/force/annulation auditée, approbation préalable d'un don `quest`.
- `operate_ability`, `get_abilities`, `approve_ability_removal` : capacités et
  charges, vote humain préalable au retrait. Les outils suivent les mêmes
  scopes, contrôles Hub frais et contrats de version que REST.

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

Les capacités et les dons d'objets rules/Codex sont livrés par la tâche 16,
avec les mêmes droits que REST. `skill/<compétence>` est calculé depuis la table
compétence → caractéristique épinglée (lots 1–5, `core/checks.py`).
L'affichage et la génération du portrait relèvent de l'interface ; l'outil
`set_character_portrait` et les routes de job/image sont disponibles.

Mêmes règles que REST : `rest` refusé au propriétaire et au joueur tiers,
`initial_hp` est une déclaration MJ non prouvée, un MJ propriétaire de la
fiche est classé « player » ; `check_bonus` signale `unsupported_feat_effects`
pour les dons non modélisés ; rollback/choix refusés en campagne.
