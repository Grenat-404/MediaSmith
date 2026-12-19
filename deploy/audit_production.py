"""Audit an installed local Compose project using read-only observations."""

import argparse
import ctypes
import hashlib
import http.client
import ipaddress
import json
import os
import re
import ssl
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


class Unavailable(Exception):
    pass


class Report:
    def __init__(self, stream):
        self.stream = stream
        self.counts = dict.fromkeys(("VALIDÉ", "ÉCHEC", "AVERTISSEMENT", "NON VÉRIFIÉ"), 0)
        self.unverified_required = False

    def add(self, status, label, detail="", *, required=True):
        self.counts[status] += 1
        if status == "NON VÉRIFIÉ" and required:
            self.unverified_required = True
        print(f"{status:14} | {label}" + (f" — {detail}" if detail else ""), file=self.stream)

    def check(self, condition, label, detail=""):
        self.add("VALIDÉ" if condition else "ÉCHEC", label, detail)

    def result(self):
        print(" · ".join(f"{count} {status}" for status, count in self.counts.items()), file=self.stream)
        return 1 if self.counts["ÉCHEC"] else 2 if self.unverified_required else 0


INSPECT = ("{"
           '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
           '"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
           '"user":{{json .Config.User}},"image":{{json .Image}},'
           '"state":{{json .State}},"host":{{json .HostConfig}},'
           '"mounts":{{json .Mounts}},"networks":{{json .NetworkSettings.Networks}},'
           '"ports":{{json .NetworkSettings.Ports}}'
           "}")
EXPECTED_NFT = {
    ("inet", "mediasmith_guard"): {
        "input": ("drop",),
        "forward": ("jump:worker_egress", "accept", "drop", "drop", "drop", "drop", "drop"),
        "worker_egress": ("drop",) * 7 + ("jump:public_ports", "drop"),
        "public_ports": ("accept", "accept", "accept", "drop"),
    },
    ("bridge", "mediasmith_l2"): {
        "forward": ("drop", "jump:proxy_segment", "jump:db_segment"),
        "proxy_segment": ("accept", "accept", "accept", "drop"),
        "db_segment": ("accept", "accept", "accept", "drop"),
    },
}


def run(command, *, timeout=20):
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(command[0]) from exc


def output(command):
    process = run(command)
    if process.returncode:
        raise Unavailable(command[0])
    return process.stdout.strip()


def command_json(command):
    try:
        return json.loads(output(command))
    except ValueError as exc:
        raise Unavailable(command[0]) from exc


def local_docker():
    if os.name != "posix" or not sys.platform.startswith("linux"):
        raise Unavailable("Linux")
    endpoint = None if os.environ.get("DOCKER_CONTEXT") else os.environ.get("DOCKER_HOST")
    if not endpoint:
        endpoints = command_json(["docker", "context", "inspect", "--format", "{{json .Endpoints}}"])
        endpoint = endpoints.get("docker", {}).get("Host", "")
    if not endpoint.startswith("unix://"):
        raise Unavailable("le contexte Docker doit utiliser un socket Unix local")


def bytes_value(value):
    match = re.fullmatch(r"([0-9]+)([bkmg]?)b?", str(value).lower())
    return int(match[1]) * 1024 ** ("bkmg".index(match[2] or "b")) if match else -1


def active_ports(container):
    return any(container["ports"].values()) if container["ports"] else False


def valid_mounts(container, volume, egress):
    mounts = container["mounts"]
    data = [item for item in mounts if item["Destination"] == "/data"]
    if len(data) != 1 or data[0].get("Type") != "volume" or data[0].get("Name") != volume or not data[0]["RW"]:
        return False
    approval = "/run/mediasmith-egress"
    if bool(egress) != any(item["Destination"] == approval for item in mounts):
        return False
    for item in mounts:
        destination = item["Destination"]
        if destination == "/data" or (destination == "/tmp" and item["Type"] == "tmpfs"):
            continue
        certificate = destination.startswith(("/run/certs/", "/run/secrets/"))
        if (item.get("RW") or item.get("Type") != "bind"
                or not (certificate or destination == approval and egress)):
            return False
        try:
            source = Path(item["Source"]).lstat()
        except OSError:
            return False
        if certificate and not stat.S_ISREG(source.st_mode):
            return False
        if destination == approval and (
            not stat.S_ISDIR(source.st_mode) or source.st_uid != 0 or source.st_mode & 0o022
        ):
            return False
    return True


