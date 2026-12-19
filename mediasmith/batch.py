import json
import re
from pathlib import PurePosixPath
from urllib.parse import urlunsplit
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile

from django.conf import settings
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.urls import path
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from filelock import FileLock, Timeout

from . import audio_tracks, exporting, jobs, media, metadata, private_files, quota, remote, views, youtube
from .errors import MediaError
from .models import BatchItem, Job

def batch_page(request):
    page = request.GET.get("page", "")
    if page and not re.fullmatch(r"[a-f0-9]{32}", page):
        raise MediaError("Identifiant de lot invalide.")
    return page


def items(request):
    return BatchItem.objects.filter(owner=views.owner(request), page=batch_page(request)).select_related(
        "source_job", "export_job"
    ).order_by("created", "id")


def selected_items(request, raw):
    entries = items(request)
    if "items" not in raw:
        return entries
    ids = raw["items"]
    if not isinstance(ids, list) or not ids or len(ids) > settings.MAX_BATCH_FILES:
        raise MediaError("Sélectionnez des éléments de ce lot.")
    try:
        ids = {UUID(str(value)) for value in ids}
    except ValueError:
        raise Http404 from None
    subset = entries.filter(pk__in=ids)
    if subset.count() != len(ids):
        raise Http404
    return subset


def normal_path(raw, *, archive=False):
    if not raw:
        return ""
    if not isinstance(raw, str) or len(raw) > (1200 if archive else 1024):
        raise MediaError("Le chemin relatif de ce fichier est trop long.")
    components = raw.replace("\\", "/").split("/")
    if re.match(r"^[A-Za-z]:", raw) or len(components) > 24 or any(part in {"", ".", ".."} for part in components):
        raise MediaError("Le chemin relatif de ce fichier est invalide.")
    return "/".join(media.clean_name(part) for part in components)


def canonical_link(value):
    parsed, host, _ = remote.parse_url(value)
    if host in youtube.YOUTUBE_HOSTS:
        remote.require_source("youtube")
        return "youtube", youtube.canonical_url(value)
    remote.require_source("url")
    if ":" in host:
        host = f"[{host}]"
    return "url", urlunsplit((parsed.scheme, host.lower(), parsed.path or "/", parsed.query, ""))


def require_room(request, page_count, count=1):
    pending = quota.transfers(views.owner(request)).filter(payload__batch=True)
    if page_count + count + pending.filter(payload__batch_page=batch_page(request)).count() > settings.MAX_BATCH_FILES:
        raise MediaError(f"Un lot accepte au maximum {settings.MAX_BATCH_FILES} éléments.")
    if BatchItem.objects.filter(owner=views.owner(request)).count() + count + pending.count() > settings.MAX_BATCH_ITEMS_PER_USER:
        raise MediaError("Ce compte a atteint sa limite d’éléments en lot. Retirez des lignes ou attendez leur expiration.")


def link_label(kind, value):
    return youtube.canonical_url(value) if kind == "youtube" else remote.parse_url(value)[1]


def create_source(owner, kind, value="", upload=None, previous=None, *, page="", replacing=()):
    remote.require_source("upload" if kind == "file" else kind)
    if kind == "file":
        name = media.clean_name(upload.name) if upload else previous.payload["name"]
        payload = {"name": name, "batch": True}
    else:
        payload = {"url": value, "name": link_label(kind, value), "batch": True}
    payload["batch_page"] = page
    job = Job(owner=owner, kind="youtube" if kind == "youtube" else "inspect", payload=payload)
    source = previous.folder / "source.bin" if previous and kind == "file" else None
    views.store_job(job, upload=upload, source=source, replacing=replacing)
    return job


def add_file(request, upload):
    if getattr(request, "upload_storage_error", None):
        return JsonResponse({"error": request.upload_storage_error}, status=507)
    if getattr(request, "upload_limit_exceeded", False) or (upload and upload.size > settings.MAX_INPUT_BYTES):
        return JsonResponse({"error": "Le fichier dépasse la limite de taille autorisée."}, status=413)
    if not upload or upload.size == 0:
        raise MediaError("Choisissez un fichier non vide.")
    require_room(request, items(request).count())
    relative = normal_path(request.POST.get("relative_path", ""))
    identity = views.owner(request)
    page = batch_page(request)
    source = create_source(identity, "file", upload=upload, page=page)
    BatchItem.objects.create(owner=identity, page=page, name=source.payload["name"], relative_path=relative,
                             source_kind="file", source_job=source)


