# État de jeu (ticket 06)

`StateHistory(engine)` consomme des personnages de progression validés et un
catalogue explicitement épinglé. Le catalogue **1.3.1**, hash
`6ad959c9e078b6221bee590b688ab3114fcd5100c51bd2707844d0eaf18542b4`,
ajoute repos, dés de vie, épuisement et 18 compteurs actifs déclarés par rules15.
Les anciennes fiches1.2.0 et leur état schéma1 restent inchangés ; elles refusent
ces nouvelles opérations et la progression d'un état initialisé. Aucune
migration automatique de catalogue ou de format n'est réalisée.

`operate(principal, id, request, catalog, server_context=None)` accepte des
DTO stricts : `expected_version`, UUID canonique `operation_id`, `kind`, puis
uniquement les champs de l'opération. La première opération `initialize` crée
les compteurs aux maxima et reprend les objets de création ; elle ne peut pas
réinitialiser un état existant. Avec `wear_armor: true` (YVE-537 : personnages
prêts, formulaire « Suivre les ressources »), l'armure et le bouclier de départ
que la classe maîtrise sont portés ; le champ est journalisé avec la requête et
relu au rejeu, absent il vaut `false`, comme pour les fiches initialisées avant. `get_state` revalide le journal avant lecture.
Les PV, pools de dés, Spellcasting, Pact Magic, conditions, épuisement,
ressources de classe et inventaire restent séparés des maxima dérivés.

Les nouvelles fiches1.3.1 utilisent le schéma2 : `spent` conserve les
consommations, même lorsqu'un rollback retire un pool ou réduit son maximum.
Les ressources disponibles valent `max(0, maximum - consommation)`. Les PV
actuels restent bornés entre zéro et leur maximum : une modification de niveau
conserve les PV actuels, les plafonne si nécessaire et recalcule
`hp_damage = maximum - actuels`. Aucun PV négatif caché ni soin automatique lors
d'une hausse du maximum. Progression
et rollback recalculent les maxima sans effacer ces consommations, restaurer
l'ancien inventaire, ni réaccorder une ressource retirée puis retrouvée. Une
armure dont l'entraînement est perdu est déséquipée, sans supprimer l'objet.
Seule une récupération validée réduit les consommations correspondantes. Les
consommations des pools retirés restent conservées tant qu'une récupération
éligible n'est pas prouvée ; une récupération partielle réduit du quantum
accordé, sans amnistier la consommation dépassant un maximum réduit.

Opérations disponibles :

- `damage(amount)`, `heal(amount)`, `temporary_hp(amount)` : absorption des PV
  temporaires, PV bornés, temporaires non cumulés. Les montants sont déjà
  arbitrés ; résistances, jets de mort et effets de sorts ne sont pas exécutés.
- `spend_slot(pool, level)` : une dépense dans `spellcasting` ou `pact`, avec
  niveau Pact Magic exact et compteur disponible.
- `spend_resource(ref, amount)` : ressources actives du registre, coûts et
  préconditions déclarés ; aucune colonne passive n'est convertie en compteur.
- `add_condition(ref)` / `remove_condition(ref)` : références condition du
  catalogue sans doublon. L'épuisement utilise `exhaustion(delta)` séparément.
  Les bornes et mort à6 viennent du registre ; soins/repos/diminution ne
  peuvent pas ressusciter un personnage mort d'épuisement.
- `add_item`, `remove_item`, `equip` : objets rules/variantes, quantités
  individuelles positives et bornées, entraînement d'armure et au plus une
  armure/un bouclier. Aucune CA complète ni gestion des mains n'est simulée.
- `short_rest`, `long_rest` : préconditions, interruptions, sommeil/activité,
  intervalle depuis le repos précédent et récupérations du registre. Le long
  repos récupère tous les dés actuellement possédés, expire les PV temporaires
  et réduit l'épuisement ; les récupérations de classe restent propres à chaque
  source. Deux événements ne peuvent pas récupérer le même repos ou des périodes
  qui se chevauchent.