def audit_container(report, container, intended, role, volume, network_names, egress):
    host = container["host"]
    security = set(host.get("SecurityOpt") or ())
    tmp = (host.get("Tmpfs") or {}).get("/tmp", "").split(",")
    core_disabled = any(limit.get("Name") == "core" and limit.get("Soft") == limit.get("Hard") == 0
                        for limit in host.get("Ulimits") or ())
    isolated = (container["user"] == "10001:10001" and host.get("ReadonlyRootfs") is True
                and host.get("Privileged") is False and host.get("Init") is True
                and host.get("IpcMode") == "private" and not host.get("PidMode") and not host.get("GroupAdd")
                and not host.get("CapAdd") and not host.get("Devices")
                and not host.get("DeviceRequests") and set(host.get("CapDrop") or ()) == {"ALL"}
                and any(value in security for value in ("no-new-privileges:true", "no-new-privileges=true"))
                and not any("unconfined" in value for value in security)
                and {"nosuid", "nodev", "noexec"}.issubset(tmp) and core_disabled)
    report.check(isolated, f"{role} · UID, capacités, seccomp et montages temporaires")
    ports_ok = not active_ports(container) and not host.get("PortBindings") and not host.get("PublishAllPorts")
    mounts_ok = valid_mounts(container, volume, egress)
    report.check(ports_ok, f"{role} · aucun port publié")
    report.check(mounts_ok, f"{role} · volume privé et montages autorisés")
    cpu = host.get("NanoCpus", 0) / 10**9
    if not cpu and host.get("CpuPeriod"):
        cpu = host.get("CpuQuota", 0) / host["CpuPeriod"]
    limits = (cpu > 0 and abs(cpu - float(intended["cpus"])) < 0.00001
              and host.get("Memory", 0) == bytes_value(intended["mem_limit"]) > 0
              and host.get("PidsLimit") == int(intended["pids_limit"]) > 0)
    report.check(limits, f"{role} · plafonds CPU, RAM et processus")
    policy = host.get("RestartPolicy", {}).get("Name")
    report.check(policy == ("no" if role == "setup" else "unless-stopped"),
                 f"{role} · politique de redémarrage")
    mode = host.get("NetworkMode")
    current = container["networks"] or {}
    if intended.get("network_mode") == "none":
        networking = mode == "none" and set(current).issubset({"none"})
    else:
        expected = {network_names[name]: config or {} for name, config in intended["networks"].items()}
        networking = (mode in expected and set(current) == set(expected)
                      and all(current[name].get("IPAddress") == config.get("ipv4_address")
                              for name, config in expected.items() if container["state"]["Running"]))
    report.check(networking, f"{role} · interfaces et IP attendues")
    if egress:
        report.check(host.get("Dns") == intended.get("dns") and host.get("DnsSearch") == ["."],
                     f"{role} · résolveur sortant réellement configuré")
    return isolated and networking and ports_ok and mounts_ok


