from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from atelier.models import OTPCode, SubscriptionPayment


class Command(BaseCommand):
    help = "Clean up expired OTP codes, stale receipt-less failed/pending payments, and expired Django sessions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show counts of records that would be deleted without removing anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        now = timezone.now()

        otp_cutoff = now - timedelta(hours=48)
        pay_cutoff = now - timedelta(days=7)

        stale_otps = OTPCode.objects.filter(created_at__lt=otp_cutoff)
        stale_payments = SubscriptionPayment.objects.filter(
            status__in=[SubscriptionPayment.Status.PENDING, SubscriptionPayment.Status.FAILED],
            created_at__lt=pay_cutoff,
            receipt_note="",
            receipt_image="",
        )

        otp_count = stale_otps.count()
        pay_count = stale_payments.count()

        if not dry_run:
            stale_otps.delete()
            stale_payments.delete()
            call_command("clearsessions")

        mode = "DRY RUN" if dry_run else "DONE"
        self.stdout.write(
            f"cleanup_db ({mode}): otp_deleted={otp_count}, payments_deleted={pay_count}"
        )
