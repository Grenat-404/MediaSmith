import os
import secrets
from ipaddress import ip_network
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured
from filelock import FileLock

BASE = Path(__file__).resolve().parent.parent
if os.name == "posix" and os.getenv("MEDIASMITH_PRODUCTION") == "1":
    os.umask(0o077)
DATA = Path(os.getenv("MEDIASMITH_DATA", BASE / "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
JOBS = Path(os.getenv("MEDIASMITH_JOBS", DATA / "jobs")).resolve()
JOBS.mkdir(parents=True, exist_ok=True)
UPLOAD_TEMP = Path(os.getenv("MEDIASMITH_UPLOAD_TEMP", DATA / "uploads")).resolve()
UPLOAD_TEMP.mkdir(parents=True, exist_ok=True)


def enabled(name, default=False):
    value = os.getenv(name, str(int(default)))
    if value not in {"0", "1"}:
        raise ImproperlyConfigured(f"{name} doit valoir 0 ou 1.")
    return value == "1"


def values(name, default=""):
    return [value.strip() for value in os.getenv(name, default).split(",") if value.strip()]


def networks(name):
    try:
        return tuple(ip_network(value, strict=False) for value in values(name))
    except ValueError:
        raise ImproperlyConfigured(f"{name} doit contenir des adresses ou réseaux IP valides.") from None


PRODUCTION = enabled("MEDIASMITH_PRODUCTION")
REQUIRE_MEDIA_READY = PRODUCTION
REQUIRE_LOGIN = PRODUCTION or enabled("MEDIASMITH_REQUIRE_LOGIN", True)


def number(name, default):
    value = int(os.getenv(name, default))
    if value < 1:
        raise ValueError(f"{name} doit être strictement positif.")
    return value


def media_binary(name):
    configured = os.getenv(f"{name.upper()}_BINARY")
    if configured:
        return configured
    if os.name == "nt":
        local = BASE / ".tools" / "ffmpeg" / "bin" / f"{name}.exe"
        if local.is_file():
            return str(local)
    return name


def secret_key():
    file = os.getenv("SECRET_KEY_FILE")
    secret = Path(file).read_text(encoding="utf-8").strip() if file else os.getenv("SECRET_KEY", "")
    if PRODUCTION and (len(secret) < 50 or len(set(secret)) < 12 or secret.startswith("django-insecure-")):
        raise ImproperlyConfigured("Fournissez un SECRET_KEY de production aléatoire ou un SECRET_KEY_FILE.")
    if secret:
        return secret
    path = DATA / "secret"
    with FileLock(str(path) + ".lock"):
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(secrets.token_urlsafe(64))
        return path.read_text(encoding="ascii")


SECRET_KEY = secret_key()
DEBUG = enabled("DEBUG")
PUBLIC_URL = os.getenv("MEDIASMITH_PUBLIC_URL", "").rstrip("/")
PUBLIC_HOST = urlsplit(PUBLIC_URL).hostname if PUBLIC_URL else None
ALLOWED_HOSTS = values("ALLOWED_HOSTS", PUBLIC_HOST or "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = values("CSRF_TRUSTED_ORIGINS", PUBLIC_URL)
TRUST_PROXY = enabled("TRUST_PROXY")
TRUSTED_PROXY_NETWORKS = networks("TRUSTED_PROXY_CIDRS")
PROXY_SCHEME_HEADER = os.getenv("PROXY_SCHEME_HEADER", "HTTP_X_FORWARDED_PROTO")
PROXY_IP_HEADER = os.getenv("PROXY_IP_HEADER", "")
if TRUST_PROXY:
    if not PROXY_SCHEME_HEADER.startswith("HTTP_") or not TRUSTED_PROXY_NETWORKS:
        raise ImproperlyConfigured("Configurez l’en-tête HTTPS et TRUSTED_PROXY_CIDRS pour le proxy de confiance.")
    if PRODUCTION and any(network.prefixlen == 0 for network in TRUSTED_PROXY_NETWORKS):
        raise ImproperlyConfigured("TRUSTED_PROXY_CIDRS ne peut pas faire confiance à toutes les adresses.")
    SECURE_PROXY_SSL_HEADER = (PROXY_SCHEME_HEADER, "https")
if PRODUCTION:
    public = urlsplit(PUBLIC_URL)
    if (DEBUG or public.scheme != "https" or not PUBLIC_HOST or public.username is not None or public.path or public.query
            or public.fragment or PUBLIC_HOST not in ALLOWED_HOSTS or any("*" in host or host.startswith(".") for host in ALLOWED_HOSTS)
            or any(not origin.startswith("https://") or "*" in origin for origin in CSRF_TRUSTED_ORIGINS)):
        raise ImproperlyConfigured("Utilisez DEBUG=0 et des domaines et origines HTTPS explicites en production.")
USE_X_FORWARDED_HOST = False
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = PRODUCTION or enabled("SECURE_COOKIES")
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Lax"
SECURE_SSL_REDIRECT = PRODUCTION
SECURE_SSL_HOST = urlsplit(PUBLIC_URL).netloc if PRODUCTION else None
SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "0")) if PRODUCTION else 0
if not 0 <= SECURE_HSTS_SECONDS <= 2 * 365 * 86400:
    raise ImproperlyConfigured("SECURE_HSTS_SECONDS doit être une durée entre 0 et deux ans.")
SECURE_HSTS_INCLUDE_SUBDOMAINS = PRODUCTION and enabled("SECURE_HSTS_INCLUDE_SUBDOMAINS")
SECURE_HSTS_PRELOAD = SECURE_HSTS_INCLUDE_SUBDOMAINS and enabled("SECURE_HSTS_PRELOAD")
SESSION_COOKIE_AGE = 7 * 86400
SESSION_ENGINE = "django.contrib.sessions.backends.db"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "login"
AUTH_PASSWORD_VALIDATORS = [{"NAME": f"django.contrib.auth.password_validation.{name}"} for name in (
    "UserAttributeSimilarityValidator", "MinimumLengthValidator", "CommonPasswordValidator", "NumericPasswordValidator",
)]
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
LANGUAGE_CODE = "fr"
USE_I18N = True
LANGUAGES = [("fr", "Français"), ("en", "English")]
LANGUAGE_COOKIE_NAME = "mediasmith_language"
LANGUAGE_COOKIE_AGE = 365 * 86400
LANGUAGE_COOKIE_SAMESITE = "Lax"
LANGUAGE_COOKIE_SECURE = SESSION_COOKIE_SECURE
USE_TZ = True
ROOT_URLCONF = "mediasmith.urls"
WSGI_APPLICATION = "mediasmith.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "mediasmith",
]
MIDDLEWARE = [
    "mediasmith.access.TrustedProxy",
    "django.middleware.security.SecurityMiddleware",
    "mediasmith.access.BrowserPolicy",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "mediasmith.i18n.StationLocaleMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "mediasmith.access.PrivateAPI",
    "mediasmith.uploads.UploadCleanup",
    "django.middleware.csrf.CsrfViewMiddleware",
]
CSRF_FAILURE_VIEW = "mediasmith.views.csrf_failure"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA / "mediasmith.sqlite3",
        "OPTIONS": {"timeout": 20, "init_command": "PRAGMA journal_mode=WAL;"},
    }
}
if os.getenv("DATABASE_URL"):
    database = urlsplit(os.environ["DATABASE_URL"])
    options = parse_qs(database.query, keep_blank_values=True)
    if (database.scheme not in {"postgres", "postgresql"} or not database.hostname or not database.path.strip("/")
            or database.fragment or set(options) - {"sslmode"} or len(options.get("sslmode", [])) > 1):
        raise ImproperlyConfigured("DATABASE_URL doit être une URL PostgreSQL. Seul le paramètre sslmode est accepté dans l’URL.")
    sslmode = os.getenv("PGSSLMODE") or options.get("sslmode", ["verify-full" if PRODUCTION else "require"])[0]
    if sslmode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
        raise ImproperlyConfigured("Le mode SSL PostgreSQL est invalide.")
    if PRODUCTION and sslmode != "verify-full":
        raise ImproperlyConfigured("Le profil de production exige PostgreSQL avec TLS et vérification du nom du serveur.")
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql", "NAME": unquote(database.path.lstrip("/")),
        "USER": unquote(database.username or ""), "PASSWORD": unquote(database.password or ""),
        "HOST": database.hostname, "PORT": database.port or 5432, "CONN_MAX_AGE": 60,
        "OPTIONS": {"sslmode": sslmode},
    }
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True,
              "OPTIONS": {"context_processors": [
                  "django.template.context_processors.request",
                  "mediasmith.i18n.catalogs",
                  "django.contrib.auth.context_processors.auth",
                  "django.contrib.messages.context_processors.messages",
              ]}}]