def add_urls(request, raw):
    if not (settings.ALLOW_DIRECT_URLS or settings.ALLOW_YOUTUBE):
        raise MediaError("Les imports par lien sont désactivés sur ce serveur.")
    values = raw.get("urls")
    if not isinstance(values, str) or not values.strip():
        raise MediaError("Collez une adresse HTTP ou HTTPS par ligne.")
    lines = [line.strip() for line in values.splitlines() if line.strip()]
    current = list(items(request))
    require_room(request, len(current), len(lines))
    seen = {item.source_job.payload["url"] for item in current if item.source_job and item.source_kind in {"youtube", "url"}}
    identity = views.owner(request)
    page = batch_page(request)
    for number, line in enumerate(lines, start=1):
        try:
            kind, value = canonical_link(line)
            if value in seen:
                raise MediaError("Lien en double. Retirez cette ligne ou conservez le premier élément.")
            source = create_source(identity, kind, value, page=page)
        except quota.Busy:
            return len(lines) - number + 1
        except MediaError as exc:
            BatchItem.objects.create(owner=identity, page=page, source_kind="url", name=f"Lien {number}", validation_error=str(exc))
        else:
            BatchItem.objects.create(owner=identity, page=page, source_kind=kind, source_job=source, name=link_label(kind, value))
            seen.add(value)
    return 0


def choices(item):
    source = item.source_job
    if not source or source.state != Job.READY:
        return []
    info = source.info
    if source.kind != "youtube":
        options = info.get("outputs", [])
        preferred = {"image": "webp", "audio": "mp3", "video": "mp4"}.get(info.get("type"))
        return [{**option, "tag_fields": metadata.capabilities(option["id"])["fields"]}
                for option in sorted(options, key=lambda option: option["id"] != preferred)]
    options = [
        ("max", "Qualité maximale", info.get("video")),
        ("mp4", "MP4 compatible", info.get("video")),
        ("video", "Vidéo seule", info.get("video")),
        ("audio", "Audio d’origine", info.get("audio")),
        ("mp3", "MP3", info.get("audio") and info.get("mp3")),
    ]
    return [{"id": key, "label": title, "tag_fields": metadata.capabilities("mp4")["fields"]}
            for key, title, allowed in options if allowed]


def selection(item, options=None):
    options = (item.options if options is None else options).copy()
    options.pop("_summary", None)
    options.pop("pattern", None)
    available = choices(item)
    if not available:
        raise MediaError("Aucun format compatible avec ce média.")
    output = options.pop("format", available[0]["id"])
    options.pop("audio_notice", None)
    if output == "video":
        options.pop("audio_tracks", None)
        options.pop("audio_default", None)
    if not isinstance(output, str) or output not in {option["id"] for option in available}:
        raise MediaError("Choisissez un format disponible pour cet élément.")
    source = item.source_job
    if source.kind != "youtube":
        return {**options, "format": output}
    mode = "both" if source.info.get("audio") and source.info.get("video") else "video" if source.info.get("video") else "audio"
    if output == "video":
        mode = "video"
    if output in {"audio", "mp3"}:
        mode = "audio"
    return {**options, "mode": mode, "profile": "mp4" if output == "mp4" else "max",
            "audio_format": "mp3" if output == "mp3" else "original", "height": None}


def item_data(item):
    source = item.source_job
    job = item.export_job or source
    state = job.state if job else "error"
    error = item.validation_error or (job.error if job else "Source expirée. Ajoutez de nouveau cet élément.")
    available = choices(item)
    if state == Job.READY and not available:
        error = "Aucun format de sortie compatible avec ce média."
    type_name = {"video": "Vidéo", "audio": "Audio", "image": "Image", "youtube": "YouTube"}
    label = item.name
    if item.source_kind in {"youtube", "url"}:
        value = source.payload.get("url") if source else None
        if value:
            label = link_label(item.source_kind, value)
        elif not re.fullmatch(r"Lien [0-9]+", label):
            label = "Lien expiré" if not item.validation_error else "Lien invalide"
    return {
        "added": item.created.isoformat(), "id": str(item.pk), "name": source.info.get("title", label) if source else label,
        "jobs": [str(identity) for identity in (item.source_job_id, item.export_job_id) if identity],
        "relative_path": item.relative_path, "type": type_name.get(source.info.get("type") if source else None)
        or {"file": "Fichier", "url": "URL directe", "youtube": "YouTube"}[item.source_kind],
        "stage": job.stage if job else "error", "state": state, "error": error, "choices": available,
        "source": views.job_data(source) if available else None,
        "metrics": views.progress_metrics(job),
        "diagnostic": views.public_diagnostic(job),
        "result": views.job_data(job)["result"] if job else {},
        "options": item.options, "progress": job.progress if job else None, "launchable": bool(available and state == Job.READY),
        "retryable": bool(job and state in {Job.ERROR, Job.CANCELLED} and not item.validation_error),
        "editing": bool(available and state in {Job.READY, Job.ERROR, Job.CANCELLED}),
    }


