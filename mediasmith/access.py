from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from posixpath import normpath
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from django.utils.translation import gettext_lazy as _
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView, PasswordChangeView, redirect_to_login
from django.db.models import F
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone as clock
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import salted_hmac
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import LoginAttempt
from . import runtime
from .uploads import is_media_upload

CONTENT_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; media-src 'self' blob:; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


class BrowserPolicy:
    def __init__(self, respond):
        self.respond = respond

    def __call__(self, request):
        response = self.respond(request)
        response.headers.setdefault("Content-Security-Policy", CONTENT_POLICY)
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        return response


class TrustedProxy:
    def __init__(self, respond):
        self.respond = respond

    def __call__(self, request):
        if settings.TRUST_PROXY:
            try:
                peer = ip_address(request.META.get("REMOTE_ADDR", ""))
                peer = getattr(peer, "ipv4_mapped", None) or peer
                trusted = any(peer in network for network in settings.TRUSTED_PROXY_NETWORKS)
            except ValueError:
                trusted = False
            if not trusted or request.META.get(settings.PROXY_SCHEME_HEADER) not in ("http", "https"):
                request.META.pop(settings.PROXY_SCHEME_HEADER, None)
            if trusted and settings.PROXY_IP_HEADER:
                try:
                    request.media_client_ip = str(ip_address(request.META.get(settings.PROXY_IP_HEADER, "")))
                except ValueError:
                    pass
        return self.respond(request)


class PrivateAPI:
    def __init__(self, respond):
        self.respond = respond

    def __call__(self, request):
        path = request.path_info
        api = path.startswith("/api/")
        if settings.PRODUCTION and api:
            peer = getattr(request, "media_client_ip", request.META.get("REMOTE_ADDR", ""))
            if not request_slot("api-ip", peer, settings.MAX_REQUESTS_PER_IP, 60):
                return self.reject("Trop de requêtes. Réessayez dans quelques instants.", 429)
        if settings.REQUIRE_LOGIN and api and not request.user.is_authenticated:
            return self.reject("Connectez-vous pour accéder à MediaSmith.", 401)
        if request.method == "POST" and is_media_upload(path):
            if not settings.ALLOW_UPLOADS:
                return self.reject("L’import de fichiers est désactivé sur ce serveur.", 403)
            if not runtime.media_ready():
                return self.reject(runtime.WORKER_MESSAGE, 503)
        if settings.PRODUCTION and api:
            if request.user.is_authenticated and not request_slot(
                "api-user", request.user.pk, settings.MAX_REQUESTS_PER_USER, 60,
            ):
                return self.reject("Trop de requêtes pour ce compte. Réessayez dans quelques instants.", 429)
        return self.respond(request)

    @staticmethod
    def reject(message, status):
        response = JsonResponse({"error": message}, status=status)
        if status == 429:
            response["Retry-After"] = "60"
        add_never_cache_headers(response)
        return response


def request_slot(scope, value, limit, window):
    now = int(clock.now().timestamp())
    end = now - now % window + window
    key = salted_hmac("mediasmith.login", f"{scope}:{end}:{value}", algorithm="sha256").hexdigest()
    LoginAttempt.objects.get_or_create(key=key, defaults={"expires": datetime.fromtimestamp(end, tz=timezone.utc)})
    return LoginAttempt.objects.filter(pk=key, attempts__lt=limit).update(attempts=F("attempts") + 1)


class StationAuthenticationForm(AuthenticationForm):
    remember_me = forms.BooleanField(label=_("Se souvenir de moi"), required=False)
    error_messages = {
        "invalid_login": _("Identifiant ou mot de passe incorrect"),
        "inactive": _("Identifiant ou mot de passe incorrect"),
    }

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Identifiant")
        self.fields["password"].label = _("Mot de passe")
        self.fields["username"].widget.attrs.update(autofocus=False, autocapitalize="none", spellcheck="false")


class SignIn(LoginView):
    template_name = "login.html"
    authentication_form = StationAuthenticationForm
    redirect_authenticated_user = True

    def get_redirect_url(self):
        target = super().get_redirect_url()
        path = normpath(unquote(urlsplit(target).path)).rstrip("/")
        if path in {reverse("login").rstrip("/"), reverse("logout").rstrip("/"),
                    reverse("admin:login").rstrip("/")}:
            return ""
        return target

    def form_valid(self, form):
        response = super().form_valid(form)
        self.request.session.set_expiry(clock.now() + timedelta(days=30) if form.cleaned_data["remember_me"] else 0)
        return response

    def post(self, request, *args, **kwargs):
        peer = getattr(request, "media_client_ip", request.META.get("REMOTE_ADDR", ""))
        limit = settings.MAX_LOGIN_ATTEMPTS
        username = normalize("NFKC", request.POST.get("username", "").strip()).casefold()[:150]
        window = settings.LOGIN_WINDOW_SECONDS
        if request_slot("login-ip", peer, 5 * limit, window) and request_slot("login-user", f"{peer}:{username}", limit, window):
            return super().post(request, *args, **kwargs)
        form = self.get_form_class()(initial={"username": request.POST.get("username", "")[:150]})
        response = self.render_to_response(self.get_context_data(form=form, throttled=True), status=429)
        response.headers["Retry-After"] = str(settings.LOGIN_WINDOW_SECONDS)
        return response


@never_cache
@require_safe
def administration_login(request):
    # Route the native admin login through the station's throttled entry point.
    if not request.user.is_authenticated:
        target = request.GET.get("next") or reverse("admin:index")
        return redirect_to_login(target)
    if admin.site.has_permission(request):
        return redirect("admin:index")
    return HttpResponseForbidden(_("L’administration est réservée aux comptes autorisés."))


@never_cache
@login_required
@require_safe
def account(request):
    return render(request, "account.html")


@method_decorator(never_cache, name="dispatch")
class ChangePassword(PasswordChangeView):
    template_name = "account.html"
    success_url = reverse_lazy("account")

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, _("Mot de passe modifié."))
        return response
