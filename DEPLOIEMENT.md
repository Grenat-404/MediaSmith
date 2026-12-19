# Déployer MediaSmith

Pour une première installation sur Alpine ou Debian, suivez le [guide de préproduction et d’audit](INSTALLATION_SERVEUR.md). Il couvre aussi la recréation, la sauvegarde et le retour arrière.

## Prérequis

Utilisez un hôte Linux maintenu sur amd64 ou arm64, Docker Engine avec seccomp et Compose 2.33.1 ou ultérieur. Le noyau doit fournir Landlock ABI 3 ou supérieur, par exemple un noyau 6.12 à jour. Sous Docker, le contrôle du worker confirme que le profil seccomp autorise Landlock. Choisissez un hôte ou une plateforme qui permet un worker de longue durée, des quotas de ressources, un volume privé partagé et un filtrage sortant indépendant de Django. [Landlock](https://www.kernel.org/doc/html/v6.6/userspace-api/landlock.html), [Réseaux Compose](https://docs.docker.com/reference/compose-file/services/#gw_priority)

Utilisez une copie et des comptes dédiés à la préproduction. Placez le proxy HTTPS derrière un VPN ou une restriction d’accès adaptée au réseau d’essai. Laissez les URL directes et YouTube désactivés pendant cette première étape.

## Préparer la configuration et le proxy

1. Créez `.env` depuis `.env.example` avec des permissions privées.

   ```bash
   umask 077
   python3 - <<'PY'
   import secrets
   from pathlib import Path

   template = Path(".env.example").read_text(encoding="utf-8")
   with Path(".env").open("x", encoding="utf-8") as target:
       target.write(template.replace("SECRET_KEY=\n", f"SECRET_KEY={secrets.token_urlsafe(64)}\n", 1))
   PY
   ```

   La création exclusive refuse d’écraser un fichier existant. Vérifiez que ses permissions sont bien 0600. Utilisez la valeur générée pour `SECRET_KEY`, ou fournissez `SECRET_KEY_FILE` monté en lecture seule et lisible par l’UID 10001. Les trois rôles utilisent la même clé. Renseignez `MEDIASMITH_PUBLIC_URL=https://media.example.com`, `CSRF_TRUSTED_ORIGINS=https://media.example.com` et `ALLOWED_HOSTS=media.example.com` avec votre nom de test. Laissez `DATABASE_URL` vide pour l’essai SQLite.

2. Sur l’hôte de test, vérifiez que le sous-réseau est libre, adaptez et vérifiez [les règles réseau](SECURITE.md#filtrage-sur-linux), puis créez le pont dédié. Donnez au conteneur proxy une adresse fixe sur ce pont. Remplacez `nom-conteneur-proxy` par son nom réel.

   ```bash
   docker network create --driver bridge --internal --ipv6=false \
     --subnet=172.30.94.0/28 \
     --opt com.docker.network.bridge.name=ms-proxy \
     --opt com.docker.network.bridge.gateway_mode_ipv4=isolated mediasmith_proxy
   docker network connect --ip 172.30.94.2 mediasmith_proxy nom-conteneur-proxy
   ```

   Si vous changez le sous-réseau ou les IP, modifiez aussi `MEDIASMITH_WEB_IP`, `TRUSTED_PROXY_CIDRS` et les adresses du pare-feu. Le proxy peut rester connecté à ses propres réseaux. Le web MediaSmith utilise son réseau dédié et, si vous activez PostgreSQL, son réseau de base dédié.

3. Dans Nginx Proxy Manager, créez un Proxy Host pour le domaine configuré, vers **HTTP**, adresse **172.30.94.3**, port **8000**. Configurez un certificat reconnu par vos navigateurs et la redirection vers HTTPS. Le port 8000 reste privé. Avec un autre proxy ou une terminaison TLS de plateforme, utilisez le même principe et configurez le CIDR du proxy **direct**. Si votre proxy ne peut pas partager le pont interne, placez une instance de proxy dédiée sur ce pont ou reproduisez la séparation avec les contrôles privés de la plateforme.

Le proxy doit conserver le `Host` public et **remplacer** les en-têtes transmis, même si le client les fournit. Avec Nginx standard, ajoutez ces directives à la location qui effectue le `proxy_pass`. Avec Nginx Proxy Manager, inspectez la configuration générée et préservez une seule valeur effective par en-tête.

```nginx
proxy_set_header Host $host;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Real-IP $remote_addr;
proxy_http_version 1.1;
proxy_cache off;
client_max_body_size 18m;
client_body_timeout 60s;
proxy_request_buffering off;
```

Le plafond Nginx concerne **une requête**. Le navigateur envoie des blocs de 8 Mio par défaut, au plus 16 Mio, avec un en-tête de longueur. Transmettez `X-Transfer-Page`, `X-Offset`, `X-Checksum` et `X-CSRFToken` sans les journaliser. N’interceptez pas les réponses JSON de l’API. Une réponse 429 doit conserver `Retry-After`. Avec 240 requêtes par minute par utilisateur, la cadence des blocs peut limiter le débit sur un réseau rapide. Dimensionnez l’instance de recette et testez les pauses sans désactiver la limitation. Les anciens clients multipart qui déposent un fichier en une seule requête restent soumis à la borne Nginx. Privilégiez la station à jour.

`MAX_INPUT_MB=15360` fixe 15 Gio pour une source et pour son résultat, indépendamment de la taille réelle de la source. Retirez `MAX_OUTPUT_MB` des anciens environnements. La variable est ignorée. Si votre ancien `MAX_INPUT_MB` vaut 1024, choisissez explicitement la nouvelle valeur souhaitée. Vérifiez le quota physique, `MAX_BATCH_MB`, `MAX_STORAGE_MB` et `MIN_FREE_MB` avant d’augmenter le plafond. Pour une conversion locale, le disque peut devoir contenir la source, une copie de travail, le résultat et les fichiers auxiliaires, puis un ZIP supplémentaire. Le web et le worker doivent partager les fichiers et les verrous exclusifs. Attendez la fin des traitements et des transferts avant toute recréation.

Gardez `TRUST_PROXY=1`, `TRUSTED_PROXY_CIDRS=172.30.94.2/32` et `PROXY_IP_HEADER=HTTP_X_REAL_IP` pour ce plan. Derrière un CDN, le proxy doit résoudre l’adresse du client uniquement depuis les passerelles approuvées du CDN. Vérifiez la taille multipart, la durée totale autorisée par la plateforme, la concurrence et le disque de tampon si elle met les requêtes en mémoire tampon. Ajoutez `limit_req` et `limit_conn` par IP au proxy, en particulier sur `/connexion/`, `/api/` et les imports. Restreignez l’accès à l’administration du proxy au réseau de gestion. Configurez ses journaux sans paramètres de requête et protégez leur accès. [En-têtes de confiance Django](https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header), [Limitation de requêtes Nginx](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)

## Démarrer et vérifier les services

Exécutez ces commandes dans le répertoire du projet de test. `setup` migre la base et doit sortir avec le code 0. `web` et `worker` doivent rester démarrés.

```bash
docker compose -p mediasmith-preprod config --quiet
docker compose -p mediasmith-preprod build --pull
docker compose -p mediasmith-preprod up --no-build --pull never -d web worker
docker compose -p mediasmith-preprod ps -a setup web worker
docker compose -p mediasmith-preprod logs --tail=80 setup web worker
docker compose -p mediasmith-preprod exec -T web python manage.py check --deploy
docker compose -p mediasmith-preprod exec -T worker python manage.py check_media_engines
docker compose -p mediasmith-preprod exec web python manage.py createsuperuser
docker compose -p mediasmith-preprod exec web python manage.py create_account alice
docker compose -p mediasmith-preprod exec web python manage.py create_account bob
```

Le contrôle du worker encode une mire H.264/AAC, relit les pistes avec ffprobe et produit une image avec Pillow. Il vérifie aussi le refus de créer des sockets IPv4 et IPv6 et de lire ou écrire un fichier factice hors de la tâche. Corrigez la compatibilité du noyau ou du moteur de conteneurs si ce contrôle échoue. Gardez le confinement et seccomp actifs.

Le profil initial `SECURE_HSTS_SECONDS=0` déclenche `security.W004`. Après avoir validé le certificat et les redirections sur le vrai domaine, activez HSTS pour ce domaine, par exemple `SECURE_HSTS_SECONDS=300` en première étape puis `31536000` après validation. Django signale `security.W005` et `security.W021` si les sous-domaines et le préchargement restent désactivés. Activez-les uniquement après avoir vérifié que tout le périmètre concerné est durablement en HTTPS. Les autres avertissements sont à examiner avant publication. [Checklist Django](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)

Les comptes ordinaires n’ont ni statut équipe ni droits d’administration. Utilisez l’administration Django pour créer, désactiver ou gérer les comptes. Le volume `media_data` contient les fichiers et, par défaut, SQLite. `docker compose down` conserve le volume. Protégez et testez séparément les sauvegardes de la base, des données nécessaires et de la clé.

Vérifiez les versions réellement installées. Sur un poste équipé de Trivy, scannez l’image que vous comptez livrer.

```bash
docker compose -p mediasmith-preprod exec -T worker dpkg-query -W ffmpeg libseccomp2
docker compose -p mediasmith-preprod exec -T worker ffmpeg -version
docker compose -p mediasmith-preprod exec -T worker python -m pip check
trivy image --severity HIGH,CRITICAL --exit-code 1 mediasmith-local
```

Analysez les alertes sur le digest que vous déploierez. [Commande Trivy](https://trivy.dev/docs/latest/guide/references/configuration/cli/trivy_image/)

## Vérifier une conversion de bout en bout

Générez une mire vidéo avec une piste audio de trois secondes. Copiez-la sur le poste de test si le navigateur est sur une autre machine.

```bash
preprod_fixtures="$(mktemp -d)"
docker compose -p mediasmith-preprod exec -T worker ffmpeg -v error \
  -f lavfi -i testsrc2=size=320x240:rate=24 \
  -f lavfi -i sine=frequency=440:sample_rate=48000 \
  -t 3 -c:v libx264 -pix_fmt yuv420p -c:a aac -f matroska pipe:1 \
  > "$preprod_fixtures/mire.mkv"
printf 'Fichier à importer : %s\n' "$preprod_fixtures/mire.mkv"
```

1. Connectez-vous avec `alice`. Dans **Convertir**, importez `mire.mkv`. Attendez **Source analysée**, choisissez **WebM** et lancez la conversion.
2. Téléchargez le fichier terminé depuis la file et ouvrez-le. Rechargez la page et vérifiez que l’aperçu et la file repartent à vide.
3. Depuis la session de `bob` dans une fenêtre séparée, ouvrez les liens directs du résultat et de l’aperçu de test d’`alice`. Attendez un refus. Déconnectez-vous d’`alice` et attendez également un refus du lien direct.
4. Importez un média de test de plus de deux blocs en limitant le débit du navigateur. Suspendez puis reprenez l’import. Changez de langue et vérifiez la quantité transférée. Recommencez en annulant, puis contrôlez l’expiration d’un transfert interrompu dans le volume de recette.
5. Ajoutez plus d’éléments que de places dans la file. Vérifiez l’attente, les sélections et les noms proposés. Exportez la sélection en ZIP et vérifiez le contenu et l’arborescence.
6. Si nécessaire, copiez le WebM téléchargé sur l’hôte Linux. Vérifiez la présence de VP9 et Opus et que le fichier se décode.

```bash
read -r -p 'Chemin du fichier WebM téléchargé : ' preprod_result
docker compose -p mediasmith-preprod exec -T worker ffprobe -v error \
  -show_entries stream=codec_type,codec_name -of default=noprint_wrappers=1 \
  -i pipe:0 < "$preprod_result"
docker compose -p mediasmith-preprod exec -T worker ffmpeg -v error -xerror \
  -i pipe:0 -map 0:v:0 -map 0:a:0 -f null - < "$preprod_result"
```

## Stockage, PostgreSQL et autres hébergements

SQLite sur volume local convient à une installation modeste sur un seul hôte. Gardez un unique service superviseur `worker`, configuré par `WORKER_CONCURRENCY`. Le volume doit contenir les envois, copies de travail, résultats et la réserve configurée. Pour un bind mount débutant vide, préparez un répertoire **dédié** accessible en lecture-écriture à l’UID/GID `10001:10001`, avec le mode `0700`.

Pour PostgreSQL, créez une base et un rôle dédiés sans privilège d’administration du serveur. Créez un pont privé distinct si PostgreSQL fonctionne en conteneur avec Compose.

```bash
docker network create --driver bridge --internal --ipv6=false \
  --subnet=172.30.96.0/28 \
  --opt com.docker.network.bridge.name=ms-db \
  --opt com.docker.network.bridge.gateway_mode_ipv4=isolated mediasmith_db
docker network connect --ip 172.30.96.5 --alias postgres.mediasmith.internal mediasmith_db nom-conteneur-postgres
docker compose -p mediasmith-preprod -f compose.yaml -f compose.postgres.yaml config --quiet
```

Configurez `DATABASE_URL` avec le nom présent dans le certificat du serveur, `PGSSLMODE=verify-full` et `PGSSLROOTCERT` si nécessaire. Montez le certificat de CA dans les trois services en lecture seule, via la configuration secrète de la plateforme ou un fichier Compose de surcharge local. Provisionnez une instance PostgreSQL dédiée, connectée uniquement à `mediasmith_db`. Vérifiez les réseaux et l’absence de port 5432 publié avec `docker inspect`, car l’ajout d’un réseau conserve les précédents. Relancez les commandes de démarrage et de vérification avec `-f compose.yaml -f compose.postgres.yaml`.

Sur une plateforme de conteneurs, déployez la même image dans trois rôles. Exécutez `python manage.py migrate --noinput` comme tâche de déploiement, puis lancez le service web avec `gunicorn --config python:mediasmith.gunicorn_conf mediasmith.wsgi:application` et le worker avec `python manage.py media_worker`. Fournissez les mêmes chemins privés aux services. Sur plusieurs hôtes, utilisez PostgreSQL et un système de fichiers privé partagé avec verrous intermachines et renommages atomiques vérifiés. Un stockage de fichiers géré peut être monté par l’hôte depuis une exportation dédiée. Si le fournisseur n’offre qu’un stockage objet, placez web et worker sur un même hôte avec volume commun. Ces montages restent à tester sur la plateforme choisie.

## Ouvrir les imports distants et publier

Appliquez la politique de [filtrage sortant et sa procédure de recette](SECURITE.md#filtrage-sur-linux) avant d’ajouter `compose.egress.yaml`. Remplissez `EGRESS_DENY_HOSTS` et `EGRESS_DENY_CIDRS` avec les adresses et noms propres au site. Les commutateurs `MEDIASMITH_ALLOW_DIRECT_URLS` et `MEDIASMITH_ALLOW_YOUTUBE` demandent chacun une fonction. Le worker exige aussi une preuve de recette valable pour son instance. Suivez [la procédure de recette distante](INSTALLATION_SERVEUR.md#7-recette-facultative-des-sources-distantes) pour l’émettre. Pour YouTube, vérifiez ensuite analyse, miniature, pistes, sous-titres et export avec un contenu autorisé depuis l’adresse de sortie réelle.

Avant l’ouverture, vérifiez aussi les certificats, les en-têtes du proxy, les plafonds de requêtes et de transfert, la restauration, la place libre, les limites des conteneurs et la purge après interruption. Scannez l’image effectivement déployée et vérifiez les mises à jour du noyau. Les résultats disponibles et les points à valider figurent dans [le rapport d’audit](AUDIT_SECURITE.md). La publication et l’application des règles de pare-feu restent manuelles.