TOKENS = re.compile(r"\{(nom|format|resolution|codec|date|numero|extension)\}")


def planned_names(entries, estimates=None):
    """Use one naming pass for previews and downloads. Never use these names as disk paths."""
    used, names = set(), {}
    for item in entries:
        if item.export_job and item.export_job.state in (*Job.ACTIVE, Job.DONE):
            assigned = item.export_job.result.get("name") or item.export_job.payload.get("output_name")
            if assigned:
                names[item.pk] = assigned
                used.add((str(PurePosixPath(item.relative_path).parent).casefold(), assigned.casefold()))
    for index, item in enumerate(entries, 1):
        if item.pk in names or not choices(item):
            continue
        plan = item.options.get("_summary", {})
        if not plan.get("format"):
            try:
                _, plan, _ = views.export_plan(item.source_job, selection(item))
            except MediaError:
                continue
        if estimates is not None:
            estimates[item.pk] = plan.get("estimated_size", plan.get("estimate"))
        extension = plan["format"]
        title = item.source_job.info.get("title") or item.name
        values = {
            "nom": PurePosixPath(media.clean_name(title)).stem, "format": extension.upper(),
            "resolution": f"{plan['height']}p" if plan.get("height") else "",
            "codec": (plan.get("video_codec") or plan.get("audio_codec") or extension).upper().replace(".", ""),
            "date": item.created.date().isoformat(), "numero": f"{index:02}", "extension": extension,
        }
        pattern = item.options.get("pattern") or "{nom}"
        raw = TOKENS.sub(lambda match: values[match.group(1)], pattern)
        stem = media.clean_name(raw.replace("/", "_").replace("\\", "_"))
        if stem.lower().endswith("." + extension):
            stem = stem[:-(len(extension) + 1)]
        parent = str(PurePosixPath(item.relative_path).parent).casefold()
        sequence = 1
        while True:
            suffix = (f" ({sequence})" if sequence > 1 else "") + "." + extension
            name = stem[:160 - len(suffix)].rstrip(" .") + suffix
            if (parent, name.casefold()) not in used:
                break
            sequence += 1
        names[item.pk] = name
        used.add((parent, name.casefold()))
    return names


def snapshot(request, **extra):
    entries = list(items(request))
    estimates = {}
    names = planned_names(entries, estimates)
    rows = []
    for item in entries:
        planned = item.export_job.payload.get("planned", {}) if item.export_job else {}
        rows.append({**item_data(item), "proposed_name": names.get(item.pk),
                     "estimated_size": estimates.get(item.pk) or planned.get("estimated_size")})
    return JsonResponse({"items": rows, **extra})


def owned_item(request, raw):
    try:
        return items(request).get(pk=UUID(raw.get("item")))
    except (BatchItem.DoesNotExist, TypeError, ValueError, AttributeError):
        raise Http404 from None


