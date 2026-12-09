from django.core.management.base import BaseCommand
from django.utils import timezone
from atelier.models import Atelier
from atelier.sms import send_expiry_reminder_sms


class Command(BaseCommand):
    help = "Send subscription/trial expiry reminder SMS to ateliers within N days of expiration."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=3,
            help="Trigger reminder when days_remaining is between 1 and this value (default: 3).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview eligible ateliers without sending SMS or updating records.",
        )

    def handle(self, *args, **options):
        max_days = max(options["days"], 1)
        dry_run = options["dry_run"]
        now = timezone.now()

        sent = 0
        skipped_already_sent = 0
        skipped_not_due = 0

        for atelier in Atelier.objects.filter(is_active=True):
            active_until = atelier.active_until
            if active_until <= now:
                skipped_not_due += 1
                continue

            days_rem = atelier.days_remaining
            if days_rem < 1 or days_rem > max_days:
                skipped_not_due += 1
                continue

            if atelier.expiry_reminder_sent_for == active_until:
                skipped_already_sent += 1
                continue

            if dry_run:
                sent += 1
                continue

            ok, _ = send_expiry_reminder_sms(
                phone=atelier.phone,
                atelier_name=atelier.name,
                days_remaining=days_rem,
                is_trial=(atelier.plan == Atelier.Plan.TRIAL),
            )
            if ok:
                atelier.expiry_reminder_sent_for = active_until
                atelier.save(update_fields=["expiry_reminder_sent_for"])
                sent += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Expiry reminders: sent={sent}, skipped_already_sent={skipped_already_sent}, "
                f"skipped_not_due={skipped_not_due}"
            )
        )
