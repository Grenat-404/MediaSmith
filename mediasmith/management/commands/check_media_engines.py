import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mediasmith.media import engine, image_operation, probe


class Command(BaseCommand):
    help = "Vérifie les moteurs isolés, le refus des sockets et l’inaccessibilité des fichiers hors tâche."

    def add_arguments(self, parser):
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument("--media-only", action="store_true")
        scope.add_argument("--deno-only", action="store_true")

    def handle(self, *args, **options):
        if not settings.PRODUCTION or sys.platform != "linux":
            raise CommandError("Lancez ce contrôle dans le worker Linux avec le profil de production.")
        if not options["deno_only"]:
            self.check_local_media()
        if options["deno_only"] or settings.ALLOW_YOUTUBE and not options["media_only"]:
            with TemporaryDirectory(dir=settings.JOBS, prefix="verification-deno-") as work:
                deno = str(settings.BASE / "mediasmith" / "production-deno")
                self.check_command([deno, "run", "--cached-only", "--no-prompt", "-"], Path(work),
                                   b"console.log('MediaSmith')\n")
            self.stdout.write(self.style.SUCCESS("Runtime Deno vérifié dans son espace isolé."))

    def check_local_media(self):
        access_check = """
import errno, os, socket, sys
assert 'SECRET_KEY' not in os.environ and 'DATABASE_URL' not in os.environ
assert open('allowed.txt', encoding='utf-8').read() == 'autorisé'
open('writable.txt', 'x').close()
for name in sys.argv[1:]:
    for mode in ('r', 'w'):
        try:
            open(name, mode).close()
        except PermissionError:
            pass
        else:
            raise RuntimeError('Le moteur peut accéder à un fichier hors de sa tâche.')
for change in (lambda: os.chmod(sys.argv[1], 0o666), lambda: os.kill(os.getppid(), 0)):
    try:
        change()
    except PermissionError:
        pass
    else:
        raise RuntimeError('Le moteur peut agir hors de sa tâche.')
for family in (socket.AF_INET, socket.AF_INET6):
    try:
        socket.socket(family).close()
    except OSError as error:
        assert error.errno == errno.EPERM, error
    else:
        raise RuntimeError('Le moteur peut créer une socket réseau.')
"""
        with (
            TemporaryDirectory(dir=settings.JOBS, prefix="verification-") as work,
            TemporaryDirectory(dir=settings.JOBS, prefix="verification-voisine-") as neighbour,
            TemporaryDirectory(dir=settings.DATA) as outside,
        ):
            folder = Path(work)
            sentinel = Path(outside) / "prive.txt"
            other_job = Path(neighbour) / "prive.txt"
            sentinel.write_text("privé", encoding="utf-8")
            other_job.write_text("privé", encoding="utf-8")
            (folder / "allowed.txt").write_text("autorisé", encoding="utf-8")
            picture = folder / "mire.png"
            Image.new("RGB", (16, 16), "purple").save(picture)
            sample = folder / "mire.mkv"
            commands = [
                ([*engine(sys.executable, work=folder), "-c", access_check, str(sentinel), str(other_job)], None),
                ([*engine(settings.FFMPEG, work=folder), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64",
                  "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-threads", "1", "-c:v", "libx264",
                  "-c:a", "aac", str(sample)], None),
            ]
            for command, stdin in commands:
                self.check_command(command, folder, stdin)
            try:
                streams = {stream["codec_type"]: stream["codec_name"] for stream in probe(sample)["streams"]}
                image_operation("cover", folder, (picture, folder / "mire.jpg"))
            except Exception as error:
                raise CommandError(str(error)) from None
            if streams != {"video": "h264", "audio": "aac"} or not (folder / "mire.jpg").is_file():
                raise CommandError("Les sorties de contrôle sont incomplètes.")
            if any(path.read_text(encoding="utf-8") != "privé" for path in (sentinel, other_job)):
                raise CommandError("Le fichier de contrôle hors tâche a été modifié.")
        self.stdout.write(self.style.SUCCESS(
            "FFmpeg, ffprobe et Pillow testés. Sockets IPv4/IPv6 et accès hors tâche refusés."
        ))

    @staticmethod
    def check_command(command, folder, stdin):
        try:
            result = subprocess.run(command, input=stdin, cwd=folder, capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CommandError(f"Impossible de vérifier le moteur : {error}") from None
        if result.returncode:
            raise CommandError(result.stderr.decode(errors="replace").strip() or f"Le moteur a renvoyé {result.returncode}.")
