import http.client
import ipaddress
import re
import socket
import ssl
import time
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit

from django.conf import settings

from . import quota, runtime
from .errors import MediaError

REDIRECTS = {301, 302, 303, 307, 308}
V6_TRANSITIONS = tuple(map(ipaddress.ip_network, ["::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"]))
PROVIDER_NETWORKS = tuple(map(ipaddress.ip_network, ["168.63.129.16/32"]))
YOUTUBE_DOMAINS = ("youtube.com", "googlevideo.com", "ytimg.com", "youtube-nocookie.com")
YOUTUBE_API_HOSTS = {"youtubei.googleapis.com", "youtube.googleapis.com"}


def require_source(kind):
    available, message = {
        "upload": (settings.ALLOW_UPLOADS, "L’import de fichiers est désactivé sur ce serveur."),
        "url": (settings.ALLOW_DIRECT_URLS, "L’import d’URL directes est désactivé sur ce serveur."),
        "youtube": (settings.ALLOW_YOUTUBE, "L’import YouTube est désactivé sur ce serveur."),
    }[kind]
    if not available:
        raise MediaError(message)
    runtime.require_media_ready()
    if kind != "upload" and not runtime.egress_ready():
        raise MediaError(runtime.EGRESS_MESSAGE)
    if kind == "youtube" and not runtime.youtube_ready():
        raise MediaError(runtime.YOUTUBE_MESSAGE)


def parse_url(value, *, length=2048):
    try:
        if len(value) > length or any(ord(char) < 33 or ord(char) == 127 for char in value) or "\\" in value:
            raise ValueError
        url = urlsplit(value)
        ports = {"http": 80, "https": 443}
        port = ports[url.scheme]
        if not url.hostname or url.username is not None or url.port not in (None, port):
            raise ValueError
        host = url.hostname.encode("idna").decode("ascii").rstrip(".")
        if not re.fullmatch(r"[a-z0-9.:-]+", host, re.I) or not re.fullmatch(r"[\x21-\x7e]*", url.path + url.query):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or len(host) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I) for label in host.split(".")
            ):
                raise ValueError from None
    except (ValueError, KeyError, UnicodeError):
        raise MediaError("Saisissez une URL HTTP ou HTTPS directe et valide.") from None
    return url, host, port


def normalized_ip(value):
    ip = ipaddress.ip_address(value)
    return getattr(ip, "ipv4_mapped", None) or ip


def protected_addresses(hosts):
    addresses = set()
    for host in hosts:
        try:
            addresses.update(normalized_ip(record[4][0]) for record in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except OSError:
            raise MediaError("Impossible de vérifier les adresses de l’hôte MediaSmith.") from None
    return addresses


def public_addresses(host, port):
    if not runtime.egress_ready():
        raise MediaError(runtime.EGRESS_MESSAGE)
    hosts = [settings.PUBLIC_HOST] if settings.PUBLIC_HOST else []
    denied_hosts = tuple(name.lower().strip("[]").rstrip(".") for name in [*hosts, *settings.EGRESS_DENY_HOSTS])
    if host.lower().rstrip(".") in denied_hosts:
        raise MediaError("L’adresse du serveur MediaSmith ou d’un service interne est bloquée.")
    protected = protected_addresses(denied_hosts) if denied_hosts else set()
    records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = []
    for _, _, _, _, address in records:
        ip = ipaddress.ip_address(address[0])
        target = getattr(ip, "ipv4_mapped", None) or ip
        if (not target.is_global or target.is_multicast or target.is_reserved or getattr(target, "is_site_local", False)
                or target in protected or any(target in network for network in (*PROVIDER_NETWORKS, *settings.EGRESS_DENY_NETWORKS))
                or (ip.version == 6 and any(ip in prefix for prefix in V6_TRANSITIONS))):
            raise MediaError("Les adresses locales, internes et réservées sont bloquées.")
        if str(target) not in addresses:
            addresses.append(str(target))
    if not addresses:
        raise MediaError("Impossible de résoudre l’adresse du fichier.")
    return addresses


def pin_connection(connection, port, addresses):
    def connect_pinned(_address, timeout, source_address):
        for address in addresses:
            try:
                return socket.create_connection((address, port), timeout, source_address)
            except OSError as exc:
                last_error = exc
        raise last_error

    # http.client conserve le nom d’hôte pour Host, le SNI et la validation TLS.
    connection._create_connection = connect_pinned
    return connection


def youtube_target(value):
    parsed, host, port = parse_url(value, length=8192)
    if parsed.scheme != "https" or not (host in YOUTUBE_API_HOSTS or any(
        host == domain or host.endswith("." + domain) for domain in YOUTUBE_DOMAINS
    )):
        raise MediaError("Cette adresse YouTube est bloquée par la politique réseau.")
    return parsed, host, port


def open_http(url, host, port, addresses):
    if url.scheme == "http" and not settings.ALLOW_PLAINTEXT_HTTP:
        raise MediaError("Ce serveur autorise uniquement les imports distants en HTTPS.")
    connection_type = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    connection = pin_connection(connection_type(host, port, timeout=settings.NETWORK_TIMEOUT), port, addresses)
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    try:
        connection.request("GET", path, headers={"Accept-Encoding": "identity", "User-Agent": "MediaSmith/1.0"})
        return connection, connection.getresponse()
    except BaseException:
        connection.close()
        raise


def fetch(value, destination, progress, *, limit=None, target=parse_url, detailed=False):
    limit = settings.MAX_INPUT_BYTES if limit is None else limit
    try:
        for _ in range(6):
            url, host, port = target(value)
            if url.scheme == "http" and not settings.ALLOW_PLAINTEXT_HTTP:
                raise MediaError("Ce serveur autorise uniquement les imports distants en HTTPS.")
            connection, response = open_http(url, host, port, public_addresses(host, port))
            try:
                if response.status in REDIRECTS and response.getheader("Location"):
                    value = urljoin(value, response.getheader("Location"))
                    continue
                if response.status != 200:
                    raise MediaError(f"Le serveur du fichier a répondu avec le code HTTP {response.status}.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise MediaError("Le serveur doit envoyer le fichier sans compression HTTP.")
                header = response.getheader("Content-Length", "") if not response.chunked else ""
                total = int(header) if header.isdecimal() and len(header) < 20 else None
                if total is not None and total > limit:
                    raise MediaError("Le fichier dépasse la limite de taille autorisée.")
                size = 0
                started = time.monotonic()
                with destination.open("wb") as stream:
                    while chunk := response.read(64 * 1024):
                        size += len(chunk)
                        if size > limit:
                            raise MediaError("Le fichier dépasse la limite de taille autorisée.")
                        quota.free_space(destination.parent, len(chunk))
                        stream.write(chunk)
                        if detailed:
                            elapsed = time.monotonic() - started
                            progress({"percent": min(100, size * 100 // total) if total else None, "bytes": size,
                                      "total_bytes": total, "speed": size / elapsed if elapsed >= 1 else None})
                        elif total:
                            progress(min(99, size * 100 // total))
                if total is not None and size != total:
                    raise MediaError("Le téléchargement du fichier est incomplet.")
                return PurePosixPath(unquote(url.path)).name[:180] or "media"
            finally:
                response.close()
                connection.close()
    except (OSError, http.client.HTTPException, ssl.SSLError):
        raise MediaError("Le fichier distant est inaccessible ou sa connexion a été interrompue.") from None
    raise MediaError("Le lien comporte trop de redirections.")
