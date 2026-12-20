# MEDIASMITH PORTABLE EDITION

[Français](#français) · [English](#english) · [Windows CI](https://github.com/Grenat-404/MediaSmith/actions/workflows/build-portable-windows.yml) · [Releases](https://github.com/Grenat-404/MediaSmith/releases) · [main](https://github.com/Grenat-404/MediaSmith/tree/main)

## Français

### Première utilisation

Version expérimentale pour Windows 10 x64 récent et Windows 11 x64 avec .NET Framework 4.8, navigateur moderne et compte standard. Utilisez un ordinateur de confiance. Prévoyez deux cœurs, 4 Gio de mémoire ou plus et de préférence un SSD ou une clé USB 3.0. Pour les gros fichiers, préférez NTFS ou exFAT. Le dossier décompressé occupe environ 400 Mio. Gardez au minimum la réserve de 512 Mio et 64 Mio de travail, plus les fichiers source, les résultats, les aperçus et les copies finales. Pour un gros export, prévoyez jusqu’à deux copies de la source et deux du résultat, davantage pour les lots et leur ZIP.

1. Consultez les [versions publiées](https://github.com/Grenat-404/MediaSmith/releases). Cherchez le paquet **MediaSmith-Portable-Windows-x64.zip** et son fichier **.sha256**. Si aucun paquet portable n’est disponible, utilisez la reconstruction ci-dessous. Le téléchargement « Source code » contient uniquement les sources.
2. Comparez l’empreinte au fichier fourni avec la même construction. Une empreinte détecte une différence, sans authentifier à elle seule l’éditeur.
3. Décompressez l’intégralité du ZIP dans un **nouveau dossier accessible en écriture**. Préférez un chemin court pour l’Explorateur et les utilitaires multimédias. Gardez `runtime`, `application` et `LICENSES` à côté de `MediaSmith.exe`.
4. Double-cliquez sur **MediaSmith.exe**. Le lanceur crée le profil, migre SQLite et attend le worker et le serveur avant d’ouvrir le navigateur. Au besoin cliquez sur **Ouvrir MediaSmith**. Le programme est non signé. Respectez les avertissements Windows, ne désactivez aucune protection.
5. Dans **Convertir**, déposez un fichier ou choisissez **Sélection directe dans Windows**. La sélection native évite l’envoi HTTP et crée un instantané privé. Sur NTFS les tâches peuvent partager cet instantané via un lien physique interne. L’original reste indépendant. Pour les dossiers, utilisez **Traitement par lot**.
6. Choisissez **Emplacement de sortie** dans les réglages. Le lanceur ouvre un sélecteur Windows. **Paramètres** propose aussi le dossier Téléchargements Windows. Cliquez sur **Télécharger** pour conserver le résultat dans `Downloads` ou le dossier choisi. Un homonyme reçoit un suffixe. Un téléchargement classique de secours suit les réglages du navigateur.
7. **Arrêter MediaSmith** permet d’attendre ou d’annuler les tâches actives. Laissez se terminer les copies de résultats. Attendez la confirmation, fermez la fenêtre et utilisez **Éjecter** dans Windows. Fermer le navigateur ou réduire le lanceur laisse tourner les traitements. La zone de notification propose la réouverture, les réglages, l’état et l’arrêt. Une nouvelle ouverture ou F5 réinitialise la vue, y compris les liens de téléchargement. Enregistrez les résultats avant de quitter cette vue.

```powershell
Get-FileHash .\MediaSmith-Portable-Windows-x64.zip -Algorithm SHA256
Get-Content .\MediaSmith-Portable-Windows-x64.zip.sha256
```

### Stockage et réseau

- **Strict**, par défaut, conserve `config/settings.json`, `config/instance`, `data/database`, les travaux sous `data/temporary` et les exports dans `Downloads`. Les dossiers situés dans la distribution sont relatifs. Si un dossier externe disparaît, vérifiez l’avertissement et la destination de repli avant de télécharger. Les préférences sont locales en clair et peuvent contenir un chemin privé. Protégez le support. Windows et le navigateur peuvent conserver des traces, des historiques et des caches.
- **Performance** utilise un espace de travail privé sous le dossier SSD choisi ou sous `LocalAppData`, dans `.mediasmith-<identifiant>`. Préférez un répertoire NTFS réservé à votre compte. Le profil reste sur la clé. Un arrêt normal supprime les travaux temporaires. Après une coupure, redémarrez sur le même PC avec le même espace de travail pour récupérer les anciens répertoires marqués. Un fichier `.part` laissé par une coupure pendant l’export dans un autre dossier peut nécessiter un contrôle manuel. Les exports finalisés sont conservés.
- **Taille**. La limite commune d’entrée et de sortie est de 15 Gio par défaut et la durée de 10 h incluses. La compression ciblée est facultative. Le délai de traitement distinct est de 30 min. FAT32 limite chaque fichier à 4 Gio moins un octet. La station adopte un plafond prudent de 4 095 Mio pour le travail sur FAT32. Elle vérifie la capacité et la réserve avant les travaux, surveille l’espace disponible et vérifie la copie finale. Lorsque la taille reste inconnue, un traitement peut encore être arrêté en cours de route.
- **Réglages**. Modifiez la langue, les dossiers, la concurrence (1 à 4 traitements et 1 à 4 transferts), la taille en Mio, la réserve, le démarrage du navigateur, la zone de notification, le nettoyage (1 h ou 24 h en fonctionnement), les services Internet, les mises à jour ou l’accélération H.264. Redémarrez pour appliquer les changements au moteur, au stockage et au réseau. L’accélération est facultative, testée par encodage au démarrage et limitée aux sorties compatibles hors cible. Sans encodeur disponible, la station utilise le CPU. **Valeurs par défaut**, puis **Enregistrer** rétablit le profil.
- La conversion, les aperçus et les lots locaux utilisent les moteurs et les ressources intégrés. YouTube et les URL HTTPS sont désactivés séparément par défaut. Leur activation et la recherche optionnelle des versions sur GitHub nécessitent Internet. N’importez que les contenus autorisés. Les restrictions de la source, du réseau ou de la région s’appliquent.

### Architecture et limites de confiance

Le lanceur WinForms utilise les composants Windows et des canaux privés pour le démarrage et les sélections natives. Python embarqué charge la même application Django, les migrations, les traductions et le worker que la branche serveur. Waitress écoute exclusivement sur `127.0.0.1`, sur 8765 ou un port libre. Une invitation aléatoire valable 45 secondes est retirée du fragment de l’adresse avant l’échange POST à usage unique. Session Django à durée de vie locale, compte sans mot de passe ni privilèges, contrôle d’origine, d’hôte, de propriétaire et CSRF restent actifs. Ne partagez jamais l’adresse d’ouverture. Les téléchargements passent un identifiant de tâche au serveur. Les chemins proviennent du lanceur.

Le mode dossier avec Python embarqué évite l’extraction complète à chaque ouverture et les chemins d’un environnement virtuel. PyInstaller en dossier aurait nécessité des règles spécifiques de collecte pour Django, Pillow et yt-dlp. Nuitka standalone aurait ajouté une chaîne de compilation et des adaptations pour les mêmes imports dynamiques. Un petit lanceur séparé permet de conserver la structure Python et de remplacer ultérieurement l’interface et les binaires pour une autre plateforme. Seul Windows x64 est fourni.

Le groupe de processus Windows assure l’arrêt des descendants du lanceur. Cette édition locale ne fournit ni Landlock, ni seccomp, ni pare-feu de conteneur. Elle fonctionne avec les droits du compte Windows et s’adresse à un seul utilisateur sur une machine de confiance. N’exposez jamais le port, n’exécutez pas une copie modifiée ou provenant d’un support non fiable et ne lancez pas plusieurs clones du même profil en mode performance. Aucun service Windows ni changement global du PATH, du registre ou du pare-feu n’est requis.

### Construction, mises à jour et dépannage

Sur un poste de construction Windows x64, prévoyez Git, Python 3.14 x64 avec venv et pip, le compilateur .NET Framework 4.x fourni par Windows, PowerShell, Edge ou Chromium, Internet au premier build et plusieurs Gio libres. Dans un nouveau dossier de travail, utilisez les commandes de [reconstruction](#build). Les versions et SHA-256 sont fixés dans `requirements-portable.txt`, `requirements-test.txt` et `scripts/package.py`. Les outils de test et l’environnement de compilation restent hors du paquet. Le script refuse de remplacer une ancienne distribution. Les tests lancent deux copies temporaires, dont une fermeture forcée de la seule fenêtre de test. L’environnement du lanceur de test empêche l’ouverture automatique du navigateur personnel. Edge utilise un profil jetable.

Arrêtez la station. Sauvegardez `Downloads` et les destinations personnalisées. Conservez l’ancienne distribution complète à part. Décompressez la nouvelle dans un dossier vide. Reprenez vos exports et éventuellement `config/settings.json` après contrôle des chemins. Conservez des identifiants d’instance distincts. Inutile de transférer la base temporaire entre versions. Pour revenir en arrière, arrêtez la nouvelle station et rouvrez l’ancien lanceur. En cas de profil bloqué, renommez `config/settings.json` après arrêt pour revenir aux réglages initiaux, sans toucher à vos médias.

Si le démarrage échoue, vérifiez le dossier complet, le droit d’écriture, le chemin, les fichiers extraits et la réserve. Si l’espace manque, choisissez un autre support ou le mode performance. Si le navigateur s’ouvre trop tard ou si le lien a expiré, utilisez **Ouvrir MediaSmith**. Si un export échoue, vérifiez l’espace du dossier final, son système de fichiers et les droits. Un lecteur réseau, un lien symbolique ou une jonction ne sont pas des destinations prises en charge.

### Diffusion

Le dossier `LICENSES` rassemble les notices, les licences des dépendances et des polices, ainsi que la configuration du fournisseur de FFmpeg. Les programmes FFmpeg et ffprobe Essentials de Gyan sont distribués sous GPL v3. Les bibliothèques liées et les autres composants ont leurs propres conditions. Avant toute redistribution publique, réunissez et vérifiez les sources correspondantes complètes, les scripts de construction et les mentions applicables à **chaque** composant. Le seul lien vers FFmpeg amont ne couvre pas nécessairement les bibliothèques liées. La construction locale est expérimentale. Voir la procédure de [publication](#release) ci-dessous.

## English

### First use

This experimental build targets recent Windows 10 x64 and Windows 11 x64 with .NET Framework 4.8, a modern browser and a standard account. Use a trusted computer. Allow two CPU cores, 4 GiB of RAM or more and preferably an SSD or USB 3.0 drive. The extracted folder is about 400 MiB. Allow the 512 MiB reserve, at least 64 MiB of workspace and space for sources, results, previews and saved copies. A large job may require twice the input size and twice the output size, plus additional space for batches and their ZIP.

1. Look for **MediaSmith-Portable-Windows-x64.zip** and the matching **.sha256** on [Releases](https://github.com/Grenat-404/MediaSmith/releases). If there is no portable package, use the [build instructions](#build). A GitHub source archive requires compilation.
2. Run `Get-FileHash .\MediaSmith-Portable-Windows-x64.zip -Algorithm SHA256` and compare against `Get-Content .\MediaSmith-Portable-Windows-x64.zip.sha256` from the same build. A checksum alone cannot authenticate a publisher.
3. Extract everything into a new writable directory. Keep the path short for Windows Explorer and media tools. Keep `application`, `runtime` and `LICENSES` alongside `MediaSmith.exe`.
4. Double-click **MediaSmith.exe**. The launcher creates the profile, migrates SQLite and waits for the worker and web server before opening the browser. Choose **EN**. The launcher is unsigned. Respect SmartScreen warnings and keep all Windows protections enabled.
5. Under **Convert**, drop a file or choose **Select directly in Windows**. Native selection skips HTTP upload and takes one private snapshot. On NTFS, tasks may share this snapshot via internal hard links, separate from the original. Use batch mode for folders.
6. Choose an output folder in output settings. The native settings also provide the Windows Downloads shortcut. Click **Download** to save to the portable `Downloads` directory or the chosen location. Duplicate names receive a suffix. The browser fallback uses your browser download preferences.
7. Click **Stop MediaSmith** to finish or cancel active tasks. Let pending saves complete. Wait for confirmation, close the launcher and choose **Eject** in Windows. Closing the browser or minimizing the launcher leaves processing active. The tray menu can reopen the app, show status, change settings or stop it. A new page or manual refresh resets the workspace, including download links. Save results before leaving.

### Storage, settings and network

- **Strict mode** is the default. Settings and the instance marker are in `config`, SQLite is in `data/database`, workspaces are under `data/temporary` and downloads default to `Downloads`. Paths within the distribution are relative. Check the warning and fallback location when external folders disappear. Your unencrypted preferences may contain a private path. Protect your drive. Windows and browsers may retain their own caches, history and traces.
- **Performance mode** creates a private `.mediasmith-<id>` workspace under a selected SSD folder or `LocalAppData`. Prefer an NTFS directory restricted to your account. The profile remains on your drive. Normal shutdown clears temporary jobs. After power loss, start again with the same PC and workspace to clean abandoned, marked directories. Check for unfinished `.part` files in the chosen output directory after an interrupted save. Final exports are preserved.
- Input and output have the same default 15 GiB per-file limit. Media may be up to 10 hours long. The separate processing timeout is 30 minutes. Size targeting is optional. FAT32 caps individual files at 4 GiB minus one byte. Its workspace ceiling is conservatively set to 4,095 MiB. The station checks available space, monitors the reserve and verifies the final copy. An export can still stop when the final size is unknown.
- **Settings** covers language, folders, storage, concurrent jobs and transfers (1–4 each), file limit and reserve in MiB, browser launch, minimize to tray, cleanup after 1 or 24 hours while running, update checks, Internet features and optional hardware H.264. Restart to apply engine, network and storage changes. A real sample encode is required at startup for compatible non-target H.264 exports. CPU encoding remains the default. Choose **Restore defaults**, then **Save** to reset preferences.
- Local editing, previews, batch jobs and conversion use the included assets and engines. YouTube and direct HTTPS imports are separate opt-ins. These features and optional GitHub release checks require Internet access. Import only authorized media. Source, region and network restrictions still apply.

### Architecture and trust

The WinForms launcher communicates over private pipes. Embedded Python loads the shared Django app, migrations, translations and worker. Waitress binds only to `127.0.0.1` on port 8765 or a free port. A random 45-second invitation is removed from the URL fragment before the single-use POST exchange. Django sessions, an unprivileged user without a password, exact origin and host validation, CSRF and per-owner checks remain active. Keep the launch URL private. Browser save requests identify tasks. Native selections supply paths.

An embedded folder avoids full startup extraction and hardcoded virtual environment paths. PyInstaller in directory mode would need tailored collection rules for Django, Pillow and yt-dlp. Nuitka would add another compilation chain while still needing dynamic import handling. Separating the launcher and platform binaries keeps the shared app reusable. Only Windows x64 is supplied.

A Windows Job Object owns launcher descendants. This single-user edition runs with the Windows account’s permissions. Linux Landlock, seccomp and container firewall isolation are unavailable. Use trusted computers and trusted copies. Never expose the local port or run duplicate copies of a performance profile simultaneously. The app requires no Windows service or global registry, firewall or PATH changes.

### Maintenance and troubleshooting

After shutdown, back up `Downloads` and external exports. Keep the old distribution separate. Extract the update into an empty directory. Copy back your exports and optionally `config/settings.json` after checking paths. Keep distinct instance markers. The temporary database does not need to be migrated between installations. To roll back, stop the new edition and reopen the previous launcher. To recover a blocked profile, rename `config/settings.json` while stopped.

For startup failures, check write permissions, extraction completeness, free space and path length. Use performance mode if space is tight. If the browser opens late or the invitation expires, click **Open MediaSmith**. For failed saves check destination capacity, file system and permissions. Network drives, junctions and symbolic links are unsupported.

## Build

**FR** — Depuis PowerShell, dans un répertoire neuf. Le dernier argument `-Destination` est facultatif. `-Offline` réutilise le cache complet et un navigateur installé. `-Python` accepte un chemin vers Python 3.14 x64. Le ZIP et l’empreinte sont écrits sous `dist`. Aucune commande n’est nécessaire sur la machine de l’utilisateur après extraction.

**EN** — On a Windows x64 build machine, use Git, PowerShell, Python 3.14 x64 with pip and venv, Windows .NET Framework 4.x compiler, Edge or Chromium, several GiB of free space and Internet for the first build. Use a fresh checkout. `-Destination` selects a new output directory, `-Offline` reuses a complete cache and installed browser and `-Python` accepts the Python executable path. The script refuses to overwrite an existing output. No commands are required on the end user’s machine after extraction.

```powershell
git clone --branch portable --single-branch https://github.com/Grenat-404/MediaSmith.git MediaSmith-portable-src
Set-Location MediaSmith-portable-src
.\portable\build-portable.ps1
Get-FileHash .\dist\MediaSmith-Portable-Windows-x64.zip -Algorithm SHA256
Get-Content .\dist\MediaSmith-Portable-Windows-x64.zip.sha256
```

```powershell
# Reconstruction depuis le cache / Rebuild from cache
.\portable\build-portable.ps1 -Offline -Destination dist\rebuild
```

Pins and hashes are in `requirements-portable.txt`, `requirements-test.txt` and `scripts/package.py`. The script builds a private tool environment, verifies dependencies, collects static files, compiles the launcher, runs the server suite, storage simulations, a launcher recovery test and a real isolated browser conversion before creating the archive and SHA-256. The forced termination test targets its disposable copy only. An isolated browser profile receives the opening invitation. The personal default browser is excluded from automation. Timestamps and compiler output can vary between builds. Compare archives against the hash from the same build.

## Release

**FR** — Le workflow Windows se déclenche sur les modifications pertinentes de `portable` ou un tag `portable-v*`. Le lancement manuel dépend de la présence du workflow sur la branche par défaut. Ne modifiez pas `main` pour l’activer. Les preuves de construction et l’empreinte sont publiées par défaut. Le paquet complet reste désactivé jusqu’à validation de la redistribution. Sur GitHub, configurez `PORTABLE_SOURCE_URL` vers les sources publiques correspondantes, puis `PORTABLE_DISTRIBUTION_SHA` sur le SHA Git complet de la construction examinée. Retirez l’accord avant un changement de dépendances. Vérifiez le ZIP sur des machines Windows propres et des supports physiques. Créez ensuite la Release à partir du SHA testé de `portable`, par exemple `portable-v1.0.0`, en joignant le ZIP, son empreinte et les sources correspondantes. Ne distribuez pas les fichiers d’un profil utilisé.

**EN** — Relevant pushes to `portable` and `portable-v*` tags trigger Windows CI. Manual dispatch depends on the workflow being present on the default branch. Keep `main` untouched. The workflow uploads build evidence and a checksum by default. `LICENSES` includes dependency and font notices and the distributor’s FFmpeg build information. Gyan Essentials FFmpeg and ffprobe are GPL v3 builds. Review each component, including linked libraries, and provide full corresponding sources, build scripts and required notices before redistributing binaries. The upstream FFmpeg link alone may be insufficient. Set the repository variables `PORTABLE_SOURCE_URL` to the public matching source bundle and `PORTABLE_DISTRIBUTION_SHA` to the full Git SHA of the reviewed build. Revoke approval before dependency changes. Verify clean Windows machines and real removable drives before creating a release such as **MediaSmith Portable v1.0.0 — Windows x64** on the tested `portable` SHA. Include the ZIP, matching SHA-256 and corresponding source access. Never distribute a used profile.

[Python Embedded](https://www.python.org/downloads/release/python-3147/) · [FFmpeg distribution](https://www.gyan.dev/ffmpeg/builds/) · [FFmpeg legal information](https://ffmpeg.org/legal.html) · [FFmpeg build revision](https://github.com/FFmpeg/FFmpeg/commit/74e4393595)
