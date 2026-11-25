# Revue du delta 20105f0 — 2026-10-19

Verdict : aucune régression nouvelle confirmée dans ce delta ; réserve P2 sur
le rejeu UI de progression, reproduite aussi sur le parent `4a97dc1`.
Le ticket09 reste `doing`, sans PASS global. Cette revue est réalisée par
l'agent auteur du delta ; elle ne remplace pas la revue par un auteur distinct
requise par le ticket.

## R09-01 — P2 — Rejeu de progression interrompu avant le receipt REST

`rpg_characters/api/frontend.py:365-376` reconstruit le formulaire depuis la
fiche actuelle avant de traduire la soumission et d'appeler REST. Après une
progression guerrier 1→2 acceptée, renvoyer le même formulaire, operation_id
et expected_version compris, renvoie 422 : le formulaire reconstruit pour
2→3 exige désormais une sous-classe. Le retry n'atteint donc pas le receipt.
Le niveau reste2, sans double mutation, mais le navigateur affiche un échec
pour une opération réussie (réponse perdue ou double soumission).

Reproduction : `tests/test_review09_probe.py::test_level_up_form_retry`,
marquée xfail strict jusqu'à correction. Le même test appliqué au parent
via git archive reproduit également l'échec : défaut hérité, pas introduit
par20105f0. Prévoir une traduction liée à la version soumise ou un mécanisme
serveur de soumission stable ; préserver les autorisations fraîches et le
refus409 d'un operation_id réutilisé avec un autre contenu. Ne pas court-circuiter
l'autorisation ni considérer un operation_id seul comme preuve de réussite.

## Vérifications

- 89 tests UI/SSO/campagnes/mutations PASS, dont Chromium réel390px, ressources,
  absence d'erreur console et de requête externe ; deux catalogues de progression.
- Sondes supplémentaires : 11 entrées multiclasse, conservation d'une invocation
  accordant un don sur les niveaux2–4 : 12 PASS. Les caractéristiques16 de la
  matrice isolent volontairement les domaines des prérequis de caractéristiques.
- Rejeu UI : 1 échec reproduit puis conservé en xfail strict ; même xfail sur
  le parent archivé. Il ne figure pas parmi les tests PASS.
- Lecture des droits, CSRF/Origin, listes de champs, scopes et délégation REST :
  aucune nouvelle voie de mutation non autorisée constatée.

Commandes :

```sh
.venv/bin/python -m pytest tests/test_frontend*.py tests/test_campaign_operations.py tests/test_api_mutations.py -q
.venv/bin/python -m pytest tests/test_review09_probe.py -q
```

## Portrait

Décision Julien enregistrée : contrôle de propriété côté media, distinct de la
visibilité. Ticket media11 créé ; contrat non encore implémenté. Le propriétaire
attendu doit venir de la fiche autorisée, et media doit comparer sa propre
valeur Asset.owner_sub. Un asset révélé d'un tiers doit être refusé. Identité
serveur dédiée à media, sans retransmission du JWT d'audience characters.

## Actualisation 2026-10-19

Le contrat media11 est désormais livré et revu PASS. Characters15 consomme son attestation dans `PATCH /api/v1/characters/{uuid}/portrait` et `set_character_portrait`, avec propriétaire de la fiche dérivé côté serveur, version/reçu et intégration réelle Hub/media. Rapport : [review-15](review-15.md). L’interface portrait du ticket09 reste à implémenter.

## Résolution ultérieure — 2026-10-19
R09-01 corrigé par `9ba10fc` ; la sonde xfail est devenue PASS. Revue
indépendante PASS limitée au correctif : `docs/review-09-followup.md`.
