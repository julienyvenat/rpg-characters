# Polices des exports PDF

TrueType statiques tirées des WOFF2 de la charte (`../../../web/static/fonts/`) par `scripts/pdf-fonts.py` : un PDF
embarque du TrueType, pas du WOFF2, et une police variable est d'abord fixée à une graisse. Seul le format change ;
le sous-ensemble « latin » reste celui des WOFF2.

| Fichier | Source | Usage |
|---|---|---|
| `cinzel-600.ttf` | Cinzel variable, graisse 600 | titres (police de titres de l'univers par défaut) |
| `spectral-400.ttf`, `spectral-400-italic.ttf` | Spectral 400 | textes d'histoire |
| `geist-400.ttf`, `geist-600.ttf` | Geist variable, graisses 400 et 600 | interface, valeurs |

Licence : SIL Open Font License 1.1, sans « Reserved Font Name » (`../../../web/static/fonts/OFL-*.txt`, installés
dans le même paquet). L'OFL autorise l'intégration dans un document et la redistribution avec la licence.
