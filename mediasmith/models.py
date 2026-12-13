import uuid

from django.conf import settings
from django.db import models


class Job(models.Model):
    STAGING = "staging"
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    DONE = "done"
    ERROR = "error"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    ACTIVE = (STAGING, QUEUED, RUNNING, CANCELLING)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.CharField(max_length=48, db_index=True)
    kind = models.CharField(max_length=16)
    state = models.CharField(max_length=10, default=QUEUED)
    stage = models.CharField(max_length=24, default=QUEUED)
    progress = models.PositiveSmallIntegerField(null=True)
    metrics = models.JSONField(default=dict, blank=True)
    payload = models.JSONField(default=dict)
    info = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    reserved_bytes = models.BigIntegerField(default=0)
    input_bytes = models.BigIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["state", "created"], name="job_state_created")]

    @property
    def folder(self):
        return settings.JOBS / self.id.hex


class BatchItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.CharField(max_length=48, db_index=True)
    page = models.CharField(max_length=32, blank=True, default="")
    name = models.CharField(max_length=2048)
    relative_path = models.CharField(max_length=1024, blank=True)
    source_kind = models.CharField(max_length=16)
    source_job = models.ForeignKey(Job, null=True, on_delete=models.SET_NULL, related_name="+")
    export_job = models.ForeignKey(Job, null=True, on_delete=models.SET_NULL, related_name="+")
    options = models.JSONField(default=dict)
    validation_error = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "page"], name="batch_owner_page")]


class UploadLease(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    size = models.BigIntegerField()
    expires = models.DateTimeField(db_index=True)
    filename = models.CharField(max_length=128, blank=True)
    owner = models.CharField(max_length=48, blank=True)
    page = models.CharField(max_length=32, blank=True)


class LoginAttempt(models.Model):
    key = models.CharField(max_length=65, primary_key=True)
    attempts = models.PositiveIntegerField(default=0)
    expires = models.DateTimeField(db_index=True)
