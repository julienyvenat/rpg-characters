# Carnet du joueur (lot 0)

CDC « Carnet du joueur » v1.0 (validé le 07/12/2026), exigences CJ-1, CJ-6 à CJ-8, CJ-10 et §9. Ce lot fixe le
contrat consommé par les lots suivants : écran du carnet dans rpg-table (lot 1), entrées automatiques écrites par
gm-agents (lot 2), lecture du carnet de groupe par le MJ IA (lot 3).

## Règle de confidentialité

Le carnet est **privé par défaut**. Une entrée privée n'est lue que par le joueur dont c'est le carnet : le MJ humain,
le MJ IA (`service/gm-agents`), un autre service, un autre joueur ou un joueur hors campagne reçoivent **404**, comme
pour une entrée qui n'existe pas, par REST comme par MCP (aucune route WebSocket dans ce service). Le carnet de groupe
ne lit en base que les entrées `visibility = group` : aucune entrée privée ne peut en sortir.

Les rôles viennent du hub à chaque appel (rattachement de campagne, `docs/campaign-binding.md`) : un joueur retiré de
la campagne perd aussitôt le carnet de groupe et les entrées qu'on lui a partagées.

## Données

- `notebookentry` : entrée d'un carnet. `campaign_ref`, `character_id` (le carnet où elle vit) et `owner_sub` (son
  joueur), `author_sub` / `author_role` (`player`, `human_gm`, `agent`), `kind` (`note`, `npc`, `place`, `quest`,
  `item`, `document`), `title`, `content`, `codex_ref` éventuelle (`codex:<type>/<slug>`), `source` (`player`,
  `automatic`, `gm`), `visibility` (`private`, `group`, `player`), `shared_with` (`character/<uuid>` quand
  `visibility = player`), `version`, `created_at`, `updated_at`.
  Idempotence : `operation_id` par auteur (même opération = même réponse, autres paramètres = 409
  `operation_conflict`) ; entrée automatique unique par personnage, par campagne et par `codex_ref`.
- `notebookdraft` : brouillon enregistré côté serveur, un pour la note en cours et un par entrée en cours de
  modification. Il survit à une coupure ou à un redémarrage. Il est effacé quand la note est enregistrée avec
  `from_draft: true` (création ou modification) ; une note écrite ailleurs (autre onglet, MCP) ne l'efface pas.

Tables créées au démarrage (`create_all`), comme les autres tables du service.

## REST (`/api/v1`)

| Route | Qui | Effet |
|---|---|---|
| `GET /characters/{id}/notebook?q=&kind=&limit=&offset=` | joueur propriétaire | ses entrées et celles qu'un autre joueur lui a partagées |
| `POST /characters/{id}/notebook` | joueur propriétaire ; MJ humain ou MJ IA | joueur : une entrée ; MJ : un document (voir plus bas) |
| `GET /notebook/{uuid}` | son joueur ; le groupe si `group` ; le destinataire si `player` | une entrée |
| `PATCH /notebook/{uuid}` | joueur propriétaire | modifier (`title`, `content`, `kind`) ou partager (`visibility`, `shared_with`), `expected_version` obligatoire |
| `DELETE /notebook/{uuid}?expected_version=` | joueur propriétaire | supprimer |
| `GET`/`PUT`/`DELETE /characters/{id}/notebook/drafts` | joueur propriétaire | relire, enregistrer, abandonner un brouillon (`entry_id` pour une modification) |
| `GET /campaigns/{slug}/notebook?q=&kind=` | joueurs, MJ et MJ IA de la campagne | carnet de groupe |
| `POST /characters/{id}/notebook/automatic` | MJ IA seulement (`characters:state`) | entrée automatique |

Recherche (CJ-10) : `q` est une suite de mots, tous présents dans le titre ou le texte, sans casse ni accents
(« incendie » trouve « INCENDIÉ ») ; `kind` filtre par type. Les listes sont triées de la plus récente à la plus
ancienne et paginées (`items`, `total`, `limit`, `offset`).

Un joueur qui lit l'entrée d'un autre (`mine: false`) ne voit pas à qui elle est partagée. Il la lit, il ne la
modifie pas (403) : compléter le carnet de groupe, c'est y ajouter ses propres entrées. Partager avec un joueur exige
un personnage de la même campagne (422 sinon) ; l'entrée apparaît dans le carnet de ce personnage seulement.

