# Audit de sécurité de MediaSmith

Cette grille publique décrit les contrôles à reproduire sur chaque version. Les résultats d’une instance, ses journaux, ses adresses et les rapports détaillés restent privés. Exécutez les essais avec des comptes, certificats, médias et services factices dans un environnement isolé.

## Contrôles

Pour chaque ligne, consignez la version, le résultat, la preuve et toute action restante dans un rapport privé. Indiquez « non vérifié » si la preuve manque. Un test local ne valide pas le déploiement sur un autre système.

| Élément | Risque | Gravité | Protection | Preuve attendue | Vérification complémentaire |
|---|---|---|---|---|---|
| Connexion, administration, CSRF, sessions | Accès anonyme, requête forgée, session réutilisable après déconnexion | Élevé | Connexion imposée en production, comptes créés par l’administration, cookies Secure/HttpOnly/Lax, jeton masqué et session invalidée côté serveur | Connexion refusée sans compte, rejet CSRF et invalidation après déconnexion | Vérifier les en-têtes et les cookies à travers le vrai proxy |
| Tentatives de connexion et débit API | Deviner un mot de passe ou saturer le service | Élevé | Fenêtres applicatives par IP et par utilisateur et codes 429 avec `Retry-After` | Réponses 401, 403 et 429 avec les comptes de test | Régler et tester les limites du proxy et la véritable IP client |
| Droit sur tâches, aperçus, sous-titres, pièces jointes et ZIP | Accès croisé entre comptes, y compris via un ancien lien direct | Élevé | Contrôles de propriétaire au web et dans la préparation du ZIP, réponses privées sans cache | Deux comptes isolés, refus des liens directs après déconnexion | Rejouer le test derrière le proxy ou CDN de production |
| Fichiers et noms ZIP | Lecture hors dossier, écrasement ou traversée à l’extraction | Élevé | Noms internes générés, lecture bornée aux tâches, chemins d’archive relatifs et non ambigus | Rejet des chemins interdits, gestion des noms réservés et doublons ZIP | Rejouer la vérification des liens symboliques sur Linux |
| Descripteurs Linux et liens symboliques réels | Résolution d’un lien vers un autre fichier privé | Élevé | Ouverture Linux par descripteurs avec `O_NOFOLLOW` et vérification de type, rejet des jonctions sous Windows | Sur Linux, création d’un lien factice et refus de sa lecture | Exécuter le test des liens sur un hôte Linux |
| Destination, DNS et redirections des imports | Accès au LAN, à la box ou aux métadonnées cloud | Critique | IP globales requises, nouvelle résolution à chaque redirection, IP épinglée, blocage des plages privées, pseudo-publiques et des alias propres au site | DNS simulé, refus IPv4 et IPv6, réponse trop volumineuse sans taille annoncée | Renseigner les noms et IP propres au futur réseau et valider la sortie réelle |
| YouTube, miniatures et sous-titres | Transport secondaire qui échappe à la validation ou transfert non borné | Élevé | Transport HTTPS contrôlé pour yt-dlp, limites de requêtes et d’octets, sous-titres préparés par le worker | Tests du transport contrôlé et du parcours YouTube simulé | Tester un contenu autorisé depuis l’adresse de sortie réelle |
| YouTube sur Internet | Flux réels ou ressources secondaires incompatibles avec la politique de sortie | Moyen | Activation indépendante et test du runtime Deno au démarrage lorsque YouTube est actif | Analyse et téléchargement d’une vidéo de démonstration autorisée | Vérifier les formats, miniatures, sous-titres et l’export réel après validation du pare-feu |
| Isolation et droits déclarés dans Compose | Accès au réseau général de l’hôte et privilèges excessifs | Critique | Ponts dédiés, ports applicatifs privés, UID 10001, racine en lecture seule, tmpfs, capacités retirées, limites CPU/RAM/PID | Résolution des configurations de base, avec sortie, avec PostgreSQL et avec les deux options | Construire les images et inspecter les montages, réseaux et limites effectifs sous Linux |
| Pare-feu Linux et séparation en fonctionnement | Atteindre l’hôte, les autres conteneurs, un chemin DNAT ou un alias public | Critique | Modèle nftables `input`, `forward` et filtrage de pont, sortie fermée par défaut | Maquette réseau, compteurs de refus et persistance après redémarrage | Vérifier la syntaxe et les flux sur une maquette, contrôler la persistance et les compteurs après redémarrage |
| Confinement natif Linux | Accès au réseau, aux secrets ou aux fichiers d’un autre traitement depuis un moteur | Critique | Arguments sans shell, protocoles limités, Landlock, seccomp, environnement minimal, dossier et processus dédiés | Mire et contrôles négatifs du worker par check_media_engines | Démarrer le worker Linux et exécuter `check_media_engines` dans le conteneur |
| Limites des médias et du stockage | Import excessif, cumul de lots, file pleine ou saturation du disque | Élevé | Plafonds configurables, réservations, compteurs de transferts, marge physique, durée source maximale de 10 h | Bornes de durée, lot trop volumineux et refus de transfert | Vérifier le disque, les quotas au niveau système et les limites de transfert du proxy |
| Annulation et purge | Sous-processus et fichiers temporaires abandonnés | Élevé | Arrêt des traitements, réconciliation des tâches interrompues, purge des médias, sessions et envois | Annulation avant et pendant la conversion, reprise et suppression des temporaires | Tester un arrêt et un redémarrage de conteneur en cours de conversion |
| Paramètres et en-têtes HTTPS | XSS, clickjacking, fuite par cache ou par en-tête forgé | Élevé | CSP, Permissions-Policy, refus des frames, nosniff, cookies de production et restrictions sur le proxy direct | Contrôle HTTPS, rejet des en-têtes non fiables, check --deploy | Certificat, TTL HSTS et comportement du reverse proxy sur le vrai domaine |
| Confidentialité des réponses | Traces, chemins ou URL avec paramètres exposés | Moyen | Détails du moteur retirés des API et du lot en production, journaux Gunicorn sans requête complète, médias hors des fichiers statiques | Messages publics filtrés et absence de cache des ressources privées | Faire la même vérification sur les journaux du proxy et du fournisseur |
| Dépendances Python | Failles connues dans Pillow et filelock | Élevé | Versions minimales relevées vers Pillow 13 et filelock 4.5.1 | Installation dans un environnement vierge, pip check et audit de dépendances | Refaire le scan à chaque mise à jour des paquets et de l’image |
| Image, FFmpeg et chaîne de livraison | Composants système ou noyau vulnérables | Élevé | Base Debian maintenue, mises à jour APT à la construction, base épinglable par digest, contexte Docker en liste d’autorisation | Rapport de scan de l’image construite et contrôle des paquets | Scanner le digest effectivement déployé, vérifier le noyau et les versions APT, corriger ou traiter les alertes |
| Fichiers de configuration et secrets | Secret ou données locales dans un artefact ou dans l’historique Git | Élevé | `.env.example` sans secret, fichier secret accepté, exclusions Git et Docker | Revue de l’index, des ressources, des identités et des secrets de chaque référence publiée | Refaire le contrôle sur les artefacts et le dépôt distant après publication |
| Stockage partagé et PostgreSQL | Montage incohérent, perte de verrou, base écoutant hors du réseau privé | Élevé | Volume privé partagé, option de pont PostgreSQL dédié et TLS avec vérification du nom | Test de visibilité des fichiers, de verrouillage et de restauration | Vérifier visibilités, verrous, sauvegarde/restauration et TLS sur la plateforme |

