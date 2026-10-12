# État de jeu — socle du ticket 06

`StateHistory(engine)` utilise les personnages de progression validés et le
catalogue épinglé 1.2.0. Aucun état complet, maximum, propriétaire ni source de
journal n'est accepté depuis une requête joueur. `operate(principal, id,
request, catalog)` reçoit un principal vérifié par la façade ; celle-ci doit
revérifier compte et membership avant chaque appel, même un replay.

Chaque requête contient `expected_version`, `operation_id` UUID canonique,
`kind` et les champs propres à l'opération. La première opération explicite
`initialize` crée les compteurs aux maxima dérivés et reprend l'inventaire de
création. Elle ne peut pas réinitialiser un état existant. Les PV, dés de vie,
emplacements Spellcasting et Pact Magic sont stockés séparément des maxima.
`get_state` revalide progression et journal avant de retourner une copie.

Opérations disponibles :

- `damage(amount)` : absorbe d'abord les PV temporaires, puis réduit les PV
  jusqu'à zéro. Le montant est déjà arbitré ; résistances, mort et effets
  automatiques des conditions ne sont pas exécutés.
- `heal(amount)` : borne les PV au maximum de la table de progression.
- `temporary_hp(amount)` : conserve la plus grande valeur, sans addition.
- `spend_slot(pool, level)` : dépense exactement un emplacement disponible,
  dans `spellcasting` ou `pact`. Le niveau Pact Magic doit correspondre à celui
  de la classe. Aucun lancement ou effet de sort n'est simulé.
- `add_condition(ref)` / `remove_condition(ref)` : références condition du
  catalogue, sans doublon ni application des effets.
- `add_item(ref, quantity)` / `remove_item(ref, quantity)` : objets rules et
  variantes du catalogue, quantités individuelles positives et bornées.
- `equip(ref, equipped)` : objet présent, entraînement d'armure de la classe
  initiale, des classes ajoutées et des choix d'ordre ; au plus une armure et
  un bouclier. Aucun calcul de CA complet ni simulation des mains occupées.

Le socle est privé : compteurs réservés au propriétaire humain avec scope
`characters:state`. L'initialisation demande également `characters:write` ;
l'inventaire demande `characters:write`. Les campagnes, MJ et agents restent refusés tant que le
contrôle membership du ticket07 n'est pas intégré. Le journal attribue la
source `player` depuis le principal serveur ; elle n'est pas une entrée joueur.
Le type `StateEvent` est distinct des révisions existantes, sans modification
rétroactive de leur schéma SQL.

La modification du personnage, sa révision et son événement d'état sont dans
la même transaction. Le contrôle SQL atomique de version accepte un seul
gagnant concurrent. Une même opération retourne son résultat original,
y compris après d'autres opérations ; un corps différent avec le même UUID
échoue. Droits, catalogue, progression, compteurs et journal sont vérifiés
avant chaque replay. Le journal est rejoué depuis l'initialisation et comparé
aux snapshots, pas seulement à leurs checksums. Le coût de validation croît
avec le nombre d'événements ; des checkpoints validés pourront optimiser ce
coût dans un ticket ultérieur.

La progression et le rollback refusent un personnage dont l'état est déjà
initialisé : aucun changement de niveau ne peut effacer les compteurs ni
réaccorder implicitement des ressources. Leur conciliation exige un contrat
explicite de migration d'état, avec contrôle des nouveaux maxima.

Blocage restant : le catalogue1.2.0 expose des remplacements de choix *après*
un repos, mais pas les préconditions du repos, récupération des PV/dés/slots,
recharges des ressources de classe ni règles d'épuisement. Ces données sont
nécessaires avant de terminer06. `short_rest`, `long_rest`, `spend_hit_die`,
`spend_resource` et `exhaustion` échouent explicitement sans mutation. Les dés
sont conservés aux maxima initiaux ; l'épuisement0 et les ressources vides sont
des valeurs initiales, sans prétendre valider leur consommation ou leurs effets.
Aucune colonne numérique de classe n'est arbitrairement convertie en ressource.
Le catalogue devra être étendu, publié et adopté explicitement ; l'ancienne
version demeure immuable.
