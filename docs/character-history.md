# Historique mécanique privé

`core.history.SheetHistory` fournit un socle transactionnel sans façade publique
(ticket07). Le principal doit provenir du vérificateur JWT ; le futur appelant
doit vérifier la fraîcheur du compte avant chaque appel, y compris les retries.
Le propriétaire humain avec scope `characters:read` peut consulter la fiche et
ses révisions, avec `characters:write` importer une fiche ou restaurer une
révision. Les campagnes sont refusées tant que leur autorisation courante ne
peut pas être vérifiée.

L’import valide un `DndSheet` strict et calcule les dérivés avec le catalogue
réel épinglé1.0.0. Il garde explicitement `derived_values_only` ; il ne constitue
pas une validation des choix de création. Les versions enregistrent données,
dérivés, état vide, édition/version/hash du catalogue, auteur, date UTC, opération
UUID et type. Le nom et les descriptions restent des métadonnées sans mutation
exposée dans ce socle. Les snapshots sont bornés256Kio et empreintés SHA-256.

Le rollback crée une nouvelle version, sans modifier les anciennes. Il valide
le snapshot strict, recalcule les dérivés avec la même version du catalogue et
refuse toute migration ou restauration d’état de jeu. Le contrôle
`expected_version` utilise une mise à jour conditionnelle en transaction commune
avec la révision. La répétition exacte de l’opération restitue sa version
résultante ; un payload différent pour le même UUID échoue. L’autorisation
précède toujours la recherche du replay et la pagination de l’historique.

Les tests vérifient permissions, audit, isolation des copies, rollback atomique,
provenance, entrées malformées, retries et deux rollbacks concurrents (un seul
gagnant). La montée complète de niveau et le multiclassage nécessitent encore
un contrat rules de progression et choix au-delà du niveau1.