def audit_network(report, definition, bridge_type, owned_ids):
    inspection = command_json(["docker", "network", "inspect", "--format", "{{json .}}", definition["name"]])
    opts = inspection.get("Options") or {}
    bridge = opts.get("com.docker.network.bridge.name")
    local_bridge = bridge and re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", bridge) and (
        Path("/sys/class/net") / bridge / "bridge"
    ).is_dir()
    report.check(inspection["Driver"] == "bridge" and not inspection.get("EnableIPv6") and local_bridge,
                 f"Pont {bridge_type} · pilote bridge IPv4 dédié")
    internal = bridge_type != "egress"
    isolated = opts.get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated"
    connected = inspection.get("Containers") or {}
    if bridge_type == "ingress":
        peers_ok = len(set(connected) - {owned_ids["web"]}) == 1 and owned_ids["web"] in connected
    elif bridge_type == "egress":
        peers_ok = set(connected) == {owned_ids["worker"]}
    else:
        foreign = set(connected) - set(owned_ids.values())
        peers_ok = len(foreign) == 1
        if peers_ok:
            peer = foreign.pop()
            peer_config = command_json([
                "docker", "inspect", "--type", "container", "--format",
                '{"networks":{{json .NetworkSettings.Networks}},'
                '"ports":{{json .NetworkSettings.Ports}},"host":{{json .HostConfig}}}', peer,
            ])
            report.check(set(peer_config["networks"] or {}) == {definition["name"]} and not active_ports(peer_config)
                         and not peer_config["host"].get("PortBindings") and not peer_config["host"].get("PublishAllPorts"),
                         "PostgreSQL · pont exclusif et aucun port publié")
    report.check(bool(inspection["Internal"]) == internal and (not internal or isolated) and peers_ok,
                 f"Pont {bridge_type} · séparation et participants")
    return inspection, bridge


def cleaned_nft(value):
    if isinstance(value, dict):
        return {key: {} if key == "counter" else cleaned_nft(item) for key, item in value.items()
                if key not in {"handle", "index", "position"}}
    if isinstance(value, list):
        return [cleaned_nft(item) for item in value]
    return value


def rule_action(rule):
    last = rule["expr"][-1]
    if "jump" in last:
        return "jump:" + last["jump"]["target"]
    return next(iter(last))


def table_rules(document):
    return [entry["rule"] for entry in document if "rule" in entry]


def ordered_actions(document, expected):
    chains = {entry["chain"]["name"] for entry in document if "chain" in entry}
    if chains != expected.keys():
        return False
    return all(tuple(rule_action(rule) for rule in table_rules(document) if rule["chain"] == chain) == actions
               for chain, actions in expected.items())


def nft_set(document, name):
    initial = next(item["set"] for item in document if item.get("set", {}).get("name") == name)
    elements = list(initial.get("elem", []))
    for entry in document:
        if entry.get("element", {}).get("name") == name:
            elements.extend(entry["element"]["elem"])
    return elements


def networks(elements):
    result = []
    for item in elements:
        if isinstance(item, str):
            result.append(ipaddress.ip_network(item, strict=False))
        elif "prefix" in item:
            prefix = item["prefix"]
            result.append(ipaddress.ip_network(f"{prefix['addr']}/{prefix['len']}", strict=False))
        elif "range" in item:
            low, high = map(ipaddress.ip_address, item["range"])
            result.extend(ipaddress.summarize_address_range(low, high))
        else:
            raise ValueError("Format de jeu nftables inconnu")
    return result


def matches(rule, left, right, op="=="):
    for statement in rule["expr"]:
        part = statement.get("match", {})
        if part.get("op") != op or part.get("right") != right:
            continue
        actual = part.get("left")
        # Trixie serializes explicit IPv4 as "ip daddr" in the ct key.
        if "ct" in left and isinstance(actual, dict) and "ct" in actual:
            ct = actual["ct"]
            if ct.get("key") == "daddr" and ct.get("family") == "ip":
                actual = {"ct": {"key": "ip daddr", "dir": ct.get("dir")}}
        if actual == left:
            return True
    return False


def hook(document, chain_name, expected_hook, priority):
    chain = next(item["chain"] for item in document if item.get("chain", {}).get("name") == chain_name)
    return (chain.get("hook") == expected_hook and chain.get("prio") == priority
            and chain.get("type") == "filter" and chain.get("policy") == "accept")


