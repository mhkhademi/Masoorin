from datetime import timedelta
from django.core.management.base import BaseCommand
from django.urls import reverse
from django.utils import timezone
from atelier.models import Order
from atelier.sms import send_fitting_sms
from atelier.templatetags.jalali_tags import to_jalali


class Command(BaseCommand):
    help = "Send automated 24-hour fitting reminder SMS for tomorrow's fittings."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview eligible reminders without sending SMS or consuming quota.",
        )
        parser.add_argument(
            "--base-url",
            default="",
            help="Optional site base URL (e.g. https://masoorin.ir) for tracking links.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        base_url = (options["base_url"] or "").rstrip("/")
        today = timezone.localdate()
        tomorrow = today + timedelta(days=1)

        orders = (
            Order.objects.select_related("atelier", "customer")
            .filter(
                fitting_date=tomorrow,
                fitting_reminder_sent_at__isnull=True,
                atelier__is_active=True,
                atelier__auto_fitting_reminder=True,
            )
            .exclude(status=Order.Status.DELIVERED)
        )

        sent = 0
        skipped_recent = 0
        skipped_quota = 0
        skipped_inactive = 0

        for order in orders:
            atelier = order.atelier
            if not atelier.has_active_subscription:
                skipped_inactive += 1
                continue

            # Skip if customer booked tomorrow's slot today OR received a fitting SMS today
            booked_today = (
                order.fitting_booked_at is not None
                and timezone.localtime(order.fitting_booked_at).date() == today
            )
            invited_today = (
                order.last_fitting_sms_sent_at is not None
                and timezone.localtime(order.last_fitting_sms_sent_at).date() == today
            )
            if booked_today or invited_today:
                skipped_recent += 1
                continue

            if dry_run:
                sent += 1
                continue

            if not atelier.consume_sms_quota():
                skipped_quota += 1
                continue

            tracking_path = reverse("atelier:track_order", args=[order.tracking_code])
            tracking_url = f"{base_url}{tracking_path}" if base_url else tracking_path
            sender_name = atelier.name if atelier.can_use_custom_sms_name else ""
            slot_display = order.get_fitting_time_slot_display() if order.fitting_time_slot else ""
            ok, _ = send_fitting_sms(
                phone=order.customer.phone,
                customer_name=order.customer.full_name,
                atelier_name=sender_name,
                garment_type=order.garment_type,
                fitting_date_jalali=to_jalali(order.fitting_date),
                fitting_slot_display=slot_display,
                tracking_url=tracking_url,
                is_reminder=True,
            )
            if ok:
                order.fitting_reminder_sent_at = timezone.now()
                order.save(update_fields=["fitting_reminder_sent_at"])
                sent += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Fitting reminders: sent={sent}, skipped_recent={skipped_recent}, "
                f"skipped_quota={skipped_quota}, skipped_inactive={skipped_inactive}"
            )
        )
