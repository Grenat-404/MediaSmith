# Sécurité de MediaSmith

MediaSmith traite des médias fournis par des utilisateurs connectés. Sur un serveur mutualisé, placez l’application et ses données sur des réseaux et des volumes dédiés. L’image Compose de base accepte les fichiers locaux. Les imports distants exigent un second fichier Compose et une politique de sortie validée sur l’hôte. Gardez cette sortie désactivée sur une plateforme qui ne permet pas de vérifier les flux.

## Fichiers à partager et fichiers privés

Le plan d’adressage et les noms de ponts sont des exemples de laboratoire. Gardez les variantes propres à un site en dehors du dépôt. Les configurations de proxy réelles, les valeurs de filtrage propres au site, les sauvegardes, les journaux, les preuves d’autorisation et les rapports d’audit restent privés. Une clé de production doit être distincte des clés de développement et de test.

Avant toute publication, examinez les fichiers suivis avec `git ls-files` et le contenu de l’index dans un terminal privé. Les exclusions ne retirent pas les fichiers déjà suivis. Utilisez `gitleaks dir --redact=100` et `gitleaks git --log-opts="--all" --redact=100` sur la copie à partager. Examinez aussi les noms de fichiers, les auteurs des commits et les métadonnées des ressources. En cas d’exposition, révoquez ou remplacez les accès concernés et vérifiez les usages avant d’envisager la suite.

## Architecture recommandée

```mermaid
flowchart LR
    Browser["Navigateur"] -->|"HTTPS 443"| Proxy["Reverse proxy"]
    Proxy -->|"HTTP 8000 · pont ms-proxy"| Web["Web Django + Gunicorn"]
    Setup["setup · migrations"] --> Store[("Volume privé MediaSmith")]
    Web --> Store
    Worker["Worker · traitement et purge"] --> Store
    Worker --> Engines["FFmpeg, ffprobe, Pillow, Deno · sans sockets"]
    Worker -.->|"DNS 53 et HTTPS 443 · pont ms-egress optionnel"| Guard["Filtrage de l’hôte"]
    Guard -.-> Internet["Sources publiques autorisées"]
    Setup -.-> Db[("PostgreSQL dédié")]
    Web -.-> Db
    Worker -.-> Db
```

La base optionnelle utilise TLS sur le pont `ms-db`. Dans le profil de base, SQLite et les fichiers transitent par le volume. Le worker et `setup` démarrent en mode réseau `none`. Le proxy seul rejoint le pont d’entrée avec le web. N’y attachez aucun autre conteneur. Un proxy partagé peut joindre le pont MediaSmith depuis ses autres réseaux. Le filtrage du pont n’autorise que les nouvelles connexions du proxy vers le web sur 8000.

| Origine → destination | Protocole et port | Condition |
|---|---|---|
| Navigateur → proxy | TCP 443 | HTTPS. TCP 80 éventuel pour la redirection ou le challenge du certificat. |
| Proxy → web | TCP 8000 | Seulement sur `ms-proxy`, depuis l’adresse fixe du proxy. |
| Web, worker, setup → stockage privé | Volume monté | Aucun port. SQLite reste sur un volume local. |
| Web, worker, setup → PostgreSQL | TCP 5432 avec TLS vérifié | Optionnel, sur `ms-db`, vers la seule adresse de la base. |
| Worker → résolveur configuré | UDP et TCP 53 | Optionnel, sur `ms-egress`, vers le résolveur autorisé. |
| Worker → sources publiques | TCP 443 | Optionnel, sur `ms-egress`. Adresses du site et destinations restreintes exclues. |

