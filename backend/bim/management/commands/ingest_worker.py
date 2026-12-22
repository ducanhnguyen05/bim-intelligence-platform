import signal
from pathlib import Path

from django.core.management.base import BaseCommand

from bim import worker
from documents import extraction
from service import scheduler


class Command(BaseCommand):
    help = (
        "Process queued IFC model versions (IfcOpenShell extraction into PostgreSQL), then queued PDF text "
        "extraction, and run the service scheduler between jobs."
    )

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Exit when the queue is empty.")
        parser.add_argument("--poll", type=float, default=2.0, help="Seconds between queue checks.")
        parser.add_argument(
            "--timeout", type=float, default=worker.DEFAULT_TIMEOUT_SECONDS, help="Seconds allowed per file."
        )
        parser.add_argument(
            "--heartbeat-file",
            type=Path,
            help="Touched every time the worker checks the queue (between jobs), for container health checks.",
        )

    def handle(self, *args, once, poll, timeout, heartbeat_file, **options):
        stopping = []

        def should_stop() -> bool:
            if heartbeat_file is not None:
                heartbeat_file.touch()
            return bool(stopping)

        def request_stop(signum, frame):
            self.stdout.write("stopping after the current job…")
            stopping.append(signum)

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        self.stdout.write(f"ingest worker started (once={once}, poll={poll}s, timeout={timeout}s)")
        n = worker.work(
            once=once,
            poll_seconds=poll,
            timeout=timeout,
            stop=should_stop,
            periodic=scheduler.Periodic(),
            side=extraction.run_next,
        )
        self.stdout.write(f"ingest worker stopped after {n} job(s)")