- `spend_hit_die(die, rest_operation_id)` : un dé serveur à la fois, après un
  repos court terminé, avant toute autre opération terminant cette phase. Le
  jet est généré par `secrets`, conservé atomiquement et rejoué sans relancer.
- `revert_state(target_version)` : « Annuler le dernier tour » de la table
  (CDC Garde-fous de table, GF-14). Remet l'état de jeu exact de la version
  `target_version` (PV, PV temporaires, conditions, épuisement, emplacements,
  ressources, objets consommés) dans une nouvelle version ; le journal garde
  tout. Réservé au MJ humain et aux services de la campagne (la table), jamais
  au joueur (403). Refusé (422) si la cible n'est pas strictement dans le passé,
  précède l'initialisation de l'état, ou si une révision intermédiaire n'est pas
  un effet de table (repos, dés de vie, inventaire, capacités accordées,
  progression ; les modifications de description ou de portrait passent) : ces
  reçus serveur ne s’annulent pas par ce chemin. La barrière
  « une fois par tour » d'une ressource déjà utilisée reste posée.

`server_context` est une dépendance serveur **hors corps joueur**. Pour un repos,
le fournisseur de temps de campagne livre exactement `rest_id` UUID,
`started_at`, `ended_at`, `initial_hp`, `sleep_seconds`, `light_activity_seconds`,
`interruptions`, `resumed`. Le core complète lui-même le précédent repos long et
le statut de consommation depuis son journal. Pour une ressource nécessitant
un contexte d'action, il fournit `turn_ref`, `action_type` (`magic`/`other`/null),
`spell_ref` ; le core vérifie les sorts accordés et conserve une barrière unique
par personnage/ressource/tour pour Action Surge. Absence de contexte : refus.
Ces fournisseurs doivent décrire les faits autorisés de la campagne ; les
réductions de maxima, variantes de durée et causes d'épuisement non structurées
ne font pas partie du profil baseline. Une façade ne peut convertir des champs
joueur en preuve serveur. Les HTTP/MCP actuels n'injectent pas ces contextes.

Par défaut, le core reste privé : propriétaire humain, scope `characters:state`
pour les compteurs, `characters:write` pour l'inventaire et également pour
l'initialisation. `StateHistory(engine, state_authorizer=provider)` permet un
fournisseur callable serveur qui vérifie compte et membership actuels à chaque
appel, même un replay, puis retourne `player`, `human_gm` ou `agent`. Le core
vérifie propriétaire/préfixe humain/service, scope et campagne ; MJ/agents
peuvent lire et modifier l'état d'une campagne, pas les choix/inventaire. Sans
fournisseur, les campagnes et services restent refusés. La source de journal
vient de ce fournisseur, jamais du corps ou d'un claim ajoutant une permission.
Le raccordement du fournisseur réel aux façades relève de07.

Character, Revision, StateEvent, preuves serveur, repos consommé et utilisation
par tour sont dans une même transaction. Le contrôle SQL atomique de version
accepte un seul gagnant. Un même acteur/opération restitue le résultat original,
y compris après d'autres opérations ; corps ou acteur différent échoue. Les
lectures bornent les révisions à la version du Character chargé, ce qui évite
un faux constat de corruption lorsqu'un autre writer commite entre les SELECT.
Le journal est rejoué depuis la création : choix, niveaux, rollback, état,
preuves et snapshots sont contrôlés, pas seulement les checksums. Le coût croît
avec l'historique ; des checkpoints validés pourront l'optimiser ultérieurement.

Le périmètre est le suivi des compteurs baseline déclarés. Conversions,
restaurations gardées spéciales (Arcane Recovery, Magical Cunning, etc.), effets
arbitraires de dons/espèces/sous-classes/invocations et exécution de combat restent
explicitement refusés ou hors du calcul. La provenance, le catalogue immuable et
les indicateurs `combat_effects_validated: false` restent conservés.
