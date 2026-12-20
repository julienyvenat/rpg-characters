# Exports PDF : socle et fiche de personnage

CDC « JDR 4.0 - CDC Exports PDF » v1.0 (validé le 07/12/2026), lot 0 (YVE-420) : export de la fiche, version normale
et « encre légère » (PDF-1, PDF-4, PDF-6, PDF-7, PDF-8, PDF-10). Ce lot pose le socle repris par le lot 1 (carnet du
joueur, même dépôt) et le lot 2 (journal de campagne).

## Décision : fpdf2, rendu Python pur

| Critère | fpdf2 (retenu) | WeasyPrint (HTML/CSS) |
|---|---|---|
| Image Docker | roues Python seules (fpdf2, fontTools, Pillow, defusedxml) : rien à ajouter à `python:3.10-slim` | Pango, HarfBuzz, cairo/GDK via apt : image plus lourde, mises à jour système à suivre |
| Polices de la charte | TrueType embarquées et sous-ensemblées | idem (`@font-face`) |
| Temps de rendu | fiche de niveau 10 en ~0,2 s sur le NAS (test < 5 s) | ~1 s et plus, mémoire plus élevée |
| Licence | LGPL-3.0 (bibliothèque utilisée telle quelle) | BSD |
| Mise en page | positionnement explicite, flux de texte avec sauts de page | CSS paginé, plus souple |

La fiche est une mise en page dense et positionnée, le carnet et le journal sont des flux de texte : fpdf2 couvre les
deux sans dépendance système. Si le journal illustré (lot 2) demande une mise en page de livre que fpdf2 rend mal, le
lot 2 pourra réévaluer WeasyPrint dans son propre service ; le style et les thèmes ci-dessous restent valables.

## Organisation

| Élément | Fichier | Rôle |
|---|---|---|
| Style de l'univers | `rpg_characters/core/pdf/style.py` | **point unique** de lecture : `universe_style(universe_ref)` → accent, police de titres |
| Thèmes | `rpg_characters/core/pdf/document.py` (`theme(style, ink)`) | `normal` (charte : fond anthracite, texte clair) et `light` (papier blanc, aucun fond sombre) |
| Document commun | `rpg_characters/core/pdf/document.py` (`PdfDocument`) | A4, polices, cadre de page, pied de page, blocs : titre de section, paragraphe, « libellé : texte », case, hexagone, cases à cocher |
| Gabarit fiche | `rpg_characters/core/pdf/sheet.py` (`render_sheet(model, theme)`) | mise en page de la fiche, à partir d'un modèle déjà traduit et filtré |
| Modèle fiche | `rpg_characters/api/pdf_export.py` (`sheet_model`) | fiche REST → lignes traduites FR/EN ; réutilise `frontend_sheet` comme la fiche mobile |
| Route | `rpg_characters/api/characters.py` | `GET /api/v1/characters/{uuid}/pdf`, voir `characters-rest.md` |
| Polices | `rpg_characters/core/pdf/fonts/`, `scripts/pdf-fonts.py` | TrueType tirées des WOFF2 de la charte (OFL) |

Un nouveau gabarit (carnet, journal) ajoute `core/pdf/<document>.py` sur `PdfDocument` et son modèle côté API ; il ne
relit ni les droits ni le style lui-même.

### Style de l'univers (PDF-6), hypothèse du lot 0

La fiche « direction artistique » de l'univers n'a pas encore de partie interface (CDC P13, lot 6, YVE-256 en backlog) :
`universe_style` renvoie les valeurs de la charte (`#d4af64`, Cinzel) pour tout univers. P13.6 y branche la lecture du
codex ; la police de titres doit alors être l'une des polices embarquées (`TITLE_FONTS`), sinon la charte s'applique.

### Encre légère (PDF-7)

