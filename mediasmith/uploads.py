import re
from pathlib import Path

from django.conf import settings
from django.core.files.uploadhandler import StopUpload, TemporaryFileUploadHandler
from django.utils import timezone

from . import quota
from .errors import MediaError


def is_media_upload(path):
    return path in {"/api/source/upload/", "/api/batch/upload/"} or bool(
        re.fullmatch(r"/api/jobs/[a-f0-9-]{36}/cover/", path)
    )


class UploadCleanup:
    def __init__(self, respond):
        self.respond = respond

    def __call__(self, request):
        try:
            return self.respond(request)
        finally:
            lease = getattr(request, "upload_lease", None)
            if lease is not None:
                try:
                    if hasattr(request, "upload_temp_file"):
                        request.upload_temp_file.close()
                finally:
                    lease.delete()


class CappedUploadHandler(TemporaryFileUploadHandler):
    def new_file(self, *args, **kwargs):
        from .views import owner as request_owner

        if not is_media_upload(self.request.path_info) or (
            settings.REQUIRE_LOGIN and not self.request.user.is_authenticated
        ):
            raise StopUpload(connection_reset=True)
        maximum = settings.MAX_INPUT_BYTES
        if self.request.path_info.endswith("/cover/"):
            maximum = min(maximum, 5 * 1024**2)
        length = self.request.META.get("CONTENT_LENGTH", "")
        size = min(maximum, int(length)) if isinstance(length, str) and re.fullmatch(r"[0-9]{1,18}", length) else maximum
        page = None
        if self.request.path_info == "/api/batch/upload/":
            page = self.request.GET.get("page", "")
            if page and not re.fullmatch(r"[a-f0-9]{32}", page):
                self.request.upload_storage_error = "Identifiant de lot invalide."
                raise StopUpload(connection_reset=True)
        try:
            lease = quota.reserve_upload(size, request_owner(self.request), page)
        except MediaError as error:
            self.request.upload_storage_error = str(error)
            raise StopUpload(connection_reset=True) from None
        self.request.upload_lease = lease
        super().new_file(*args, **kwargs)
        self.request.upload_temp_file = self.file
        lease.filename = Path(self.file.temporary_file_path()).name
        lease.save(update_fields=["filename"])

    def receive_data_chunk(self, raw_data, start):
        lease = self.request.upload_lease
        if start + len(raw_data) > lease.size:
            self.request.upload_limit_exceeded = True
            raise StopUpload(connection_reset=True)
        if timezone.now() >= lease.expires:
            self.request.upload_storage_error = "Le délai d’envoi du fichier est dépassé."
            raise StopUpload(connection_reset=True)
        try:
            quota.free_space(Path(settings.FILE_UPLOAD_TEMP_DIR), len(raw_data))
        except MediaError as error:
            self.request.upload_storage_error = str(error)
            raise StopUpload(connection_reset=True) from None
        super().receive_data_chunk(raw_data, start)