def save_option(item, requested):
    options = item.options.copy()
    if "pattern" in requested:
        pattern = requested["pattern"]
        if not isinstance(pattern, str) or len(pattern) > 120 or re.search("[{}]", TOKENS.sub("", pattern)):
            raise MediaError("Modèle de nom invalide. Utilisez les variables proposées.")
        options["pattern"] = pattern.strip()
    if "format" in requested:
        options["format"] = requested["format"]
    if "audio_tracks" in requested:
        options.pop("audio_notice", None)
        options.pop("audio_tracks", None)
        options.pop("audio_default", None)
        if requested["audio_tracks"] is not None:
            options["audio_tracks"] = requested["audio_tracks"]
            options["audio_default"] = requested.get("audio_default")
    elif "format" in requested and requested["format"] not in (audio_tracks.MULTIPLE | {"max"}):
        chosen = options.get("audio_tracks", [])
        if len(chosen) > 1:
            default = options.get("audio_default") or chosen[0]
            options.update(audio_tracks=[default], audio_default=default)
    if "audio_language" in requested:
        preference = requested["audio_language"]
        if not isinstance(preference, str) or not audio_tracks.language_key(preference):
            raise MediaError("Choisissez une langue audio proposée.")
        preference = audio_tracks.language(preference)
        tracks = item.source_job.info.get("audio_tracks", [])
        matches = [track for track in tracks if audio_tracks.language_key(track.get("language")) == audio_tracks.language_key(preference)]
        if "-" in preference:
            matches = [track for track in matches if audio_tracks.language(track.get("language")).partition("-")[2] == preference.partition("-")[2]]
        track = audio_tracks.default_track(matches or tracks)
        if track:
            options.update(audio_tracks=[track["id"]], audio_default=track["id"])
            options["audio_notice"] = None if matches else {"wanted": preference, "track": track}
    if "privacy" in requested:
        if requested["privacy"] not in ("keep", "location", "personal"):
            raise MediaError("Choisissez une option de confidentialité.")
        options["privacy"] = requested["privacy"]
    if "target_mb" in requested:
        value = requested["target_mb"]
        if value is None:
            options.pop("target_mb", None)
        elif type(value) not in (int, float) or not 0 < value <= settings.MAX_OUTPUT_BYTES / (1024 * 1024):
            raise MediaError("Saisissez une taille maximale positive dans la limite du serveur.")
        else:
            options["target_mb"] = value
    tags = options.get("tags", {}).copy()
    for key in ("artist", "album"):
        if key in requested:
            value = requested[key]
            if not isinstance(value, str) or len(value) > 500:
                raise MediaError("L’artiste et l’album sont limités à 500 caractères.")
            if value:
                tags[key] = {"action": "set", "value": value}
            else:
                tags.pop(key, None)
    if tags:
        options["tags"] = tags
    else:
        options.pop("tags", None)
    _, summary, _ = views.export_plan(item.source_job, selection(item, options))
    options["_summary"] = {
        **{key: summary.get(key) for key in ("format", "height", "video_codec", "audio_codec", "rates")},
        "operation": summary["operation"], "warning": summary["warning"],
        "estimate": summary["estimated_size"], "conflicts": summary["metadata"]["conflicts"],
        "audio_tracks": summary["audio_tracks"], "audio_default": summary["audio_default"],
    }
    item.options = options
    item.save(update_fields=["options", "updated"])


def apply_options(request, raw):
    changed = skipped = 0
    errors = []
    output = raw.get("format")
    if output is not None and not isinstance(output, str):
        raise MediaError("Choisissez un format de sortie.")
    for item in selected_items(request, raw):
        data = item_data(item)
        if not data["editing"]:
            continue
        available = {choice["id"] for choice in data["choices"]}
        requested = {key: raw[key] for key in ("target_mb", "artist", "album", "privacy", "audio_language", "pattern") if key in raw}
        if output in available:
            requested["format"] = output
        selected = requested.get("format", item.options.get("format"))
        choice = next((choice for choice in data["choices"] if choice["id"] == selected), data["choices"][0])
        for field in ("artist", "album"):
            if field not in choice["tag_fields"]:
                requested.pop(field, None)
        if not requested:
            skipped += 1
            continue
        try:
            save_option(item, requested)
            changed += 1
        except MediaError as exc:
            errors.append({"item": str(item.pk), "message": str(exc)})
            skipped += 1
    return changed, skipped, errors


def queue(request, item, names):
    response = views.queue_export(request, item.source_job, selection(item), batch_page=item.page,
                                  replacing=(item.export_job_id,), output_name=names.get(item.pk))
    if response.status_code != 202:
        raise MediaError("Impossible de lancer la conversion de cet élément.")
    item.export_job_id = json.loads(response.content)["id"]
    item.validation_error = ""
    item.save(update_fields=["export_job", "validation_error", "updated"])


def retry(request, item, names):
    if item.source_job and item.source_job.state == Job.READY:
        queue(request, item, names)
        return
    source = item.source_job
    if not source:
        raise MediaError("La source a expiré. Ajoutez de nouveau le fichier ou le lien.")
    item.source_job = create_source(item.owner, item.source_kind, source.payload.get("url", ""), previous=source, page=item.page,
                                    replacing=(item.source_job_id, item.export_job_id))
    item.export_job = None
    item.save(update_fields=["source_job", "export_job", "updated"])