STATIC_URL = "/static/"
STATIC_ROOT = Path(os.getenv("MEDIASMITH_STATIC_ROOT", BASE / "staticfiles")).resolve()
if any(path.is_relative_to(STATIC_ROOT) or STATIC_ROOT.is_relative_to(path) for path in (DATA, JOBS, UPLOAD_TEMP)):
    raise ImproperlyConfigured("Les médias et envois doivent rester hors du répertoire des fichiers statiques.")
if JOBS.is_relative_to(UPLOAD_TEMP) or UPLOAD_TEMP.is_relative_to(JOBS):
    raise ImproperlyConfigured("Les tâches et les envois doivent utiliser des répertoires distincts.")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
if DEBUG:
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
FILE_UPLOAD_HANDLERS = ["mediasmith.uploads.CappedUploadHandler"]
FILE_UPLOAD_TEMP_DIR = str(UPLOAD_TEMP)
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 1
DATA_UPLOAD_MAX_NUMBER_FIELDS = 30
MAX_INPUT_MB = number("MAX_INPUT_MB", 15 * 1024)
MAX_INPUT_BYTES = MAX_INPUT_MB * 1024 * 1024
# Compatibility aliases only. Old deployment files may still set MAX_OUTPUT_MB.
MAX_OUTPUT_MB = MAX_INPUT_MB
MAX_OUTPUT_BYTES = MAX_INPUT_BYTES
JOB_TIMEOUT_SECONDS = number("JOB_TIMEOUT_SECONDS", 1800)
MAX_MEDIA_SECONDS = number("MAX_MEDIA_SECONDS", 36000)
if PRODUCTION and MAX_MEDIA_SECONDS > 36000:
    raise ImproperlyConfigured("MAX_MEDIA_SECONDS ne peut pas dépasser 36000 en production.")
