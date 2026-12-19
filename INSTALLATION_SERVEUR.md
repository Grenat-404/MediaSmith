# Installer MediaSmith sur un serveur

Cette recette crée une station privée. Elle commence avec les fichiers locaux, SQLite et un seul traitement à la fois. YouTube et les URL directes restent désactivés. Utilisez des comptes et médias de test. L’ouverture sur Internet et l’installation des règles sur un hôte existant sont des opérations manuelles.

## 1. Choisir l’emplacement

**VM Debian dédiée recommandée.** Placez la VM sur un réseau de test ou derrière un VPN. Évitez les montages de dossiers personnels et les routes vers les réseaux de gestion et de stockage. Le guide fournit un petit proxy HTTPS accessible depuis la boucle locale de la VM. Vous pouvez le joindre par tunnel SSH pendant la recette.

**Alpine existant.** Réutilisez Docker et Nginx Proxy Manager. MediaSmith et le proxy partagent un pont dédié. MediaSmith ne rejoint aucun pont utilisé par vos autres applications. N’effectuez les essais de filtrage qu’avec la maquette isolée de l’étape 5. Si un correctif impose de modifier le noyau, Docker ou le pare-feu partagé, préférez la VM pour poursuivre la recette.

| Mécanisme | Alpine existant | VM Debian |
|---|---|---|
| Landlock | Dépend du noyau réellement démarré et de son paramètre `lsm`. Une version récente du système Alpine ne suffit pas à le confirmer. | Debian 13 fournit une branche 6.12. Contrôlez l’ABI effective dans la VM et dans le conteneur. |
| seccomp | Docker doit conserver son profil seccomp. Le conteneur apporte ses bibliothèques Debian, même sur un hôte Alpine. | Même exigence. Le profil de Docker doit permettre à MediaSmith d’installer son propre filtre et Landlock. |
| nftables | Nécessite nftables, les hooks `inet` et `bridge` et le suivi de connexions sur pont. Persistance par OpenRC. | Même exigence. Persistance par systemd. Exécuter le test de maquette sur le noyau de la VM. |
| Limites des conteneurs | Les contrôleurs mémoire, CPU et PID de cgroups doivent être disponibles au daemon. | Même exigence. Le script contrôle les valeurs appliquées par Docker. |