@require_GET
@views.api
def listing(request):
    return snapshot(request)


@require_POST
@views.api
def upload(request):
    remote.require_source("upload")
    if request.content_type == "application/json":
        from .transfers import finish
        return finish(request, grouped=True)
    # Django analyse le formulaire et le fichier avant de verrouiller la modification du lot.
    upload_file = request.FILES.get("file")
    try:
        with FileLock(str(settings.JOBS / ".batch.lock"), timeout=30):
            failure = add_file(request, upload_file)
    except Timeout:
        raise MediaError("Une autre opération modifie le lot. Réessayez dans quelques instants.") from None
    return failure if failure is not None else snapshot(request)


@require_POST
@views.api
def change(request):
    raw = views.read_json(request)
    operation = raw.get("action")
    try:
        with FileLock(str(settings.JOBS / ".batch.lock"), timeout=30):
            return perform(request, raw, operation)
    except Timeout:
        raise MediaError("Une autre opération modifie le lot. Réessayez dans quelques instants.") from None


def perform(request, raw, operation):
    if operation == "urls":
        return snapshot(request, remaining=add_urls(request, raw))
    if operation == "apply":
        changed, skipped, errors = apply_options(request, raw)
        return snapshot(request, changed=changed, skipped=skipped, errors=errors)
    if operation in {"remove-selected", "cancel-selected"}:
        if "items" not in raw:
            raise MediaError("Sélectionnez des éléments de ce lot.")
        for item in selected_items(request, raw):
            job = item.export_job or item.source_job
            if operation == "cancel-selected" and job and job.state in Job.ACTIVE:
                jobs.request_cancellation(job)
            elif operation == "remove-selected" and (not job or job.state not in Job.ACTIVE):
                item.delete()
        return snapshot(request)
    if operation in {"launch", "retry-all"}:
        changed = 0
        errors = []
        waiting = []
        names = planned_names(list(items(request)))
        for item in selected_items(request, raw):
            data = item_data(item)
            eligible = data["launchable"] if operation == "launch" else data["retryable"] and data["state"] == Job.ERROR
            if not eligible:
                continue
            if waiting:
                waiting.append(str(item.pk))
                continue
            try:
                if operation == "launch":
                    queue(request, item, names)
                else:
                    retry(request, item, names)
                changed += 1
            except quota.Busy:
                waiting.append(str(item.pk))
            except MediaError as exc:
                errors.append({"item": str(item.pk), "message": str(exc)})
        return snapshot(request, changed=changed, errors=errors, waiting=waiting)
    item = owned_item(request, raw)
    data = item_data(item)
    if operation == "update" and data["editing"]:
        save_option(item, raw)
    elif operation == "preview" and data["editing"]:
        start = exporting.timestamp(raw.get("start", "0"))
        changes = raw.get("settings", {})
        if not isinstance(changes, dict):
            raise MediaError("Vérifiez les réglages de l’aperçu.")
        opts = {**item.options, **{key: changes[key] for key in ("format", "target_mb", "audio_tracks", "audio_default") if key in changes}}
        return views.queue_sample(request, item.source_job, selection(item, opts), start, raw.get("listen"), batch_page=item.page)
    elif operation == "retry" and data["retryable"]:
        retry(request, item, planned_names(list(items(request))))
    elif operation == "cancel":
        jobs.request_cancellation(item.export_job or item.source_job)
    elif operation == "replace":
        # The old row may have started exporting while the second file was
        # uploading. An active job or a completed result must not disappear.
        replacement = owned_item(request, {"item": raw.get("replacement")})
        if (replacement.pk == item.pk or replacement.source_kind != "file" or item.source_kind != "file"
                or data["state"] not in (Job.READY, Job.ERROR, Job.CANCELLED) or data["result"]):
            raise MediaError("Cette action est indisponible pour cet élément.")
        item.delete()
    elif operation == "remove" and data["state"] not in (Job.RUNNING, Job.CANCELLING):
        job = item.export_job or item.source_job
        if job and job.state == Job.QUEUED:
            if jobs.request_cancellation(job).state == Job.CANCELLING:
                return snapshot(request)
        item.delete()
    else:
        raise MediaError("Cette action est indisponible pour cet élément.")
    return snapshot(request)