RETENTION_SECONDS = number("RETENTION_SECONDS", 86400)
WORKER_CONCURRENCY = number("WORKER_CONCURRENCY", 1)
FFMPEG_THREADS = number("FFMPEG_THREADS", 2)
MAX_QUEUE_PER_SESSION = number("MAX_QUEUE_PER_USER", os.getenv("MAX_QUEUE_PER_SESSION", 8))
MAX_QUEUE_TOTAL = number("MAX_QUEUE_TOTAL", 64)
NETWORK_TIMEOUT = number("NETWORK_TIMEOUT", 15)
ALLOW_UPLOADS = enabled("MEDIASMITH_ALLOW_UPLOADS", True)
ALLOW_DIRECT_URLS = enabled("MEDIASMITH_ALLOW_DIRECT_URLS", not PRODUCTION)
ALLOW_YOUTUBE = enabled("MEDIASMITH_ALLOW_YOUTUBE", not PRODUCTION)
ALLOW_PLAINTEXT_HTTP = enabled("MEDIASMITH_ALLOW_PLAINTEXT_HTTP", not PRODUCTION)
MAX_YOUTUBE_METADATA_BYTES = number("MAX_YOUTUBE_METADATA_MB", 32) * 1024**2
MAX_YOUTUBE_REQUESTS = number("MAX_YOUTUBE_REQUESTS", 24000)
EGRESS_DENY_NETWORKS = networks("EGRESS_DENY_CIDRS")
EGRESS_DENY_HOSTS = values("EGRESS_DENY_HOSTS")
MAX_BATCH_BYTES = max(MAX_INPUT_MB, number("MAX_BATCH_MB", MAX_INPUT_MB * 4)) * 1024**2
MAX_BATCH_FILES = number("MAX_BATCH_FILES", 64)
MAX_BATCH_ITEMS_PER_USER = number("MAX_BATCH_ITEMS_PER_USER", 256)
if MAX_BATCH_FILES > MAX_BATCH_ITEMS_PER_USER or MAX_BATCH_FILES > 256:
    raise ImproperlyConfigured("MAX_BATCH_FILES doit rester inférieur ou égal à 256 et à MAX_BATCH_ITEMS_PER_USER.")
MAX_STORAGE_BYTES = number("MAX_STORAGE_MB", MAX_INPUT_MB * 8) * 1024**2
MIN_FREE_BYTES = number("MIN_FREE_MB", 256) * 1024**2
MAX_AUX_BYTES = number("MAX_JOB_AUX_MB", 64) * 1024**2
MAX_UPLOAD_SECONDS = number("MAX_UPLOAD_SECONDS", 1800)
MAX_UPLOADS_PER_USER = number("MAX_UPLOADS_PER_USER", 2)
MAX_UPLOADS_TOTAL = number("MAX_UPLOADS_TOTAL", 8)
UPLOAD_CHUNK_BYTES = min(16, number("UPLOAD_CHUNK_MB", 8)) * 1024**2
UPLOAD_PARALLEL = min(MAX_UPLOADS_PER_USER, MAX_UPLOADS_TOTAL, number("UPLOAD_PARALLEL", 2))
MAX_REQUESTS_PER_USER = number("MAX_REQUESTS_PER_USER", 240)
MAX_REQUESTS_PER_IP = number("MAX_REQUESTS_PER_IP", 480)
MAX_LOGIN_ATTEMPTS = number("MAX_LOGIN_ATTEMPTS", 10)
LOGIN_WINDOW_SECONDS = number("LOGIN_WINDOW_SECONDS", 900)
FFMPEG = media_binary("ffmpeg")
FFPROBE = media_binary("ffprobe")