Un partage ne vaut que tant que le personnage qui a écrit l'entrée (et, pour un partage avec un joueur, celui qui la
reçoit) est dans la campagne, non archivé : détacher ou archiver un personnage retire ses entrées du carnet de groupe
et des carnets où il les avait partagées. Tant qu'il reste joueur de la campagne, le joueur peut les reprendre
(`visibility = private`) ou les supprimer. Un joueur retiré de la campagne par le hub, dont le personnage y reste
rattaché, ne peut plus y toucher : ses entrées de groupe restent dans le carnet de groupe jusqu'au détachement ou à
l'archivage du personnage.

## Relais de la table (lot 1)

Le navigateur d'un joueur n'a qu'un jeton d'audience `rpg-table` ; l'écran du carnet passe donc par le serveur de la
table. Sur les routes REST du carnet, `service/table` muni de `characters:state` peut ajouter l'en-tête
`X-Acting-Sub: user/<id>` (le sujet vérifié de l'humain connecté à son écran). L'appel est alors traité **comme si cet
humain appelait lui-même** : `characters:read` et `characters:write`, rôle relu au hub pour ce sujet à chaque appel
(`player`, ou `gm` traité en MJ humain), compte global actif exigé pour écrire. Toutes les règles ci-dessus
s'appliquent à lui : un joueur relayé ne lit que son carnet, un MJ relayé ne fait que remettre un document.

Tout autre appelant qui envoie cet en-tête (MJ IA, autre service, jeton humain, table sans `characters:state`) ou un
sujet qui n'est pas `user/…` reçoit **403**. Le relais n'existe ni en MCP ni sur les autres routes du service. Sans
l'en-tête, la table reste un service : 404 sur toute entrée privée. Précédent : `acting_sub` de la mémoire de campagne
du hub (`rpg-hub/rpg_hub/core/memory.py`).

## Points d'écriture des autres lots

- **Document du MJ (lot 1, CJ-4)** : `POST /characters/{id}/notebook` par le MJ humain (directement ou relayé par la
  table) ou le MJ IA, `kind = document`,
  `visibility = private` (sinon 403). L'entrée arrive dans le carnet privé du joueur avec `source = gm`. La réponse
  n'est qu'un reçu (`id`, `character_id`, `kind`, `source`, `codex_ref`, `version`, `created_at`) : le MJ ne relit
  pas le carnet. Le joueur la partage ou la supprime ; il ne la réécrit pas.
- **Entrée automatique (lot 2)** : `POST /characters/{id}/notebook/automatic` par `service/gm-agents`, corps
  `{kind: npc|place|quest|item, codex_ref, title, content}`. Idempotente par `codex_ref`, par personnage et par
  campagne : un appel identique ne change rien, un appel différent met l'entrée à jour (nom révélé, faits appris ; `version` + 1).
  gm-agents n'y met que ce que le personnage sait : nom révélé, sinon sa description (« le marchand balafré »).
  Réponse : un reçu. Si le joueur a supprimé l'entrée, l'appel suivant la recrée. Si le joueur l'a partagée avec le
  groupe, la mise à jour y apparaît aussi : c'est ce que le personnage sait, et le joueur a choisi de le partager.
- **Lecture par le MJ IA (lot 3)** : outil MCP `read_group_notebook` (REST `GET /campaigns/{slug}/notebook`), qui ne
  renvoie que le carnet de groupe.

## Épingles de carte (CDC Carte du monde, lot 4 : MO-14, MO-15, CJ-5)

Une entrée `place` peut porter `pin = {map: "codex:map/<slug>", x, y}` (fractions 0..1 de l'image de la carte),
posée à la création (`POST /characters/{id}/notebook`). Elle suit les règles de visibilité de toute entrée : privée par
défaut (ni les autres joueurs, ni le MJ, ni le MJ IA ne la voient), partagée avec le groupe elle apparaît dans le carnet
de groupe avec sa position. `?map=codex:map/<slug>` sur le carnet et le carnet de groupe ne garde que les épingles de
cette carte (la table les affiche sur la carte). Colonnes `pin_map`, `pin_x`, `pin_y` ajoutées au démarrage sur une base
existante (nullables, sans valeur par défaut).

## MCP

`list_notebook`, `read_group_notebook`, `get_notebook_entry`, `add_notebook_entry`, `record_notebook_entry`,
`update_notebook_entry`, `delete_notebook_entry`, `save_notebook_draft`, `get_notebook_drafts` : mêmes règles que
les routes REST qu'ils appellent ; une entrée privée d'un autre renvoie `not_found`. `pin` (ajout) et `map` (lectures)
comme en REST.

## Hors de ce lot

Écran du carnet (rpg-table, lot 1), écriture automatique côté gm-agents (lot 2), export PDF, croquis. Les épingles de la carte
du monde (CJ-5) sont décrites plus haut.