def archive_members(entries):
    names = set()
    directories = set()
    for item in entries:
        parent = PurePosixPath(normal_path(item.relative_path)).parent
        directories.update(str(directory).casefold() for directory in (parent, *parent.parents))
    for item in entries:
        parent = PurePosixPath(normal_path(item.relative_path)).parent
        job = item.export_job
        if job.owner != item.owner:
            continue
        for result in [job.result, *job.result.get("attachments", [])]:
            if not result.get("file"):
                continue
            display = PurePosixPath(media.clean_name(result["name"]))
            name = parent / display
            index = 2
            while str(name).casefold() in names or str(name).casefold() in directories:
                ending = f" ({index}){display.suffix}"
                name = parent / (display.stem[:160 - len(ending)].rstrip(" .") + ending)
                index += 1
            names.add(str(name).casefold())
            yield job.folder / result["file"], str(name)


class ZipSink:
    def __init__(self):
        self.chunks = []

    def write(self, data):
        self.chunks.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def drain(self):
        chunks, self.chunks = self.chunks, []
        yield from chunks


def stream_zip(members, progress=None):
    sink = ZipSink()
    with ZipFile(sink, mode="w", compression=ZIP_STORED, allowZip64=True) as archive:
        for source, name in members:
            try:
                reader = private_files.open_file(source)
            except FileNotFoundError:
                if progress:
                    raise MediaError("Un résultat a expiré pendant la création du ZIP.") from None
                continue
            with reader, archive.open(name, mode="w", force_zip64=True) as writer:
                while chunk := reader.read(262144):
                    writer.write(chunk)
                    if progress:
                        progress(len(chunk))
                    yield from sink.drain()
            yield from sink.drain()
    yield from sink.drain()


def write_archive(job, report):
    saved = job.payload["members"]
    folders = {folder for folder, _, _ in saved}
    if any(not re.fullmatch(r"[a-f0-9]{32}", folder) for folder in folders):
        raise MediaError("L’archive contient un résultat indisponible.")
    owned_folders = {identity.hex for identity in Job.objects.filter(pk__in=folders, owner=job.owner, state=Job.DONE)
                     .values_list("pk", flat=True)}
    if owned_folders != folders:
        raise MediaError("Un résultat a expiré avant la création du ZIP.")
    members = [(settings.JOBS / folder / filename, normal_path(alias, archive=True)) for folder, filename, alias in saved]
    total = job.payload["total_bytes"]
    processed = 0

    def update(size):
        nonlocal processed
        processed += size
        report("archiving", {"percent": min(99, processed * 100 // total) if total else None,
                             "bytes": processed, "total_bytes": total})

    report("archiving")
    destination = job.folder / "result.zip"
    with destination.open("wb") as stream:
        for chunk in stream_zip(members, update):
            stream.write(chunk)
    return media.result_info(destination, "mediasmith-lot")


@require_http_methods(["GET", "POST"])
@views.api
def download_archive(request):
    page = batch_page(request)
    if request.method == "GET" and settings.PRODUCTION:
        ready = Job.objects.filter(owner=views.owner(request), kind="archive", state=Job.DONE,
                                   payload__archive_page=page).order_by("-created").first()
        if not ready:
            raise MediaError("Préparez l’archive depuis le panneau du lot.")
        return views.serve(ready.folder / "result.zip", ready.result["name"], attachment=True)
    raw = views.read_json(request) if request.method == "POST" and request.content_type == "application/json" else {}
    entries = list(selected_items(request, raw).filter(export_job__state=Job.DONE))
    members = []
    total = 0
    for source, name in archive_members(entries):
        try:
            total += private_files.size(source)
        except FileNotFoundError:
            continue
        members.append((source, name))
    if total > settings.MAX_BATCH_BYTES:
        raise MediaError("Les résultats du lot dépassent la limite de taille pour l’archive.")
    if not members:
        raise MediaError("Convertissez au moins un élément avant de télécharger l’archive.")
    if request.method == "POST":
        payload = {"name": "Archive du lot", "total_bytes": total, "archive_page": page,
                   "members": [(source.parent.name, source.name, name) for source, name in members]}
        return views.store_job(views.create_job(request, "archive", payload))
    response = StreamingHttpResponse(stream_zip(members), content_type="application/zip")
    response.headers["Content-Disposition"] = 'attachment; filename="mediasmith-lot.zip"'
    response.headers["X-Accel-Buffering"] = "no"
    return response


urlpatterns = [
    path("api/batch/", listing),
    path("api/batch/upload/", upload),
    path("api/batch/change/", change),
    path("api/batch/archive/", download_archive),
]