SMTP, SSH, SMB, NFS, réseau des autres conteneurs et accès aux interfaces de l’hôte restent fermés depuis les conteneurs MediaSmith. Si un stockage géré est monté par l’hôte, autorisez le seul endpoint de stockage au niveau de l’hôte, avec une exportation dédiée. [Ponts Docker et modes de passerelle](https://docs.docker.com/engine/network/port-publishing/#gateway-modes)

## Filtrage sur Linux

Le modèle [deploy/firewall.nft](deploy/firewall.nft) cible les ponts Linux d’un Docker Engine rootful. Il filtre les flux vers l’hôte dans `input`, le trafic routé dans `forward` et les connexions entre conteneurs sur un même pont dans la famille `bridge`. Il applique le refus par défaut sur les flux MediaSmith et laisse les autres ponts à la politique existante. Il ne remplace ni le pare-feu général du serveur ni le filtrage du proxy. Le modèle repose sur le suivi d’état dans le pont Linux et une version de nftables qui accepte `destroy table`, par exemple celle de Debian 13. [Suivi d’état dans les ponts nftables](https://wiki.nftables.org/wiki-nftables/index.php/Bridge_filtering), [Docker et nftables](https://docs.docker.com/engine/network/firewall-nftables/)

1. Dans une préproduction isolée, adaptez les noms de pont, la véritable interface WAN, les IP du proxy, du web et du worker, puis le résolveur. Contrôlez les sous-réseaux utilisés par Docker et par le site avant de créer ces ponts. Les réseaux Compose de cette procédure restent en IPv4. Le modèle refuse aussi le routage IPv6 depuis le worker.
2. **Remplissez `site_v4` avant tout accès sortant.** Indiquez les adresses publiques de l’hôte, du proxy, de la box, des entrées DNS publiques des autres applications et de leurs services intermédiaires, ainsi que tout préfixe routable utilisé dans le LAN, un VPN, un réseau interne de l’hébergeur ou les autres ponts Docker. Incluez les IP publiques vers lesquelles une redirection, un CDN ou une traduction NAT peut ramener au site. La règle vérifie les destinations avant et après DNAT. Inscrivez les CIDR dans `EGRESS_DENY_CIDRS` et les noms DNS dans `EGRESS_DENY_HOSTS` en complément. Un nom bloqué doit rester résolvable pour que les imports fonctionnent. Si une IP flotte, tenez la liste à jour ou gardez la sortie fermée.
3. Vérifiez le fichier sans l’appliquer. Sur un hôte d’essai, appliquez ensuite le modèle manuellement via son mécanisme de pare-feu. Cette commande remplace uniquement les deux tables MediaSmith. Évitez `flush ruleset`, qui supprimerait aussi les règles Docker et celles des autres services.

   ```bash
   sudo nft --check --file deploy/firewall.nft
   # À exécuter manuellement sur la préproduction après examen.
   sudo nft --file deploy/firewall.nft
   sudo nft list table inet mediasmith_guard
   sudo nft list table bridge mediasmith_l2
   ```

4. Vérifiez que le chargement persiste au redémarrage et dans le bon ordre avec Docker, nftables, firewalld ou la gestion réseau de votre distribution. Docker avec un backend iptables expose aussi `DOCKER-USER` pour filtrer le transit. Cette chaîne seule ne remplace ni le filtrage `INPUT` de l’hôte ni les règles de pont. N’appliquez pas ces règles à l’aveugle avec un backend différent, en mode rootless ou sur un système d’orchestration géré. Reproduisez les restrictions avec le pare-feu/VPC de la plateforme et validez les chemins réels. [Docker et iptables](https://docs.docker.com/engine/network/firewall-iptables/)
5. Après avoir renseigné `site_v4`, ajoutez `elements = { 172.30.95.2 }` dans `egress_workers` avec l’IP effective du worker. Ce jeu vide bloque la sortie publique par défaut. Vérifiez à nouveau le fichier puis appliquez-le sur la maquette. Créez le pont sortant dédié. Seul le worker le rejoint. Conservez `MEDIASMITH_ALLOW_PLAINTEXT_HTTP=0` pour ce profil.

   ```bash
   docker network create --driver bridge --ipv6=false \
     --subnet=172.30.95.0/28 \
     --opt com.docker.network.bridge.name=ms-egress mediasmith_egress
   docker compose -p mediasmith-preprod -f compose.yaml -f compose.egress.yaml config --quiet
   docker compose -p mediasmith-preprod -f compose.yaml -f compose.egress.yaml up --no-build --pull never -d web worker
   ```

   Préparez aussi le répertoire d’autorisation en lecture seule comme indiqué dans [la recette distante](INSTALLATION_SERVEUR.md#7-recette-facultative-des-sources-distantes) avant d’ajouter cette surcharge. Les interrupteurs `MEDIASMITH_ALLOW_DIRECT_URLS` et `MEDIASMITH_ALLOW_YOUTUBE` restent soumis à une preuve valide pour l’instance du worker. Avec PostgreSQL, incluez également `-f compose.postgres.yaml` dans ces commandes.

### Contrôles sur une maquette

Inspectez les permissions et réseaux effectifs sans imprimer l’environnement des conteneurs.

```bash
docker compose -p mediasmith-preprod ps -a setup web worker
docker compose -p mediasmith-preprod port web 8000
docker inspect --format '{{.Config.User}} rootfs-lecture-seule={{.HostConfig.ReadonlyRootfs}} privilegie={{.HostConfig.Privileged}} capacites={{.HostConfig.CapDrop}} options={{.HostConfig.SecurityOpt}} pids={{.HostConfig.PidsLimit}} memoire={{.HostConfig.Memory}} cpu={{.HostConfig.NanoCpus}}' \
  "$(docker compose -p mediasmith-preprod ps -q worker)"
docker network inspect --format '{{.Internal}} {{range .Containers}}{{.Name}} {{end}}' mediasmith_proxy
```

Le port 8000 ne doit être publié sur aucune interface hôte. Reportez les options `-f` utilisées au démarrage dans vos vérifications. Vérifiez la liste des montages du web et du worker et contrôlez qu’elle contient uniquement des volumes MediaSmith, les répertoires temporaires et les éventuels certificats/secrets attendus.

Utilisez une maquette avec des services **factices** contrôlés par vous pour vérifier les flux. Démarrez un service accessible au poste de test sur un autre pont, un sur l’hôte de maquette et un endpoint HTTPS public autorisé. Vérifiez d’abord qu’ils répondent depuis une sonde admise. Depuis le worker, seul l’endpoint public autorisé doit répondre. Vérifiez les refus depuis `ms-egress` vers un service privé IPv4, IPv6, la maquette de métadonnées et le proxy de maquette via son IP publique listée dans `site_v4`. Depuis le web, vérifiez l’absence de route externe et le refus des nouvelles connexions vers le proxy. Si PostgreSQL est activé, vérifiez la connexion TLS depuis les trois services clients et son refus depuis un pont étranger. Regardez les compteurs d’abandon nftables après chaque essai. Après redémarrage, répétez ces contrôles avant d’activer les sources distantes.

Exemple pour le service TCP factice de l’autre pont. Renseignez uniquement son adresse de maquette. La connexion doit échouer depuis le worker alors que le service répond à la sonde de contrôle.

```bash
read -r -p 'IP de la maquette interdite : ' preprod_fixture_ip
docker compose -p mediasmith-preprod -f compose.yaml -f compose.egress.yaml exec -T worker \
  python -c 'import socket, sys; socket.create_connection((sys.argv[1], 8443), timeout=3).close()' "$preprod_fixture_ip"
sudo nft list table inet mediasmith_guard
```

Confirmez aussi que le DNS du worker utilise uniquement le résolveur prévu et que les refus restent effectifs après la recréation des ponts.

Consultez [le guide de préproduction](DEPLOIEMENT.md) pour tester les téléchargements, les quotas physiques, le certificat, les sessions et le flux de conversion.

## Barrières applicatives

- **Accès.** La production exige une authentification Django. L’administration crée ou désactive les comptes. Les API autorisent les tâches, ZIP, aperçus, sous-titres, sources de lecture et résultats selon le propriétaire. Le mode privé désactive le cache des réponses concernées. Les cookies de session et CSRF sont Secure, HttpOnly et SameSite Lax. L’application maintient des fenêtres de débit par IP et par compte et bloque les tentatives de connexion répétées. Gardez les comptes d’administration peu nombreux et retirez les accès inutilisés.
- **Envois segmentés.** Le serveur vérifie le propriétaire, la session, l’identifiant de page et la protection CSRF. Les blocs binaires ont une taille bornée, une position attendue et une empreinte SHA-256. Ils sont écrits sous verrou dans un fichier de travail privé. Le worker vérifie le chaînage des empreintes sur disque avant l’analyse du contenu. Ce contrôle d’intégrité ne certifie pas la provenance du média. Conservez HTTPS et les limites de requêtes. Excluez les en-têtes de transfert et le corps des requêtes des journaux. Les réservations inactives expirent suivant `MAX_UPLOAD_SECONDS`.
- **Réseau sortant.** L’import accepte des URL HTTP(S) standard et le profil de production exige HTTPS par défaut. Chaque téléchargement et redirection revalide les résultats DNS, puis la connexion utilise une IP validée avec SNI et certificat pour le nom d’origine. yt-dlp utilise le transport contrôlé, avec liste de domaines, plafonds de requêtes et transferts cumulés. Les aperçus et les sous-titres passent par le worker. Les playlists fournies par les utilisateurs ne sont pas importées comme médias. [OWASP SSRF](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)
- **Fichiers et moteurs.** Noms de travail générés, validation du type réel, lecture par descripteur Linux sans suivre les liens, ZIP à chemins relatifs et vérifiés. Les moteurs natifs traitent des fichiers locaux avec protocoles restreints, arguments sans shell, accès Landlock à leur dossier de travail, filtre seccomp et environnement nettoyé. Landlock refuse l’appel d’exécution `execve` sur les fichiers de tâche. Si le stockage le permet, ajoutez `noexec,nodev,nosuid` au montage du volume et vérifiez les options réellement appliquées. Le volume nommé reste lisible par les services qui en ont besoin. Limitez les montages à ce volume privé et gardez le profil seccomp de Docker actif. Les conteneurs démarrent sans capacités ni privilèges additionnels et avec une racine en lecture seule.
- **Ressources.** Les paramètres dans `.env.example` plafonnent les requêtes, transferts, lots, tâches simultanées, file et espace privé. La durée source maximale est de 10 h, indépendamment du temps d’exécution de la tâche. Le worker arrête les processus en cas d’annulation, de dépassement ou de manque de place. Il réconcilie les tâches interrompues à son redémarrage et purge les résultats, envois et sessions expirés. Une limite de disque/volume au niveau de l’hôte complète la comptabilité applicative.
- **Journaux et mises à jour.** Les messages publics gardent l’étape et une cause générique. Restreignez l’accès aux journaux du proxy, de l’hôte et des conteneurs. Gardez le proxy et Docker à jour, scannez les dépendances Python et l’image construite, vérifiez les versions Debian de FFmpeg et du noyau hôte, puis reconstruisez l’image. Pour un déploiement reproductible, renseignez `MEDIASMITH_PYTHON_IMAGE` avec un digest approuvé de la base et promouvez le digest de l’image construite après recette. [Suivi sécurité FFmpeg Debian](https://security-tracker.debian.org/tracker/source-package/ffmpeg), [OWASP Django](https://cheatsheetseries.owasp.org/cheatsheets/Django_Security_Cheat_Sheet.html)

Les conteneurs partagent le noyau de l’hôte. Sur une machine contenant données personnelles et services privés, utilisez si possible une VM dédiée, avec une passerelle de sortie appliquant les mêmes interdictions. Les processus web et superviseur worker accèdent à la base et au stockage applicatifs pour remplir leurs fonctions. L’isolation des moteurs natifs s’ajoute à cette séparation. Gardez les URL directes et YouTube coupés si les IP du site, le filtrage sortant ou les correctifs de l’hôte ne peuvent être maintenus.
