# Contexte de fiche pour le moteur de règles — lot 9

Source : CDC « Moteur de règles exploitable par des routines » v1.0 (RM-2, RM-14 à RM-16).
rpg-rules résout les actions sans mémoire : la table lui envoie, à chaque demande, l'extrait de fiche de chaque
personnage concerné. rpg-characters fournit cet extrait et applique ensuite la part de la fiche (emplacements,
objets consommés, PV). Hormis la classe d'armure, aucune règle de jeu n'est calculée ici : le moteur déduit lui-même le DD, le bonus
d'attaque de sort et le coût réel.

## Lecture : `GET /api/v1/characters/{id}/rules-context`

Lecture complète requise (propriétaire, MJ de la campagne, service de table), `characters:read`.
MCP : `get_rules_context`.

```json
{"schema_version": "1", "character_id": "character/…", "character_version": 12, "edition_id": "dnd5e-srd-5.2.1",
 "catalog": {"mechanics": {"version": "1.2.0", "sha256": "…"}, "resolution": {"version": "1.3.0", "sha256": "…"}},
 "creature": {"kind": "character", "name": "Mage", "level": 7, "abilities": {"str": 8, "dex": 14, "…": 0},
   "armor_class": 12, "proficiency_bonus": 3, "save_proficiencies": ["int", "wis"], "skill_proficiencies": ["arcana"], "skill_expertise": [],
   "classes": [{"class": "class/wizard", "level": 7}], "spell_slots": {"1": 4, "2": 3, "3": 3, "4": 1},
   "invocations": [], "prepared_spells": ["spell/fireball", "…"],
   "inventory": [{"id": "equipment/component-pouch", "ref": "equipment/component-pouch", "name": "component pouch",
                  "quantity": 1, "value_gp": 25.0}],
   "hit_points": {"current": 40, "max": 44, "temp": 0}},
 "unavailable": {}, "sources": {"license": "…", "attribution": "…"}}
```

- Les identifiants de caractéristiques sont ceux du paquet de résolution : la correspondance se fait sur les
  libellés anglais publiés par `GET /api/v1/editions/{édition}/resolution` (mis en cache comme les autres lectures).
  Si elle échoue, `abilities` manque et `unavailable.abilities` vaut `ability_labels_mismatch`.
- Maîtrises de sauvegarde : celles de la classe de départ, comme `check-bonus`.
- Emplacements restants par niveau (niveaux ayant un maximum), emplacements de pacte avec leur niveau.
- Objets : `id` = `ref` (ou `ref#instance`), valeur en po depuis le catalogue épinglé, nom tiré de la référence
  ou de l'objet du codex.
- Vision dans le noir (CDC Murs, portes, vision et éclairage, MV-15) : `darkvision_ft`, portée en pieds de l'espèce
  de la fiche, lue dans `light.species_darkvision_ft` du même catalogue de résolution (paquet 1.5.0 et suivants) ;
  absente si l'espèce n'en a pas ou si le catalogue ne la donne pas.
- Espèce (CDC Butin, BU-10) : `species`, l'espèce de la fiche (`species/<slug>`), pour la capacité de charge (un
  Goliath compte une taille de plus).
- Perception passive (MV-23, portes secrètes) : `passive_perception` = 10 + bonus de `check-bonus` `skill/perception`
  (glossaire SRD « Passive Perception ») ; absente si ce bonus est indisponible.
- Classe d'armure (YVE-325) : `armor_class`, calculée depuis l'équipement **porté** (`equipped`) et le catalogue épinglé :
  armure (Dextérité plafonnée selon la catégorie), bouclier, style Défense ; sans armure, la meilleure formule parmi
  10 + DEX, barbare, moine (perdue avec un bouclier) et ensorcellement draconique, jamais deux à la fois. Absente avec sa
  raison dans `unavailable.armor_class` : `game_state_not_initialized`, `missing_armor_rule`, ou
  `unsupported_equipped_item` (objet porté du codex sans équivalent `rules:equipment/…`, par exemple un objet magique).
  Les effets temporaires (Armure du mage, Bouclier, abri) ne sont pas comptés, et ni la table ni le moteur ne les ajoutent
  aujourd'hui : le MJ donne alors la bonne valeur dans `ac` de l'action. Le butin du groupe tenu par un personnage n'est pas
  lu non plus. L'équipement d'un personnage neuf n'est pas porté tant qu'il ne l'équipe pas.
- États, concentration, mains libres, position et éclairage de la case sont tenus par la table (RM-2).

## Écriture : `POST /api/v1/characters/{id}/rules-effects`

`characters:state` ; propriétaire, MJ humain ou service MJ de la campagne (la table). MCP : `apply_rules_effects`.

```json
{"operation_id": "…", "expected_version": 12, "confirmed": true,
 "effects": [{"brick": "resource.spend", "resource": "spell_slot", "slot_level": 4},
             {"brick": "item.consume", "item": "equipment/diamond", "quantity": 1, "spell": "spell/revivify"},
             {"brick": "outcome.damage", "total": 7}]}
```

| Brique | Opération appliquée |
| --- | --- |
| `resource.spend` (`spell_slot`, `pact_slot`) | `spend_slot` (niveau vérifié) |
| `item.consume` | `consume_item`, **seulement avec `confirmed: true`** (confirmation du joueur, RM-16) ; objet libre, non marqué ; audité (`ItemAudit`, raison `rules:<sort>`) |
| `outcome.damage` / `outcome.healing` | `damage` / `heal` du total résolu (PV temporaires d'abord, plafond au maximum) |

Toute autre brique est refusée (422) sans rien appliquer. Chaque brique devient une opération versionnée, avec un
`operation_id` dérivé de celui de la demande : une nouvelle tentative rend le même reçu.

## Vérification

`tests/test_armor_class.py` (classe d'armure), `tests/test_rules_context.py` (projection, libellés, cache, refus, idempotence, MCP) et, dans rpg-table,
`tests/test_rules_engine_real.py` (vraie pile : la Boule de feu retire l'emplacement de niveau 4).
