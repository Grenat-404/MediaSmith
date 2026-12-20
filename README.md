# MEDIASMITH PORTABLE EDITION

<img src="mediasmith/static/mediasmith/mark.svg" width="72" alt="MediaSmith">

**Windows x64 · Français / English · Version expérimentale / Experimental build**

[Guide français](portable/README.md#français) · [English guide](portable/README.md#english) · [Constructions / Builds](https://github.com/Grenat-404/MediaSmith/actions/workflows/build-portable-windows.yml) · [Releases](https://github.com/Grenat-404/MediaSmith/releases) · [Version serveur / Server edition](https://github.com/Grenat-404/MediaSmith/tree/main)

Une station multimédia transportable sur clé USB, disque externe ou dossier local. Décompressez l’archive **portable** complète, double-cliquez sur `MediaSmith.exe` et choisissez vos fichiers. Les conversions locales fonctionnent hors ligne. Les résultats téléchargés vont dans `Downloads`. Arrêtez la station dans le lanceur avant d’éjecter le disque.

A self-contained media workstation for a USB drive, external disk or local folder. Extract the entire **portable** package, double-click `MediaSmith.exe` and choose your files. Local conversions work offline. Downloads go to `Downloads`. Stop the launcher before ejecting the drive.

Dans [Releases](https://github.com/Grenat-404/MediaSmith/releases), choisissez **MediaSmith-Portable-Windows-x64.zip** pour obtenir `MediaSmith.exe`. Le ZIP « Source code » nécessite une compilation.

Choose **MediaSmith-Portable-Windows-x64.zip** from [Releases](https://github.com/Grenat-404/MediaSmith/releases) for `MediaSmith.exe`. The GitHub source ZIP requires a build.

```powershell
.\portable\build-portable.ps1
```

---

## Documentation de la version serveur / Server edition reference

Les commandes ci-dessous concernent Django et Docker en mode serveur. L’application portable inclut son propre environnement.
The commands below are for the hosted edition. The portable application includes its own runtime.

MediaSmith permet de convertir un fichier, de préparer un extrait ou de traiter un dossier depuis un navigateur. Les médias et les résultats restent dans l’espace privé de l’instance pendant une durée configurable. Un worker séparé exécute les traitements longs.

[Windows](#windows) · [Linux](#linux) · [Docker Compose](#docker-compose) · [Configuration](#configuration) · [Tests](#tests) · [Sécurité](SECURITE.md) · [Nouveautés](CHANGELOG.md)

## Fonctionnalités

- **Français / English** — Choisissez **FR** ou **EN** dans l’en-tête de la station ou sur la page de connexion. La langue change immédiatement, y compris pendant une conversion. La première visite se fait en français. Le cookie `mediasmith_language` conserve la préférence un an, même après déconnexion. Un rechargement vide toujours la station sans arrêter les traitements du serveur.
- **Convertir** — Déposez un fichier ou importez une URL directe autorisée. Consultez les propriétés détectées, sélectionnez les pistes audio et définissez la résolution, la qualité ou une taille maximale.
- **Prévisualiser** — Comparez une image avant et après conversion au même niveau de zoom. Écoutez une piste ou générez un extrait audio ou vidéo d’au plus dix secondes dans la sélection.
- **Monter** — Définissez les bornes d’un extrait, réglez les métadonnées et la pochette, retirez les données de localisation ou recalez des sous-titres SRT et VTT. Les sous-titres peuvent être séparés, intégrés ou incrustés selon le format.
- **YouTube** — Analysez un lien autorisé. Choisissez vidéo avec son, vidéo seule ou audio seul. Le profil de qualité maximale conserve les flux compatibles. Le profil MP4 vise H.264 et AAC.
- **Importer** — Suivez les octets envoyés, le débit et les temps mesurés. Suspendez, reprenez ou annulez chaque envoi. Utilisez HTTPS ou la boucle locale pour accéder à Web Crypto.
- **Traiter un lot** — Combinez fichiers, dossiers et liens. Triez les lignes, recherchez un fichier, sélectionnez des éléments et appliquez des réglages communs ou individuels. Récupérez les résultats choisis individuellement ou en ZIP avec les chemins relatifs.
- **Suivre les tâches** — Consultez l’étape en cours, annulez un traitement ou choisissez la destination des téléchargements si le navigateur le permet.

### Formats de sortie

| Type | Formats |
|---|---|
| Vidéo | MP4, MKV, WebM, MOV, AVI |
| Audio et extraction depuis une vidéo | MP3, WAV, FLAC, M4A, Ogg Vorbis, Opus, AIFF |
| Image | JPEG, PNG, WebP, AVIF, TIFF, BMP, ICO |

Les formats réellement proposés dépendent des encodeurs disponibles. Les images animées et multipages utilisent la première image. Une sortie ICO est limitée à 256 × 256 pixels.

## Architecture

```mermaid
flowchart LR
    B[Navigateur] --> W[Django et API]
    W --> D[(SQLite ou PostgreSQL)]
    W --> F[(Stockage privé)]
    T[Worker] --> D
    T --> F
    T --> M[FFmpeg, ffprobe et Pillow]
    T -. Sources distantes autorisées .-> Y[yt-dlp et import HTTPS]
```

Django sert les pages HTML et l’API. JavaScript gère le lecteur, les réglages et la progression. Le web et le worker partagent la base et les mêmes fichiers privés. En production, Gunicorn et WhiteNoise servent l’application derrière un proxy HTTPS. SQLite convient à un stockage local partagé par les services d’un même hôte. Les [autres configurations de stockage](DEPLOIEMENT.md#stockage-postgresql-et-autres-hébergements) demandent une base et des fichiers accessibles aux deux services.

## Installation locale

Prévoyez **Python 3.13 ou 3.14**, Git, FFmpeg et ffprobe, ainsi que l’espace nécessaire aux sources, fichiers intermédiaires et résultats. Placez les exécutables dans le `PATH` ou définissez `FFMPEG_BINARY` et `FFPROBE_BINARY` dans les deux terminaux. Sous Windows, le projet reconnaît aussi les deux exécutables dans `.tools/ffmpeg/bin/`.

Depuis une copie existante, placez-vous à sa racine. Pour obtenir le code depuis GitHub, utilisez les commandes suivantes.

```sh
git clone https://github.com/Grenat-404/MediaSmith.git
cd MediaSmith
```

Les commandes locales utilisent une base SQLite et une clé de développement créée automatiquement dans `data/`. Réservez ce mode à la boucle locale. Exécutez la création du premier administrateur une seule fois et choisissez vous-même son mot de passe à l’invite.

### Windows

Dans PowerShell, vérifiez que les exécutables sont disponibles, puis installez et démarrez Django.

```powershell
python --version
ffmpeg -version
ffprobe -version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:MEDIASMITH_PRODUCTION = '0'
$env:MEDIASMITH_REQUIRE_LOGIN = '1'
$env:DEBUG = '1'
.\.venv\Scripts\python.exe manage.py migrate --noinput
.\.venv\Scripts\python.exe manage.py createsuperuser --username utilisateur
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Dans un second PowerShell, à la racine du même projet, lancez le worker.

```powershell
$env:MEDIASMITH_PRODUCTION = '0'
$env:MEDIASMITH_REQUIRE_LOGIN = '1'
.\.venv\Scripts\python.exe manage.py media_worker
```

### Linux

Sur Debian 13, installez les prérequis avec `sudo apt install git python3 python3-venv ffmpeg`. Vérifiez la version de Python sur les autres distributions. Lancez l’application avec un compte ordinaire.

```sh
python3 --version
ffmpeg -version
ffprobe -version
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export MEDIASMITH_PRODUCTION=0 MEDIASMITH_REQUIRE_LOGIN=1 DEBUG=1
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py createsuperuser --username utilisateur
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Dans un second terminal à la racine du projet, démarrez le worker.

```sh
export MEDIASMITH_PRODUCTION=0 MEDIASMITH_REQUIRE_LOGIN=1
.venv/bin/python manage.py media_worker
```

Ouvrez **[http://127.0.0.1:8000](http://127.0.0.1:8000)**. Connectez-vous, choisissez **Convertir**, déposez un petit PNG de test et choisissez WebP. Vérifiez le fichier téléchargé après l’état **Terminé**. Si la tâche reste en attente, vérifiez que le worker utilise la même base et les mêmes répertoires que le web.

Gérez les utilisateurs depuis le menu **Administration** ou lancez `python manage.py create_account utilisateur2` avec le Python de l’environnement virtuel. L’inscription publique est désactivée. Aux lancements suivants, seuls le web et le worker sont nécessaires. Après une mise à jour, réinstallez les dépendances et appliquez les migrations avant de redémarrer les deux processus.

## Docker Compose

Pour un serveur Linux, commencez par le [guide d’installation](INSTALLATION_SERVEUR.md). Il décrit une préproduction privée avec proxy, Docker Engine, Compose ≥ 2.33.1, Landlock, seccomp et nftables. Le profil de base utilise un volume nommé et un worker sans accès réseau.

1. Préparez le fichier privé `.env` depuis [le modèle](.env.example). La [procédure de configuration](DEPLOIEMENT.md#préparer-la-configuration-et-le-proxy) génère une clé sans l’afficher. Adaptez l’origine HTTPS, le domaine, la confiance accordée au proxy et les adresses de laboratoire.
2. Préparez le réseau externe dédié `mediasmith_proxy` et le proxy selon le guide. Le serveur web écoute **sur le port interne 8000**. Compose ne publie aucun port sur l’hôte.
3. Depuis le répertoire du projet, contrôlez la configuration, construisez et inspectez l’image avant de la démarrer.

```sh
docker compose -p mediasmith-preprod config --quiet
docker compose -p mediasmith-preprod build --pull
# Effectuer les contrôles d’image du guide avant de poursuivre.
docker compose -p mediasmith-preprod up --no-build --pull never -d web worker
docker compose -p mediasmith-preprod ps -a setup web worker
docker compose -p mediasmith-preprod exec -T web python manage.py check --deploy
docker compose -p mediasmith-preprod exec -T worker python manage.py check_media_engines
docker compose -p mediasmith-preprod exec web python manage.py createsuperuser
```

Le service `setup` applique les migrations et doit sortir avec le code 0. Ouvrez ensuite l’origine HTTPS du proxy privé. Suivez la [recette complète](DEPLOIEMENT.md#vérifier-une-conversion-de-bout-en-bout) avant tout accès externe.

## Configuration

Compose lit `.env`. En lancement Python direct, définissez les variables dans l’environnement des processus. Gardez les valeurs privées hors du dépôt. Les tailles des paramètres `_MB` sont en Mio, soit 1 048 576 octets.

| Variable | Local / modèle Compose | Usage |
|---|---|---|
| `MEDIASMITH_REQUIRE_LOGIN` | 1 / 1 | Connexion requise, imposée en production |
| `MEDIASMITH_ALLOW_UPLOADS` | 1 / 1 | Import de fichiers |
| `MEDIASMITH_ALLOW_DIRECT_URLS`, `MEDIASMITH_ALLOW_YOUTUBE` | 1 / 0 | Sources distantes indépendantes |
| `MEDIASMITH_DATA` | `data/` / `/data` | Base SQLite et répertoires privés par défaut |
| `MAX_INPUT_MB` | 15 360 | Plafond commun à une source et à un résultat, en Mio |
| `UPLOAD_CHUNK_MB`, `UPLOAD_PARALLEL` | 8 et 2 | Taille d’un bloc (1 à 16 Mio) et transferts simultanés par page |
| `MAX_UPLOADS_PER_USER`, `MAX_UPLOADS_TOTAL` | 2 et 8 | Réservations d’import simultanées par utilisateur et sur l’instance |
| `MAX_UPLOAD_SECONDS` | 1 800 | Inactivité maximale d’un transfert segmenté avant purge |
| `MAX_BATCH_FILES` | 64 | Nombre maximal d’éléments d’un lot |
| `MAX_QUEUE_PER_USER`, `MAX_QUEUE_TOTAL` | 8 et 64 | Tâches simultanément en attente ou actives, analyses comprises |
| `MAX_BATCH_MB`, `MAX_STORAGE_MB` | 61 440 et 122 880 dans le modèle | Budgets cumulés du lot et quota global, en Mio |
| `MAX_MEDIA_SECONDS` | 36 000 | Durée source maximale, 10 heures incluses |
| `JOB_TIMEOUT_SECONDS` | 1 800 | Temps maximal de traitement, téléchargement compris |
| `WORKER_CONCURRENCY`, `FFMPEG_THREADS` | 1 et 2 | Traitements simultanés et threads par traitement |
| `RETENTION_SECONDS` | 86 400 | Durée de conservation avant purge par le worker |

### Plafond du serveur et compression volontaire

Avec `MAX_INPUT_MB=15360`, une vidéo de 2 Gio peut produire 3 Gio, et une sortie de 15 Gio exactement est acceptée si les réserves de disque, la file, le lot et les autres quotas le permettent. Au-delà, le worker refuse le résultat. Les flux compatibles sont conservés lorsque le montage et les réglages le permettent.

**Migration** — Supprimez `MAX_OUTPUT_MB` de vos anciennes configurations. Cette variable est désormais ignorée, même si sa valeur était plus basse. Vérifiez `MAX_INPUT_MB` avant de redémarrer les deux services. Si ce paramètre vaut 1024, les deux plafonds restent à 1 Gio. Le budget d’un lot est au moins égal au plafond individuel. Par défaut, sans surcharge, Django le fixe à quatre fois ce plafond et fixe le quota global à huit fois ce plafond. Ce dernier et la réserve de disque restent indépendants. Aucune migration de schéma n’est nécessaire pour cette évolution.

**Compresser vers une taille cible** est désactivé au départ. Activez le réglage pour choisir un préréglage ou saisir une taille en Mio. Le budget tient compte de la durée exportée et des pistes. Un aperçu utilise le débit de l’export prévu. Après des essais bornés, MediaSmith vérifie le poids final, fichiers de sous-titres séparés compris. Dans un lot, la cible s’applique à chaque fichier. 1 Gio vaut 1 024 Mio. Les débits audio et vidéo sont en kbit/s ou Mbit/s décimaux.

### Reprise et organisation des lots

La station transfère deux fichiers à la fois par défaut. Elle conserve le fichier sélectionné et les positions dans la page courante. Chaque morceau est vérifié puis acquitté. Les erreurs temporaires déclenchent au plus trois nouvelles tentatives par morceau avant reprise manuelle. Une file pleine provoque une attente distincte. Un fichier suspendu conserve sa réservation jusqu’à reprise, annulation ou expiration. Après une expiration, sélectionnez le fichier à nouveau.

La barre d’import mesure les octets transmis par le navigateur. Après une interruption, elle revient au dernier morceau confirmé. Le worker vérifie le fichier complet avant l’analyse. Les pourcentages de la file concernent l’étape affichée. La barre du lot mesure la part des octets sources dont le résultat est terminé ou la part des fichiers terminés si les tailles sont inconnues. L’enregistrement dans un dossier choisi peut être mesuré. Un téléchargement classique reste géré par le navigateur.

Les transferts en attente d’admission et la liste des opérations différées restent dans la page. Gardez-la ouverte pour que les lots dépassant la capacité de la file soient admis progressivement. Après F5, les tâches déjà admises poursuivent leur exécution. Le navigateur démarre une nouvelle vue vide. Les transferts incomplets sont abandonnés et le worker nettoie les restes à expiration.

Le nom et la taille servent à signaler les doublons potentiels. Vous pouvez les ignorer, conserver les deux ou remplacer une ligne inactive sans résultat. La sélection s’applique aux réglages, au lancement et au ZIP. **Tout sélectionner** cible les lignes visibles. Sans sélection, les actions de conversion et d’archive concernent tout le lot.

Dans **Renommage automatique**, saisissez par exemple `{nom}_{resolution}_{codec}.{extension}`. Les variables `{format}`, `{date}` (jour d’ajout en UTC) et `{numero}` (rang du fichier dans le lot) sont également disponibles. Appliquez le modèle et vérifiez le nom sous chaque source. Les noms incompatibles sont nettoyés et les conflits numérotés par dossier. Le nom affiché ne sert jamais de chemin de travail.

## Sécurité et limites

- Les routes privées vérifient le propriétaire des tâches. Le profil de production exige HTTPS, une clé externe et des domaines explicites. La protection CSRF et la limitation des tentatives de connexion restent actives.
- Ne traitez que des contenus autorisés. Les sources distantes dépendent des restrictions de la source, du moteur et du filtrage sortant. En production, l’activation nécessite la validation des protections du worker et du réseau. Consultez [les règles de sécurité](SECURITE.md) et [la grille de contrôle](AUDIT_SECURITE.md).
- Un rechargement complet vide la vue, la file affichée et le choix de dossier. Il conserve la session valide et les traitements déjà lancés continuent sur le serveur. Le sélecteur de dossier dépend du navigateur et d’un contexte sécurisé.
- Les aperçus et la qualité de compression dépendent des codecs. Une taille cible peut être impossible à atteindre. Le nettoyage des métadonnées ne masque pas les informations visibles ou audibles.

## Traductions

La station utilise les traductions locales de Django et un catalogue partagé avec JavaScript. Le fichier [django.po](mediasmith/locale/en/LC_MESSAGES/django.po) associe chaque texte français à sa version anglaise. Le catalogue compilé `django.mo` est fourni pour le démarrage local. Les noms de fichiers, les titres et les métadonnées des utilisateurs restent inchangés.

### Maintenir les catalogues

Depuis la racine du projet, dans l’environnement Python de développement, installez `polib`. Cette dépendance sert uniquement à la maintenance.

```sh
python -m pip install polib==1.2.0
python tools/update_translations.py en
```

Le script ajoute les nouvelles clés détectées sans effacer les messages indirects du worker. Si des traductions manquent, il les liste et s’arrête avant la compilation. Complétez les `msgstr` du fichier PO, puis relancez les commandes suivantes. Redémarrez ensuite le serveur web pour vider le cache des catalogues.

```sh
python tools/update_translations.py en
python tools/update_translations.py en --check
python manage.py test tests.test_i18n
```

- Utilisez `{% translate 'Texte' %}` dans les templates et `gettext_lazy` dans les formulaires. Pour le navigateur, utilisez `I18n.set` avec une clé française ou une fonction qui appelle `t`. Passez les données utilisateur dans des paramètres nommés comme `{name}` et conservez ces paramètres dans la traduction. Utilisez `plural` pour les compteurs.
- Ajoutez manuellement au PO les libellés indirects non détectés. Pour les erreurs du worker contenant des valeurs, renseignez aussi `ERROR_TEMPLATES` dans `mediasmith/i18n.py`. Une clé de la station sans traduction s’affiche en français. Les dates saisies comme métadonnées gardent leur format d’origine.
- Pour préparer une langue supplémentaire, lancez par exemple `python tools/update_translations.py de`. Adaptez les règles de pluriel de l’en-tête PO, traduisez, compilez, puis ajoutez `("de", "Deutsch")` à `LANGUAGES` dans `mediasmith/settings.py`. Le sélecteur reprend cette liste.
- Versionnez ensemble le PO et le MO généré par le script. Évitez d’utiliser `makemessages` seul sur ce catalogue partagé, car il ne reconnaît pas toutes les clés JavaScript et les diagnostics enregistrés.

### Compilation Docker

Le contexte Docker inclut les PO et exclut les MO locaux. Le Dockerfile installe GNU gettext et exécute `django-admin compilemessages` dans `/app/mediasmith` avant la collecte des fichiers statiques. Depuis une configuration Docker renseignée selon le guide, reconstruisez et contrôlez l’image avant de la déployer.

```sh
docker compose build
docker compose run --rm --no-deps web python -c "import gettext; assert gettext.translation('django', 'mediasmith/locale', ['en']).gettext('Convertir') == 'Convert'"
```

## Tests

Dans une **copie de test isolée** sans données réelles, activez l’environnement avec `.\.venv\Scripts\Activate.ps1` sous PowerShell ou `. .venv/bin/activate` sous Linux. Vérifiez que FFmpeg et ffprobe sont dans le `PATH`. Les tests Django génèrent leurs propres médias et simulent les destinations réseau.

```sh
python -m pip check
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
```

Pour tester l’interface avec Playwright, installez `python -m pip install playwright`, puis `python -m playwright install chromium`. Un navigateur Chromium déjà installé peut être indiqué avec `BROWSER_EXECUTABLE`. Le parcours HTTPS local utilise deux comptes, un certificat et une base temporaires. Indiquez le chemin de l’exécutable OpenSSL dans `OPENSSL_BINARY`.

```powershell
$env:OPENSSL_BINARY = (Get-Command openssl).Source
python -m tests.browser_production
```

```sh
OPENSSL_BINARY="$(command -v openssl)" python -m tests.browser_production
```

Sous Windows, le test HTTPS utilise un worker de développement. La vérification du confinement est réservée à Linux. Pour tester la connexion HTTP, lancez `python -m tests.browser_auth`. Ce scénario démarre le serveur et le worker avec une base temporaire. Libérez le port 8000 ou définissez `TEST_BASE_URL=http://127.0.0.1:8100` en choisissant un port libre.

Pour les scripts de conversion sans connexion, utilisez uniquement une instance jetable sur la boucle locale. Ouvrez un terminal dédié, pointez `MEDIASMITH_DATA` vers un dossier temporaire vide, laissez `DATABASE_URL`, `MEDIASMITH_JOBS` et `MEDIASMITH_UPLOAD_TEMP` non définies et exécutez `python manage.py migrate`. Définissez `MEDIASMITH_PRODUCTION=0`, `MEDIASMITH_REQUIRE_LOGIN=0`, `DEBUG=1`, `TEST_MANAGE_SERVER=1` et `TEST_MANAGE_WORKER=1`. Lancez `python tests/browser_smoke.py` avec `MAX_INPUT_MB=2` pour le refus des envois trop volumineux.

Rétablissez les limites normales pour `browser_advanced.py`, `browser_batch.py`, `browser_preview.py`, `browser_queue_output.py`, `browser_workspace.py`, `browser_i18n.py` et `browser_youtube.py` dans le même dossier. Le scénario `python tests/browser_i18n.py` vérifie la traduction pendant une conversion WebM, le dossier de sortie simulé et la réouverture du navigateur. Le scénario `browser_youtube.py` simule YouTube. Le scénario réel `tests/youtube_live.py` exige une vidéo autorisée et un réseau adapté. Fermez le terminal de test avant de revenir à l’instance habituelle.

Le scénario `python tests/browser_redesign.py` envoie 20 fichiers. Le test `python tests/browser_layout.py` vérifie les deux langues, onze résolutions et cinq facteurs de zoom simulés en pixels CSS. Les 440 contrôles couvrent une station vide, un média chargé, un lot et une file aux états simulés. Le scénario `python tests/browser_queue_output.py` teste séparément l’annulation de traitements réels et l’écriture dans un dossier de test du navigateur. Indiquez un répertoire privé dans `TEST_SCREENSHOTS` pour garder les captures de contrôle hors du dépôt.

Pour `python tests/browser_transfers.py`, utilisez dans la même instance jetable `MAX_INPUT_MB=64`, `MAX_STORAGE_MB=4096`, `MAX_QUEUE_PER_USER=4`, `UPLOAD_CHUNK_MB=8` et `WORKER_CONCURRENCY=1`. Le scénario interrompt un envoi, simule une réponse perdue, vérifie la reprise, l’annulation, la préparation de 64 fichiers puis l’export d’une sélection de dix fichiers en ZIP. Les tests `python manage.py test tests.test_transfers` simulent les poids de plusieurs Gio et convertissent réellement de petites images.

## Ressources graphiques

Le monogramme et les visuels filaires sont servis localement. Les polices embarquées conservent leurs licences et attributions [Barlow Condensed](mediasmith/static/mediasmith/fonts/barlow-OFL.txt) et [IBM Plex Mono](mediasmith/static/mediasmith/fonts/plex-OFL.txt).