`ink=light` ne peint aucun fond : papier blanc, surfaces crème très claires, texte presque noir, accent assombri pour
le texte. Seuls l'accent (filets, hexagones de maîtrise) et le portrait sont colorés ; le remplissage des hexagones
est l'accent éclairci jusqu'à une luminance de 0,6, si bien qu'un accent d'univers sombre (P13.6) reste clair. Le test lit les opérations de
remplissage du PDF et refuse toute zone peinte de luminance inférieure à 0,5.

## Contenu et droits (PDF-1, PDF-4)

La route lit la fiche avec la même autorisation que l'export JSON (`visible(..., full=True)`) : propriétaire, MJ de la
campagne (humain ou service). Le modèle ne reçoit que cette fiche, ses bonus (`check-bonuses`), ses jets
(`roll-options`) et le catalogue épinglé dans la langue demandée ; il ne calcule aucune règle.

Page 1 : identité (espèce, classes et sous-classes, niveau, historique) et portrait ; classe d'armure, initiative,
vitesse, points de vie, PV temporaires, maîtrise, dés de vie ; caractéristiques ; jets de sauvegarde et 18 compétences
(hexagone plein = maîtrise, double = expertise) ; espèce, historique, dons, langues, outils, armures et armes maîtrisées,
états. Ensuite : attaques (armes de l'inventaire, attaque de sort), équipement et bourse, sorts (emplacements à cocher,
sorts mineurs et préparés par niveau, grimoire), capacités de classe, description privée et publique. Une fiche texte
(R-4) exporte son texte et ses descriptions.

Non inclus au lot 0 : les informations données par le MJ et les notes (export du carnet, lot 1), le journal des
révisions. Les capacités de classe et les langues n'ont pas de libellé traduit dans le catalogue : elles s'affichent
comme sur la fiche mobile, depuis leur identifiant. Tailles, types de dégâts et maîtrises d'armures et d'armes, sans
libellé non plus, sont traduits dans `api/pdf_export.py`.

## Règles communes

- Rien n'est conservé sur le serveur : le PDF est construit en mémoire et renvoyé `no-store`.
- Mise en page originale, jamais copiée d'une maquette protégée : seuls l'ordre et la nature des informations suivent
  une fiche de personnage habituelle. Pied de page : attribution SRD 5.2.1 (CC BY 4.0) pour une fiche à règles.
- Le portrait n'est dessiné que s'il s'ouvre en PNG ou JPEG de 16 millions de pixels au plus ; sinon la fiche sort
  sans portrait. Comme les routes d'image, un portrait ou une campagne changé pendant l'appel à Media est écarté.
- Un caractère absent des polices (hors sous-ensemble latin) s'imprime « ? » plutôt que de disparaître.

## Carnet du joueur (lot 1, YVE-421 : PDF-3, PDF-4, PDF-7, PDF-8, PDF-10)

`GET /api/v1/characters/{uuid}/notebook/pdf?lang=en|fr&ink=normal|light` (scope read) renvoie le carnet entier du
joueur : `Notebook.export` relit `personal` sans pagination, donc exactement ce que l'écran du carnet montre (ses
entrées privées, celles qu'il a partagées, celles que d'autres lui ont partagées, documents du MJ et entrées
automatiques). Seul le joueur propriétaire l'obtient ; le MJ, le MJ IA et un autre joueur reçoivent 403, un
personnage inconnu 404. Le relais de la table (`X-Acting-Sub`) fonctionne comme sur les autres routes du carnet.
Une note privée n'apparaît donc que dans l'export de son auteur.

Gabarit `core/pdf/notebook.py` (flux de texte, une section par type, entrées de la plus ancienne à la plus récente,
ligne discrète visibilité · origine · date) ; modèle traduit `notebook_model` dans `api/pdf_export.py`. Fichiers
`<nom>-carnet[-encre-legere].pdf` / `<nom>-notebook[-light-ink].pdf`. Un carnet de 120 longues entrées sort en moins
de 5 s (test).

Non fait ici : le bouton « Exporter en PDF » de l'écran du carnet, qui est dans rpg-table (relais du navigateur).
