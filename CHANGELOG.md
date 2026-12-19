# Journal des modifications de MediaSmith

## Transferts, lots et suivi des traitements

### Importer et reprendre

- Les fichiers locaux passent par des blocs vérifiés. L’interface indique le volume envoyé, le temps écoulé et, si la mesure le permet, le débit et le temps restant.
- Un envoi peut être suspendu, repris ou annulé. En cas de coupure, le navigateur réessaie le bloc jusqu’à trois fois, puis propose une reprise manuelle. Cette reprise exige que la page reste ouverte et que la réservation soit valide.
- Le serveur accepte un bloc déjà reçu si sa position et son empreinte concordent. Le worker relit le fichier avant de l’analyser.
- Un rechargement conserve la langue et ouvre une station vide. Les tâches admises continuent sur le serveur. Les transferts inachevés sont abandonnés et les fichiers expirés sont purgés.

### Organiser le lot

- Les imports et les conversions ont des files distinctes. Si la file du serveur est pleine, la page diffère les prochains envois et lancements.
- La liste affiche les miniatures et les propriétés disponibles. Elle propose recherche, tri, sélection, gestion des doublons, réglages groupés, annulation, relance et téléchargement sélectif en ZIP.
- Les modèles de noms sont facultatifs. Vérifiez le nom proposé avant de lancer les conversions. Les sous-dossiers sont conservés dans le ZIP et les homonymes reçoivent un suffixe.

### Lire la progression

- La bande MEDIASMITH indique l’activité de la page. Les étapes utilisent les mesures des transferts et du moteur lorsqu’elles sont disponibles. La station distingue les mesures des estimations.
- L’aperçu utilise un signal décoratif à vide. Pour les sources compatibles, la forme d’onde et le spectre proviennent de l’extrait audio et l’histogramme de la miniature.
- Les tailles et débits de transfert utilisent les unités binaires françaises et anglaises. Les débits d’encodage restent décimaux. Les durées incluent les heures.

### Mettre à jour une installation

1. Attendez la fin des traitements et sauvegardez la configuration privée. Aucune migration de schéma supplémentaire n’est requise.
2. Choisissez `MAX_INPUT_MB` pour **chaque source et chaque résultat**. Avec 15 360 Mio, les deux plafonds valent 15 Gio. Retirez `MAX_OUTPUT_MB`, désormais ignoré. Une sortie peut être plus volumineuse que la source. Seule l’activation explicite d’une cible demande une compression vers un poids donné.
3. Vérifiez le stockage réel et les quotas. Le modèle prévoit 60 Gio pour les sources du lot, 60 Gio pour ses résultats et 120 Gio au total, y compris les espaces de travail. Ces budgets ne constituent pas une garantie de place libre.
4. Redémarrez ensemble le web et le worker. Le modèle utilise deux transferts de blocs de 8 Mio par page et une conversion à la fois. Prévoyez HTTPS ou la boucle locale pour Web Crypto. Le proxy de recette accepte 18 Mio par requête.
5. Contrôlez un envoi suspendu puis repris, une conversion, un lot et un ZIP dans un espace de test privé.

Voir [le démarrage local](README.md), [l’installation Linux](INSTALLATION_SERVEUR.md), [la recette Docker](DEPLOIEMENT.md) et [les règles de sécurité](SECURITE.md).