def audit_firewall(report, bridges, worker_ip, resolver, site_ips, issuing):
    try:
        tables = {name: command_json(["nft", "-j", "-n", "list", "table", *name])["nftables"]
                  for name in EXPECTED_NFT}
    except Unavailable:
        # A readable ruleset distinguishes a missing table from lack of permission.
        try:
            command_json(["nft", "-j", "list", "tables"])
        except Unavailable:
            report.add("NON VÉRIFIÉ", "Pare-feu nftables", "L’outil ou le droit de lecture des tables est indisponible.")
        else:
            report.check(False, "Pare-feu nftables", "Les deux tables MediaSmith doivent être chargées.")
        return ""
    try:
        inet, bridge = tables[("inet", "mediasmith_guard")], tables[("bridge", "mediasmith_l2")]
        hooks = hook(inet, "input", "input", -10) and hook(inet, "forward", "forward", -10) and hook(bridge, "forward", "forward", 0)
        shape = all(ordered_actions(tables[name], expected) for name, expected in EXPECTED_NFT.items())
        restricted = networks(nft_set(inet, "restricted_v4"))
        site = networks(nft_set(inet, "site_v4"))
        admitted = networks(nft_set(inet, "egress_workers"))
        reserved = tuple(ipaddress.ip_network(value) for value in (
            "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
            "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "168.63.129.16/32",
        ))
        covered = all(any(target.subnet_of(block) for block in restricted) for target in reserved)
        site_ok = all(any(target.subnet_of(block) for block in site) for target in site_ips)
        live_rules = json.dumps([*table_rules(inet), *table_rules(bridge)], sort_keys=True)
        used_bridges = all(f'"{name}"' in live_rules for name in bridges.values())
        only_worker = admitted == ([ipaddress.ip_network(worker_ip)] if worker_ip and admitted else [])
        egress_rules = [line for line in table_rules(inet) if line["chain"] == "worker_egress"]
        route_rules = [line for line in table_rules(inet) if line["chain"] == "public_ports"]
        has_nat_guard = all(matches(egress_rules[index], {"ct": {"key": "ip daddr", "dir": "original"}},
                                    f"@{name}") for index, name in ((3, "restricted_v4"), (5, "site_v4")))
        dst = {"payload": {"protocol": "ip", "field": "daddr"}}
        has_ip_guard = all(matches(egress_rules[index], dst, f"@{name}")
                           for index, name in ((2, "restricted_v4"), (4, "site_v4")))
        known_ports = all(matches(rule, {"payload": {"protocol": protocol, "field": "dport"}}, port)
                          for rule, protocol, port in zip(route_rules, ("udp", "tcp", "tcp"), (53, 53, 443)))
        known_resolver = not resolver or all(matches(rule, dst, resolver) for rule in route_rules[:2])
        report.check(hooks and shape and covered and used_bridges and has_nat_guard and has_ip_guard,
                     "Pare-feu nftables · hooks, ordre, réseaux réservés et garde DNAT")
        report.check(known_ports and known_resolver, "Pare-feu nftables · DNS autorisé et port HTTPS")
        report.check(only_worker and site_ok and (not issuing or bool(site and admitted)),
                     "Pare-feu nftables · autorisation du worker et destinations du site")
        if not admitted:
            report.add("VALIDÉ", "Sortie distante", "Aucun worker autorisé par le pare-feu.")
    except (KeyError, ValueError, StopIteration, IndexError, TypeError):
        report.check(False, "Pare-feu nftables", "La structure des tables ne correspond pas au modèle de recette.")
        return ""
    normalized = {"/".join(name): cleaned_nft([item for item in document if "metainfo" not in item])
                  for name, document in tables.items()}
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def audit_https(report, origin, ca_file, expected):
    if not origin:
        report.add("NON VÉRIFIÉ", "HTTPS de bout en bout", "Fournissez l’origine de la station avec --https.",
                   required=False)
        return
    parsed = urlsplit(origin)
    if origin.rstrip("/") != expected or parsed.scheme != "https" or not parsed.hostname:
        report.check(False, "HTTPS de bout en bout", "L’origine fournie diffère de celle de MediaSmith.")
        return
    try:
        connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=6,
                                                context=ssl.create_default_context(cafile=ca_file))
        try:
            connection.request("GET", "/")
            answer = connection.getresponse()
            redirect = answer.status in (302, 303) and (answer.getheader("Location") or "").startswith("/connexion/")
        finally:
            connection.close()
        try:
            connection.request("GET", "/connexion/")
            answer = connection.getresponse()
            headers_ok = (answer.status == 200 and answer.getheader("X-Frame-Options") == "DENY"
                          and answer.getheader("X-Content-Type-Options") == "nosniff"
                          and "frame-ancestors 'none'" in (answer.getheader("Content-Security-Policy") or "")
                          and "no-store" in (answer.getheader("Cache-Control") or ""))
            cookies = [value.lower() for key, value in answer.headers.items() if key.lower() == "set-cookie"]
            csrf_ok = any("csrftoken=" in item and "; secure" in item and "; httponly" in item
                          and "samesite=lax" in item for item in cookies)
        finally:
            connection.close()
        report.check(redirect and headers_ok and csrf_ok, "HTTPS · certificat, redirection et page de connexion")
    except (OSError, ValueError, http.client.HTTPException):
        report.check(False, "HTTPS de bout en bout", "La vérification TLS ou la requête privée a échoué.")


