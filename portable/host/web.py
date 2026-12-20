"""Capability handoff and a narrow bridge to native UI actions."""
import os
import shutil
import queue
import secrets
import time

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_GET

from mediasmith import private_files, views, quota
from mediasmith.models import Job
from mediasmith.urls import urlpatterns as station
from . import storage

state = None


class LocalOnly:
    def __init__(self, respond):
        self.respond = respond

    def __call__(self, request):
        if not state or request.META.get("REMOTE_ADDR") != "127.0.0.1" or request.get_host() != state.host:
            return HttpResponse(status=403)
        if request.headers.get("Origin", state.origin) != state.origin:
            return HttpResponse(status=403)
        if request.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
            return HttpResponse(status=403)
        if request.method not in ("GET", "HEAD") and request.headers.get("Origin") != state.origin:
            return HttpResponse(status=403)
        if request.path != "/" and not request.path.startswith(("/api/", "/static/", "/portable/")):
            return HttpResponse(status=404)
        request.COOKIES.setdefault(settings.LANGUAGE_COOKIE_NAME, state.values["language"])
        # Close admission before draining work, including long native copies.
        with state.lock:
            if state.stopping and not request.path.endswith("/cancel/"):
                return HttpResponse(status=503)
            state.requests += 1
        try:
            return self.respond(request)
        finally:
            with state.lock:
                state.requests -= 1


@never_cache
@require_GET
def landing(request):
    response = HttpResponse(
        '<!doctype html><meta charset="utf-8"><meta name="color-scheme" content="dark">'
        '<meta name="referrer" content="no-referrer"><title>MediaSmith Portable</title>'
        '<meta name="csrf-token" content="' + get_token(request) + '">'
        '<p>MediaSmith Portable · Ouvrez la station depuis MediaSmith.exe. / Open the station from MediaSmith.exe.</p>'
        '<script src="/static/mediasmith/portable-entry.js"></script>')
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@never_cache
@require_POST
def exchange(request):
    token = request.headers.get("X-Station-Ticket", "")
    with state.lock:
        if not token.isascii() or not secrets.compare_digest(state.ticket, token) or not token or time.monotonic() > state.until:
            return HttpResponse(status=403)
        state.ticket = ""
    if not request.user.is_authenticated:
        request.session.flush()
        login(request, get_user_model().objects.get(username="portable", is_active=True, is_staff=False))
    return HttpResponse(status=204)


@never_cache
@require_GET
def home(request):
    if not request.user.is_authenticated:
        return landing(request)
    return views.index(request)


class Selection:
    """One bounded private snapshot, with no browser upload or persistent path."""
    def __init__(self, stream):
        self.stream = stream
        self.size = os.fstat(stream.fileno()).st_size

    def chunks(self, chunk_size):
        remaining = self.size
        while remaining:
            block = self.stream.read(min(chunk_size, remaining))
            if not block:
                raise OSError("source changed")
            remaining -= len(block)
            yield block
        if self.stream.read(1):
            raise OSError("source changed")


def import_file(request, selected):
    source = storage.local(selected)
    if (not source.is_file() or source.is_relative_to(settings.JOBS.parent) or
            source.is_relative_to(storage.ROOT) and not source.is_relative_to(storage.ROOT / "Downloads")):
        raise ValueError("private")
    from mediasmith import media, remote
    remote.require_source("upload")
    with source.open("rb") as stream:
        upload = Selection(stream)
        if not 0 < upload.size <= settings.MAX_INPUT_BYTES:
            return JsonResponse({"error": "Le fichier dépasse la limite de taille autorisée."}, status=413)
        job = views.create_job(request, "inspect", {"name": media.clean_name(source.name)})
        return views.store_job(job, upload=upload)


def save(request, body):
    from uuid import UUID
    try:
        job = views.owned(request, UUID(str(body.get("id"))))
        if job.state != Job.DONE:
            raise Http404
        result = job.result
        index = body.get("index")
        if index is not None:
            if type(index) != int or index < 0:
                raise Http404
            result = result["attachments"][index]
    except (ValueError, KeyError, IndexError):
        raise Http404 from None
    directory = state.output
    with private_files.open_file(job.folder / result["file"]) as source:
        size = os.fstat(source.fileno()).st_size
        if size > storage.bound(size, storage.filesystem(directory)):
            return JsonResponse({"error": "FAT32 · Maximum 4 Gio moins un octet. Préférez exFAT ou NTFS."}, status=413)
        if shutil.disk_usage(directory).free < size + settings.MIN_FREE_BYTES:
            return JsonResponse({"error": quota.SPACE_ERROR}, status=507)
        with state.lock:
            if job.pk in state.writes:
                return JsonResponse({"busy": True}, status=409)
            state.writes[job.pk] = (0, size)
        try:
            def progress(amount):
                state.writes[job.pk] = (amount, size)
            saved = storage.save_result(source, size, result["name"], directory, settings.MIN_FREE_BYTES, progress)
        finally:
            state.writes.pop(job.pk, None)
    return JsonResponse({"name": saved, "folder": directory.name})


@require_POST
@views.api
def action(request, command):
    if not request.user.is_authenticated:
        raise Http404
    body = views.read_json(request)
    try:
        if command == "save":
            return save(request, body)
        if command == "language" and body.get("language") in {"fr", "en"}:
            state.update({"language": body["language"]})
        elif command == "settings":
            state.emit("settings", values=state.values, defaults=storage.defaults())
        elif command == "reset":
            state.update({"output": "Downloads"})
        elif command in {"folder", "select"}:
            selected = state.dialog(command)
            if command == "select":
                return import_file(request, selected) if selected else JsonResponse(None, safe=False)
            if selected:
                state.update({"output": selected})
        elif command != "info":
            raise Http404
        return JsonResponse({"folder": state.output.name, "default": state.values["output"] == "Downloads",
                             "writes": {str(k): v for k, v in state.writes.copy().items()},
                             "fat": storage.filesystem(state.output) in {"FAT", "FAT32"},
                             "online": state.values["youtube"] or state.values["direct"]})
    except (OSError, ValueError, queue.Empty):
        return JsonResponse({"error": "L’espace de stockage disponible est insuffisant. Réessayez après le nettoyage des fichiers."},
                            status=400)


urlpatterns = [
    path("", home),
    path("portable/start/", landing),
    path("portable/exchange/", exchange),
    path("portable/<str:command>/", action),
    *station,
]