## Vérifications reproductibles

Suivez les [instructions de test](README.md#tests) pour les prérequis, les variables à fournir et la base temporaire. Installez les outils de développement uniquement dans un environnement de test.

```bash
python manage.py test
python -m tests.browser_auth
python -m tests.browser_production
python -m pip_audit -r requirements.txt
```

Utilisez une base et des fichiers temporaires. Le script navigateur HTTPS crée son certificat de test et ses comptes. Dans son exécution Windows, le web emploie les réglages de production et le worker de développement exécute la conversion. Les autres paramètres d’exécution des scripts sont décrits dans le [README](README.md).

Le contrôle Django de production doit utiliser une origine HTTPS fictive, une clé éphémère, DEBUG désactivé et des hôtes explicites. Examinez notamment les avertissements HSTS avant toute activation sur le domaine réel. Les scénarios simulés ne dispensent pas d’une validation séparée des sorties réseau.

Pour la recette Linux, utilisez [le guide de déploiement](DEPLOIEMENT.md) et [l’architecture et les règles réseau](SECURITE.md). Vérifiez aussi l’image construite et le noyau via le suivi de sécurité de votre distribution. [Django 5.2.20](https://docs.djangoproject.com/en/dev/releases/5.2.20/), [Pillow 13](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html), [FFmpeg chez Debian](https://security-tracker.debian.org/tracker/source-package/ffmpeg)

## Décision de déploiement

- **Local** — Limiter le serveur de développement à la boucle locale et vérifier une conversion complète avec un compte dédié.
- **Préproduction privée** — Suivre le [guide d’installation](INSTALLATION_SERVEUR.md), conserver les imports distants désactivés et tester sur Linux la maquette réseau, les permissions, le confinement, la sauvegarde et le redémarrage.
- **Accès Internet** — Vérifier l’image réellement construite, les correctifs, le proxy HTTPS, le filtrage indépendant, les quotas et la restauration. Les fonctions distantes restent fermées tant que la preuve réseau et son renouvellement ne sont pas validés.
