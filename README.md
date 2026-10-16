# rpg-characters

Fiches et état persistant des personnages de la plateforme RPG.

Contrat v1 : [spec](docs/spec-v1.md), [conventions plateforme](../docs/conventions-inter-services.md),
[identité et autorisation](../docs/identity-v1.md).

Socle exécutable : [installation et configuration](docs/skeleton.md).
JWT et client rules REST/MCP avec cache local ; mécanique et fiches suivent
les tickets du vault liés par `.ai/project_memory`. Dépôt local sans remote.

Paramètres d’initiative et de marche privés, couverture et indisponibilités : [contrat combat](docs/combat-snapshot.md).

Création privée sans univers, création/rattachement en campagne et grants serveur : [contrat campagne](docs/campaign-binding.md).
