from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.notifications.apns import Client, NotConfigured
from apps.notifications.featured import build_payload, notify_week, readers_to_notify
from engine.featured import week_start_for


class Command(BaseCommand):
    help = "Notify iPhones about this week's featured papers, once per reader per week."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Show what would be sent, and send nothing."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        week_start = week_start_for(timezone.localdate())
        if options["dry_run"]:
            for user in readers_to_notify(week_start):
                payload = build_payload(user, week_start)
                alert = payload["aps"]["alert"] if payload else "nothing to send"
                self.stdout.write(f"user {user.pk}, {len(user.devices.all())} device(s): {alert}")
            return
        try:
            with Client() as client:
                tally = notify_week(client, week_start)
        except NotConfigured as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"{week_start}: {tally.notified} notified, "
            f"{tally.nothing_new} with nothing new, {tally.failed} failed"
        )
        if tally.failed:
            raise CommandError("Some notifications could not be sent; run this again to retry.")
