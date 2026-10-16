# Revue indépendante — tâche 14

Verdict final : **PASS**, sur `a98a79d` corrigé par `99046f2`, le 2026-10-16.
Le finding initial P2 ci-dessous a été corrigé avant acceptation.
Reviewer indépendant du développeur ; aucun code métier modifié.

Le scénario réel commité a été exécuté : **1 PASS, zéro skip, en27,81s**.
Vrais hub/rules/codex/characters, création/rattachement, assignation hub,
présence et contexte puis vrais validateurs/sources table, sans SQL campaign_ref.
Le correctif hub `ec6e776` satisfait le contrat de lecture de la fiche.

P2 : une exclusion de la campagne cible après la première validation permet
encore le rattachement d'une fiche privée. Access.campaign vérifie le rôle,
puis le catalogue et le replay sont lus ; set_campaign ne revalide ensuite
que le compte et l'ancienne campagne, qui vaut None. La mise à jour retourne200
et écrit campagne/version alors que le sujet a été exclu de la cible.

Reproduction indépendante : `tests/test_review14.py` retire l'appartenance
juste après la validation cible. Attendu404 sans effet ; observé200/version2.
Ce constat a entraîné un retour doing avant correction. Le correctif
`99046f2` relit la campagne cible et son grant après catalogue/replay, vérifie
l’humain en dernier puis autorise CAS ou reçu. Création et retry appliquent
la même frontière après calcul des choix.

Revue finale : correctif commité relu et `git show --check 99046f2` PASS.
`pytest -q tests/test_review14.py tests/test_campaigns.py
tests/test_campaigns_real.py` exécuté indépendamment : **11 PASS, zéro skip,
en39,93s**. La régression indépendante d’exclusion, les probes après replay
et création, les reçus/CAS/concurrence, la migration conservant les données
et le cycle réel création→assignation→présence→table sont acceptés.

La tâche14 est done. La création privée sans univers et la campagne/univers
vérifiés suivent le choix produit ; aucun transfert/détachement implicite
n’est ajouté. Ce delta ne clôt pas les façades/UI générales07–09 ni le
contrat de fiche engagée en session. Dépendance de parcours produit table06/10
satisfaite sur ce périmètre ; aucun SQLcampaign_ref nécessaire.
