import os

from django.conf import settings
from django.core.management.base import BaseCommand

from mediasmith.engine_guard import bind_parent
from mediasmith.jobs import process_job
from mediasmith.models import Job


class Command(BaseCommand):
    help = "Exécute une tâche sélectionnée par le worker."

    def add_arguments(self, parser):
        parser.add_argument("id")
        parser.add_argument("--parent", type=int)

    def handle(self, *args, **options):
        if options["parent"]:
            bind_parent(options["parent"])
        job = Job.objects.filter(pk=options["id"], state=Job.RUNNING).first()
        if job:
            if settings.PRODUCTION and job.folder.is_dir() and not job.folder.is_symlink():
                os.chdir(job.folder)
            process_job(job)
