import signal

from django.core.management.base import BaseCommand

from bim import worker


class Command(BaseCommand):
    help = "Process queued IFC model versions (IfcOpenShell extraction into PostgreSQL)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Exit when the queue is empty.")
        parser.add_argument("--poll", type=float, default=2.0, help="Seconds between queue checks.")
        parser.add_argument(
            "--timeout", type=float, default=worker.DEFAULT_TIMEOUT_SECONDS, help="Seconds allowed per file."
        )

    def handle(self, *args, once, poll, timeout, **options):
        stopping = []

        def request_stop(signum, frame):
            self.stdout.write("stopping after the current job…")
            stopping.append(signum)

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        self.stdout.write(f"ingest worker started (once={once}, poll={poll}s, timeout={timeout}s)")
        n = worker.work(once=once, poll_seconds=poll, timeout=timeout, stop=lambda: bool(stopping))
        self.stdout.write(f"ingest worker stopped after {n} job(s)")