def audit_kernel(report):
    abi = -1
    if os.uname().machine in {"x86_64", "aarch64"}:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        abi = libc.syscall(444, None, 0, 1)
    report.check(abi >= 3, "Noyau Linux · Landlock ABI ≥ 3", f"ABI {abi}" if abi >= 0 else
                 "Vérifiez le noyau en cours, CONFIG_SECURITY_LANDLOCK et la liste lsm au démarrage.")
    try:
        security = command_json(["docker", "info", "--format", "{{json .SecurityOptions}}"])
    except Unavailable:
        report.add("NON VÉRIFIÉ", "Docker · seccomp")
    else:
        security = security or []
        report.check(any("name=seccomp" in option and "unconfined" not in option for option in security),
                     "Docker · seccomp")
        report.check(not any("name=rootless" in option for option in security),
                     "Docker · daemon rootful sur les ponts de l’hôte")


def audit_policy(report, compose, role):
    try:
        info = command_json([*compose, "exec", "-T", role, "python", "manage.py", "production_status"])
    except Unavailable:
        report.check(False, f"{role} · diagnostic de production", "Conteneur indisponible ou paramétrage Django invalide.")
        return {}
    report.check(info["processes"]["confined"], f"{role} · utilisateurs et privilèges des processus",
                 f"{info['processes']['count']} processus lus dans son espace PID.")
    report.check(all(info["files"].values()), f"{role} · permissions des répertoires et fichiers sensibles",
                 ", ".join(name for name, ok in info["files"].items() if not ok))
    report.check(all(info["production"].values()), f"{role} · réglages Django appliqués",
                 ", ".join(name for name, ok in info["production"].items() if not ok))
    limits = info["limits"]
    sane = (all(type(size) is int and size > 0 for size in limits.values())
            and limits["MAX_MEDIA_SECONDS"] <= 36000
            and limits["MAX_QUEUE_PER_SESSION"] <= limits["MAX_QUEUE_TOTAL"]
            and limits["WORKER_CONCURRENCY"] <= limits["MAX_QUEUE_TOTAL"]
            and limits["MAX_BATCH_FILES"] <= limits["MAX_BATCH_ITEMS_PER_USER"]
            and limits["MAX_INPUT_BYTES"] <= limits["MAX_BATCH_BYTES"] <= limits["MAX_STORAGE_BYTES"]
            and limits["MAX_INPUT_BYTES"] == limits["MAX_OUTPUT_BYTES"] < limits["MAX_STORAGE_BYTES"]
            and limits.get("UPLOAD_CHUNK_BYTES", 0) in range(1024**2, 17 * 1024**2, 1024**2)
            and 0 < limits.get("UPLOAD_PARALLEL", 0) <= min(limits.get("MAX_UPLOADS_PER_USER", 0), limits["MAX_UPLOADS_TOTAL"]))
    report.check(sane, f"{role} · quotas et durées",
                 f"{limits['WORKER_CONCURRENCY']} traitement(s), "
                 f"{limits['MAX_INPUT_BYTES'] // 1024**2} Mio par source et résultat, "
                 f"{limits['MAX_BATCH_FILES']} fichiers par lot, "
                 f"purge après {limits['RETENTION_SECONDS']} s.")
    return info