Landlock ABI 3 couvre notamment la restriction de troncature. Le diagnostic peut échouer même avec un noyau compatible si Landlock est absent de la liste LSM au démarrage ou bloqué par le profil seccomp du daemon. Le profil amont de Moby 28 comporte les appels Landlock. Le test du worker vérifie le profil réellement utilisé avec votre noyau. Gardez les LSM existants lors d’un réglage de démarrage et conservez seccomp et les privilèges minimaux. [Documentation Landlock](https://docs.kernel.org/6.12/userspace-api/landlock.html), [Profil seccomp Moby 28](https://github.com/moby/moby/blob/v28.0.0/profiles/seccomp/default.json), [Nouveautés Debian 13](https://www.debian.org/releases/trixie/release-notes/whats-new.en.html)

## 2. Préparer Linux et vérifier Docker

Les commandes d’administration ci-dessous sont à lancer dans un terminal d’administration de la **maquette ou VM de préproduction**. Exécutez les commandes de projet depuis la racine du dépôt.

Sur Alpine, installez les outils de recette. Si le plugin Compose manque, ajoutez `docker-cli-compose`. Gardez votre installation Docker existante tant que ses versions répondent au contrôle.

```sh
apk add python3 openssl iproute2 util-linux-misc nftables coreutils
docker version
docker compose version
rc-service docker status
```

Sur une VM Debian 13 neuve, installez Docker Engine et le plugin Compose depuis le dépôt officiel, ou utilisez une installation Docker maintenue qui satisfait les versions indiquées ci-dessous.

```sh
apt-get update
apt-get install -y ca-certificates curl python3 openssl iproute2 nftables util-linux
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: $VERSION_CODENAME
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker.service
docker version
docker compose version
```

Utilisez Docker Engine **28 ou ultérieur**, Compose **2.33.1 ou ultérieur** et un hôte rootful amd64 ou arm64. Le modèle demande **Linux 6.3 ou ultérieur** et **nftables 1.0.7 ou ultérieur** pour `destroy table`. Préférez un noyau maintenu comme celui de Debian 13. Le contrôle dans l’image et le test nftables en maquette restent les preuves déterminantes. [Introduction de destroy table](https://lists.openwall.net/netdev/2023/03/13/332)

```sh
uname -srmo
command -v unshare nsenter ip nft python3
nft --version
docker info --format '{{json .SecurityOptions}}'
docker info --format '{{.CgroupVersion}}'
cat /sys/kernel/security/lsm
```

Si le dernier fichier est inaccessible, le script interroge directement l’ABI Landlock. Sous Alpine, `util-linux-misc` fournit les outils de namespaces nécessaires. Le modèle maintient ses tables nftables séparées des règles Docker. Conservez le backend du daemon sur l’hôte partagé et vérifiez les flux réels avec ce backend. [Docker sous Alpine](https://wiki.alpinelinux.org/wiki/Docker), [Paquet Alpine util-linux-misc](https://pkgs.alpinelinux.org/package/v3.23/main/x86_64/util-linux-misc), [Installation Docker sous Debian](https://docs.docker.com/engine/install/debian/), [Modes de passerelle Docker](https://docs.docker.com/engine/network/port-publishing/#gateway-modes), [Docker et nftables](https://docs.docker.com/engine/network/firewall-nftables/)

## 3. Préparer MediaSmith et son proxy

Conservez les paramètres réels, rapports et sauvegardes hors du dépôt public. Placez les fichiers du projet dans un répertoire dédié, par exemple `/opt/mediasmith-preprod`. Les commandes utilisent un volume et un nom de projet réservés à la recette. Avant de créer les ponts, vérifiez que les sous-réseaux proposés sont libres dans votre environnement.

```sh
cd /opt/mediasmith-preprod
umask 077
python3 - <<'PY'
import secrets
from pathlib import Path

template = Path(".env.example").read_text(encoding="utf-8")
with Path(".env").open("x", encoding="utf-8") as target:
    target.write(template.replace("SECRET_KEY=\n", f"SECRET_KEY={secrets.token_urlsafe(64)}\n", 1))
PY
```

Cette commande crée un nouveau fichier privé avec une clé aléatoire sans l’afficher. Si un fichier existe déjà, elle s’arrête sans le modifier. Vérifiez alors ses permissions et sa configuration avant de continuer. Ouvrez `.env` dans un éditeur, gardez `DATABASE_URL` vide et utilisez un tag dédié comme `MEDIASMITH_IMAGE=mediasmith-preprod:recette1`. Conservez `MEDIASMITH_ALLOW_DIRECT_URLS=0`, `MEDIASMITH_ALLOW_YOUTUBE=0` et `SECURE_HSTS_SECONDS=0`. Configurez `MEDIASMITH_PUBLIC_URL` et `CSRF_TRUSTED_ORIGINS` avec la même origine HTTPS, puis `ALLOWED_HOSTS` avec le nom seul. Le proxy est le seul pair de confiance, à l’adresse `172.30.94.2/32` avec le plan suivant.

```sh
docker network create --driver bridge --internal --ipv6=false \
  --subnet=172.30.94.0/28 \
  --opt com.docker.network.bridge.name=ms-proxy \
  --opt com.docker.network.bridge.gateway_mode_ipv4=isolated mediasmith_proxy
```

### Dimensionner les transferts

Conservez `MAX_INPUT_MB=15360` pour un maximum de 15 Gio par fichier entrant ou sortant. Le paramètre historique `MAX_OUTPUT_MB` est ignoré. Une ancienne limite individuelle plus basse reste en vigueur si `MAX_INPUT_MB` la spécifie. Les valeurs de départ du modèle réservent un budget de 60 Gio pour les sources du lot, autant pour ses résultats et 120 Gio au total sur le volume. Ces limites ne garantissent pas la disponibilité de cet espace. Le quota total inclut aussi les copies de travail, les fichiers temporaires et les archives. Prévoyez une marge et abaissez les budgets si nécessaire. Une valeur de `MAX_BATCH_MB` inférieure au plafond individuel est ramenée à ce dernier.

Commencez avec `UPLOAD_PARALLEL=2`, `UPLOAD_CHUNK_MB=8` et `WORKER_CONCURRENCY=1`. En production, ouvrez la station avec un certificat HTTPS reconnu par votre navigateur pour que Web Crypto soit disponible. Configurez la limite du proxy à 18 Mio **par requête** pour la station segmentée. Après le démarrage, comparez les limites du web et du worker avec la commande suivante.

```sh
for service in web worker; do
  docker compose -p mediasmith-preprod exec -T "$service" python manage.py shell -c 'from django.conf import settings as s; print(s.MAX_INPUT_BYTES, s.MAX_OUTPUT_BYTES, s.MAX_BATCH_BYTES, s.UPLOAD_CHUNK_BYTES, s.UPLOAD_PARALLEL)'
done
```

### Option A · Nginx Proxy Manager sur le même hôte

Choisissez un nom de préproduction et un certificat approuvé par le navigateur de test. Restreignez l’accès à ce nom au VPN ou aux postes de recette. Rattachez le proxy à l’adresse fixe après avoir remplacé le nom fictif ci-dessous par son nom de conteneur.

```sh
docker network connect --ip 172.30.94.2 mediasmith_proxy nom-du-conteneur-npm
```

Dans Nginx Proxy Manager, pointez le Proxy Host vers **HTTP**, adresse **172.30.94.3**, port **8000**. Configurez TLS et le transfert du `Host`, de `X-Forwarded-Proto` et de `X-Real-IP`. Le proxy doit fixer les deux derniers à partir de la requête réelle pour supprimer toute valeur client. Inspectez la location Nginx effective et désactivez le cache des pages privées. Les détails et limites d’envoi figurent dans le [guide du reverse proxy](DEPLOIEMENT.md#préparer-la-configuration-et-le-proxy).

### Option B · Proxy privé sur la VM Debian

Utilisez `https://media.preprod.test:8443` pour les deux origines et `media.preprod.test` pour `ALLOWED_HOSTS`. La recette ci-dessous publie le proxy uniquement sur `127.0.0.1:8443` de la VM. Créez le certificat de test depuis le dossier du projet. Les valeurs d’UID s’appliquent à l’instance Nginx de test explicitement lancée en UID/GID 101.

```sh
install -d -m 0750 -o 101 -g 101 /etc/mediasmith/recette-tls
openssl req -x509 -newkey rsa:3072 -nodes -days 14 \
  -subj '/CN=media.preprod.test' -addext 'subjectAltName=DNS:media.preprod.test' \
  -keyout /etc/mediasmith/recette-tls/key.pem -out /etc/mediasmith/recette-tls/cert.pem
chown 101:101 /etc/mediasmith/recette-tls/key.pem /etc/mediasmith/recette-tls/cert.pem
chmod 0400 /etc/mediasmith/recette-tls/key.pem
chmod 0444 /etc/mediasmith/recette-tls/cert.pem
docker network create --driver bridge --ipv6=false mediasmith_recette_proxy
docker run -d --name mediasmith-recette-nginx --restart unless-stopped \
  --network mediasmith_recette_proxy -p 127.0.0.1:8443:8443 \
  --user 101:101 --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=128m --memory 256m --pids-limit 32 \
  --mount "type=bind,src=$(pwd)/deploy/nginx.preprod.conf,dst=/etc/nginx/nginx.conf,readonly" \
  --mount type=bind,src=/etc/mediasmith/recette-tls,dst=/run/recette,readonly \
  --entrypoint nginx nginx:stable-alpine -g 'daemon off;'
docker network connect --ip 172.30.94.2 mediasmith_proxy mediasmith-recette-nginx
```

Faites résoudre `media.preprod.test` vers `127.0.0.1` dans la VM et sur le poste de recette. Sur le poste, utilisez un tunnel `ssh -L 8443:127.0.0.1:8443 utilisateur@vm-preprod`, puis approuvez uniquement le certificat public de test dans un profil de navigateur adapté. Conservez la clé privée dans la VM. Le script peut utiliser le certificat public avec `--ca-file`. Le proxy n’est pas publié sur l’adresse réseau de la VM.

## 4. Construire, contrôler et démarrer

Identifiez l’image exacte avant de la démarrer. Sur l’hôte de build ou un poste de contrôle avec Trivy, scannez son identifiant ou son digest. Gardez le rapport et la nomenclature SBOM avec les preuves de recette.

```sh
docker compose -p mediasmith-preprod config --quiet
docker compose -p mediasmith-preprod build --pull
image_ref=mediasmith-preprod:recette1
image_id=$(docker image inspect --format '{{.Id}}' "$image_ref")
printf '%s\n' "$image_id"
trivy image --scanners vuln,secret --severity HIGH,CRITICAL --exit-code 1 "$image_id"
trivy image --format cyclonedx --output mediasmith-recette.sbom.json "$image_id"
```

Examinez séparément les alertes Debian, Python et celles de l’image du proxy. Si le scan signale une alerte élevée, arrêtez la promotion et corrigez-la ou documentez précisément son traitement. Après le scan, consignez l’identifiant scanné ci-dessus dans `/var/lib/mediasmith-recette/image-id`, dans un dossier privé. Si vous déplacez l’image, scannez le digest utilisé lors du déploiement. Conservez le scan sur l’hôte de build et gardez le worker sans sortie. [Scan d’image Trivy](https://trivy.dev/docs/latest/guide/references/configuration/cli/trivy_image/), [Suivi FFmpeg Debian](https://security-tracker.debian.org/tracker/source-package/ffmpeg)

```sh
install -d -m 0700 /var/lib/mediasmith-recette
(umask 077 && printf '%s\n' "$image_id" > /var/lib/mediasmith-recette/image-id)
docker compose -p mediasmith-preprod up --no-build --pull never -d web worker
docker compose -p mediasmith-preprod ps -a setup web worker
docker compose -p mediasmith-preprod exec -T worker dpkg-query -W ffmpeg libseccomp2
docker compose -p mediasmith-preprod exec -T worker python -m pip check
docker compose -p mediasmith-preprod exec -T worker python manage.py check_media_engines
docker compose -p mediasmith-preprod exec web python manage.py createsuperuser
docker compose -p mediasmith-preprod exec web python manage.py create_account alice
docker compose -p mediasmith-preprod exec web python manage.py create_account bob
```

Dans le navigateur de test, connectez-vous et terminez un téléchargement à partir d’une mire. Suivez [la recette FFmpeg et ffprobe](DEPLOIEMENT.md#vérifier-une-conversion-de-bout-en-bout). Vérifiez aussi l’accès croisé entre les comptes de test, l’annulation, le nettoyage et la vue vierge après F5.

Le worker publie son état après le test du confinement et un premier nettoyage. En cas d’échec, l’interface affiche la cause générale et bloque les nouveaux traitements. Consultez `docker compose -p mediasmith-preprod logs --tail=80 worker` côté administration. Si seul Deno échoue, les conversions locales restent disponibles et YouTube reste indisponible.

## 5. Valider le filtrage sur une maquette

Exécutez ce test sur Linux depuis la racine du projet. Il crée un espace réseau neuf, des ponts et des services factices. Le script vérifie les connexions témoins avant le chargement du modèle dans cet espace. Les IP utilisées dans la maquette n’ont aucune route vers l’extérieur. Les processus factices s’arrêtent à la fin.

```sh
sh deploy/test-network.sh
```

Attendez le refus du trafic vers l’hôte factice, les autres ponts, les pairs du worker, les destinations IPv6, la maquette de métadonnées et les alias directs ou traduits par DNAT. La sortie doit rester fermée avant admission. Après admission dans la maquette, vérifiez le proxy vers le web, le port DNS TCP et UDP, HTTPS et le flux PostgreSQL factice. Ces essais évaluent les règles nftables dans l’espace de maquette. La liaison avec les ponts Docker et le résolveur du daemon reste à confirmer sur l’installation.

Préparez ensuite une **copie** du modèle `deploy/firewall.nft` pour votre plan d’adressage. Suivez [la procédure de filtrage](SECURITE.md#filtrage-sur-linux) et vérifiez les noms des interfaces, les plages publiques du site et la syntaxe. Gardez `egress_workers` vide pendant la recette locale. L’application initiale et tout changement d’un pare-feu d’hôte sont réservés à son administrateur.

Pour rendre les tables persistantes sur la VM dédiée, préparez le fichier dans `/etc/mediasmith/firewall.nft` et installez l’unité prévue avant Docker. Les exemples ci-dessous sont des opérations manuelles, à réaliser seulement après la validation de la maquette et l’examen de la configuration de l’hôte.

```sh
# Debian, en VM dédiée
install -d -m 0750 /etc/mediasmith
install -m 0600 /chemin/vers/firewall-relu.nft /etc/mediasmith/firewall.nft
nft --check --file /etc/mediasmith/firewall.nft
install -m 0644 deploy/mediasmith-firewall.service /etc/systemd/system/mediasmith-firewall.service
install -d -m 0755 /etc/systemd/system/docker.service.d
install -m 0644 deploy/docker-mediasmith-firewall.conf /etc/systemd/system/docker.service.d/mediasmith-firewall.conf
systemctl daemon-reload
systemctl enable --now mediasmith-firewall.service
```

```sh
# Alpine, sur un hôte de recette isolé
install -d -m 0750 /etc/mediasmith
install -m 0600 /chemin/vers/firewall-relu.nft /etc/mediasmith/firewall.nft
nft --check --file /etc/mediasmith/firewall.nft
install -m 0755 deploy/mediasmith-firewall.openrc /etc/init.d/mediasmith-firewall
rc-update add mediasmith-firewall default
rc-service mediasmith-firewall start
```

Les fichiers de service chargent uniquement les tables MediaSmith. Ils recréent `/run/mediasmith-egress` au démarrage sans restaurer la preuve précédente. Dans la VM dédiée, le fichier systemd impose un chargement réussi avant le démarrage de Docker. Sur Alpine partagé, OpenRC ordonne les services et le worker suspend les imports distants tant que l’audit n’a pas émis de nouvelle preuve. Vérifiez l’ordre avec le pare-feu général du serveur. Un rechargement global exécutant `flush ruleset` efface aussi ces tables. Avant un changement des règles, suspendez les sources et refaites l’audit et la recette réseau.

## 6. Auditer l’installation et la recréation

Exécutez l’audit avec le nom de projet utilisé au démarrage. Il observe les trois services MediaSmith, lit les tables nftables et exécute une mire temporaire dans le worker. Le rapport affiche `VALIDÉ`, `ÉCHEC`, `AVERTISSEMENT` et `NON VÉRIFIÉ`. Le code 1 signale un échec et le code 2 un contrôle indispensable non vérifié. HTTPS reste non vérifié sans argument `--https`, et l’audit n’émet alors aucune requête HTTP.

```sh
sh ./audit-production.sh --project mediasmith-preprod \
  --https https://media.preprod.test:8443 --ca-file /etc/mediasmith/recette-tls/cert.pem \
  --image-id "$(cat /var/lib/mediasmith-recette/image-id)"
```

Avec Nginx Proxy Manager et un certificat reconnu par Linux, passez le nom HTTPS de la station sans `--ca-file`. Si PostgreSQL est configuré, ajoutez `--postgres`. Le diagnostic affiche le nom des contrôles et les compteurs sans imprimer `.env`, les secrets ni les journaux utilisateur.

Sur le projet de test, recréez les services sans changer la configuration. Contrôlez ensuite un redémarrage de la **VM de recette** dans une fenêtre prévue. La politique de redémarrage et la vérification des protections sont réappliquées. Après chaque opération, relancez l’audit et une petite conversion. Vérifiez que le worker redevient sain, que les tables sont chargées, que les ports et montages sont identiques et que les imports distants sont toujours indisponibles.

```sh
docker compose -p mediasmith-preprod up --no-build --pull never --force-recreate -d web worker
docker compose -p mediasmith-preprod ps -a setup web worker
sh ./audit-production.sh --project mediasmith-preprod \
  --https https://media.preprod.test:8443 --ca-file /etc/mediasmith/recette-tls/cert.pem \
  --image-id "$(cat /var/lib/mediasmith-recette/image-id)"
```

[Politique de redémarrage Docker](https://docs.docker.com/engine/containers/start-containers-automatically/)

## 7. Recette facultative des sources distantes

Conservez le profil local jusqu’à la validation du filtrage de sortie. Pour un essai distant, suivez le [plan du pont sortant](SECURITE.md#filtrage-sur-linux) dans la VM. Renseignez toutes les IP publiques ou routables du site avant d’admettre l’IP du worker. Configurez le répertoire volatil prévu par la surcharge, avec un propriétaire root et des droits d’écriture réservés à root.

```sh
install -d -m 0755 -o root -g root /run/mediasmith-egress
docker compose -p mediasmith-preprod -f compose.yaml -f compose.egress.yaml config --quiet
```

Une fois la maquette passée et le filtrage réel de préproduction testé uniquement sur des cibles maîtrisées, activez la source voulue dans `.env` et recréez le projet. La surcharge de sortie fournit au worker une résolution locale bloquée pour le nom `media.preprod.test` de la VM. Avec un autre nom, le domaine de la station et les noms indiqués dans `EGRESS_DENY_HOSTS` doivent être résolvables depuis le worker pour que l’import fonctionne.

```sh
docker compose -p mediasmith-preprod -f compose.yaml -f compose.egress.yaml \
  up --no-build --pull never -d web worker
sh ./audit-production.sh --project mediasmith-preprod --egress \
  --https https://media.preprod.test:8443 --ca-file /etc/mediasmith/recette-tls/cert.pem
```

Les réglages restent suspendus tant qu’aucune preuve valide n’est montée. Ajoutez `--site-ip` pour chaque IP ou plage à retrouver dans `site_v4`. Conservez l’empreinte affichée après contrôle des règles et des flux. L’empreinte couvre l’ordre et le contenu des règles sans compter les paquets.

Dans un terminal root, remplacez les variables d’exemple puis émettez la preuve. Cette commande produit seulement du JSON sur stdout. Le bloc suivant installe atomiquement ce JSON sur le volume en lecture seule du worker.

```sh
role_url=https://media.preprod.test:8443
site_ip=ADRESSE_IPV4_DU_SITE
policy_sha=EMPREINTE_VALIDEE
preprod_proof=$(mktemp /run/mediasmith-egress/.approval.XXXXXX)
if sh ./audit-production.sh --project mediasmith-preprod --egress \
    --https "$role_url" --ca-file /etc/mediasmith/recette-tls/cert.pem \
    --site-ip "$site_ip" --firewall-sha256 "$policy_sha" --issue-egress > "$preprod_proof"; then
    chmod 0444 "$preprod_proof"
    mv -f "$preprod_proof" /run/mediasmith-egress/approval.json
fi
```

Rechargez l’interface après le prochain signal du worker. La preuve expire après dix minutes ou au changement de worker ou de démarrage Linux. Un redémarrage demande une nouvelle émission après audit. Avant une modification du pare-feu, renommez manuellement `/run/mediasmith-egress/approval.json` ou désactivez les interrupteurs et recréez le projet. Un nouvel audit compare l’empreinte au pare-feu chargé. Entre deux audits, le worker applique une autorisation à durée limitée. À expiration, il interrompt aussi les traitements distants encore actifs. Pour une recette YouTube, utilisez un petit contenu autorisé et contrôlez aussi la miniature et les sous-titres.

## 8. Sauvegarder, mettre à jour et revenir en arrière

### Sauvegarde SQLite et fichiers

Arrêtez la création de tâches et attendez la fin des traitements. Pour une sauvegarde cohérente, arrêtez l’écriture du web et du worker. Ne sauvegardez que le volume de la station dans un emplacement privé. Appliquez les mêmes options Compose que pour le lancement de votre projet.

```sh
umask 077
stamp=$(date +%Y%m%d-%H%M%S)
backup="/var/backups/mediasmith/$stamp"
install -d -m 0700 "$backup"
(
  set -eu
  web_id=$(docker compose -p mediasmith-preprod ps -q web)
  image_ref=$(docker inspect --format '{{.Config.Image}}' "$web_id")
  docker compose -p mediasmith-preprod stop web worker
  docker compose -p mediasmith-preprod run --rm --no-deps -T setup \
    tar --exclude=./jobs/.worker-status.json -C /data -czf - . > "$backup/data.tar.gz"
  install -m 0600 .env "$backup/env.prive"
  docker image save --output "$backup/image.tar" "$image_ref"
  tar -tzf "$backup/data.tar.gz" >/dev/null
  (cd "$backup" && sha256sum data.tar.gz env.prive image.tar > SHA256SUMS)
  docker compose -p mediasmith-preprod up --no-build --pull never -d web worker
)
```

Conservez la configuration Compose, le tag, l’identifiant d’image et les éventuels certificats et secrets externes avec la procédure de récupération. Chiffrez la copie exportée et testez sa restauration. Pour le profil PostgreSQL, faites en plus un `pg_dump -Fc` de la base MediaSmith pendant la même fenêtre. Restaurez ce dump avec `pg_restore` dans une **nouvelle base dédiée** avant de pointer `DATABASE_URL` dessus. Le volume de médias reste à sauvegarder.

### Mise à jour

1. Sauvegardez la version active. Attribuez à la candidate un tag distinct tel que `mediasmith-preprod:recette2`.
2. Construisez et scannez ce tag selon l’étape 4. Rejouez la recette sur une copie des données avant de planifier l’arrêt.
3. En maintenance, stoppez le web et le worker, mettez à jour `.env` et relancez avec `docker compose -p mediasmith-preprod up --no-build --pull never -d web worker`. Le service `setup` migre la base. Vérifiez son code de sortie et relancez l’audit.
4. Redémarrez seulement les fonctions distantes validées pour la nouvelle instance.

### Retour à la version précédente

Préparez une copie du dépôt correspondant à la version sauvegardée. Restaurez l’archive dans un projet distinct pour garder intact le volume de la version qui a échoué. Vérifiez l’intégrité de la sauvegarde et restaurez les fichiers dans un volume neuf avant le basculement.

```sh
(cd "$backup" && sha256sum -c SHA256SUMS)
docker image load --input "$backup/image.tar"
install -m 0600 "$backup/env.prive" .env
docker compose -p mediasmith-restauration run --rm --no-deps -T setup \
  tar -xzpf - -C /data < "$backup/data.tar.gz"
docker compose -p mediasmith-restauration run --rm --no-deps -T setup \
  python manage.py migrate --check
```

Après vérification, retirez les conteneurs de l’ancien projet sans supprimer son volume, puis démarrez le projet restauré. Les deux web utilisent la même IP du pont et doivent basculer pendant une fenêtre prévue.

```sh
docker compose -p mediasmith-preprod down
docker compose -p mediasmith-restauration up --no-build --pull never -d web worker
sh ./audit-production.sh --project mediasmith-restauration \
  --https https://media.preprod.test:8443 --ca-file /etc/mediasmith/recette-tls/cert.pem
```

Une image précédente et sa base sauvegardée vont ensemble si une migration a modifié le schéma. Rejouez la connexion, la conversion et le téléchargement après le retour arrière.

## Checklist avant exposition sur Internet

- [ ] Valider les flux de la maquette et la fermeture par défaut, puis tester la préproduction avec des cibles dédiées.
- [ ] Vérifier l’audit après création, recréation et redémarrage réel de la VM de recette.
- [ ] Valider le noyau, Landlock, seccomp et l’arrêt propre du worker dans son conteneur.
- [ ] Vérifier les volumes privés, droits, quotas physiques, espace libre et expiration après interruption.
- [ ] Tester le certificat, les en-têtes de confiance, la limite d’upload, les règles de débit, le cache et HSTS sur le domaine choisi.
- [ ] Tester avec deux comptes l’accès aux tâches, aux liens directs et aux archives.
- [ ] Scanner l’image par digest, vérifier les mises à jour du proxy et du noyau, conserver la SBOM.
- [ ] Vérifier le chargement durable du pare-feu et maintenir la liste des IP publiques à bloquer.
- [ ] Restaurer une sauvegarde dans un projet de test, puis convertir et télécharger un fichier.
- [ ] Laisser YouTube et les URL directes désactivés si leur filtrage ou leur recette restent incomplets.
- [ ] Réserver l’ouverture publique et le changement du pare-feu réel à l’administrateur.
