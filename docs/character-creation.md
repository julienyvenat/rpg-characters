# Création guidée (ticket 04)

`core.creation.CreationGuide(snapshot, lang)` consomme uniquement le catalogue
épinglé et vérifié, sans réseau ni persistance. `options()` fournit les étapes,
références et libellés de classe/espèce/historique, tailles autorisées, compétences
de classe, paramètres de tableau standard et d'achat de points, provenance et
blocages connus. Les libellés sont ceux de la langue du snapshot (en/fr).

`validate_choices(data)` valide des choix de niveau 1 : références typées,
taille d'espèce, nombre et options de compétences de classe, attribution exacte
du tableau standard ou dépenses dans le budget, augmentations +2/+1 ou trois
+1 parmi les caractéristiques de l'historique. Les caractéristiques de base
et augmentations restent séparées pour vérifier le budget avant les bonus.
La sortie décrit les scores ajustés et les compétences/don de l'historique ;
elle constitue un résultat d'étape, pas une fiche persistable ou un DTO DndSheet.

Les erreurs exposent uniquement code stable, chemin connu et message FR/EN.
Aucune valeur saisie ou clé inconnue n'est renvoyée. Types stricts, listes et
dictionnaires bornés ; booléens et champs supplémentaires refusés.

Le catalogue 1.0.0 déclare `complete_character_creation_validation: false`.
Les langues, paramètres de jets serveur, choix d'équipement de départ,
accessibilité et nombre des sorts, choix d'outils, effets des dons et traits
d'origine supplémentaires ne sont pas assez structurés pour finaliser une
création. Aucun texte de règle n'est interprété pour combler ces lacunes.
`rolled` échoue explicitement ; `finalize(data)` vérifie les étapes disponibles
puis refuse systématiquement la finalisation. Les résultats portent toujours
`complete_character_creation: false`. La capacité complète exige une nouvelle
version rules revue puis une adoption explicite de son hash dans characters.