def audit_django_check(report, compose):
    result = run([*compose, "exec", "-T", "web", "python", "manage.py", "check", "--deploy",
                  "--fail-level", "WARNING"])
    codes = set(re.findall(r"\bsecurity\.[WE][0-9]+\b", result.stdout + result.stderr))
    if result.returncode == 0:
        report.check(True, "Django · check --deploy")
    elif codes and codes <= {"security.W004", "security.W005", "security.W021"}:
        report.add("AVERTISSEMENT", "Django · check --deploy", "HSTS à valider sur le domaine · " + ", ".join(sorted(codes)))
    else:
        report.check(False, "Django · check --deploy", ", ".join(sorted(codes)) or "Consultez la console du web.")


def audit_engines(report, compose, worker):
    state = worker.get("worker") or {}
    cleanup = state.get("cleanup")
    live_cleanup = type(cleanup) in (int, float) and 0 <= time.time() - cleanup <= 90
    report.check(state.get("ready") is True and live_cleanup, "Worker · démarrage protégé et purge périodique")
    try:
        probe = run([*compose, "exec", "-T", "worker", "python", "manage.py", "check_media_engines"], timeout=100)
    except Unavailable:
        report.add("NON VÉRIFIÉ", "Moteurs · essai de confinement")
    else:
        report.check(probe.returncode == 0, "Moteurs · FFmpeg, ffprobe, Pillow et confinement",
                     "Mire et sentinelles traitées." if probe.returncode == 0 else
                     "Exécutez check_media_engines dans le worker pour consulter la cause.")


def parser():
    options = argparse.ArgumentParser(description="Contrôle non destructif d’un projet MediaSmith installé.")
    options.add_argument("--project", default="mediasmith-preprod", help="Nom du projet Compose de test.")
    options.add_argument("--postgres", action="store_true", help="Inclut la surcharge PostgreSQL.")
    options.add_argument("--egress", action="store_true", help="Inclut la surcharge réseau sortant.")
    options.add_argument("--https", help="Origine MediaSmith à tester. Sans cet argument, aucune requête HTTPS.")
    options.add_argument("--ca-file", help="CA de préproduction pour vérifier le certificat.")
    options.add_argument("--site-ip", action="append", default=[], metavar="CIDR", help="IP ou plage à retrouver dans site_v4.")
    options.add_argument("--firewall-sha256", help="Empreinte de la politique relue et testée.")
    options.add_argument("--image-id", help="Identifiant sha256 de l’image scannée avant démarrage.")
    options.add_argument("--issue-egress", action="store_true", help="Écrit la preuve volatile sur stdout après tous les contrôles.")
    return options


def main(argv=None):
    options = parser()
    args = options.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project):
        options.error("nom de projet Compose invalide")
    if args.image_id and not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id):
        options.error("--image-id exige l’identifiant sha256 de l’image")
    if args.issue_egress and not (args.egress and args.site_ip and args.https
                                  and re.fullmatch(r"[0-9a-f]{64}", args.firewall_sha256 or "")):
        options.error("--issue-egress exige --egress, --https, --site-ip et --firewall-sha256 après la recette réseau")
    try:
        site_ips = [ipaddress.IPv4Network(address, strict=False) for address in args.site_ip]
    except ValueError:
        options.error("--site-ip doit contenir une IP ou un CIDR IPv4")
    report = Report(sys.stderr if args.issue_egress else sys.stdout)
    compose = ["docker", "compose", "-p", args.project, "-f", "compose.yaml"]
    if args.egress:
        compose += ["-f", "compose.egress.yaml"]
    if args.postgres:
        compose += ["-f", "compose.postgres.yaml"]
    try:
        local_docker()
        env = Path(".env").lstat()
        report.check(stat.S_ISREG(env.st_mode) and not env.st_mode & 0o077, "Hôte · fichier .env privé")
        audit_kernel(report)
        model = command_json([*compose, "config", "--no-env-resolution", "--format", "json"])
        network_names = {name: network["name"] for name, network in model["networks"].items()}
        volume = model["volumes"]["media_data"]["name"]
        ids = {}
        policies = {}
        images = set()
        for role in ("setup", "web", "worker"):
            identity = output([*compose, "ps", "-a", "-q", role])
            if not re.fullmatch(r"[0-9a-f]{64}", identity):
                raise Unavailable(f"conteneur {role} absent ou plusieurs réplicas")
            ids[role] = identity
            container = command_json(["docker", "inspect", "--type", "container", "--format", INSPECT, identity])
            if container["project"] != args.project or container["service"] != role:
                raise Unavailable("périmètre Compose inattendu")
            available = container["state"]["Running"] if role != "setup" else (
                container["state"]["Status"] == "exited" and container["state"]["ExitCode"] == 0)
            report.check(available, f"{role} · état du conteneur")
            images.add(container["image"])
            isolated = audit_container(report, container, model["services"][role], role, volume, network_names,
                                       args.egress and role == "worker")
            if role != "setup" and available and isolated:
                policies[role] = audit_policy(report, compose, role)
        report.check(len(images) == 1, "Image · même identifiant exécuté par les trois services")
        if args.image_id:
            report.check(images == {args.image_id}, "Image · identifiant identique à l’image scannée")
        else:
            report.add("NON VÉRIFIÉ", "Image · correspondance avec le scan", "Fournissez --image-id.", required=False)
        topology = {name: audit_network(report, definition, name, ids) for name, definition in model["networks"].items()}
        worker_ip = model["services"]["worker"]["networks"]["egress"]["ipv4_address"] if args.egress else None
        dns = model["services"]["worker"].get("dns", [])
        if args.egress:
            report.check(len(dns) == 1, "Worker · un seul résolveur sortant déclaré")
        resolver = dns[0] if len(dns) == 1 else None
        digest = audit_firewall(report, {name: bridge for name, (_, bridge) in topology.items()},
                                worker_ip, resolver, site_ips, args.issue_egress)
        if digest:
            print(f"SHA-256 des deux tables nftables | {digest}", file=report.stream)
        if args.firewall_sha256:
            report.check(digest == args.firewall_sha256, "Pare-feu · empreinte validée en recette")
        web, worker = policies.get("web", {}), policies.get("worker", {})
        if web:
            proxy = web["proxy"]
            endpoints = topology["ingress"][0].get("Containers") or {}
            peers = [item["IPv4Address"].split("/")[0] for cid, item in endpoints.items() if cid != ids["web"]]
            report.check(proxy["trusted"] and proxy["peers"] == [address + "/32" for address in peers],
                         "Proxy · confiance limitée au seul pair du pont")
            audit_django_check(report, compose)
        if web and worker:
            expected_db = "postgresql" if args.postgres else "sqlite"
            report.check(web["database"] == worker["database"] == expected_db,
                         "Base · moteur configuré cohérent avec le profil")
            source_flags = worker["requested"]
            wanted = source_flags["direct"] or source_flags["youtube"]
            state = worker["worker"]
            approved = state.get("egress") is True
            report.check(web["requested"] == source_flags and not source_flags["plaintext"]
                         and (args.egress or not (wanted or approved)),
                         "Sources · commutateurs cohérents et HTTP distant désactivé")
            if wanted and not approved:
                report.add("AVERTISSEMENT", "YouTube et URL directes", "Demandés dans .env, suspendus sans preuve valide.")
            if approved:
                report.check(bool(digest) and state.get("approval_firewall") == digest,
                             "Sortie · preuve liée aux tables actuellement chargées")
            if args.issue_egress:
                report.check(wanted, "Sortie · au moins une source demandée")
        if worker:
            audit_engines(report, compose, worker)
        audit_https(report, args.https, args.ca_file, web.get("proxy", {}).get("origin"))
        report.add("NON VÉRIFIÉ", "Flux réels et redémarrage",
                   "Exécutez la maquette et la recette de redémarrage séparément.", required=False)
    except (Unavailable, OSError, ValueError, KeyError, TypeError) as error:
        detail = str(error) if isinstance(error, Unavailable) else "Configuration ou état d’installation illisible."
        report.add("NON VÉRIFIÉ", "Contrôles restants", detail)
        return report.result()
    result = report.result()
    if args.issue_egress and result == 0:
        state = policies["worker"]["worker"]
        print(json.dumps({"worker": state["worker"], "boot": state["boot"],
                          "firewall": digest, "issued": int(time.time())}))
    return result


if __name__ == "__main__":
    sys.exit(main())
