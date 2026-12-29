import shutil
import tempfile

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    Atelier,
    ConsultationRequest,
    Customer,
    Measurement,
    Order,
    PromoCode,
    RoadmapItemStatus,
    SubscriptionPayment,
)

User = get_user_model()


class OrderPaymentAndOOBTests(TestCase):
    """Tests for order payment recording and HTMX OOB cockpit updates."""

    def setUp(self):
        self.user = User.objects.create_user(username="owner1", password="secret")
        self.other_user = User.objects.create_user(username="owner2", password="secret")

        self.atelier = Atelier.objects.create(
            name="مزون تست",
            owner=self.user,
            phone="09120000001",
        )
        self.other_atelier = Atelier.objects.create(
            name="مزون دیگر",
            owner=self.other_user,
            phone="09120000002",
        )

        self.customer = Customer.objects.create(
            atelier=self.atelier,
            full_name="مریم رضایی",
            phone="09121112233",
        )
        self.order = Order.objects.create(
            atelier=self.atelier,
            customer=self.customer,
            garment_type="مانتو مجلسی",
            total_price=5_000_000,
            deposit=1_000_000,
        )
        self.client.force_login(self.user)

    def test_partial_payment_supports_persian_digits_and_commas(self):
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"amount": "۱,۵۰۰,۰۰۰"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 2_500_000)
        self.assertEqual(self.order.remaining_balance, 2_500_000)

    def test_partial_payment_rejects_amount_above_remaining_balance(self):
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"amount": "9,999,999"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 1_000_000)
        self.assertEqual(self.order.remaining_balance, 4_000_000)
        html = resp.content.decode("utf-8")
        self.assertIn("حداکثر مبلغ قابل ثبت: 4,000,000 تومان", html)

    def test_partial_payment_rejects_zero_or_empty_amount(self):
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"amount": "0"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 1_000_000)
        self.assertIn("مبلغ پرداختی باید بیشتر از صفر باشد.", resp.content.decode("utf-8"))

    def test_settle_action_pays_full_remaining_balance(self):
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"action": "settle"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, self.order.total_price)
        self.assertEqual(self.order.remaining_balance, 0)

    def test_payment_from_dashboard_includes_oob_panels(self):
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"action": "settle"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('id="cockpit-stats"', html)
        self.assertIn('id="cockpit-fittings"', html)
        self.assertIn('id="cockpit-pipeline"', html)
        self.assertIn('id="cockpit-all-link"', html)
        self.assertIn('hx-swap-oob="outerHTML"', html)

    def test_payment_from_orders_page_omits_oob_and_respects_filters(self):
        other_order = Order.objects.create(
            atelier=self.atelier,
            customer=self.customer,
            garment_type="کت دامن",
            status=Order.Status.CUTTING,
            total_price=3_000_000,
            deposit=500_000,
        )
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"amount": "500000", "status_filter": Order.Status.REGISTERED, "q": "مانتو"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/orders/",
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertNotIn('hx-swap-oob="outerHTML"', html)
        self.assertIn("مانتو مجلسی", html)
        self.assertNotIn(other_order.garment_type, html)

    def test_status_update_from_dashboard_returns_oob_panels(self):
        url = reverse("atelier:update_order_status", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {"status": Order.Status.CUTTING},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CUTTING)
        html = resp.content.decode("utf-8")
        self.assertIn('id="cockpit-pipeline"', html)
        self.assertIn('hx-swap-oob="outerHTML"', html)

    def test_cannot_record_payment_for_other_atelier_order(self):
        self.client.force_login(self.other_user)
        url = reverse("atelier:record_order_payment", args=[self.order.tracking_code])
        resp = self.client.post(url, {"action": "settle"})
        self.assertEqual(resp.status_code, 404)

    def test_edit_order_updates_fields_and_returns_oob_from_dashboard(self):
        url = reverse("atelier:edit_order", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {
                "garment_type": "لباس شب کارشده",
                "fitting_date": "1405/09/20",
                "fitting_time_slot": Order.FittingSlot.S16_18,
                "delivery_date": "1405/09/25",
                "total_price": "7,500,000",
                "deposit": "2,000,000",
                "notes": "یقه دلبری و آستین حریر",
            },
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.garment_type, "لباس شب کارشده")
        self.assertEqual(self.order.fitting_time_slot, Order.FittingSlot.S16_18)
        self.assertIsNotNone(self.order.fitting_date)
        self.assertIsNotNone(self.order.delivery_date)
        self.assertGreaterEqual(self.order.delivery_date, self.order.fitting_date)
        self.assertEqual(self.order.total_price, 7_500_000)
        self.assertEqual(self.order.deposit, 2_000_000)
        self.assertEqual(self.order.notes, "یقه دلبری و آستین حریر")

        html = resp.content.decode("utf-8")
        self.assertIn("لباس شب کارشده", html)
        self.assertIn("یقه دلبری و آستین حریر", html)
        self.assertIn('hx-swap-oob="outerHTML"', html)

    def test_edit_order_clamps_delivery_date_and_deposit_and_ignores_invalid_slot(self):
        self.order.fitting_time_slot = Order.FittingSlot.S10_12
        self.order.save(update_fields=["fitting_time_slot"])

        url = reverse("atelier:edit_order", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            {
                "garment_type": "مانتو مجلسی",
                "fitting_date": "1405/09/25",
                "fitting_time_slot": "invalid-slot",
                "delivery_date": "1405/09/20",
                "total_price": "4,000,000",
                "deposit": "6,000,000",
                "notes": "",
            },
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/orders/",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("isError", resp.headers.get("HX-Trigger", ""))
        self.order.refresh_from_db()
        # Rejecting deposit > total_price prevents silently losing payment history
        self.assertEqual(self.order.deposit, 1_000_000)

    def test_delete_order_removes_record_and_updates_dashboard_oob(self):
        url = reverse("atelier:delete_order", args=[self.order.tracking_code])
        resp = self.client.post(
            url,
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Order.objects.filter(id=self.order.id).exists())
        html = resp.content.decode("utf-8")
        self.assertIn('id="cockpit-stats"', html)
        self.assertIn('hx-swap-oob="outerHTML"', html)

    def test_cannot_edit_or_delete_other_atelier_order(self):
        self.client.force_login(self.other_user)
        edit_resp = self.client.post(
            reverse("atelier:edit_order", args=[self.order.tracking_code]),
            {"garment_type": "تست"},
        )
        del_resp = self.client.post(
            reverse("atelier:delete_order", args=[self.order.tracking_code]),
        )
        self.assertEqual(edit_resp.status_code, 404)
        self.assertEqual(del_resp.status_code, 404)
        self.assertTrue(Order.objects.filter(id=self.order.id).exists())

    def test_create_and_edit_order_with_model_image_and_notes(self):
        tmp_media = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=tmp_media):
                img = SimpleUploadedFile("dress.jpg", b"\xff\xd8\xff\xe0fake-jpeg-bytes", content_type="image/jpeg")
                resp = self.client.post(
                    reverse("atelier:create_order"),
                    {
                        "customer_id": self.customer.id,
                        "garment_type": "کت و شلوار",
                        "fitting_date": "1405/09/20",
                        "delivery_date": "1405/09/25",
                        "total_price": "8,000,000",
                        "deposit": "2,000,000",
                        "notes": "پارچه کرپ مازراتی",
                        "model_image": img,
                    },
                )
                self.assertEqual(resp.status_code, 302)
                created = Order.objects.get(garment_type="کت و شلوار")
                self.assertEqual(created.notes, "پارچه کرپ مازراتی")
                self.assertTrue(bool(created.model_image.name))

                # Remove image via edit_order
                edit_resp = self.client.post(
                    reverse("atelier:edit_order", args=[created.tracking_code]),
                    {
                        "garment_type": "کت و شلوار",
                        "total_price": "8,000,000",
                        "deposit": "2,000,000",
                        "notes": "پارچه کرپ مازراتی",
                        "remove_model_image": "1",
                    },
                    HTTP_HX_REQUEST="true",
                    HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
                )
                self.assertEqual(edit_resp.status_code, 200)
                created.refresh_from_db()
                self.assertFalse(bool(created.model_image.name))
        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)

    def test_create_order_ignores_non_image_upload(self):
        bad_file = SimpleUploadedFile("script.txt", b"hello", content_type="text/plain")
        resp = self.client.post(
            reverse("atelier:create_order"),
            {
                "customer_id": self.customer.id,
                "garment_type": "شومیز حریر",
                "total_price": "2,000,000",
                "deposit": "500,000",
                "model_image": bad_file,
            },
        )
        self.assertEqual(resp.status_code, 302)
        created = Order.objects.get(garment_type="شومیز حریر")
        self.assertFalse(bool(created.model_image.name))

    def test_order_print_view_renders_measurements_and_enforces_atelier_scope(self):
        Measurement.objects.create(customer=self.customer, bust=92, waist=70, notes="سرشانه افتاده")
        self.order.notes = "یقه ایستاده"
        self.order.save(update_fields=["notes"])

        resp = self.client.get(reverse("atelier:order_print", args=[self.order.tracking_code]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn(self.order.tracking_code, html)
        self.assertIn("یقه ایستاده", html)
        self.assertIn("سرشانه افتاده", html)
        self.assertIn("92", html)

        self.client.force_login(self.other_user)
        other_resp = self.client.get(reverse("atelier:order_print", args=[self.order.tracking_code]))
        self.assertEqual(other_resp.status_code, 404)

    def test_customers_page_search_and_filters(self):
        c2 = Customer.objects.create(
            atelier=self.atelier,
            full_name="زهرا کریمی",
            phone="09129998877",
        )
        Measurement.objects.create(customer=self.customer, bust=90)
        other_cust = Customer.objects.create(
            atelier=self.other_atelier,
            full_name="مشتری مزون دیگر",
            phone="09120009999",
        )

        url = reverse("atelier:customers_page")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn(self.customer.full_name, html)
        self.assertIn(c2.full_name, html)
        self.assertNotIn(other_cust.full_name, html)

        # Search by name/phone via HTMX
        search_resp = self.client.get(url, {"q": "0912999"}, HTTP_HX_REQUEST="true")
        self.assertEqual(search_resp.status_code, 200)
        s_html = search_resp.content.decode("utf-8")
        self.assertIn(c2.full_name, s_html)
        self.assertNotIn(self.customer.full_name, s_html)

        # Filter by active orders
        active_resp = self.client.get(url, {"filter": "active"}, HTTP_HX_REQUEST="true")
        a_html = active_resp.content.decode("utf-8")
        self.assertIn(self.customer.full_name, a_html)
        self.assertNotIn(c2.full_name, a_html)

        # Filter by measured customers
        meas_resp = self.client.get(url, {"filter": "measured"}, HTTP_HX_REQUEST="true")
        m_html = meas_resp.content.decode("utf-8")
        self.assertIn(self.customer.full_name, m_html)
        self.assertNotIn(c2.full_name, m_html)

    def test_atelier_settings_updates_profile_and_fitting_calendar_rules(self):
        url = reverse("atelier:atelier_settings")
        resp = self.client.post(
            url,
            {
                "name": "مزون پرنسس",
                "phone": "09128887766",
                "address": "همدان، خیابان مهدیه",
                "closed_weekdays": ["3", "4"],  # Thu & Fri closed
                "active_fitting_slots": [Order.FittingSlot.S10_12, Order.FittingSlot.S16_18],
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.name, "مزون پرنسس")
        self.assertEqual(self.atelier.address, "همدان، خیابان مهدیه")
        self.assertEqual(self.atelier.get_closed_weekday_set(), {3, 4})
        self.assertEqual(
            self.atelier.get_active_slot_choices(),
            [
                (Order.FittingSlot.S10_12, "۱۰:۰۰ تا ۱۲:۰۰"),
                (Order.FittingSlot.S16_18, "۱۶:۰۰ تا ۱۸:۰۰"),
            ],
        )

        # Reject all 7 days closed
        bad_resp = self.client.post(
            url,
            {
                "name": "مزون پرنسس",
                "phone": "09128887766",
                "closed_weekdays": ["0", "1", "2", "3", "4", "5", "6"],
                "active_fitting_slots": [Order.FittingSlot.S10_12],
            },
        )
        self.assertIn("حداقل یک روز در هفته باید برای نوبت‌دهی پرو باز باشد.", bad_resp.content.decode("utf-8"))

        # VIP tracking portal enforces closed_weekdays & active_fitting_slots
        self.order.status = Order.Status.READY_FOR_FITTING
        self.order.save(update_fields=["status"])
        today = timezone.localdate()
        closed_day = next(
            today + timedelta(days=i)
            for i in range(1, 10)
            if (today + timedelta(days=i)).weekday() == 3
        )
        open_day = next(
            today + timedelta(days=i)
            for i in range(1, 10)
            if (today + timedelta(days=i)).weekday() not in {3, 4}
        )

        track_url = reverse("atelier:track_order", args=[self.order.tracking_code])
        closed_post = self.client.post(
            track_url,
            {"fitting_date": closed_day.isoformat(), "fitting_time_slot": Order.FittingSlot.S10_12},
        )
        self.assertIn("روزهای تعطیل مزون", closed_post.content.decode("utf-8"))

        disabled_slot_post = self.client.post(
            track_url,
            {"fitting_date": open_day.isoformat(), "fitting_time_slot": Order.FittingSlot.S12_14},
        )
        self.assertIn("بازه ساعتی انتخاب‌شده معتبر نیست", disabled_slot_post.content.decode("utf-8"))

        ok_post = self.client.post(
            track_url,
            {"fitting_date": open_day.isoformat(), "fitting_time_slot": Order.FittingSlot.S16_18},
        )
        self.assertEqual(ok_post.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.fitting_date, open_day)
        self.assertEqual(self.order.fitting_time_slot, Order.FittingSlot.S16_18)

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_new_atelier_starts_with_14_day_trial_and_sandbox_checkout_upgrades_plan(self):
        self.assertEqual(self.atelier.plan, Atelier.Plan.TRIAL)
        self.assertTrue(self.atelier.has_active_subscription)
        self.assertGreaterEqual(self.atelier.days_remaining, 13)

        # Render subscription page
        sub_resp = self.client.get(reverse("atelier:subscription_page"))
        self.assertEqual(sub_resp.status_code, 200)
        self.assertIn("پلن حرفه‌ای", sub_resp.content.decode("utf-8"))

        # Checkout PRO monthly in sandbox mode -> redirects to callback with Authority & Status=OK
        checkout_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly"},
        )
        self.assertEqual(checkout_resp.status_code, 302)
        payment = SubscriptionPayment.objects.get(atelier=self.atelier)
        self.assertEqual(payment.amount, 790_000)
        self.assertEqual(payment.status, SubscriptionPayment.Status.PENDING)

        # Follow callback (triggers subscription receipt SMS)
        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")) as mock_sub_sms:
            cb_resp = self.client.get(checkout_resp["Location"])
            self.assertEqual(cb_resp.status_code, 302)
            mock_sub_sms.assert_called_once()
            self.assertEqual(mock_sub_sms.call_args.kwargs["amount_toman"], 790_000)
        payment.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(payment.status, SubscriptionPayment.Status.PAID)
        self.assertTrue(bool(payment.ref_id))
        self.assertEqual(self.atelier.plan, Atelier.Plan.PRO)
        self.assertGreaterEqual(self.atelier.days_remaining, 29)

    def test_cancelled_subscription_callback_marks_payment_failed(self):
        payment = SubscriptionPayment.objects.create(
            atelier=self.atelier,
            plan=Atelier.Plan.STARTER,
            billing_cycle="monthly",
            amount=490_000,
            authority="SBX-CANCEL-123",
        )
        cb_url = reverse("atelier:subscription_callback")
        resp = self.client.get(cb_url, {"Authority": "SBX-CANCEL-123", "Status": "NOK"})
        self.assertEqual(resp.status_code, 302)
        payment.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(payment.status, SubscriptionPayment.Status.FAILED)
        self.assertEqual(self.atelier.plan, Atelier.Plan.TRIAL)

    def test_expired_subscription_blocks_all_mutations_server_side(self):
        self.atelier.trial_ends_at = timezone.now() - timedelta(days=1)
        self.atelier.save(update_fields=["trial_ends_at"])
        self.assertFalse(self.atelier.has_active_subscription)

        # HTMX forged POST -> 403 + HX-Redirect, DB untouched
        resp = self.client.post(
            reverse("atelier:record_order_payment", args=[self.order.tracking_code]),
            {"action": "settle"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp["HX-Redirect"], reverse("atelier:subscription_page"))
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 1_000_000)

        # Normal forged POST -> 302 to subscription_page, order NOT deleted or created
        del_resp = self.client.post(reverse("atelier:delete_order", args=[self.order.tracking_code]))
        self.assertEqual(del_resp.status_code, 302)
        self.assertTrue(Order.objects.filter(id=self.order.id).exists())

        create_resp = self.client.post(
            reverse("atelier:create_order"),
            {"customer_id": self.customer.id, "garment_type": "دور زدن", "total_price": "1000"},
        )
        self.assertEqual(create_resp.status_code, 302)
        self.assertFalse(Order.objects.filter(garment_type="دور زدن").exists())

    def test_starter_plan_blocks_payment_tracking_and_uses_generic_sms_name(self):
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = timezone.now() + timedelta(days=30)
        self.atelier.save(update_fields=["plan", "subscription_ends_at"])

        # Forged payment POST on Starter plan -> 403
        resp = self.client.post(
            reverse("atelier:record_order_payment", args=[self.order.tracking_code]),
            {"action": "settle"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 1_000_000)

        # Forged deposit in create_order & edit_order on Starter plan -> ignored
        self.client.post(
            reverse("atelier:create_order"),
            {
                "customer_id": self.customer.id,
                "garment_type": "شال ابریشم",
                "total_price": "2,000,000",
                "deposit": "1,500,000",
            },
        )
        new_order = Order.objects.get(garment_type="شال ابریشم")
        self.assertEqual(new_order.deposit, 0)

        self.client.post(
            reverse("atelier:edit_order", args=[self.order.tracking_code]),
            {
                "garment_type": "مانتو مجلسی",
                "total_price": "5,000,000",
                "deposit": "4,500,000",
            },
            HTTP_HX_REQUEST="true",
        )
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 1_000_000)

        # Starter dashboard shows active sales value & weekly deliveries instead of pending balance or duplicate stage counts
        dash_html = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("ارزش سفارش‌های فعال", dash_html)
        self.assertIn("تحویل این هفته", dash_html)
        self.assertNotIn("مانده‌حساب جاری", dash_html)
        self.assertNotIn("مانده‌حساب:", dash_html)

        # Fitting SMS on Starter uses generic sender name
        self.order.status = Order.Status.READY_FOR_FITTING
        self.order.save(update_fields=["status"])
        with patch("atelier.views.send_fitting_sms", return_value=(True, "ok")) as mock_sms:
            sms_resp = self.client.post(reverse("atelier:send_fitting_sms", args=[self.order.tracking_code]))
            self.assertEqual(sms_resp.status_code, 200)
            mock_sms.assert_called_once()
            self.assertEqual(mock_sms.call_args.kwargs["atelier_name"], "")

    def test_monthly_sms_quota_enforced_and_resets_next_month(self):
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = timezone.now() + timedelta(days=30)
        self.atelier.sms_quota_month = timezone.localdate().strftime("%Y-%m")
        self.atelier.sms_sent_count = 50  # Quota exhausted
        self.atelier.save(update_fields=["plan", "subscription_ends_at", "sms_quota_month", "sms_sent_count"])

        self.order.status = Order.Status.READY_FOR_FITTING
        self.order.save(update_fields=["status"])
        with patch("atelier.views.send_fitting_sms", return_value=(True, "ok")) as mock_sms:
            resp = self.client.post(reverse("atelier:send_fitting_sms", args=[self.order.tracking_code]))
            self.assertEqual(resp.status_code, 200)
            mock_sms.assert_not_called()
            self.assertIn("سهمیه پیامک ماهانه شما به پایان رسیده است", resp.content.decode("utf-8"))

        # Previous month resets automatically
        self.atelier.sms_quota_month = "2020-01"
        self.atelier.save(update_fields=["sms_quota_month"])
        self.assertEqual(self.atelier.current_sms_used, 0)
        self.assertEqual(self.atelier.sms_remaining, 50)

    def test_checkout_ignores_tampered_amount_in_post(self):
        resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly", "amount": "1"},
        )
        self.assertEqual(resp.status_code, 302)
        payment = SubscriptionPayment.objects.get(atelier=self.atelier)
        self.assertEqual(payment.amount, 790_000)

    def test_fitting_sms_switches_link_label_when_slot_already_booked(self):
        from .sms import send_fitting_sms

        with patch("builtins.print") as mock_print, override_settings(DEBUG=True, SMS_PROVIDER=""):
            send_fitting_sms(
                phone="09121112233",
                customer_name="مریم",
                atelier_name="",
                garment_type="مانتو",
                fitting_date_jalali="1405/09/18",
                fitting_slot_display="۱۸:۰۰ تا ۲۰:۰۰",
                tracking_url="http://testserver/track/M-123/",
            )
            printed = mock_print.call_args[0][0]
            self.assertIn("نوبت پرو: 1405/09/18 (۱۸:۰۰ تا ۲۰:۰۰)", printed)
            self.assertIn("پیگیری سفارش:", printed)
            self.assertNotIn("انتخاب نوبت پرو:", printed)

    def test_customer_and_order_urls_use_non_sequential_public_codes(self):
        self.assertTrue(self.customer.public_id.startswith("C-"))
        self.assertTrue(self.order.tracking_code.startswith("M-"))
        url = reverse("atelier:customer_detail", args=[self.customer.public_id])
        self.assertIn(self.customer.public_id, url)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(url).status_code, 404)

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_sms_pack_checkout_adds_permanent_balance_and_consumes_after_monthly_quota(self):
        # Exhaust monthly quota first
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = timezone.now() + timedelta(days=30)
        self.atelier.sms_quota_month = timezone.localdate().strftime("%Y-%m")
        self.atelier.sms_sent_count = 50
        self.atelier.save(
            update_fields=["plan", "subscription_ends_at", "sms_quota_month", "sms_sent_count"]
        )
        self.assertEqual(self.atelier.sms_remaining, 0)

        # Purchase 100 SMS pack
        checkout_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"sms_pack": "pack_100"},
        )
        self.assertEqual(checkout_resp.status_code, 302)
        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")) as mock_sub_sms:
            cb_resp = self.client.get(checkout_resp["Location"])
            self.assertEqual(cb_resp.status_code, 302)
            mock_sub_sms.assert_called_once()
            self.assertIn("100 پیامک", mock_sub_sms.call_args.kwargs["plan_name"])

        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.plan, Atelier.Plan.STARTER)
        self.assertEqual(self.atelier.extra_sms_balance, 100)
        self.assertEqual(self.atelier.sms_remaining, 100)

        # Consuming 1 SMS draws from extra_sms_balance
        self.assertTrue(self.atelier.consume_sms_quota())
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.extra_sms_balance, 99)
        self.assertEqual(self.atelier.sms_remaining, 99)

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_prorated_upgrade_discounts_remaining_days_and_blocks_downgrade(self):
        # Active Starter plan with ~15 days remaining (paid 490,000)
        now = timezone.now()
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = now + timedelta(days=15)
        self.atelier.save(update_fields=["plan", "subscription_ends_at"])
        SubscriptionPayment.objects.create(
            atelier=self.atelier,
            plan=Atelier.Plan.STARTER,
            billing_cycle="monthly",
            amount=490_000,
            status=SubscriptionPayment.Status.PAID,
            paid_at=now - timedelta(days=15),
        )

        # Upgrade Starter -> Pro: 790,000 - (15 * 490,000 / 30 = 245,000) = 545,000
        checkout_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly"},
        )
        self.assertEqual(checkout_resp.status_code, 302)
        upgrade_pay = SubscriptionPayment.objects.filter(
            atelier=self.atelier, plan=Atelier.Plan.PRO
        ).first()
        self.assertIsNotNone(upgrade_pay)
        self.assertTrue(upgrade_pay.is_upgrade)
        self.assertEqual(upgrade_pay.amount, 545_000)

        # Callback activates Pro for 30 days from NOW (not 15 + 30 = 45 days)
        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")):
            self.client.get(checkout_resp["Location"])
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.plan, Atelier.Plan.PRO)
        self.assertLessEqual(self.atelier.days_remaining, 31)
        self.assertGreaterEqual(self.atelier.days_remaining, 29)

        # Downgrade Pro -> Starter is blocked server-side while active
        bad_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.STARTER, "billing_cycle": "monthly"},
        )
        self.assertEqual(bad_resp.status_code, 302)
        self.assertEqual(
            SubscriptionPayment.objects.filter(
                atelier=self.atelier, status=SubscriptionPayment.Status.PENDING
            ).count(),
            0,
        )

    def test_subscription_page_shows_smart_upsell_for_starter_and_hides_for_business(self):
        now = timezone.now()
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = now + timedelta(days=15)
        self.atelier.save(update_fields=["plan", "subscription_ends_at"])
        SubscriptionPayment.objects.create(
            atelier=self.atelier,
            plan=Atelier.Plan.STARTER,
            billing_cycle="monthly",
            amount=490_000,
            status=SubscriptionPayment.Status.PAID,
            paid_at=now - timedelta(days=15),
        )

        starter_html = self.client.get(reverse("atelier:subscription_page")).content.decode("utf-8")
        self.assertIn("پیشنهاد هوشمند به‌جای خرید بسته تکی", starter_html)
        self.assertIn("545,000", starter_html)

        self.atelier.plan = Atelier.Plan.BUSINESS
        self.atelier.save(update_fields=["plan"])
        bus_html = self.client.get(reverse("atelier:subscription_page")).content.decode("utf-8")
        self.assertNotIn("پیشنهاد هوشمند به‌جای خرید بسته تکی", bus_html)

    def test_dashboard_shows_3_day_expiry_warning_for_trial_and_paid_plans(self):
        # 10 days left on trial -> no warning
        self.atelier.trial_ends_at = timezone.now() + timedelta(days=10)
        self.atelier.save(update_fields=["trial_ends_at"])
        html_ok = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertNotIn("دوره آزمایشی رایگان باقی مانده", html_ok)

        # 2 days left on trial -> trial warning
        self.atelier.trial_ends_at = timezone.now() + timedelta(days=2)
        self.atelier.save(update_fields=["trial_ends_at"])
        html_trial = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("دوره آزمایشی رایگان باقی مانده", html_trial)

        # 3 days left on paid Starter plan -> paid renewal warning
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = timezone.now() + timedelta(days=2, hours=12)
        self.atelier.save(update_fields=["plan", "subscription_ends_at"])
        html_paid = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("تا پایان پلن شروع باقی مانده", html_paid)

    def test_dashboard_shows_low_and_empty_sms_quota_nudge(self):
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = timezone.now() + timedelta(days=20)
        self.atelier.sms_quota_month = timezone.localdate().strftime("%Y-%m")
        self.atelier.sms_sent_count = 45  # 5 remaining
        self.atelier.save(
            update_fields=["plan", "subscription_ends_at", "sms_quota_month", "sms_sent_count"]
        )

        low_html = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("فقط 5 پیامک از سهمیه شما باقی مانده است", low_html)

        self.atelier.sms_sent_count = 50  # 0 remaining
        self.atelier.save(update_fields=["sms_sent_count"])
        empty_html = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("سهمیه پیامک شما به پایان رسیده است", empty_html)

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_promo_code_validation_discount_and_single_use_per_atelier(self):
        promo = PromoCode.objects.create(
            code="NOWRUZ20",
            discount_percent=20,
            max_discount_amount=200_000,
            applies_to=PromoCode.AppliesTo.PLAN,
            max_uses=5,
        )

        # AJAX validation succeeds
        val_resp = self.client.post(
            reverse("atelier:validate_promo_code"),
            {"code": "nowruz20"},
        )
        self.assertTrue(val_resp.json()["ok"])

        # Cannot apply PLAN-only promo to SMS pack
        bad_pack = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"sms_pack": "pack_100", "promo_code": "NOWRUZ20"},
        )
        self.assertEqual(bad_pack.status_code, 302)
        self.assertEqual(SubscriptionPayment.objects.filter(atelier=self.atelier).count(), 0)

        # Apply to PRO monthly (790,000 -> 20% = 158,000 -> 632,000)
        ok_plan = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly", "promo_code": "NOWRUZ20"},
        )
        self.assertEqual(ok_plan.status_code, 302)
        pay = SubscriptionPayment.objects.get(atelier=self.atelier)
        self.assertEqual(pay.discount_amount, 158_000)
        self.assertEqual(pay.amount, 632_000)

        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")):
            self.client.get(ok_plan["Location"])

        promo.refresh_from_db()
        self.assertEqual(promo.used_count, 1)

        # Same atelier cannot reuse the same promo code again
        reuse_resp = self.client.post(
            reverse("atelier:validate_promo_code"),
            {"code": "NOWRUZ20"},
        )
        self.assertFalse(reuse_resp.json()["ok"])
        self.assertIn("قبلاً", reuse_resp.json()["error"])

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_renewal_extends_existing_days_and_callback_replay_is_idempotent(self):
        now = timezone.now()
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = now + timedelta(days=10)
        self.atelier.save(update_fields=["plan", "subscription_ends_at"])

        promo = PromoCode.objects.create(
            code="CAP1M",
            discount_percent=25,
            max_discount_amount=1_000_000,
            applies_to=PromoCode.AppliesTo.ALL,
        )

        # Renew Starter monthly -> 10 + 30 = 40 days, no proration credit
        renew_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.STARTER, "billing_cycle": "monthly"},
        )
        self.assertEqual(renew_resp.status_code, 302)
        renew_pay = SubscriptionPayment.objects.get(atelier=self.atelier)
        self.assertFalse(renew_pay.is_upgrade)
        self.assertEqual(renew_pay.amount, 490_000)

        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")):
            self.client.get(renew_resp["Location"])
            # Replay same callback -> must NOT extend another 30 days
            self.client.get(renew_resp["Location"])

        self.atelier.refresh_from_db()
        self.assertGreaterEqual(self.atelier.days_remaining, 39)
        self.assertLessEqual(self.atelier.days_remaining, 41)

        # Upgrade Starter -> Pro Yearly (7,500,000 - credit) with capped promo (1,000,000 max)
        up_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "yearly", "promo_code": "CAP1M"},
        )
        self.assertEqual(up_resp.status_code, 302)
        up_pay = SubscriptionPayment.objects.filter(atelier=self.atelier, plan=Atelier.Plan.PRO).first()
        self.assertEqual(up_pay.discount_amount, 1_000_000)

        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")):
            self.client.get(up_resp["Location"])
            # Replay callback -> promo.used_count must stay 1
            self.client.get(up_resp["Location"])

        promo.refresh_from_db()
        self.assertEqual(promo.used_count, 1)
        self.atelier.refresh_from_db()
        self.assertGreaterEqual(self.atelier.days_remaining, 364)

    @override_settings(ALLOW_SANDBOX_PAYMENT=True)
    def test_last_day_upgrade_prevents_gaming_and_combines_fixed_promo_with_1000_floor(self):
        now = timezone.now()
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.subscription_ends_at = now + timedelta(hours=12)  # 1 day remaining
        self.atelier.extra_sms_balance = 25
        self.atelier.save(update_fields=["plan", "subscription_ends_at", "extra_sms_balance"])
        SubscriptionPayment.objects.create(
            atelier=self.atelier,
            plan=Atelier.Plan.STARTER,
            billing_cycle="monthly",
            amount=490_000,
            status=SubscriptionPayment.Status.PAID,
            paid_at=now - timedelta(days=29),
        )

        # Without promo: 790,000 - int(490,000/30 * 1 = 16,333) = 773,667
        resp1 = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly"},
        )
        pay1 = SubscriptionPayment.objects.get(atelier=self.atelier, plan=Atelier.Plan.PRO)
        self.assertEqual(pay1.amount, 773_667)
        pay1.delete()

        # Huge fixed promo clamps final amount to 1,000 Toman floor
        PromoCode.objects.create(code="GIFT10M", discount_amount=10_000_000)
        resp2 = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly", "promo_code": "GIFT10M"},
        )
        self.assertEqual(resp2.status_code, 302)
        pay2 = SubscriptionPayment.objects.get(atelier=self.atelier, plan=Atelier.Plan.PRO)
        self.assertEqual(pay2.amount, 1_000)

        with patch("atelier.views.send_subscription_sms", return_value=(True, "ok")):
            self.client.get(resp2["Location"])

        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.plan, Atelier.Plan.PRO)
        self.assertEqual(self.atelier.extra_sms_balance, 25)  # Preserved after upgrade

    def test_expired_inactive_maxed_and_scoped_promo_codes_rejected(self):
        now = timezone.now()
        PromoCode.objects.create(code="OLD", discount_percent=10, expires_at=now - timedelta(days=1))
        PromoCode.objects.create(code="OFF", discount_percent=10, is_active=False)
        PromoCode.objects.create(code="FULL", discount_percent=10, max_uses=1, used_count=1)
        PromoCode.objects.create(code="PACKONLY", discount_amount=19_000, applies_to=PromoCode.AppliesTo.SMS_PACK)

        for bad_code in ("OLD", "OFF", "FULL", "NOPE"):
            v = self.client.post(reverse("atelier:validate_promo_code"), {"code": bad_code}).json()
            self.assertFalse(v["ok"], msg=f"{bad_code} should fail")
            self.client.post(
                reverse("atelier:subscription_checkout"),
                {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly", "promo_code": bad_code},
            )
        self.assertEqual(SubscriptionPayment.objects.filter(atelier=self.atelier).count(), 0)

        # PACKONLY rejected on plan, accepted on pack_50 (69,000 - 19,000 = 50,000)
        self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly", "promo_code": "PACKONLY"},
        )
        self.assertEqual(SubscriptionPayment.objects.filter(atelier=self.atelier).count(), 0)

        pack_resp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"sms_pack": "pack_50", "promo_code": "PACKONLY"},
        )
        self.assertEqual(pack_resp.status_code, 302)
        pack_pay = SubscriptionPayment.objects.get(atelier=self.atelier)
        self.assertEqual(pack_pay.amount, 50_000)
        self.assertEqual(pack_pay.discount_amount, 19_000)


class FounderHQTests(TestCase):
    """Tests for the Founder Superadmin Command Center (/hq/)."""

    def setUp(self):
        self.owner = User.objects.create_user(username="atelier_owner", password="secret")
        self.superadmin = User.objects.create_superuser(
            username="founder", email="founder@masoorin.ir", password="secret"
        )
        self.atelier = Atelier.objects.create(
            name="مزون الماس",
            owner=self.owner,
            phone="09123334455",
        )

    def test_hq_blocks_anonymous_and_regular_atelier_owners(self):
        hq_url = reverse("atelier:hq_home")
        anon = self.client.get(hq_url)
        self.assertEqual(anon.status_code, 302)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(hq_url).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("atelier:hq_atelier_update", args=[self.atelier.public_id]),
                {"quick_action": "toggle_active"},
            ).status_code,
            403,
        )

    def test_hq_all_tabs_render_for_superadmin(self):
        self.client.force_login(self.superadmin)
        for tab in ("overview", "ateliers", "payments", "promos", "consultations", "system"):
            resp = self.client.get(reverse("atelier:hq_home"), {"tab": tab})
            self.assertEqual(resp.status_code, 200)

    def test_hq_atelier_management_and_impersonation(self):
        self.client.force_login(self.superadmin)

        # Toggle suspend -> blocks atelier subscription
        self.client.post(
            reverse("atelier:hq_atelier_update", args=[self.atelier.public_id]),
            {"quick_action": "toggle_active"},
        )
        self.atelier.refresh_from_db()
        self.assertFalse(self.atelier.is_active)
        self.assertFalse(self.atelier.has_active_subscription)

        # Full update with Persian digits
        self.client.post(
            reverse("atelier:hq_atelier_update", args=[self.atelier.public_id]),
            {
                "name": "مزون الماس VIP",
                "phone": "09123334455",
                "plan": Atelier.Plan.PRO,
                "extra_sms_balance": "۱۲۰",
                "add_days": "۳۰",
                "is_active": "1",
            },
        )
        self.atelier.refresh_from_db()
        self.assertTrue(self.atelier.is_active)
        self.assertEqual(self.atelier.name, "مزون الماس VIP")
        self.assertEqual(self.atelier.plan, Atelier.Plan.PRO)
        self.assertEqual(self.atelier.extra_sms_balance, 120)
        self.assertGreaterEqual(self.atelier.days_remaining, 29)

        # View dedicated read-only HQ atelier detail page (no private customer PII exposed)
        cust = Customer.objects.create(atelier=self.atelier, full_name="مشتری محرمانه", phone="09120001122")
        Order.objects.create(atelier=self.atelier, customer=cust, garment_type="کت", total_price=3_400_000, deposit=1_000_000)
        detail_url = reverse("atelier:hq_atelier_detail", args=[self.atelier.public_id])
        self.assertTrue(self.atelier.public_id.startswith("A-"))
        detail_resp = self.client.get(detail_url)
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode("utf-8")
        self.assertIn("مزون الماس VIP", detail_html)
        self.assertIn("1 مشتری", detail_html)
        self.assertIn("3,400,000", detail_html)
        self.assertNotIn("مشتری محرمانه", detail_html)
        self.assertNotIn("09120001122", detail_html)

        # Regular atelier owner cannot access HQ atelier detail page
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(detail_url).status_code,
            403,
        )

    def test_hq_manual_payment_promo_and_consultations_crud(self):
        self.client.force_login(self.superadmin)

        # Manual card-to-card payment for pack_50
        self.client.post(
            reverse("atelier:hq_payment_create_manual"),
            {"atelier_id": self.atelier.id, "target": "pack_50", "ref_id": "CARD-99"},
        )
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.extra_sms_balance, 50)
        self.assertTrue(SubscriptionPayment.objects.filter(ref_id="CARD-99", status="paid").exists())

        # Create, toggle, delete promo with Persian digits
        self.client.post(
            reverse("atelier:hq_promo_create"),
            {"code": "VIP30", "discount_percent": "۳۰", "max_uses": "۱۰"},
        )
        promo = PromoCode.objects.get(code="VIP30")
        self.assertEqual(promo.discount_percent, 30)
        self.assertEqual(promo.max_uses, 10)
        self.client.post(reverse("atelier:hq_promo_toggle", args=[promo.id]))
        promo.refresh_from_db()
        self.assertFalse(promo.is_active)
        self.client.post(reverse("atelier:hq_promo_delete", args=[promo.id]))
        self.assertFalse(PromoCode.objects.filter(code="VIP30").exists())

        # Consultation toggle & delete
        lead = ConsultationRequest.objects.create(phone="09127778899")
        self.client.post(reverse("atelier:hq_consultation_toggle", args=[lead.id]))
        lead.refresh_from_db()
        self.assertTrue(lead.is_contacted)
        self.client.post(reverse("atelier:hq_consultation_delete", args=[lead.id]))
        self.assertFalse(ConsultationRequest.objects.filter(id=lead.id).exists())

    def test_province_saved_on_registration_and_rendered_on_hq_iran_map(self):
        with override_settings(DEBUG=True, SMS_PROVIDER=""), patch(
            "atelier.views.send_otp_sms", return_value=(True, "dev")
        ) as mock_sms:
            self.client.post(
                reverse("atelier:register_send_otp"),
                {
                    "atelier_name": "مزون الوند",
                    "owner_name": "مینا کریمی",
                    "phone": "09181112233",
                    "province": Atelier.Province.HAMEDAN,
                    "password": "84927153",
                },
            )
            from .models import OTPCode

            sent_code = mock_sms.call_args[0][1]
            otp = OTPCode.objects.get(phone="09181112233")
            self.assertNotEqual(otp.code, sent_code)
            self.assertEqual(len(otp.code), 64)
            self.client.post(reverse("atelier:register_verify_otp"), {"code": sent_code})
        created_at = Atelier.objects.get(phone="09181112233")
        self.assertEqual(created_at.province, Atelier.Province.HAMEDAN)

        self.client.force_login(self.superadmin)
        at_html = self.client.get(reverse("atelier:hq_home"), {"tab": "ateliers"}).content.decode("utf-8")
        self.assertIn("نقشه پراکندگی مزون‌ها در ایران", at_html)
        self.assertIn("همدان", at_html)

        filt_html = self.client.get(
            reverse("atelier:hq_home"), {"tab": "ateliers", "province": Atelier.Province.HAMEDAN}
        ).content.decode("utf-8")
        self.assertIn("مزون الوند", filt_html)
        self.assertNotIn("مزون الماس", filt_html)

        search_html = self.client.get(
            reverse("atelier:hq_atelier_search"), {"q": "الوند"}
        ).content.decode("utf-8")
        self.assertIn("مزون الوند", search_html)
        self.assertNotIn("مزون الماس", search_html)


class CustomerPhoneRulesTests(TestCase):
    def setUp(self):
        self.owner1 = User.objects.create_user(username="09121111111", password="p1")
        self.atelier1 = Atelier.objects.create(
            owner=self.owner1, name="مزون یک", phone="09121111111", plan=Atelier.Plan.PRO
        )
        self.owner2 = User.objects.create_user(username="09122222222", password="p2")
        self.atelier2 = Atelier.objects.create(
            owner=self.owner2, name="مزون دو", phone="09122222222", plan=Atelier.Plan.PRO
        )

    def test_same_customer_allowed_across_ateliers_but_unique_per_atelier_and_no_self(self):
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError

        self.client.force_login(self.owner1)
        # 1. Owner cannot register their own phone as a customer of their own atelier
        resp_self = self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "خودم", "phone": "۰۹۱۲۱۱۱۱۱۱۱"},
            follow=True,
        )
        self.assertEqual(Customer.objects.filter(atelier=self.atelier1).count(), 0)
        self.assertIn("شماره موبایل خود مزون", resp_self.content.decode("utf-8"))

        # Model clean() also rejects owner's own phone
        with self.assertRaises(ValidationError):
            Customer(atelier=self.atelier1, full_name="خودم", phone="09121111111").full_clean()

        # 2. Registering a valid customer works, and duplicate in same atelier is blocked
        self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "سارا", "phone": "09129998877"},
        )
        self.assertEqual(Customer.objects.filter(atelier=self.atelier1, phone="09129998877").count(), 1)

        resp_dup = self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "سارا تکراری", "phone": "۰۹۱۲۹۹۹۸۸۷۷"},
            follow=True,
        )
        self.assertEqual(Customer.objects.filter(atelier=self.atelier1, phone="09129998877").count(), 1)
        self.assertIn("قبلاً در مزون شما ثبت شده است", resp_dup.content.decode("utf-8"))

        # DB UniqueConstraint also enforces uniqueness per atelier
        from django.db import transaction

        with self.assertRaises(IntegrityError), transaction.atomic():
            Customer.objects.create(atelier=self.atelier1, full_name="تکراری", phone="09129998877")

        # 3. Same customer phone AND owner1's phone CAN be registered as customers of atelier2
        self.client.force_login(self.owner2)
        self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "سارا در مزون دو", "phone": "09129998877"},
        )
        self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "مدیر مزون یک", "phone": "09121111111"},
        )
        self.assertEqual(Customer.objects.filter(atelier=self.atelier2).count(), 2)


class MultiUserTeamTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09120000001", password="ownerpass", first_name="مدیر")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون ویژه",
            phone="09120000001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )

    def test_multi_user_requires_business_plan_enforces_5_user_limit_and_permissions(self):
        from .models import AtelierMember

        self.client.force_login(self.owner)
        # Blocked on PRO plan
        resp_pro = self.client.post(
            reverse("atelier:team_member_add"),
            {"full_name": "زهرا", "phone": "09121110001", "role": "tailor", "password": "pass12345"},
            follow=True,
        )
        self.assertEqual(AtelierMember.objects.count(), 0)
        self.assertIn("فقط در پلن ویژه", resp_pro.content.decode("utf-8"))

        # Upgrade to BUSINESS
        self.atelier.plan = Atelier.Plan.BUSINESS
        self.atelier.save(update_fields=["plan"])

        # Add 4 active staff invites (total 5 users including owner) without pre-creating User accounts
        for i in range(1, 5):
            self.client.post(
                reverse("atelier:team_member_add"),
                {
                    "full_name": f"همکار {i}",
                    "phone": f"0912111000{i}",
                    "role": AtelierMember.Role.TAILOR,
                },
            )
        self.assertEqual(self.atelier.total_users_count, 5)
        self.assertFalse(User.objects.filter(username="09121110001").exists())

        # Adding 5th staff member (6th user) is blocked
        resp_limit = self.client.post(
            reverse("atelier:team_member_add"),
            {"full_name": "نفر ششم", "phone": "09121110009", "role": "cutter"},
            follow=True,
        )
        self.assertEqual(AtelierMember.objects.count(), 4)
        self.assertIn("تکمیل شده است", resp_limit.content.decode("utf-8"))

        # Staff member #1 self-registers via OTP and auto-joins inviting atelier without creating a duplicate atelier
        from .models import OTPCode

        atelier_count_before = Atelier.objects.count()
        self.client.logout()
        with patch("atelier.views.send_otp_sms", return_value=(True, "dev")) as mock_sms:
            self.client.post(
                reverse("atelier:register_send_otp"),
                {
                    "atelier_name": "مزون موقت",
                    "owner_name": "همکار ۱",
                    "phone": "09121110001",
                    "password": "StrongStaffPassword1!",
                },
            )
        sent_code = mock_sms.call_args[0][1]
        verify_resp = self.client.post(reverse("atelier:register_verify_otp"), {"code": sent_code})
        self.assertEqual(verify_resp.headers.get("HX-Redirect"), "/dashboard/")
        self.assertEqual(Atelier.objects.count(), atelier_count_before)
        m1 = AtelierMember.objects.get(phone="09121110001")
        self.assertIsNotNone(m1.user_id)

        # Staff member can access dashboard & see their role, and create a customer
        dash_html = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("مزون ویژه", dash_html)
        self.assertIn("خیاط", dash_html)
        self.client.post(
            reverse("atelier:create_customer"),
            {"full_name": "مشتری همکار", "phone": "09128887766"},
        )
        self.assertTrue(Customer.objects.filter(atelier=self.atelier, phone="09128887766").exists())

        # Staff member cannot access settings, subscription, or checkout
        self.assertRedirects(self.client.get(reverse("atelier:atelier_settings")), reverse("atelier:dashboard"))
        self.assertRedirects(self.client.get(reverse("atelier:subscription_page")), reverse("atelier:dashboard"))
        self.assertEqual(
            self.client.post(reverse("atelier:subscription_checkout"), {"plan": "pro"}).status_code,
            403,
        )

        # Owner disables member #1 -> member loses atelier access, freeing 1 slot
        self.client.force_login(self.owner)
        m1.refresh_from_db()
        self.client.post(reverse("atelier:team_member_toggle", args=[m1.id]))
        m1.refresh_from_db()
        self.assertFalse(m1.is_active)
        self.assertEqual(self.atelier.total_users_count, 4)

        self.client.force_login(m1.user)
        staff_dash = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertNotIn("مشتری همکار", staff_dash)

        # Owner can delete a member; adding a staff/superuser phone is blocked
        self.client.force_login(self.owner)
        self.client.post(reverse("atelier:team_member_delete", args=[m1.id]))
        self.assertFalse(AtelierMember.objects.filter(id=m1.id).exists())

        User.objects.create_superuser("09129998877", "s@example.com", "SuperPass123!")
        resp_su = self.client.post(
            reverse("atelier:team_member_add"),
            {"full_name": "ادمین کل", "phone": "09129998877", "role": "manager"},
            follow=True,
        )
        self.assertFalse(AtelierMember.objects.filter(phone="09129998877").exists())
        self.assertIn("امکان افزودن این شماره", resp_su.content.decode("utf-8"))


class FittingReminderTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09125550001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون یادآور",
            phone="09125550001",
            plan=Atelier.Plan.PRO,
            closed_weekdays="",
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.customer = Customer.objects.create(
            atelier=self.atelier, full_name="نرگس", phone="09125559999"
        )

    def test_24h_reminder_sends_once_and_skips_same_day_booking_or_invite(self):
        from io import StringIO
        from django.core.management import call_command

        today = timezone.localdate()
        tomorrow = today + timedelta(days=1)

        # 1. Eligible order (booked 3 days ago for tomorrow)
        eligible = Order.objects.create(
            atelier=self.atelier,
            customer=self.customer,
            garment_type="مانتو مجلسی",
            status=Order.Status.READY_FOR_FITTING,
            fitting_date=tomorrow,
            fitting_time_slot=Order.FittingSlot.S16_18,
            fitting_booked_at=timezone.now() - timedelta(days=3),
        )

        # 2. Customer booked tomorrow TODAY via public tracking link -> must be skipped
        booked_today_order = Order.objects.create(
            atelier=self.atelier,
            customer=self.customer,
            garment_type="کت و دامن",
            status=Order.Status.READY_FOR_FITTING,
        )
        self.client.post(
            reverse("atelier:track_order", args=[booked_today_order.tracking_code]),
            {"fitting_date": tomorrow.isoformat(), "fitting_time_slot": Order.FittingSlot.S10_12},
        )
        booked_today_order.refresh_from_db()
        self.assertIsNotNone(booked_today_order.fitting_booked_at)

        # 3. Fitting invite SMS sent TODAY -> must be skipped
        invited_today_order = Order.objects.create(
            atelier=self.atelier,
            customer=self.customer,
            garment_type="پیراهن شب",
            status=Order.Status.READY_FOR_FITTING,
            fitting_date=tomorrow,
            last_fitting_sms_sent_at=timezone.now(),
        )

        out = StringIO()
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            call_command("send_fitting_reminders", stdout=out)
        output = out.getvalue()
        self.assertIn("sent=1", output)
        self.assertIn("skipped_recent=2", output)

        eligible.refresh_from_db()
        booked_today_order.refresh_from_db()
        invited_today_order.refresh_from_db()
        self.atelier.refresh_from_db()

        self.assertIsNotNone(eligible.fitting_reminder_sent_at)
        self.assertIsNone(booked_today_order.fitting_reminder_sent_at)
        self.assertIsNone(invited_today_order.fitting_reminder_sent_at)
        self.assertEqual(self.atelier.current_sms_used, 1)

        # Running again does not resend
        out2 = StringIO()
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            call_command("send_fitting_reminders", stdout=out2)
        self.assertIn("sent=0", out2.getvalue())
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.current_sms_used, 1)


class CustomerEditAndExportTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09126660001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون صادرات",
            phone="09126660001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.c1 = Customer.objects.create(atelier=self.atelier, full_name="مریم اول", phone="09126661111")
        self.c2 = Customer.objects.create(atelier=self.atelier, full_name="مریم دوم", phone="09126662222")
        self.o1 = Order.objects.create(
            atelier=self.atelier, customer=self.c1, garment_type="کت مجلسی", total_price=2_000_000, deposit=500_000
        )

    def test_customer_profile_edit_validation_and_business_csv_export(self):
        self.client.force_login(self.owner)
        url = reverse("atelier:customer_detail", args=[self.c1.public_id])

        # Reject duplicate phone of c2
        resp_dup = self.client.post(
            url, {"full_name": "مریم ویرایش", "phone": "۰۹۱۲۶۶۶۲۲۲۲"}, follow=True
        )
        self.c1.refresh_from_db()
        self.assertEqual(self.c1.phone, "09126661111")
        self.assertIn("مشتری دیگری با این شماره", resp_dup.content.decode("utf-8"))

        # Reject owner's own phone
        resp_own = self.client.post(
            url, {"full_name": "مریم ویرایش", "phone": "09126660001"}, follow=True
        )
        self.c1.refresh_from_db()
        self.assertEqual(self.c1.phone, "09126661111")
        self.assertIn("شماره موبایل خود مزون", resp_own.content.decode("utf-8"))

        # Valid edit updates name and phone
        self.client.post(url, {"full_name": "مریم بهار", "phone": "09126663333", "bust": "94"})
        self.c1.refresh_from_db()
        self.assertEqual(self.c1.full_name, "مریم بهار")
        self.assertEqual(self.c1.phone, "09126663333")

        # CSV export blocked on PRO, allowed on BUSINESS
        export_url = reverse("atelier:orders_export")
        self.assertEqual(self.client.get(export_url).status_code, 403)

        self.atelier.plan = Atelier.Plan.BUSINESS
        self.atelier.save(update_fields=["plan"])
        csv_resp = self.client.get(export_url)
        self.assertEqual(csv_resp.status_code, 200)
        csv_text = csv_resp.content.decode("utf-8-sig")
        self.assertIn(self.o1.tracking_code, csv_text)
        self.assertIn("مریم بهار", csv_text)
        self.assertIn("1500000", csv_text)


class AtelierFinanceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09127770001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون مالی",
            phone="09127770001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.cust = Customer.objects.create(atelier=self.atelier, full_name="سارا مالی", phone="09127771111")
        Order.objects.create(
            atelier=self.atelier,
            customer=self.cust,
            garment_type="مانتو",
            total_price=3_200_000,
            deposit=1_200_000,
        )

    def test_atelier_finance_view_and_permissions(self):
        from .models import AtelierMember

        self.client.force_login(self.owner)
        fin_url = reverse("atelier:atelier_finance")

        # PRO owner sees totals and unpaid orders
        html = self.client.get(fin_url).content.decode("utf-8")
        self.assertIn("3,200,000", html)
        self.assertIn("1,200,000", html)
        self.assertIn("2,000,000", html)
        self.assertIn("سارا مالی", html)

        # STARTER owner sees upgrade prompt instead
        self.atelier.plan = Atelier.Plan.STARTER
        self.atelier.save(update_fields=["plan"])
        starter_html = self.client.get(fin_url).content.decode("utf-8")
        self.assertIn("ارتقا و مشاهده پلن‌ها", starter_html)
        self.assertNotIn("سفارش‌های تسویه‌نشده", starter_html)

        # BUSINESS staff member cannot access finance report
        self.atelier.plan = Atelier.Plan.BUSINESS
        self.atelier.save(update_fields=["plan"])
        staff_user = User.objects.create_user(username="09127772222", password="p2")
        AtelierMember.objects.create(
            atelier=self.atelier, user=staff_user, full_name="خیاط", phone="09127772222"
        )
        self.client.force_login(staff_user)
        self.assertRedirects(self.client.get(fin_url), reverse("atelier:dashboard"))


class OrderStageSafetyTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09128880001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون ایمن",
            phone="09128880001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.cust = Customer.objects.create(atelier=self.atelier, full_name="لیلا", phone="09128881111")
        self.order = Order.objects.create(
            atelier=self.atelier,
            customer=self.cust,
            garment_type="پیراهن",
            status=Order.Status.CUTTING,
        )

    def test_tap_to_confirm_markup_and_prev_status_rollback_without_sms(self):
        self.client.force_login(self.owner)
        orders_html = self.client.get(reverse("atelier:orders_page")).content.decode("utf-8")
        self.assertIn('hx-trigger="confirmed"', orders_html)
        self.assertIn("confirmNextStage(this)", orders_html)
        self.assertIn("بازگشت به ثبت شده", orders_html)

        # Rollback from CUTTING to REGISTERED does not consume SMS
        self.client.post(
            reverse("atelier:update_order_status", args=[self.order.tracking_code]),
            {"status": Order.Status.REGISTERED},
        )
        self.order.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.REGISTERED)
        self.assertEqual(self.atelier.current_sms_used, 0)


class SearchAndHistoryTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(username="hqroot", password="pw", email="")
        self.owner = User.objects.create_user(username="09129990001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون جستجو",
            phone="09129990001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.cust = Customer.objects.create(atelier=self.atelier, full_name="نسترن", phone="09129991111")
        self.order = Order.objects.create(
            atelier=self.atelier, customer=self.cust, garment_type="مانتو کتی"
        )

    def test_search_by_codes_and_measurement_history(self):
        self.client.force_login(self.owner)
        # Search orders by tracking_code
        orders_html = self.client.get(
            reverse("atelier:orders_page"), {"q": self.order.tracking_code}
        ).content.decode("utf-8")
        self.assertIn(self.order.tracking_code, orders_html)
        self.assertIn("مانتو کتی", orders_html)

        # Save two measurements and verify history appears on customer_detail
        detail_url = reverse("atelier:customer_detail", args=[self.cust.public_id])
        self.client.post(detail_url, {"full_name": "نسترن", "phone": "09129991111", "bust": "90"})
        self.client.post(detail_url, {"full_name": "نسترن", "phone": "09129991111", "bust": "94"})
        detail_html = self.client.get(detail_url).content.decode("utf-8")
        self.assertIn("تاریخچه تغییرات اندازه (2)", detail_html)
        self.assertIn(self.cust.public_id, detail_html)

        # Admin & HQ search by tracking_code and public_id
        self.client.force_login(self.superadmin)
        admin_order = self.client.get("/admin/atelier/order/", {"q": self.order.tracking_code})
        self.assertContains(admin_order, self.order.tracking_code)
        admin_cust = self.client.get("/admin/atelier/customer/", {"q": self.cust.public_id})
        self.assertContains(admin_cust, self.cust.public_id)
        admin_atelier = self.client.get("/admin/atelier/atelier/", {"q": self.atelier.public_id})
        self.assertContains(admin_atelier, self.atelier.public_id)

        hq_search = self.client.get(reverse("atelier:hq_atelier_search"), {"q": self.atelier.public_id})
        self.assertContains(hq_search, "مزون جستجو")

        # HQ Support tab lookup by order tracking_code, customer public_id, and atelier public_id
        sup_order = self.client.get(reverse("atelier:hq_home"), {"tab": "support", "q": self.order.tracking_code})
        self.assertContains(sup_order, self.order.tracking_code)
        self.assertContains(sup_order, f"/admin/atelier/order/{self.order.id}/change/")

        # Also works when digits are typed/converted to Persian digits, and only shows Orders section for M-
        fa_code = self.order.tracking_code.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
        sup_fa = self.client.get(reverse("atelier:hq_home"), {"tab": "support", "q": fa_code})
        self.assertContains(sup_fa, self.order.tracking_code)
        self.assertNotContains(sup_fa, "مشتری مطابق")
        self.assertNotContains(sup_fa, "مزونی مطابق")

        sup_cust = self.client.get(reverse("atelier:hq_home"), {"tab": "support", "q": self.cust.public_id})
        self.assertContains(sup_cust, self.cust.public_id)

        sup_atelier = self.client.get(reverse("atelier:hq_home"), {"tab": "support", "q": self.atelier.public_id})
        self.assertContains(sup_atelier, "مزون جستجو")


class CustomerDeleteAndExpiryReminderTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09124440001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون یادآوری اشتراک",
            phone="09124440001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=2),
        )
        self.c_with_order = Customer.objects.create(
            atelier=self.atelier, full_name="با سفارش", phone="09124441111"
        )
        self.c_empty = Customer.objects.create(
            atelier=self.atelier, full_name="بدون سفارش", phone="09124442222"
        )
        Order.objects.create(atelier=self.atelier, customer=self.c_with_order, garment_type="مانتو")

    def test_safe_customer_delete_and_expiry_reminder_command(self):
        from io import StringIO
        from django.core.management import call_command

        self.client.force_login(self.owner)
        # Cannot delete customer with existing order
        resp_block = self.client.post(
            reverse("atelier:delete_customer", args=[self.c_with_order.public_id]),
            follow=True,
        )
        self.assertTrue(Customer.objects.filter(id=self.c_with_order.id).exists())
        self.assertIn("امکان حذف پرونده وجود ندارد", resp_block.content.decode("utf-8"))

        # Can delete customer with zero orders
        resp_ok = self.client.post(
            reverse("atelier:delete_customer", args=[self.c_empty.public_id]),
            follow=True,
        )
        self.assertFalse(Customer.objects.filter(id=self.c_empty.id).exists())
        self.assertIn("حذف شد", resp_ok.content.decode("utf-8"))

        # Expiry reminder sends once within 3 days and does not consume atelier SMS quota
        out = StringIO()
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            call_command("send_expiry_reminders", stdout=out)
        self.assertIn("sent=1", out.getvalue())

        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.expiry_reminder_sent_for, self.atelier.active_until)
        self.assertEqual(self.atelier.current_sms_used, 0)

        # Second run skips already sent
        out2 = StringIO()
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            call_command("send_expiry_reminders", stdout=out2)
        self.assertIn("sent=0", out2.getvalue())
        self.assertIn("skipped_already_sent=1", out2.getvalue())


class OrderWorkflowBranchingTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09123330001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون چرخه",
            phone="09123330001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.cust = Customer.objects.create(atelier=self.atelier, full_name="مژگان", phone="09123331111")

    def test_post_fitting_branches_and_delivery_sms(self):
        self.client.force_login(self.owner)

        # Case A: Fitting -> Immediate Delivery (no SMS sent!)
        o_direct = Order.objects.create(
            atelier=self.atelier, customer=self.cust, garment_type="کت", status=Order.Status.READY_FOR_FITTING
        )
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            self.client.post(
                reverse("atelier:update_order_status", args=[o_direct.tracking_code]),
                {"status": Order.Status.DELIVERED},
            )
        o_direct.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(o_direct.status, Order.Status.DELIVERED)
        self.assertIsNone(o_direct.last_delivery_sms_sent_at)
        self.assertEqual(self.atelier.current_sms_used, 0)

        # Case B: Fitting -> Alteration (no SMS) -> Ready for Delivery (sends delivery SMS) -> Resend
        o_alt = Order.objects.create(
            atelier=self.atelier,
            customer=self.cust,
            garment_type="مانتو مجلسی",
            status=Order.Status.READY_FOR_FITTING,
            total_price=3_000_000,
            deposit=1_000_000,
        )
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            self.client.post(
                reverse("atelier:update_order_status", args=[o_alt.tracking_code]),
                {"status": Order.Status.ALTERATION},
            )
        o_alt.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(o_alt.status, Order.Status.ALTERATION)
        self.assertEqual(self.atelier.current_sms_used, 0)

        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            self.client.post(
                reverse("atelier:update_order_status", args=[o_alt.tracking_code]),
                {"status": Order.Status.READY_FOR_DELIVERY},
            )
        o_alt.refresh_from_db()
        self.atelier.refresh_from_db()
        self.assertEqual(o_alt.status, Order.Status.READY_FOR_DELIVERY)
        self.assertIsNotNone(o_alt.last_delivery_sms_sent_at)
        self.assertEqual(self.atelier.current_sms_used, 1)

        # Immediate resend is blocked by cooldown so SMS credit is not wasted
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            cooldown_resp = self.client.post(
                reverse("atelier:send_delivery_sms", args=[o_alt.tracking_code])
            )
        self.assertContains(cooldown_resp, "به‌تازگی ارسال شده")
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.current_sms_used, 1)

        # Once cooldown passes, 1-click resend succeeds and consumes 1 SMS
        o_alt.last_delivery_sms_sent_at = timezone.now() - timedelta(minutes=10)
        o_alt.save(update_fields=["last_delivery_sms_sent_at"])
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            resend_resp = self.client.post(
                reverse("atelier:send_delivery_sms", args=[o_alt.tracking_code])
            )
        self.assertContains(resend_resp, "مجدداً ارسال شد")
        self.atelier.refresh_from_db()
        self.assertEqual(self.atelier.current_sms_used, 2)


class SecurityHardeningTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09121230001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون امن",
            phone="09121230001",
            plan=Atelier.Plan.BUSINESS,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )

    def test_measurement_parsing_resilience_and_staff_restrictions(self):
        from decimal import Decimal
        from .models import AtelierMember

        self.client.force_login(self.owner)
        # Persian digits & invalid measurement values must not 500
        resp = self.client.post(
            reverse("atelier:create_customer"),
            {
                "full_name": "مهسا",
                "phone": "09121234567",
                "bust": "۹۴٫۵",
                "waist": "abc",
                "hip": "999999",
            },
        )
        self.assertEqual(resp.status_code, 302)
        cust = Customer.objects.get(atelier=self.atelier, phone="09121234567")
        m = cust.measurements.first()
        self.assertEqual(m.bust, Decimal("94.5"))
        self.assertIsNone(m.waist)
        self.assertIsNone(m.hip)

        # Staff member cannot export CSV or probe promo codes
        staff = User.objects.create_user(username="09121230002", password="p2")
        AtelierMember.objects.create(
            atelier=self.atelier, user=staff, full_name="خیاط", phone="09121230002"
        )
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("atelier:orders_export")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("atelier:validate_promo_code"), {"code": "VIP"}).status_code,
            403,
        )


class MarketingCampaignTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(username="hqmkt", password="pw", email="")
        self.owner1 = User.objects.create_user(username="09121000001", password="p1")
        self.owner2 = User.objects.create_user(username="09121000002", password="p2")
        Atelier.objects.create(owner=self.owner1, name="مزون یک", phone="09121000001", plan=Atelier.Plan.TRIAL)
        Atelier.objects.create(
            owner=self.owner2,
            name="مزون دو",
            phone="09121000002",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=20),
        )

    def test_marketing_banks_bulk_import_and_campaign_send(self):
        from .models import MarketingCampaign, MarketingContactList

        # Non-superuser cannot access marketing endpoints
        self.client.force_login(self.owner1)
        self.assertEqual(self.client.get(reverse("atelier:hq_home"), {"tab": "marketing"}).status_code, 403)

        self.client.force_login(self.superadmin)
        # 1. Create custom bank & bulk import (with duplicates, Persian digits, name, invalid)
        self.client.post(reverse("atelier:hq_marketing_list_create"), {"name": "مزون‌های همدان"})
        lst = MarketingContactList.objects.get(name="مزون‌های همدان")
        imp_resp = self.client.post(
            reverse("atelier:hq_marketing_import"),
            {
                "list_id": lst.id,
                "raw_numbers": "09181112233\nسارا,۰۹۱۸۴۴۴۵۵۶۶\n09181112233\ninvalid123",
            },
        )
        self.assertContains(imp_resp, "2 شماره جدید، 1 تکراری، 1 نامعتبر")
        self.assertEqual(lst.contacts.count(), 2)

        # 2. Send campaign to built-in all_ateliers bank
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            camp1 = self.client.post(
                reverse("atelier:hq_marketing_send"),
                {
                    "title": "تخفیف پاییزه مزون‌ها",
                    "target": "all_ateliers",
                    "message": "کد تخفیف VIP30 فعال شد.",
                },
            )
        self.assertContains(camp1, "موفق: 2")
        c_obj = MarketingCampaign.objects.get(title="تخفیف پاییزه مزون‌ها")
        self.assertEqual(c_obj.total_recipients, 2)
        self.assertEqual(c_obj.sent_count, 2)

        # 3. Send campaign to custom list
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            camp2 = self.client.post(
                reverse("atelier:hq_marketing_send"),
                {
                    "title": "کمپین همدان",
                    "target": f"list:{lst.id}",
                    "message": "دعوت به تست رایگان ماسورین",
                },
            )
        self.assertContains(camp2, "موفق: 2")
        self.assertEqual(MarketingCampaign.objects.count(), 2)

    def test_campaign_attribution_referral_and_inapp_banner(self):
        from .models import MarketingBanner, OTPCode

        ref_atelier = Atelier.objects.get(phone="09121000001")

        # 1. Visit landing with ?ref=hamedan-bouali and submit consultation
        self.client.get(reverse("atelier:landing"), {"ref": "hamedan-bouali"})
        self.client.post(reverse("atelier:consultation"), {"phone": "09187778899"})
        lead = ConsultationRequest.objects.get(phone="09187778899")
        self.assertEqual(lead.acquisition_source, "hamedan-bouali")

        # 2. Register a new atelier via referral ?ref=<ref_atelier.public_id>
        self.client.get(reverse("atelier:register"), {"ref": ref_atelier.public_id})
        with override_settings(DEBUG=True, SMS_PROVIDER=""), patch(
            "atelier.views.send_otp_sms", return_value=(True, "dev")
        ) as mock_sms:
            self.client.post(
                reverse("atelier:register_send_otp"),
                {
                    "atelier_name": "مزون معرفی‌شده",
                    "owner_name": "مهناز",
                    "phone": "09182223344",
                    "password": "84927153",
                },
            )
            sent_code = mock_sms.call_args[0][1]
            self.client.post(reverse("atelier:register_verify_otp"), {"code": sent_code})

        new_at = Atelier.objects.get(phone="09182223344")
        self.assertEqual(new_at.acquisition_source, ref_atelier.public_id)
        self.assertEqual(new_at.referred_by, ref_atelier)

        # 3. Superuser creates a trial-only in-app banner and views Marketing Center
        self.client.force_login(self.superadmin)
        self.client.post(
            reverse("atelier:hq_marketing_banner_create"),
            {
                "title": "تخفیف ویژه آزمایشی",
                "message": "فقط امروز با کد VIP30 ارتقا دهید.",
                "target_audience": MarketingBanner.TargetAudience.TRIAL,
                "cta_label": "مشاهده پلن‌ها",
                "cta_url": "/dashboard/subscription/",
            },
        )
        mkt_html = self.client.get(reverse("atelier:hq_home"), {"tab": "marketing"}).content.decode("utf-8")
        self.assertIn("hamedan-bouali", mkt_html)
        self.assertIn("مزون یک", mkt_html)
        self.assertIn("تخفیف ویژه آزمایشی", mkt_html)

        # Trial atelier sees banner on dashboard; PRO atelier does not
        self.client.force_login(self.owner1)
        self.assertIn("تخفیف ویژه آزمایشی", self.client.get(reverse("atelier:dashboard")).content.decode("utf-8"))
        self.client.force_login(self.owner2)
        self.assertNotIn("تخفیف ویژه آزمایشی", self.client.get(reverse("atelier:dashboard")).content.decode("utf-8"))


class SEOAndCrawlTests(TestCase):
    def test_robots_sitemap_meta_tags_and_json_ld(self):
        robots = self.client.get(reverse("atelier:robots_txt"))
        self.assertEqual(robots.status_code, 200)
        self.assertIn("Disallow: /dashboard/", robots.content.decode("utf-8"))
        self.assertIn("Disallow: /hq/", robots.content.decode("utf-8"))
        self.assertIn("Disallow: /auth/", robots.content.decode("utf-8"))
        self.assertIn("Sitemap:", robots.content.decode("utf-8"))

        sitemap = self.client.get(reverse("atelier:sitemap_xml"))
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn("<urlset", sitemap.content.decode("utf-8"))
        self.assertIn("/register/", sitemap.content.decode("utf-8"))

        # Landing page has clean canonical (without ?ref=), index/follow, OG, and JSON-LD
        land_html = self.client.get(reverse("atelier:landing"), {"ref": "seo-test"}).content.decode("utf-8")
        self.assertIn('<meta name="robots" content="index, follow">', land_html)
        self.assertIn('<meta property="og:title"', land_html)
        self.assertIn('<meta property="og:image"', land_html)
        self.assertIn('<meta name="twitter:image"', land_html)
        self.assertIn('"@type": "Organization"', land_html)
        self.assertIn('"@type": "WebSite"', land_html)
        self.assertIn("SoftwareApplication", land_html)
        self.assertIn("FAQPage", land_html)
        self.assertIn("<main>", land_html)
        self.assertIn("</main>", land_html)
        self.assertNotIn("<h4>", land_html)
        self.assertNotIn("?ref=seo-test", land_html)

        # Login & Register pages have unique titles and exactly one <h1>
        login_html = self.client.get(reverse("atelier:login")).content.decode("utf-8")
        reg_html = self.client.get(reverse("atelier:register")).content.decode("utf-8")
        self.assertEqual(login_html.count("<h1>"), 1)
        self.assertEqual(reg_html.count("<h1>"), 1)
        self.assertIn("ورود به پنل مزون", login_html)
        self.assertIn("ثبت‌نام رایگان مزون", reg_html)

        # Private pages have noindex
        owner = User.objects.create_user(username="09120009999", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون سئو", phone="09120009999")
        cust = Customer.objects.create(atelier=atelier, full_name="مشتری", phone="09120008888")
        order = Order.objects.create(atelier=atelier, customer=cust, garment_type="کت")

        track_html = self.client.get(reverse("atelier:track_order", args=[order.tracking_code])).content.decode("utf-8")
        self.assertIn("noindex, nofollow", track_html)

        self.client.force_login(owner)
        dash_html = self.client.get(reverse("atelier:dashboard")).content.decode("utf-8")
        self.assertIn("noindex, nofollow", dash_html)
        self.assertIn("mobile-bottom-nav", dash_html)
        self.assertIn("mobile-more-sheet", dash_html)


class OrdersFilterDrawerTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09123210001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون فیلتر",
            phone="09123210001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.cust = Customer.objects.create(atelier=self.atelier, full_name="زهرا", phone="09123211111")
        today = timezone.localdate()
        self.o_near = Order.objects.create(
            atelier=self.atelier,
            customer=self.cust,
            garment_type="مانتو نزدیک",
            fitting_date=today + timedelta(days=2),
        )
        self.o_far = Order.objects.create(
            atelier=self.atelier,
            customer=self.cust,
            garment_type="مانتو دور",
            fitting_date=today + timedelta(days=20),
        )

    def test_orders_page_filter_drawer_counts_and_date_range(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()

        page_html = self.client.get(reverse("atelier:orders_page")).content.decode("utf-8")
        self.assertIn("همه مراحل (2)", page_html)
        self.assertIn("فیلترها", page_html)

        # Filter by fitting_date range -> only o_near matches
        filtered = self.client.get(
            reverse("atelier:orders_page"),
            {
                "date_field": "fitting",
                "date_from": (today + timedelta(days=1)).isoformat(),
                "date_to": (today + timedelta(days=5)).isoformat(),
            },
        ).content.decode("utf-8")
        self.assertIn("مانتو نزدیک", filtered)
        self.assertNotIn("مانتو دور", filtered)


class SmsIrDispatchTests(TestCase):
    def test_smsir_all_templates_payloads(self):
        import json
        from unittest.mock import MagicMock, patch
        from .sms import (
            send_delivery_ready_sms,
            send_expiry_reminder_sms,
            send_fitting_sms,
            send_marketing_sms,
            send_otp_sms,
            send_subscription_sms,
        )

        captured = []

        def fake_urlopen(req, timeout=10):
            captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            resp = MagicMock()
            resp.read.return_value = json.dumps({"status": 1, "message": "ok"}).encode("utf-8")
            resp.__enter__.return_value = resp
            return resp

        with override_settings(
            SMS_PROVIDER="smsir",
            SMSIR_API_KEY="test-key",
            SMSIR_TEMPLATE_ID="101",
            SMSIR_FITTING_TEMPLATE_ID="102",
            SMSIR_FITTING_REMINDER_TEMPLATE_ID="103",
            SMSIR_SUB_TEMPLATE_ID="104",
            SMSIR_EXPIRY_TEMPLATE_ID="105",
            SMSIR_DELIVERY_TEMPLATE_ID="106",
            SMSIR_LINE_NUMBER="30007732",
        ), patch("atelier.sms.urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertTrue(send_otp_sms("09121112233", "54321")[0])
            self.assertTrue(
                send_fitting_sms(
                    "09121112233", "سارا", "مزون تست", "مانتو", tracking_url="https://masoorin.ir/track/M-1/"
                )[0]
            )
            self.assertTrue(
                send_fitting_sms(
                    "09121112233",
                    "سارا",
                    "مزون تست",
                    "مانتو",
                    fitting_date_jalali="1405/09/25",
                    fitting_slot_display="۱۶:۰۰ تا ۱۸:۰۰",
                    tracking_url="https://masoorin.ir/track/M-1/",
                    is_reminder=True,
                )[0]
            )
            self.assertTrue(send_subscription_sms("09121112233", "مزون تست", "پلن حرفه‌ای", "ماهانه", 790000, "1405/10/20", "REF-1")[0])
            self.assertTrue(send_expiry_reminder_sms("09121112233", "مزون تست", 2, is_trial=False)[0])
            self.assertTrue(send_delivery_ready_sms("09121112233", "سارا", "مزون تست", "مانتو", 500000, "https://masoorin.ir/track/M-1/")[0])
            self.assertTrue(send_marketing_sms("09121112233", "کد تخفیف VIP30")[0])

        self.assertEqual(len(captured), 7)
        # Verify fitting invite sends Link (not Date)
        invite_params = {p["name"]: p["value"] for p in captured[1][1]["parameters"]}
        self.assertEqual(invite_params["Link"], "https://masoorin.ir/track/M-1/")
        self.assertNotIn("Date", invite_params)
        # Verify 24h reminder sends Date + Link
        rem_params = {p["name"]: p["value"] for p in captured[2][1]["parameters"]}
        self.assertIn("1405/09/25", rem_params["Date"])
        self.assertEqual(rem_params["Link"], "https://masoorin.ir/track/M-1/")
        # Verify bulk marketing hits /v1/send/bulk
        self.assertEqual(captured[6][0], "https://api.sms.ir/v1/send/bulk")


class RateLimitAndErrorPagesTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        from .models import PlatformSettings

        cache.clear()

    def test_custom_404_and_500_pages(self):
        from django.test import RequestFactory
        from .views import custom_404, custom_500

        rf = RequestFactory()
        resp_404 = custom_404(rf.get("/nonexistent-page-xyz/"))
        self.assertEqual(resp_404.status_code, 404)
        body_404 = resp_404.content.decode("utf-8")
        self.assertIn("۴۰۴", body_404)
        self.assertIn("این صفحه در مزون پیدا نشد!", body_404)

        resp_500 = custom_500(rf.get("/"))
        self.assertEqual(resp_500.status_code, 500)
        body_500 = resp_500.content.decode("utf-8")
        self.assertIn("۵۰۰", body_500)
        self.assertIn("اختلال موقتی در پردازش درخواست", body_500)

    def test_otp_send_cooldown_and_verify_bruteforce_lock(self):
        from django.test import override_settings
        from .models import OTPCode

        payload = {
            "atelier_name": "مزون تست محدودیت",
            "owner_name": "سارا",
            "phone": "09127778899",
            "password": "84927153",
        }
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            r1 = self.client.post(reverse("atelier:register_send_otp"), payload)
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(OTPCode.objects.filter(phone="09127778899").count(), 1)

            # Second send within 60s is blocked
            r2 = self.client.post(reverse("atelier:register_send_otp"), payload)
            self.assertIn("صبر کنید", r2.content.decode("utf-8"))
            self.assertEqual(OTPCode.objects.filter(phone="09127778899").count(), 1)

            # 5 wrong verification attempts invalidate the OTP
            for _ in range(5):
                rv = self.client.post(reverse("atelier:register_verify_otp"), {"code": "00000"})
            self.assertIn("کد جدید دریافت کنید", rv.content.decode("utf-8"))
            self.assertFalse(OTPCode.objects.filter(phone="09127778899", is_used=False).exists())

    def test_consultation_and_login_rate_limits(self):
        c1 = self.client.post(reverse("atelier:consultation"), {"phone": "09126665544"})
        c2 = self.client.post(reverse("atelier:consultation"), {"phone": "09126665544"})
        c3 = self.client.post(reverse("atelier:consultation"), {"phone": "09126665544"})
        self.assertIn("شماره شما ثبت شد", c1.content.decode("utf-8"))
        self.assertIn("شماره شما ثبت شد", c2.content.decode("utf-8"))
        self.assertIn("قبلاً ثبت شده است", c3.content.decode("utf-8"))

        for _ in range(12):
            self.client.post(reverse("atelier:login_submit"), {"phone": "09120001111", "password": "wrong"})
        blocked = self.client.post(reverse("atelier:login_submit"), {"phone": "09120001111", "password": "wrong"})
        self.assertIn("تلاش‌های ناموفق زیاد بوده است", blocked.content.decode("utf-8"))


class PWATests(TestCase):
    def test_manifest_sw_pwa_start_and_vip_exclusion(self):
        man = self.client.get(reverse("atelier:manifest_json"))
        self.assertEqual(man.status_code, 200)
        self.assertIn("application/manifest+json", man["Content-Type"])
        data = man.json()
        self.assertEqual(data["start_url"], "/pwa-start/")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(len(data["icons"]), 4)
        purposes = {ic["purpose"] for ic in data["icons"]}
        self.assertEqual(purposes, {"any", "maskable"})

        sw = self.client.get(reverse("atelier:service_worker"))
        self.assertEqual(sw.status_code, 200)
        self.assertIn("javascript", sw["Content-Type"])
        self.assertRegex(sw.content.decode("utf-8"), r"masoorin-pwa-v\d+")

        robots = self.client.get(reverse("atelier:robots_txt"))
        self.assertIn("Disallow: /pwa-start/", robots.content.decode("utf-8"))

        # Anonymous user on /pwa-start/ -> landing
        r_anon = self.client.get(reverse("atelier:pwa_start"))
        self.assertEqual(r_anon.status_code, 302)
        self.assertEqual(r_anon["Location"], reverse("atelier:landing"))

        # Landing includes PWA manifest & SW
        land_html = self.client.get(reverse("atelier:landing")).content.decode("utf-8")
        self.assertIn('rel="manifest"', land_html)
        self.assertIn("serviceWorker.register", land_html)

        # Authenticated user on /pwa-start/ -> dashboard
        owner = User.objects.create_user(username="09120007777", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون PWA", phone="09120007777")
        cust = Customer.objects.create(atelier=atelier, full_name="مشتری", phone="09120006666")
        order = Order.objects.create(atelier=atelier, customer=cust, garment_type="مانتو")

        self.client.force_login(owner)
        r_auth = self.client.get(reverse("atelier:pwa_start"))
        self.assertEqual(r_auth.status_code, 302)
        self.assertEqual(r_auth["Location"], reverse("atelier:dashboard"))

        # VIP customer tracking portal must NOT include PWA manifest or SW
        track_html = self.client.get(reverse("atelier:track_order", args=[order.tracking_code])).content.decode("utf-8")
        self.assertNotIn('rel="manifest"', track_html)
        self.assertNotIn("serviceWorker.register", track_html)


class AccountAndExportTests(TestCase):
    def test_change_password_and_customers_csv_export(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import Measurement

        owner = User.objects.create_user(username="09128889900", password="oldpassword1")
        atelier = Atelier.objects.create(
            owner=owner,
            name="مزون پگاه",
            phone="09128889900",
            plan=Atelier.Plan.STARTER,
            subscription_ends_at=timezone.now() + timedelta(days=10),
        )
        cust = Customer.objects.create(atelier=atelier, full_name="زهرا نوری", phone="09121110022")
        Measurement.objects.create(customer=cust, bust=94, waist=76)

        self.client.force_login(owner)

        # Starter plan cannot export customers CSV
        r_forbidden = self.client.get(reverse("atelier:customers_export"))
        self.assertEqual(r_forbidden.status_code, 403)

        # Business plan can export customers CSV with BOM & measurements
        atelier.plan = Atelier.Plan.BUSINESS
        atelier.save(update_fields=["plan"])
        r_csv = self.client.get(reverse("atelier:customers_export"))
        self.assertEqual(r_csv.status_code, 200)
        csv_text = r_csv.content.decode("utf-8-sig")
        self.assertIn("زهرا نوری", csv_text)
        self.assertIn("09121110022", csv_text)
        self.assertIn("94", csv_text)

        # Wrong current password does not change password
        self.client.post(
            reverse("atelier:change_password"),
            {"current_password": "wrong", "new_password": "newpassword1", "confirm_password": "newpassword1"},
        )
        owner.refresh_from_db()
        self.assertTrue(owner.check_password("oldpassword1"))

        # Valid change updates password and keeps user authenticated
        r_ok = self.client.post(
            reverse("atelier:change_password"),
            {"current_password": "oldpassword1", "new_password": "newpassword1", "confirm_password": "newpassword1"},
        )
        self.assertEqual(r_ok.status_code, 302)
        owner.refresh_from_db()
        self.assertTrue(owner.check_password("newpassword1"))
        self.assertIn("_auth_user_id", self.client.session)


class CardToCardPaymentTests(TestCase):
    def test_full_card_to_card_checkout_sms_alert_and_hq_approval(self):
        from unittest.mock import patch
        from django.test import override_settings
        from .gateways import get_active_gateway_name
        from .models import PlatformSettings, SubscriptionPayment

        admin_user = User.objects.create_superuser(username="admin_c2c", password="pw", email="")
        self.client.force_login(admin_user)
        r_cfg = self.client.post(
            reverse("atelier:hq_save_card_settings"),
            {
                "card_number": "6037-9975-0000-1234",
                "card_holder_name": "محمدحسین خادمی",
                "bank_name": "بانک ملی",
                "admin_notify_phone": "09129998877",
            },
        )
        self.assertEqual(r_cfg.status_code, 200)
        cfg = PlatformSettings.get_solo()
        self.assertEqual(cfg.card_number, "6037997500001234")
        self.assertEqual(cfg.admin_notify_phone, "09129998877")
        with override_settings(PAYMENT_GATEWAY=""):
            self.assertEqual(get_active_gateway_name(), "card_to_card")

        owner = User.objects.create_user(username="09123334455", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون کارت", phone="09123334455")
        self.client.force_login(owner)

        with override_settings(PAYMENT_GATEWAY=""):
            r_chk = self.client.post(
                reverse("atelier:subscription_checkout"),
                {"plan": Atelier.Plan.PRO, "billing_cycle": "monthly"},
            )
            self.assertEqual(r_chk.status_code, 302)
            self.assertIn("/dashboard/subscription/card-pay/C2C-", r_chk["Location"])

            pay = SubscriptionPayment.objects.get(atelier=atelier)
            self.assertEqual(pay.gateway, "card_to_card")

            r_page = self.client.get(r_chk["Location"])
            self.assertEqual(r_page.status_code, 200)
            self.assertIn("6037-9975-0000-1234", r_page.content.decode("utf-8"))
            self.assertIn("محمدحسین خادمی", r_page.content.decode("utf-8"))

            with patch("atelier.views.send_admin_payment_alert_sms", return_value=(True, "dev")) as mock_sms:
                r_sub = self.client.post(
                    reverse("atelier:card_payment_submit", args=[pay.authority]),
                    {"receipt_note": "پیگیری 987654"},
                )
            self.assertEqual(r_sub.status_code, 302)
            self.assertIn("status=review", r_sub["Location"])
            mock_sms.assert_called_once()
            self.assertEqual(mock_sms.call_args[0][0], "09129998877")

        pay.refresh_from_db()
        self.assertEqual(pay.status, SubscriptionPayment.Status.WAITING_REVIEW)
        self.assertEqual(pay.receipt_note, "پیگیری 987654")

        # HQ approves payment -> plan upgrades and payment marked PAID
        self.client.force_login(admin_user)
        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            r_app = self.client.post(reverse("atelier:hq_payment_approve", args=[pay.id]), {"ref_id": ""})
        self.assertEqual(r_app.status_code, 200)
        pay.refresh_from_db()
        atelier.refresh_from_db()
        self.assertEqual(pay.status, SubscriptionPayment.Status.PAID)
        self.assertEqual(pay.ref_id, "پیگیری 987654")
        self.assertEqual(atelier.plan, Atelier.Plan.PRO)

    def test_abandoned_pending_payment_expires_dedups_and_cancels(self):
        from datetime import timedelta
        from django.test import override_settings
        from django.utils import timezone
        from .models import PlatformSettings, SubscriptionPayment

        PlatformSettings.objects.update_or_create(
            pk=1, defaults={"card_number": "6037997500001234", "card_holder_name": "تست"}
        )
        owner = User.objects.create_user(username="09123338899", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون انصراف", phone="09123338899")
        self.client.force_login(owner)

        with override_settings(PAYMENT_GATEWAY=""):
            # Old stale pending payment (>30m) auto-expires on subscription page load
            stale = SubscriptionPayment.objects.create(
                atelier=atelier,
                plan=Atelier.Plan.STARTER,
                amount=490000,
                gateway="card_to_card",
                authority="C2C-STALE1",
                status=SubscriptionPayment.Status.PENDING,
            )
            SubscriptionPayment.objects.filter(pk=stale.pk).update(
                created_at=timezone.now() - timedelta(minutes=35)
            )
            self.client.get(reverse("atelier:subscription_page"))
            stale.refresh_from_db()
            self.assertEqual(stale.status, SubscriptionPayment.Status.FAILED)

            # Creating a second checkout closes the first pending payment
            self.client.post(reverse("atelier:subscription_checkout"), {"sms_pack": "pack_50"})
            p1 = SubscriptionPayment.objects.get(atelier=atelier, sms_pack_key="pack_50")
            self.client.post(reverse("atelier:subscription_checkout"), {"sms_pack": "pack_100"})
            p1.refresh_from_db()
            p2 = SubscriptionPayment.objects.get(atelier=atelier, sms_pack_key="pack_100")
            self.assertEqual(p1.status, SubscriptionPayment.Status.FAILED)
            self.assertEqual(p2.status, SubscriptionPayment.Status.PENDING)

            # Explicit cancel closes the pending payment
            r_cancel = self.client.post(reverse("atelier:card_payment_cancel", args=[p2.authority]))
            self.assertEqual(r_cancel.status_code, 302)
            p2.refresh_from_db()
            self.assertEqual(p2.status, SubscriptionPayment.Status.FAILED)


class CustomerOrderFrictionTests(TestCase):
    def test_save_customer_and_open_order_plus_direct_order_from_profile(self):
        owner = User.objects.create_user(username="09125550101", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون جریان کار", phone="09125550101")
        self.client.force_login(owner)

        # 1. Save customer with next_action=create_order -> redirects to dashboard?open_order_for=...
        r_cust = self.client.post(
            reverse("atelier:create_customer"),
            {
                "full_name": "الهام رضایی",
                "phone": "09125550202",
                "bust": "92",
                "next_action": "create_order",
            },
        )
        self.assertEqual(r_cust.status_code, 302)
        cust = Customer.objects.get(atelier=atelier, phone="09125550202")
        self.assertIn(f"open_order_for={cust.public_id}", r_cust["Location"])

        r_dash = self.client.get(r_cust["Location"])
        self.assertEqual(r_dash.status_code, 200)
        dash_html = r_dash.content.decode("utf-8")
        self.assertIn(f'value="{cust.id}"', dash_html)
        self.assertIn("openModal('modal-order')", dash_html)

        # 2. Returning customer profile has direct "+ ثبت سفارش جدید" modal & returns to profile
        profile_url = reverse("atelier:customer_detail", args=[cust.public_id])
        r_prof = self.client.get(profile_url)
        self.assertEqual(r_prof.status_code, 200)
        prof_html = r_prof.content.decode("utf-8")
        self.assertIn("openNewOrderForCustomer()", prof_html)
        self.assertIn("ثبت سفارش جدید برای الهام رضایی", prof_html)

        r_ord = self.client.post(
            reverse("atelier:create_order"),
            {
                "customer_id": cust.id,
                "garment_type": "مانتو کتی",
                "total_price": "3,200,000",
                "next_url": profile_url,
            },
        )
        self.assertEqual(r_ord.status_code, 302)
        self.assertEqual(r_ord["Location"], profile_url)
        self.assertTrue(Order.objects.filter(atelier=atelier, customer=cust, garment_type="مانتو کتی").exists())


class HQSystemControlsTests(TestCase):
    def test_waiting_payment_badge_test_sms_and_reminder_runner(self):
        from django.test import override_settings
        from .models import SubscriptionPayment

        admin_user = User.objects.create_superuser(username="admin_sys", password="pw", email="")
        owner = User.objects.create_user(username="09124445566", password="pw")
        atelier = Atelier.objects.create(owner=owner, name="مزون سیستم", phone="09124445566")
        SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=Atelier.Plan.PRO,
            amount=790000,
            gateway="card_to_card",
            status=SubscriptionPayment.Status.WAITING_REVIEW,
            receipt_note="123456",
        )

        self.client.force_login(admin_user)
        r_ov = self.client.get(reverse("atelier:hq_home"))
        self.assertEqual(r_ov.status_code, 200)
        ov_html = r_ov.content.decode("utf-8")
        self.assertIn("فیش کارت‌به‌کارت", ov_html)
        self.assertIn("hq-nav-badge is-alert", ov_html)

        with override_settings(DEBUG=True, SMS_PROVIDER=""):
            r_sms = self.client.post(reverse("atelier:hq_test_sms"), {"phone": "09124445566"})
            self.assertEqual(r_sms.status_code, 200)
            self.assertIn("پیامک تست به 09124445566 ارسال شد", r_sms.content.decode("utf-8"))

        r_fit = self.client.post(reverse("atelier:hq_run_reminders"), {"kind": "fitting", "dry_run": "1"})
        self.assertEqual(r_fit.status_code, 200)
        self.assertIn("یادآور نوبت پرو فردا", r_fit.content.decode("utf-8"))

        r_exp = self.client.post(reverse("atelier:hq_run_reminders"), {"kind": "expiry", "dry_run": "1"})
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn("یادآور انقضای اشتراک", r_exp.content.decode("utf-8"))


class HQAtelierDetailControlsTests(TestCase):
    def test_notes_team_list_plan_update_and_temp_password_in_detail(self):
        from .models import AtelierMember

        admin_user = User.objects.create_superuser(username="admin_dtl", password="pw", email="")
        owner = User.objects.create_user(username="09127770011", password="oldpw123")
        atelier = Atelier.objects.create(owner=owner, name="مزون پرونده", phone="09127770011")
        staff_user = User.objects.create_user(username="09127770022", password="pw")
        AtelierMember.objects.create(
            atelier=atelier,
            user=staff_user,
            full_name="زهرا خیاط",
            phone="09127770022",
            role=AtelierMember.Role.TAILOR,
        )

        self.client.force_login(admin_user)

        # Detail page displays team member
        r_det = self.client.get(reverse("atelier:hq_atelier_detail", args=[atelier.public_id]))
        self.assertEqual(r_det.status_code, 200)
        self.assertIn("زهرا خیاط", r_det.content.decode("utf-8"))

        # Save private admin notes
        r_notes = self.client.post(
            reverse("atelier:hq_atelier_save_notes", args=[atelier.public_id]),
            {"admin_notes": "تماس گرفته شد؛ هفته آینده تمدید می‌کند."},
        )
        self.assertEqual(r_notes.status_code, 200)
        atelier.refresh_from_db()
        self.assertEqual(atelier.admin_notes, "تماس گرفته شد؛ هفته آینده تمدید می‌کند.")

        # Quick update from detail page (return_to=detail)
        r_upd = self.client.post(
            reverse("atelier:hq_atelier_update", args=[atelier.public_id]),
            {"return_to": "detail", "quick_action": "add_50_sms"},
        )
        self.assertEqual(r_upd.status_code, 200)
        atelier.refresh_from_db()
        self.assertEqual(atelier.extra_sms_balance, 50)

        # Reset owner temporary password from detail page
        r_pw = self.client.post(
            reverse("atelier:hq_atelier_reset_password", args=[atelier.public_id]),
            {"new_password": "M-TEMP99"},
        )
        self.assertEqual(r_pw.status_code, 200)
        self.assertIn("M-TEMP99", r_pw.content.decode("utf-8"))
        owner.refresh_from_db()
        self.assertTrue(owner.check_password("M-TEMP99"))


class HQAnalyticsExportAndNotesTests(TestCase):
    def test_monthly_revenue_csv_exports_churn_risk_and_consultation_note(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import ConsultationRequest, SubscriptionPayment

        admin_user = User.objects.create_superuser(username="admin_exp", password="pw", email="")
        owner = User.objects.create_user(username="09128881122", password="pw")
        atelier = Atelier.objects.create(
            owner=owner,
            name="مزون ریزش",
            phone="09128881122",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=4),
        )
        SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=Atelier.Plan.PRO,
            amount=790000,
            status=SubscriptionPayment.Status.PAID,
            paid_at=timezone.now(),
        )
        lead = ConsultationRequest.objects.create(phone="09123339988")

        self.client.force_login(admin_user)

        r_pay = self.client.get(reverse("atelier:hq_home") + "?tab=payments")
        self.assertEqual(r_pay.status_code, 200)
        self.assertIn("روند درآمد ۶ ماه اخیر پلتفرم", r_pay.content.decode("utf-8"))

        r_csv_p = self.client.get(reverse("atelier:hq_export_payments_csv"))
        self.assertEqual(r_csv_p.status_code, 200)
        self.assertIn("مزون ریزش", r_csv_p.content.decode("utf-8-sig"))

        r_csv_a = self.client.get(reverse("atelier:hq_export_ateliers_csv"))
        self.assertEqual(r_csv_a.status_code, 200)
        self.assertIn("مزون ریزش", r_csv_a.content.decode("utf-8-sig"))

        r_mkt = self.client.get(reverse("atelier:hq_home") + "?tab=marketing")
        self.assertEqual(r_mkt.status_code, 200)
        self.assertIn("مزون‌های در آستانه ریزش", r_mkt.content.decode("utf-8"))

        r_note = self.client.post(
            reverse("atelier:hq_consultation_save_note", args=[lead.id]),
            {"admin_notes": "فردا ساعت ۱۰ تماس مجدد"},
        )
        self.assertEqual(r_note.status_code, 200)
        lead.refresh_from_db()
        self.assertEqual(lead.admin_notes, "فردا ساعت ۱۰ تماس مجدد")


class WeeklyScheduleTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="09127770001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون برنامه",
            phone="09127770001",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.other_owner = User.objects.create_user(username="09127770002", password="p2")
        self.other_atelier = Atelier.objects.create(
            owner=self.other_owner,
            name="مزون دیگر",
            phone="09127770002",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.c1 = Customer.objects.create(atelier=self.atelier, full_name="بهاره امروز", phone="09127771111")
        self.c2 = Customer.objects.create(atelier=self.atelier, full_name="سحر فردا", phone="09127772222")
        self.c3 = Customer.objects.create(atelier=self.atelier, full_name="مینا پس‌فردا", phone="09127773333")
        self.other_cust = Customer.objects.create(atelier=self.other_atelier, full_name="مشتری مزون دیگر", phone="09127774444")

        today = timezone.localdate()
        # Today: two fittings in reverse creation order to verify slot sorting (10-12 before 16-18)
        self.o_today_late = Order.objects.create(
            atelier=self.atelier,
            customer=self.c1,
            garment_type="کت مجلسی",
            status=Order.Status.READY_FOR_FITTING,
            fitting_date=today,
            fitting_time_slot=Order.FittingSlot.S16_18,
            total_price=3000000,
            deposit=1000000,
        )
        self.o_today_early = Order.objects.create(
            atelier=self.atelier,
            customer=self.c2,
            garment_type="مانتو کتی",
            status=Order.Status.SEWING,
            fitting_date=today,
            fitting_time_slot=Order.FittingSlot.S10_12,
        )
        # Tomorrow: one delivery
        self.o_tomorrow_delivery = Order.objects.create(
            atelier=self.atelier,
            customer=self.c2,
            garment_type="پیراهن شب",
            status=Order.Status.READY_FOR_DELIVERY,
            delivery_date=today + timedelta(days=1),
            total_price=5000000,
            deposit=2000000,
        )
        # Day after tomorrow: delivered order should NOT appear
        self.o_delivered = Order.objects.create(
            atelier=self.atelier,
            customer=self.c3,
            garment_type="شلوار تحویل‌شده",
            status=Order.Status.DELIVERED,
            fitting_date=today + timedelta(days=2),
            delivery_date=today + timedelta(days=2),
        )
        # Overdue fitting (yesterday)
        self.o_overdue = Order.objects.create(
            atelier=self.atelier,
            customer=self.c3,
            garment_type="پالتو معوق",
            status=Order.Status.CUTTING,
            fitting_date=today - timedelta(days=1),
        )
        # Next week (+8 days)
        self.o_next_week = Order.objects.create(
            atelier=self.atelier,
            customer=self.c1,
            garment_type="کت هفته بعد",
            status=Order.Status.REGISTERED,
            delivery_date=today + timedelta(days=8),
        )
        # Other atelier order today (must not leak)
        Order.objects.create(
            atelier=self.other_atelier,
            customer=self.other_cust,
            garment_type="لباس مزون دیگر",
            status=Order.Status.READY_FOR_FITTING,
            fitting_date=today,
            fitting_time_slot=Order.FittingSlot.S10_12,
        )

    def test_dashboard_shows_day_grouped_fittings_and_deliveries(self):
        self.client.force_login(self.owner)
        resp = self.client.get(reverse("atelier:dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("برنامه پرو و تحویل این هفته", html)
        self.assertIn("امروز", html)
        self.assertIn("فردا", html)
        self.assertIn("بهاره امروز", html)
        self.assertIn("سحر فردا", html)
        self.assertIn("پیراهن شب", html)
        self.assertIn("1 معوق", html)
        # Delivered & other atelier excluded
        self.assertNotIn("شلوار تحویل‌شده", html)
        self.assertNotIn("مشتری مزون دیگر", html)
        # Slot ordering: 10-12 appears before 16-18
        self.assertLess(html.index("۱۰:۰۰ تا ۱۲:۰۰"), html.index("۱۶:۰۰ تا ۱۸:۰۰"))

    def test_schedule_page_ranges_filters_and_htmx_status_update(self):
        self.client.force_login(self.owner)
        url = reverse("atelier:schedule_page")

        # Default this_week
        html = self.client.get(url).content.decode("utf-8")
        self.assertIn("برنامه پرو و تحویل مزون برنامه", html)
        self.assertIn("کت مجلسی", html)
        self.assertIn("پیراهن شب", html)
        self.assertNotIn("کت هفته بعد", html)

        # Next week
        next_html = self.client.get(url, {"range": "next_week"}, HTTP_HX_REQUEST="true").content.decode("utf-8")
        self.assertIn("کت هفته بعد", next_html)
        self.assertNotIn("کت مجلسی", next_html)

        # Overdue
        overdue_html = self.client.get(url, {"range": "overdue"}, HTTP_HX_REQUEST="true").content.decode("utf-8")
        self.assertIn("پالتو معوق", overdue_html)

        # Filter kind=deliveries
        del_html = self.client.get(url, {"range": "this_week", "kind": "deliveries"}, HTTP_HX_REQUEST="true").content.decode("utf-8")
        self.assertIn("پیراهن شب", del_html)
        self.assertNotIn("کت مجلسی", del_html)

        # Inline status advance from schedule page re-renders schedule_content
        advance_resp = self.client.post(
            reverse("atelier:update_order_status", args=[self.o_tomorrow_delivery.tracking_code]),
            {"status": Order.Status.DELIVERED, "range": "this_week", "kind": "all"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/schedule/",
        )
        self.assertEqual(advance_resp.status_code, 200)
        self.o_tomorrow_delivery.refresh_from_db()
        self.assertEqual(self.o_tomorrow_delivery.status, Order.Status.DELIVERED)
        self.assertNotIn("پیراهن شب", advance_resp.content.decode("utf-8"))


class LegalAndFooterTests(TestCase):
    def test_privacy_and_terms_pages_and_footer_links(self):
        for route_name in ("atelier:privacy", "atelier:terms"):
            resp = self.client.get(reverse(route_name))
            self.assertEqual(resp.status_code, 200)
            html = resp.content.decode("utf-8")
            self.assertIn("امنیت اطلاعات مشتریان شما، خط قرمز ماست", html)
            self.assertIn("مالکیت ۱۰۰٪ برای مزون", html)

        landing_html = self.client.get(reverse("atelier:landing")).content.decode("utf-8")
        self.assertIn(reverse("atelier:privacy"), landing_html)
        self.assertIn("قوانین و حریم خصوصی", landing_html)
        self.assertIn("امنیت اطلاعات مزون‌ها", landing_html)

        auth_html = self.client.get(reverse("atelier:register")).content.decode("utf-8")
        self.assertIn(reverse("atelier:privacy"), auth_html)

        sitemap_xml = self.client.get(reverse("atelier:sitemap_xml")).content.decode("utf-8")
        self.assertIn("/privacy/", sitemap_xml)


class HqRoadmapTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="hqroadmap", password="pw", email="")
        self.normal_user = User.objects.create_user(username="09120009999", password="p1")

    def test_roadmap_tab_and_toggle_persists_in_db(self):
        # Normal user cannot access HQ roadmap or toggle
        self.client.force_login(self.normal_user)
        self.assertEqual(
            self.client.get(reverse("atelier:hq_home"), {"tab": "roadmap"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("atelier:hq_roadmap_toggle"), {"item_key": "v11_vip_branding"}).status_code,
            403,
        )

        # Superuser loads roadmap tab
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("atelier:hq_home"), {"tab": "roadmap"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("نقشه راه محصول ماسورین", html)
        self.assertIn("v1.0", html)
        self.assertIn("v2.0", html)
        self.assertIn("6 از 19", html)

        # Toggle v1.1 item to done -> persisted in RoadmapItemStatus
        toggle_url = reverse("atelier:hq_roadmap_toggle")
        r_on = self.client.post(toggle_url, {"item_key": "v11_vip_branding"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r_on.status_code, 200)
        self.assertTrue(RoadmapItemStatus.objects.get(item_key="v11_vip_branding").is_done)
        self.assertIn("7 از 19", r_on.content.decode("utf-8"))

        # Toggle again -> back to False
        r_off = self.client.post(toggle_url, {"item_key": "v11_vip_branding"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(RoadmapItemStatus.objects.get(item_key="v11_vip_branding").is_done)
        self.assertIn("6 از 19", r_off.content.decode("utf-8"))

        # Toggle default_done=True item -> flips to False
        r_v1 = self.client.post(toggle_url, {"item_key": "v1_core_panel"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r_v1.status_code, 200)
        self.assertFalse(RoadmapItemStatus.objects.get(item_key="v1_core_panel").is_done)

        # Unknown key returns error alert cleanly
        r_bad = self.client.post(toggle_url, {"item_key": "unknown_key"}, HTTP_HX_REQUEST="true")
        self.assertEqual(r_bad.status_code, 200)
        self.assertIn("آیتم نقشه راه یافت نشد", r_bad.content.decode("utf-8"))


class DynamicPricingTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="hqprice", password="pw", email="")
        self.owner = User.objects.create_user(username="09126660001", password="p1")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون قیمت",
            phone="09126660001",
            plan=Atelier.Plan.TRIAL,
            trial_ends_at=timezone.now() + timedelta(days=10),
        )

    def test_250_pack_default_299k_and_hq_pricing_updates_everywhere(self):
        # Default 250-pack price is 299,000 on subscription page
        self.client.force_login(self.owner)
        sub_url = reverse("atelier:subscription_page")
        self.assertIn("299,000", self.client.get(sub_url).content.decode("utf-8"))

        # Non-superuser cannot update pricing
        self.assertEqual(
            self.client.post(reverse("atelier:hq_save_pricing"), {"starter_monthly_price": "550000"}).status_code,
            403,
        )

        # Superuser updates prices via HQ System tab
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse("atelier:hq_save_pricing"),
            {
                "starter_monthly_price": "550,000",
                "starter_yearly_price": "5,200,000",
                "pro_monthly_price": "890,000",
                "pro_yearly_price": "8,500,000",
                "business_monthly_price": "1,690,000",
                "business_yearly_price": "16,200,000",
                "sms_pack_50_price": "79,000",
                "sms_pack_100_price": "139,000",
                "sms_pack_250_price": "329,000",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("به‌روزرسانی شد", resp.content.decode("utf-8"))

        # Landing page reflects updated prices
        landing_html = self.client.get(reverse("atelier:landing")).content.decode("utf-8")
        self.assertIn("550,000", landing_html)
        self.assertIn("890,000", landing_html)
        self.assertIn("1,690,000", landing_html)

        # Subscription page & checkout reflect updated prices
        self.client.force_login(self.owner)
        sub_html = self.client.get(sub_url).content.decode("utf-8")
        self.assertIn("890,000", sub_html)
        self.assertIn("329,000", sub_html)

        self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "pro", "billing_cycle": "monthly"},
        )
        latest_plan_pay = SubscriptionPayment.objects.filter(atelier=self.atelier, sms_pack_count=0).latest("id")
        self.assertEqual(latest_plan_pay.amount, 890_000)

        self.client.post(
            reverse("atelier:subscription_checkout"),
            {"sms_pack": "pack_250"},
        )
        latest_pack_pay = SubscriptionPayment.objects.filter(atelier=self.atelier, sms_pack_count=250).latest("id")
        self.assertEqual(latest_pack_pay.amount, 329_000)


class SecurityHardeningTests(TestCase):
    def test_sandbox_disabled_in_production_and_ip_spoof_ignored(self):
        from .gateways import get_active_gateway_name, calculate_plan_checkout
        from .ratelimit import get_client_ip
        from .views import _csv_safe, _extract_valid_image
        from django.test import RequestFactory

        with override_settings(DEBUG=False, ALLOW_SANDBOX_PAYMENT=False, PAYMENT_GATEWAY="", ZARINPAL_MERCHANT_ID=""):
            self.assertEqual(get_active_gateway_name(), "disabled")

        rf = RequestFactory()
        req = rf.get("/", HTTP_X_FORWARDED_FOR="1.2.3.4", REMOTE_ADDR="10.0.0.5")
        with override_settings(TRUST_X_FORWARDED_FOR=False):
            self.assertEqual(get_client_ip(req), "10.0.0.5")
        with override_settings(TRUST_X_FORWARDED_FOR=True):
            self.assertEqual(get_client_ip(req), "1.2.3.4")

        self.assertEqual(_csv_safe("=cmd|' /C calc'!A0"), "'=cmd|' /C calc'!A0")
        self.assertEqual(_csv_safe("+123"), "'+123")
        self.assertEqual(_csv_safe("سارا احمدی"), "سارا احمدی")

        fake_img = SimpleUploadedFile("evil.jpg", b"not-an-image", content_type="image/jpeg")
        self.assertIsNone(_extract_valid_image(fake_img))
        real_img = SimpleUploadedFile("ok.png", b"\x89PNG\r\n\x1a\n1234", content_type="image/png")
        self.assertIsNotNone(_extract_valid_image(real_img))

        # Staff member cannot delete orders or customers
        owner = User.objects.create_user(username="09125550001", password="p1")
        staff = User.objects.create_user(username="09125550002", password="p2")
        atelier = Atelier.objects.create(
            owner=owner,
            name="مزون امنیت",
            phone="09125550001",
            plan=Atelier.Plan.BUSINESS,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        from .models import AtelierMember
        AtelierMember.objects.create(atelier=atelier, user=staff, full_name="خیاط", phone="09125550002")
        cust = Customer.objects.create(atelier=atelier, full_name="مریم", phone="09125551111")
        order = Order.objects.create(atelier=atelier, customer=cust, garment_type="مانتو")

        self.client.force_login(staff)
        self.assertEqual(
            self.client.post(reverse("atelier:delete_order", args=[order.tracking_code])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("atelier:delete_customer", args=[cust.public_id])).status_code,
            403,
        )
        self.assertTrue(Order.objects.filter(id=order.id).exists())
        self.assertTrue(Customer.objects.filter(id=cust.id).exists())

        # Proration never credits more than paid_base after a price increase
        atelier.plan = Atelier.Plan.STARTER
        atelier.subscription_ends_at = timezone.now() + timedelta(days=20)
        atelier.save(update_fields=["plan", "subscription_ends_at"])
        SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=Atelier.Plan.STARTER,
            billing_cycle=SubscriptionPayment.BillingCycle.MONTHLY,
            amount=490_000,
            status=SubscriptionPayment.Status.PAID,
            paid_at=timezone.now() - timedelta(days=10),
        )
        from .models import PlatformSettings
        cfg = PlatformSettings.get_solo()
        cfg.starter_monthly_price = 900_000
        cfg.pro_monthly_price = 1_200_000
        cfg.save(update_fields=["starter_monthly_price", "pro_monthly_price"])
        info = calculate_plan_checkout(atelier, Atelier.Plan.PRO, "monthly")
        # 20 days * (490,000 / 30) = ~326,666 (NOT 20 * 900,000 / 30 = 600,000)
        self.assertLessEqual(info["credit"], 350_000)

        # Pending registration session stores password hash, not plaintext
        from django.core.cache import cache
        cache.clear()
        self.client.logout()
        with patch("atelier.views.send_otp_sms", return_value=(True, "dev")):
            self.client.post(
                reverse("atelier:register_send_otp"),
                {
                    "atelier_name": "مزون رمز",
                    "owner_name": "زهرا",
                    "phone": "09125558899",
                    "province": "tehran",
                    "password": "MySecretPassword123",
                },
            )
        pending = self.client.session.get("pending_register")
        self.assertIsNotNone(pending)
        self.assertNotIn("password", pending)
        self.assertIn("password_hash", pending)
        self.assertNotEqual(pending["password_hash"], "MySecretPassword123")


class DatabaseOptimizationTests(TestCase):
    def test_measurement_deduplication_and_cleanup_db_command(self):
        from io import StringIO
        from django.core.management import call_command
        from .models import OTPCode

        owner = User.objects.create_user(username="09124449901", password="p1")
        atelier = Atelier.objects.create(
            owner=owner,
            name="مزون دیتابیس",
            phone="09124449901",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        cust = Customer.objects.create(atelier=atelier, full_name="ندا تست", phone="09124449902")
        self.client.force_login(owner)
        detail_url = reverse("atelier:customer_detail", args=[cust.public_id])

        # First save creates 1 measurement
        self.client.post(detail_url, {"full_name": "ندا تست", "phone": "09124449902", "bust": "92", "notes": "یادداشت"})
        self.assertEqual(cust.measurements.count(), 1)

        # Identical save does NOT create a duplicate row
        self.client.post(detail_url, {"full_name": "ندا تست", "phone": "09124449902", "bust": "92", "notes": "یادداشت"})
        self.assertEqual(cust.measurements.count(), 1)

        # Changed value creates a new row
        self.client.post(detail_url, {"full_name": "ندا تست", "phone": "09124449902", "bust": "95", "notes": "یادداشت"})
        self.assertEqual(cust.measurements.count(), 2)

        # cleanup_db removes old OTPs and stale receipt-less payments, keeps fresh/paid ones
        old_otp = OTPCode.objects.create(phone="09124449902", code="12345", purpose=OTPCode.Purpose.REGISTER)
        OTPCode.objects.filter(id=old_otp.id).update(created_at=timezone.now() - timedelta(hours=72))
        fresh_otp = OTPCode.objects.create(phone="09124449902", code="54321", purpose=OTPCode.Purpose.REGISTER)

        stale_pay = SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=Atelier.Plan.PRO,
            amount=790_000,
            status=SubscriptionPayment.Status.PENDING,
        )
        SubscriptionPayment.objects.filter(id=stale_pay.id).update(created_at=timezone.now() - timedelta(days=10))
        paid_pay = SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=Atelier.Plan.PRO,
            amount=790_000,
            status=SubscriptionPayment.Status.PAID,
        )
        SubscriptionPayment.objects.filter(id=paid_pay.id).update(created_at=timezone.now() - timedelta(days=10))

        buf = StringIO()
        call_command("cleanup_db", dry_run=True, stdout=buf)
        self.assertIn("otp_deleted=1", buf.getvalue())
        self.assertIn("payments_deleted=1", buf.getvalue())
        self.assertTrue(OTPCode.objects.filter(id=old_otp.id).exists())

        buf = StringIO()
        call_command("cleanup_db", stdout=buf)
        self.assertFalse(OTPCode.objects.filter(id=old_otp.id).exists())
        self.assertTrue(OTPCode.objects.filter(id=fresh_otp.id).exists())
        self.assertFalse(SubscriptionPayment.objects.filter(id=stale_pay.id).exists())
        self.assertTrue(SubscriptionPayment.objects.filter(id=paid_pay.id).exists())


class SupportSystemSecurityTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        from .models import PlatformSettings

        cache.clear()
        self.user_a = User.objects.create_user(username="09120001111", password="pw")
        self.atelier_a = Atelier.objects.create(
            owner=self.user_a,
            name="مزون الف",
            phone="09120001111",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.user_b = User.objects.create_user(username="09120002222", password="pw")
        self.atelier_b = Atelier.objects.create(
            owner=self.user_b,
            name="مزون ب",
            phone="09120002222",
            plan=Atelier.Plan.BUSINESS,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        self.admin = User.objects.create_superuser(
            username="09129999999", password="pw", email="admin@masoorin.ir"
        )
        self.cfg = PlatformSettings.get_solo()
        self.cfg.support_telegram_url = "https://t.me/masoorin_support"
        self.cfg.support_phone = "09123456789"
        self.cfg.support_hours = "۹ تا ۲۱"
        self.cfg.save()

    def test_auth_required(self):
        res = self.client.get(reverse("atelier:support_page"))
        self.assertEqual(res.status_code, 302)

    def test_create_reply_xss_and_idor(self):
        from .models import SupportMessage, SupportThread

        self.client.force_login(self.user_a)
        xss_body = "سلام <script>alert(1)</script> تست"
        res = self.client.post(
            reverse("atelier:support_create_thread"),
            {"subject": "مشکل پیامک", "body": xss_body},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(b"<script>alert(1)</script>", res.content)
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", res.content)

        thread = SupportThread.objects.get(atelier=self.atelier_a)
        self.assertEqual(thread.source, SupportThread.Source.PANEL)
        self.assertFalse(thread.is_read_by_admin)
        self.assertTrue(thread.is_read_by_user)
        self.assertEqual(SupportMessage.objects.filter(thread=thread).count(), 1)

        # Atelier B MUST NOT access or reply to Atelier A's thread (IDOR protection)
        self.client.force_login(self.user_b)
        res_get = self.client.get(reverse("atelier:support_thread_partial", args=[thread.public_id]))
        self.assertEqual(res_get.status_code, 404)
        res_reply = self.client.post(
            reverse("atelier:support_reply_thread", args=[thread.public_id]),
            {"body": "hijack"},
        )
        self.assertEqual(res_reply.status_code, 404)

    def test_phone_gating_and_safe_telegram_validation(self):
        # Pro plan does NOT get tel: link
        self.client.force_login(self.user_a)
        res_pro = self.client.get(reverse("atelier:support_page"))
        self.assertEqual(res_pro.status_code, 200)
        self.assertNotIn(b"tel:09123456789", res_pro.content)
        self.assertIn(b"https://t.me/masoorin_support", res_pro.content)

        # Business plan gets tel: link
        self.client.force_login(self.user_b)
        res_biz = self.client.get(reverse("atelier:support_page"))
        self.assertEqual(res_biz.status_code, 200)
        self.assertIn(b"tel:09123456789", res_biz.content)

        # Malicious Telegram URL rejected
        self.cfg.support_telegram_url = "javascript:alert(1)"
        self.assertEqual(self.cfg.get_safe_telegram_url(), "")
        self.cfg.support_telegram_url = "@valid_handle"
        self.assertEqual(self.cfg.get_safe_telegram_url(), "https://t.me/valid_handle")

    def test_hq_access_control_and_reply_flow(self):
        from .models import SupportThread

        self.client.force_login(self.user_a)
        self.client.post(
            reverse("atelier:support_create_thread"),
            {"subject": "سؤال مالی", "body": "راهنمایی می‌خواستم"},
        )
        thread = SupportThread.objects.get(atelier=self.atelier_a)

        # Non-superuser blocked from HQ endpoints
        res_forbid = self.client.post(
            reverse("atelier:hq_support_reply", args=[thread.public_id]),
            {"body": "fake admin"},
        )
        self.assertEqual(res_forbid.status_code, 403)
        res_cfg_forbid = self.client.post(
            reverse("atelier:hq_save_support_settings"),
            {"support_telegram_url": "@hacked"},
        )
        self.assertEqual(res_cfg_forbid.status_code, 403)

        # Superuser replies and updates unread flag
        self.client.force_login(self.admin)
        res_hq = self.client.post(
            reverse("atelier:hq_support_reply", args=[thread.public_id]),
            {"body": "پاسخ پشتیبانی آماده است."},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res_hq.status_code, 200)
        thread.refresh_from_db()
        self.assertEqual(thread.status, SupportThread.Status.ANSWERED)
        self.assertFalse(thread.is_read_by_user)

        # Atelier views support page -> clears unread flag
        self.client.force_login(self.user_a)
        res_view = self.client.get(reverse("atelier:support_page"))
        self.assertEqual(res_view.status_code, 200)
        self.assertIn("پاسخ پشتیبانی آماده است.".encode("utf-8"), res_view.content)
        thread.refresh_from_db()
        self.assertTrue(thread.is_read_by_user)

        # Superuser closes thread -> customer cannot reply
        self.client.force_login(self.admin)
        self.client.post(reverse("atelier:hq_support_toggle_status", args=[thread.public_id]))
        thread.refresh_from_db()
        self.assertEqual(thread.status, SupportThread.Status.CLOSED)

        self.client.force_login(self.user_a)
        res_closed = self.client.post(
            reverse("atelier:support_reply_thread", args=[thread.public_id]),
            {"body": "پیام روی ترد بسته"},
        )
        self.assertEqual(res_closed.status_code, 400)
        self.assertEqual(thread.messages.count(), 2)

    def test_hq_save_support_settings_validation(self):
        self.client.force_login(self.admin)
        res_bad = self.client.post(
            reverse("atelier:hq_save_support_settings"),
            {"support_telegram_url": "javascript:alert(1)", "support_phone": "09123456789"},
        )
        self.assertEqual(res_bad.status_code, 200)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.support_telegram_url, "https://t.me/masoorin_support")

        res_ok = self.client.post(
            reverse("atelier:hq_save_support_settings"),
            {
                "support_telegram_url": "@new_masoorin",
                "support_phone": "02188776655",
                "support_hours": "۱۰ تا ۲۰",
            },
        )
        self.assertEqual(res_ok.status_code, 200)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.support_telegram_url, "https://t.me/new_masoorin")
        self.assertEqual(self.cfg.support_phone, "02188776655")
        self.assertEqual(self.cfg.support_hours, "۱۰ تا ۲۰")

    def test_sql_template_html_and_null_byte_injection_neutralized(self):
        from .models import SupportThread

        self.client.force_login(self.user_a)
        payload = "'; DROP TABLE atelier_order; -- {{ 7*7 }} {% load static %} <img src=x onerror=alert(1)>\x00"
        res = self.client.post(
            reverse("atelier:support_create_thread"),
            {"subject": "تست<svg onload=alert(1)>\x00", "body": payload},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res.status_code, 200)
        # SQLi stored literally, no tables dropped
        self.assertTrue(SupportThread.objects.filter(atelier=self.atelier_a).exists())
        # SSTI NOT evaluated (still literal {{ 7*7 }})
        self.assertIn(b"{{ 7*7 }}", res.content)
        # HTML/JS strictly escaped
        self.assertNotIn(b"<img src=x onerror=alert(1)>", res.content)
        self.assertIn(b"&lt;img src=x onerror=alert(1)&gt;", res.content)
        self.assertNotIn(b"<svg onload=alert(1)>", res.content)
        # Null byte stripped before saving
        thread = SupportThread.objects.get(atelier=self.atelier_a)
        self.assertNotIn("\x00", thread.subject)
        self.assertNotIn("\x00", thread.messages.first().body)

        # Also verify HQ renders the payload escaped (no admin XSS!)
        self.client.force_login(self.admin)
        res_hq = self.client.get(reverse("atelier:hq_home") + f"?tab=support&thread={thread.public_id}")
        self.assertEqual(res_hq.status_code, 200)
        self.assertNotIn(b"<img src=x onerror=alert(1)>", res_hq.content)
        self.assertIn(b"&lt;img src=x onerror=alert(1)&gt;", res_hq.content)
        self.assertNotIn(b"<svg onload=alert(1)>", res_hq.content)
        self.assertIn(b"{{ 7*7 }}", res_hq.content)

    def test_quote_reply_and_cross_thread_idor_blocked(self):
        from .models import SupportMessage, SupportThread

        # Atelier A creates a thread with two messages
        self.client.force_login(self.user_a)
        self.client.post(
            reverse("atelier:support_create_thread"),
            {"subject": "دو سؤال", "body": "سؤال اول"},
        )
        thread_a = SupportThread.objects.get(atelier=self.atelier_a)
        msg_1 = thread_a.messages.first()
        self.client.post(
            reverse("atelier:support_reply_thread", args=[thread_a.public_id]),
            {"body": "سؤال دوم"},
        )
        msg_2 = thread_a.messages.order_by("id").last()

        # Atelier B creates its own thread
        self.client.force_login(self.user_b)
        self.client.post(
            reverse("atelier:support_create_thread"),
            {"subject": "گفتگوی ب", "body": "پیام ب"},
        )
        thread_b = SupportThread.objects.get(atelier=self.atelier_b)

        # Admin quotes msg_1 specifically
        self.client.force_login(self.admin)
        res_hq = self.client.post(
            reverse("atelier:hq_support_reply", args=[thread_a.public_id]),
            {"body": "پاسخ به سؤال اول", "reply_to_id": str(msg_1.id)},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res_hq.status_code, 200)
        admin_reply = thread_a.messages.order_by("id").last()
        self.assertEqual(admin_reply.reply_to_id, msg_1.id)
        self.assertIn("سؤال اول".encode("utf-8"), res_hq.content)

        # Cross-thread IDOR: Atelier B tries to quote Atelier A's msg_2 -> ignored (reply_to=None)
        self.client.force_login(self.user_b)
        res_idor = self.client.post(
            reverse("atelier:support_reply_thread", args=[thread_b.public_id]),
            {"body": "تلاش برای نقل قول نامجاز", "reply_to_id": str(msg_2.id)},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(res_idor.status_code, 200)
        b_reply = SupportMessage.objects.filter(thread=thread_b).order_by("id").last()
        self.assertIsNone(b_reply.reply_to_id)


class InfrastructureDiagnosticsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="09128887766", password="pw", email="ops@masoorin.ir"
        )
        self.user = User.objects.create_user(username="09128880011", password="pw")

    def test_request_id_header_and_log_viewer_access(self):
        res = self.client.get(reverse("atelier:landing"))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.headers.get("X-Request-ID"))

        # Non-superuser cannot access HQ system logs
        self.client.force_login(self.user)
        res_forbid = self.client.get(reverse("atelier:hq_home") + "?tab=system&log=errors")
        self.assertEqual(res_forbid.status_code, 403)

        # Superuser can view allowlisted logs safely; unknown/traversal values fall back to errors
        self.client.force_login(self.admin)
        res_ok = self.client.get(reverse("atelier:hq_home") + "?tab=system&log=../../etc/passwd")
        self.assertEqual(res_ok.status_code, 200)
        self.assertIn("لاگ‌ها و عیب‌یابی سیستم".encode("utf-8"), res_ok.content)

    def test_read_log_tail_blocks_traversal(self):
        from .hq_views import _read_log_tail

        lines, size_kb = _read_log_tail("../../config/settings.py")
        self.assertEqual(lines, [])
        self.assertEqual(size_kb, 0)

    def test_compress_uploaded_image_safe_fallback(self):
        from .images import compress_uploaded_image

        tiny_png = SimpleUploadedFile(
            "test.png",
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde",
            content_type="image/png",
        )
        out = compress_uploaded_image(tiny_png)
        self.assertIsNotNone(out)

    def test_vip_portal_ref_and_share_sheet_render(self):
        from .models import Customer, Order

        atelier = Atelier.objects.create(
            owner=self.user,
            name="مزون رز",
            phone="09123334455",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        cust = Customer.objects.create(atelier=atelier, full_name="سارا تست", phone="09121112233")
        order = Order.objects.create(
            atelier=atelier,
            customer=cust,
            garment_type="مانتو مجلسی",
            total_price=2_000_000,
        )

        # VIP portal contains subtle branding link with ?ref=vip_portal
        res_track = self.client.get(reverse("atelier:track_order", args=[order.tracking_code]))
        self.assertEqual(res_track.status_code, 200)
        self.assertIn(b"?ref=vip_portal", res_track.content)

        # Orders page renders VIP share trigger and modal markup
        self.client.force_login(self.user)
        res_orders = self.client.get(reverse("atelier:orders_page"))
        self.assertEqual(res_orders.status_code, 200)
        self.assertIn(b"openVipShareSheet(this)", res_orders.content)
        self.assertIn(b"vip-share-sheet", res_orders.content)

    def test_protected_media_access_control_and_x_accel(self):
        from .models import Customer, Order, SubscriptionPayment

        tmp_media = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=tmp_media, DEBUG=False):
                user_b = User.objects.create_user(username="09125556677", password="pw")
                atelier_a = Atelier.objects.create(
                    owner=self.user, name="مزون الف", phone="09121110000", plan=Atelier.Plan.PRO,
                    subscription_ends_at=timezone.now() + timedelta(days=30),
                )
                atelier_b = Atelier.objects.create(
                    owner=user_b, name="مزون ب", phone="09122220000", plan=Atelier.Plan.PRO,
                    subscription_ends_at=timezone.now() + timedelta(days=30),
                )
                cust_a = Customer.objects.create(atelier=atelier_a, full_name="زهرا", phone="09123330000")
                png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
                order = Order.objects.create(
                    atelier=atelier_a, customer=cust_a, garment_type="مانتو", total_price=1_000_000,
                    model_image=SimpleUploadedFile("m.png", png_bytes, content_type="image/png"),
                )
                pay = SubscriptionPayment.objects.create(
                    atelier=atelier_a, plan=Atelier.Plan.PRO, amount=790_000,
                    status=SubscriptionPayment.Status.WAITING_REVIEW,
                    receipt_image=SimpleUploadedFile("r.png", png_bytes, content_type="image/png"),
                )

                # Anonymous blocked on both
                self.assertEqual(self.client.get(order.model_image.url).status_code, 403)
                self.assertEqual(self.client.get(pay.receipt_image.url).status_code, 403)

                # Path traversal blocked
                self.assertEqual(self.client.get("/media/../../config/settings.py").status_code, 404)

                # Atelier B blocked from Atelier A media
                self.client.force_login(user_b)
                self.assertEqual(self.client.get(order.model_image.url).status_code, 403)
                self.assertEqual(self.client.get(pay.receipt_image.url).status_code, 403)

                # Atelier A gets X-Accel-Redirect header on its own files
                self.client.force_login(self.user)
                r_img = self.client.get(order.model_image.url)
                self.assertEqual(r_img.status_code, 200)
                self.assertTrue(r_img.headers.get("X-Accel-Redirect", "").startswith("/_protected_media/orders/models/"))
                r_rec = self.client.get(pay.receipt_image.url)
                self.assertEqual(r_rec.status_code, 200)
                self.assertTrue(r_rec.headers.get("X-Accel-Redirect", "").startswith("/_protected_media/receipts/"))

                # Superuser allowed on receipts
                self.client.force_login(self.admin)
                self.assertEqual(self.client.get(pay.receipt_image.url).status_code, 200)
        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)


class SeoGeoAndAnalyticsTests(TestCase):
    """Comprehensive tests for SEO endpoints, feature/guide pages, UTM/traffic tracking, and /hq/?tab=seo."""

    def setUp(self):
        self.admin = User.objects.create_superuser(username="09370000001", password="pw", email="")
        self.owner = User.objects.create_user(username="09120000002", password="pw")
        self.atelier = Atelier.objects.create(
            owner=self.owner,
            name="مزون سئو",
            phone="09120000002",
            plan=Atelier.Plan.PRO,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )

    def _extract_jsonld_graph(self, html: str):
        import json
        import re

        m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(m, "Expected JSON-LD script block")
        return json.loads(m.group(1))["@graph"]

    def test_robots_llms_and_sitemap_xml(self):
        import xml.etree.ElementTree as ET

        robots = self.client.get(reverse("atelier:robots_txt"))
        self.assertEqual(robots.status_code, 200)
        rt = robots.content.decode("utf-8")
        for private in ("/dashboard/", "/hq/", "/admin/", "/track/", "/auth/", "/pwa-start/"):
            self.assertIn(f"Disallow: {private}", rt)
        for bot in ("GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot"):
            self.assertIn(f"User-agent: {bot}", rt)
        self.assertIn("Sitemap:", rt)

        llms = self.client.get(reverse("atelier:llms_txt"))
        self.assertEqual(llms.status_code, 200)
        lt = llms.content.decode("utf-8")
        self.assertIn("برگرفته از ماسوره خیاطی", lt)
        self.assertIn("کوک‌نما", lt)
        self.assertNotIn("پرتال VIP", lt)
        for expected_path in (
            "/features/measurements/",
            "/features/fitting-calendar/",
            "/features/sms-tracking/",
            "/compare/notebook-vs-masoorin/",
            "/guides/",
            "/guides/measurement-checklist/",
            "/guides/reduce-fitting-no-shows/",
            "/guides/deposit-tracking-guide/",
        ):
            self.assertIn(expected_path, lt)

        sm = self.client.get(reverse("atelier:sitemap_xml"))
        self.assertEqual(sm.status_code, 200)
        root = ET.fromstring(sm.content)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [el.text.strip() for el in root.findall(".//sm:loc", ns)]
        self.assertEqual(len(locs), 12)
        self.assertEqual(len(root.findall(".//sm:lastmod", ns)), 12)
        self.assertTrue(any("/story/" in u for u in locs))
        for forbidden in ("/login/", "/terms/", "/dashboard/", "/hq/", "/track/"):
            self.assertFalse(any(forbidden in u for u in locs), f"Forbidden URL in sitemap: {forbidden}")

    def test_landing_seo_accessibility_and_brand_identity(self):
        r = self.client.get(reverse("atelier:landing"))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")

        self.assertIn('lang="fa" dir="rtl"', html)
        self.assertEqual(html.count("<h1"), 1)
        self.assertIn('htmx.min.js" defer', html)
        self.assertIn('persian-digits.js" defer', html)
        self.assertEqual(html.count('rel="preload" href="/static/fonts/IRANSansXFaNum-'), 3)
        self.assertIn('role="tab"', html)
        self.assertIn('aria-selected="true"', html)
        self.assertIn("og-masoorin.jpg", html)
        self.assertIn("برگرفته از ماسوره خیاطی", html)
        self.assertIn("09375944801", html)
        self.assertIn("mhkhademi87@gmail.com", html)
        self.assertNotIn("color:var(--gold);", html)
        self.assertNotIn("پرتال VIP", html)
        self.assertNotIn("←", html)
        self.assertNotIn("→", html)

        graph = self._extract_jsonld_graph(html)
        by_type = {node.get("@type"): node for node in graph}
        self.assertIn("Organization", by_type)
        self.assertIn("WebSite", by_type)
        self.assertIn("SoftwareApplication", by_type)
        self.assertIn("FAQPage", by_type)
        self.assertEqual(len(by_type["FAQPage"]["mainEntity"]), 4)
        self.assertEqual(by_type["Organization"]["telephone"], "+989375944801")
        self.assertEqual(by_type["Organization"]["email"], "mhkhademi87@gmail.com")

    def test_canonical_noindex_and_error_page_favicons(self):
        terms = self.client.get(reverse("atelier:terms"))
        self.assertEqual(terms.status_code, 200)
        self.assertIn('rel="canonical" href="http://testserver/privacy/"', terms.content.decode("utf-8"))

        login_page = self.client.get(reverse("atelier:login"))
        self.assertEqual(login_page.status_code, 200)
        self.assertIn("noindex, nofollow", login_page.content.decode("utf-8"))

        for err_tpl in ("400.html", "403.html", "404.html", "500.html"):
            from django.template.loader import render_to_string

            rendered = render_to_string(err_tpl)
            self.assertIn("/static/images/favicon.svg", rendered, f"Missing favicon in {err_tpl}")
            self.assertIn("noindex, nofollow", rendered, f"Missing noindex in {err_tpl}")

    def test_feature_and_compare_pages(self):
        paths = [
            "/features/measurements/",
            "/features/fitting-calendar/",
            "/features/sms-tracking/",
            "/compare/notebook-vs-masoorin/",
        ]
        titles = set()
        for path in paths:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            html = r.content.decode("utf-8")
            self.assertEqual(html.count("<h1"), 1, path)
            self.assertIn('class="fp-trust-item"', html, path)
            self.assertIn("m-arrow is-left", html, path)
            self.assertNotIn("←", html, path)
            self.assertNotIn("→", html, path)
            self.assertNotIn("پرتال VIP", html, path)

            import re

            t = re.search(r"<title>(.*?)</title>", html, re.S)
            self.assertIsNotNone(t)
            titles.add(t.group(1).strip())

            graph = self._extract_jsonld_graph(html)
            types = {n.get("@type") for n in graph}
            self.assertTrue({"BreadcrumbList", "SoftwareApplication", "FAQPage"}.issubset(types))

        self.assertEqual(len(titles), 4, "Every feature/compare page must have a unique title")

    def test_guides_hub_articles_and_no_dict_items_bug(self):
        hub = self.client.get(reverse("atelier:guides_index"))
        self.assertEqual(hub.status_code, 200)
        hub_html = hub.content.decode("utf-8")
        self.assertIn("m-arrow is-left", hub_html)
        self.assertNotIn("←", hub_html)
        hub_types = {n.get("@type") for n in self._extract_jsonld_graph(hub_html)}
        self.assertTrue({"BreadcrumbList", "CollectionPage"}.issubset(hub_types))

        for slug in ("measurement-checklist", "reduce-fitting-no-shows", "deposit-tracking-guide"):
            r = self.client.get(reverse("atelier:guide_detail", args=[slug]))
            self.assertEqual(r.status_code, 200, slug)
            html = r.content.decode("utf-8")
            # Regression guard: dict.items() must never leak into rendered HTML
            self.assertNotIn("('heading'", html, slug)
            self.assertNotIn("('text'", html, slug)
            self.assertNotIn("\\u200c", html, slug)
            self.assertIn("m-arrow is-left", html, slug)
            self.assertNotIn("←", html, slug)
            self.assertNotIn("→", html, slug)
            self.assertNotIn("پرتال VIP", html, slug)
            types = {n.get("@type") for n in self._extract_jsonld_graph(html)}
            self.assertTrue({"BreadcrumbList", "Article", "FAQPage"}.issubset(types))

        self.assertEqual(self.client.get("/guides/nonexistent-guide/").status_code, 404)

    def test_utm_attribution_and_page_visit_tracking(self):
        from .models import ConsultationRequest, PageVisitStat

        # Bot hits must be ignored
        bot_client = self.client_class()
        bot_client.get("/?utm_source=bot_test", HTTP_USER_AGENT="Googlebot/2.1 (+http://www.google.com/bot.html)")
        self.assertEqual(PageVisitStat.objects.filter(source="bot_test").count(), 0)

        # Real visitor with UTM params lands on feature page
        real_ua = "Mozilla/5.0 (Linux; Android 13; SM-A536B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
        real_client = self.client_class()
        r = real_client.get(
            "/features/measurements/?utm_source=instagram&utm_medium=bio&utm_campaign=launch_1405",
            HTTP_USER_AGENT=real_ua,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            PageVisitStat.objects.get(path="/features/measurements/", source="instagram").hits, 1
        )
        # Repeat hit increments in place without duplicating rows
        real_client.get("/features/measurements/?utm_source=instagram", HTTP_USER_AGENT=real_ua)
        self.assertEqual(
            PageVisitStat.objects.get(path="/features/measurements/", source="instagram").hits, 2
        )

        # Submitting consultation preserves full UTM + first landing page
        c_resp = real_client.post(reverse("atelier:consultation"), {"phone": "09128887766"})
        self.assertEqual(c_resp.status_code, 200)
        cr = ConsultationRequest.objects.get(phone="09128887766")
        self.assertEqual(cr.acquisition_source, "instagram")
        self.assertEqual(cr.utm_medium, "bio")
        self.assertEqual(cr.utm_campaign, "launch_1405")
        self.assertEqual(cr.landing_page, "/features/measurements/")

        # Google referer classified as 'google'
        c2 = self.client_class()
        c2.get(
            "/guides/",
            HTTP_USER_AGENT=real_ua,
            HTTP_REFERER="https://www.google.com/search?q=masoorin",
        )
        self.assertEqual(PageVisitStat.objects.get(path="/guides/", source="google").hits, 1)

    def test_hq_seo_panel_permissions_scan_actions_and_traffic(self):
        from .models import PageVisitStat, SeoActionItem, SeoAuditSnapshot

        # Anonymous blocked
        self.assertEqual(self.client.get("/hq/?tab=seo").status_code, 302)
        self.assertEqual(self.client.post(reverse("atelier:hq_seo_run_scan")).status_code, 302)

        # Regular atelier owner blocked
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/hq/?tab=seo").status_code, 403)
        self.assertEqual(self.client.post(reverse("atelier:hq_seo_run_scan")).status_code, 403)
        self.assertEqual(self.client.post(reverse("atelier:hq_seo_action_add"), {"title": "x"}).status_code, 403)

        # Superuser runs live scan
        self.client.force_login(self.admin)
        scan_resp = self.client.post(reverse("atelier:hq_seo_run_scan"), HTTP_HX_REQUEST="true")
        self.assertEqual(scan_resp.status_code, 200)
        snap = SeoAuditSnapshot.objects.order_by("-id").first()
        self.assertIsNotNone(snap)
        self.assertGreaterEqual(snap.overall_score, 90)
        self.assertEqual(snap.critical_count, 0)
        self.assertEqual(snap.high_count, 0)

        # Auto action cannot be deleted via manual delete endpoint
        auto_item = SeoActionItem.objects.filter(is_manual=False).first()
        self.assertIsNotNone(auto_item)
        self.assertEqual(
            self.client.post(reverse("atelier:hq_seo_action_delete", args=[auto_item.id])).status_code,
            404,
        )

        # Toggle action item
        orig = auto_item.is_done
        self.client.post(reverse("atelier:hq_seo_action_toggle"), {"item_id": auto_item.id}, HTTP_HX_REQUEST="true")
        auto_item.refresh_from_db()
        self.assertNotEqual(auto_item.is_done, orig)

        # Add & delete manual action
        self.client.post(
            reverse("atelier:hq_seo_action_add"),
            {"title": "اقدام تستی سئو", "category": "content", "severity": "high"},
            HTTP_HX_REQUEST="true",
        )
        manual = SeoActionItem.objects.get(title="اقدام تستی سئو", is_manual=True)
        del_resp = self.client.post(reverse("atelier:hq_seo_action_delete", args=[manual.id]), HTTP_HX_REQUEST="true")
        self.assertEqual(del_resp.status_code, 200)
        self.assertFalse(SeoActionItem.objects.filter(pk=manual.pk).exists())

        # Standalone analytics dashboard & SEO reports subtab render cleanly
        PageVisitStat.objects.create(day=timezone.localdate(), path="/", source="google", hits=5)
        r_analytics = self.client.get("/hq/?tab=analytics")
        self.assertEqual(r_analytics.status_code, 200)
        t_html = r_analytics.content.decode("utf-8")
        self.assertIn("آمار بازدید و ورودی سایت", t_html)
        self.assertIn("بازدید امروز", t_html)
        self.assertIn("بازدید روزانه (۱۴ روز اخیر)", t_html)
        self.assertIn("بازدید ماهانه (۱۲ ماه اخیر)", t_html)
        self.assertIn("تفکیک منابع ورودی و UTM", t_html)

        r_reports = self.client.get("/hq/?tab=seo&sub=reports")
        self.assertEqual(r_reports.status_code, 200)
        self.assertIn("seo-geo-audit-report.md", r_reports.content.decode("utf-8"))


class AdminSecurityMiddlewareTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_admin_headers_and_login_rate_limits(self):
        get_resp = self.client.get("/admin/login/")
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(get_resp["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(get_resp["Cache-Control"], "no-store")

        for _ in range(5):
            r = self.client.post("/admin/login/", {"username": "boss", "password": "wrong"})
            self.assertNotEqual(r.status_code, 429)

        blocked_acct = self.client.post("/admin/login/", {"username": "boss", "password": "wrong"})
        self.assertEqual(blocked_acct.status_code, 429)
        self.assertIn("Retry-After", blocked_acct)

        cache.clear()
        for i in range(10):
            r = self.client.post("/admin/login/", {"username": f"u{i}", "password": "wrong"})
            self.assertNotEqual(r.status_code, 429)

        blocked_ip = self.client.post("/admin/login/", {"username": "u99", "password": "wrong"})
        self.assertEqual(blocked_ip.status_code, 429)
        self.assertIn("Retry-After", blocked_ip)

    def test_hq_support_uses_dynamic_admin_url(self):
        su = User.objects.create_superuser("rootadmin", "r@example.com", "Str0ngPass!123")
        at = Atelier.objects.create(name="تست ادمین", owner=su, phone="09120001122")
        cust = Customer.objects.create(atelier=at, full_name="سارا", phone="09123334455")
        order = Order.objects.create(atelier=at, customer=cust, garment_type="مانتو")
        self.client.force_login(su)
        resp = self.client.get(f"/hq/?tab=support&q={order.tracking_code}")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("admin:atelier_order_change", args=[order.id]))

    def test_logout_requires_post(self):
        user = User.objects.create_user("09124445566", password="StrongPassword1!")
        self.client.force_login(user)
        get_resp = self.client.get(reverse("atelier:logout"))
        self.assertEqual(get_resp.status_code, 405)
        self.assertTrue(int(self.client.session["_auth_user_id"]) == user.id)
        post_resp = self.client.post(reverse("atelier:logout"))
        self.assertRedirects(post_resp, reverse("atelier:landing"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_pragmatic_password_check_blocks_trivial_allows_numeric(self):
        from .views import _is_weak_password

        self.assertIsNotNone(_is_weak_password("12345678", "09123334455"))
        self.assertIsNotNone(_is_weak_password("11111111", "09123334455"))
        self.assertIsNotNone(_is_weak_password("09123334455", "09123334455"))
        self.assertIsNotNone(_is_weak_password("password", "09123334455"))
        self.assertIsNone(_is_weak_password("84927153", "09123334455"))
        self.assertIsNone(_is_weak_password("48291736", "09123334455"))

    def test_customers_export_csv_active_filter(self):
        owner = User.objects.create_user("09127770011", password="84927153")
        at = Atelier.objects.create(
            name="مزون صادرات",
            owner=owner,
            phone="09127770011",
            plan=Atelier.Plan.BUSINESS,
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        c_active = Customer.objects.create(atelier=at, full_name="مریم فعال", phone="09121110099")
        c_done = Customer.objects.create(atelier=at, full_name="زهرا تمام‌شده", phone="09121110098")
        Order.objects.create(atelier=at, customer=c_active, garment_type="مانتو", status=Order.Status.SEWING)
        Order.objects.create(atelier=at, customer=c_active, garment_type="شلوار", status=Order.Status.DELIVERED)
        Order.objects.create(atelier=at, customer=c_done, garment_type="کت", status=Order.Status.DELIVERED)

        self.client.force_login(owner)
        resp = self.client.get(reverse("atelier:customers_export"), {"filter": "active"})
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8-sig")
        self.assertIn("مریم فعال", body)
        self.assertNotIn("زهرا تمام‌شده", body)

    def test_step8_redirect_escape_and_session_msg(self):
        owner = User.objects.create_user("09128880011", password="84927153")
        at = Atelier.objects.create(
            name="مزون امن",
            owner=owner,
            phone="09128880011",
            subscription_ends_at=timezone.now() + timedelta(days=30),
        )
        cust = Customer.objects.create(atelier=at, full_name="سارا", phone="09128880022")
        self.client.force_login(owner)

        # Backslash open redirect is blocked
        r_order = self.client.post(
            reverse("atelier:create_order"),
            {"customer_id": cust.id, "garment_type": "مانتو", "next_url": "/\\evil.com"},
        )
        self.assertRedirects(r_order, reverse("atelier:dashboard"))

        # Subscription msg spoofing via URL query is ignored; server-side message works
        r_spoof = self.client.get(reverse("atelier:subscription_page"), {"status": "error", "msg": "کارت‌به‌کارت جعلی"})
        self.assertNotIn("کارت‌به‌کارت جعلی", r_spoof.content.decode("utf-8"))

        r_bad_cb = self.client.get(reverse("atelier:subscription_callback"), follow=True)
        self.assertNotIn("msg=", r_bad_cb.redirect_chain[0][0])
        self.assertIn("کد پیگیری تراکنش نامعتبر است.", r_bad_cb.content.decode("utf-8"))

        # SMS provider error text is HTML-escaped
        self.client.logout()
        with patch("atelier.views.send_otp_sms", return_value=(False, "<script>alert(1)</script>")):
            r_sms = self.client.post(
                reverse("atelier:register_send_otp"),
                {
                    "atelier_name": "مزون تست",
                    "owner_name": "نرگس",
                    "phone": "09128880099",
                    "password": "84927153",
                },
            )
        sms_html = r_sms.content.decode("utf-8")
        self.assertNotIn("<script>alert(1)</script>", sms_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", sms_html)

    def test_step9_bot_filtering_and_source_cap(self):
        from .models import PageVisitStat

        PageVisitStat.objects.all().delete()
        # Empty UA, Go HTTP client, and curl should NOT be counted
        for ua in ("", "Go-http-client/1.1", "Mozilla/5.0 (compatible; UptimeRobot/2.0)", "curl/8.4.0"):
            self.client.get(reverse("atelier:landing"), HTTP_USER_AGENT=ua)
        self.assertEqual(PageVisitStat.objects.count(), 0)

        # Real browser UA IS counted with sanitized source
        real_ua = "Mozilla/5.0 (Linux; Android 13; SM-A536B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
        self.client.get(reverse("atelier:landing"), {"ref": "My Campaign!@#"}, HTTP_USER_AGENT=real_ua)
        stat = PageVisitStat.objects.get(path="/")
        self.assertEqual(stat.source, "mycampaign")
        self.assertEqual(stat.hits, 1)

        # Daily unique source cap prevents unbounded DB growth
        today = timezone.localdate()
        PageVisitStat.objects.bulk_create(
            [PageVisitStat(day=today, path="/", source=f"s{i}", hits=1) for i in range(50)]
        )
        self.client.get(reverse("atelier:landing"), {"ref": "spam999"}, HTTP_USER_AGENT=real_ua)
        self.assertFalse(PageVisitStat.objects.filter(day=today, source="spam999").exists())
        self.assertTrue(PageVisitStat.objects.filter(day=today, source="other").exists())

    def test_promo_pending_30min_reservation_and_release(self):
        from .models import PlatformSettings

        cfg = PlatformSettings.get_solo()
        cfg.card_number = "6037991122334455"
        cfg.save(update_fields=["card_number"])

        u1 = User.objects.create_user("09126660001", password="84927153")
        a1 = Atelier.objects.create(name="مزون اول", owner=u1, phone="09126660001")
        u2 = User.objects.create_user("09126660002", password="84927153")
        a2 = Atelier.objects.create(name="مزون دوم", owner=u2, phone="09126660002")
        promo = PromoCode.objects.create(code="ONEONLY", discount_percent=20, max_uses=1)

        # User 1 reserves the single promo slot in PENDING
        self.client.force_login(u1)
        r1 = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "pro", "billing_cycle": "monthly", "promo_code": "ONEONLY"},
        )
        pay1 = SubscriptionPayment.objects.get(atelier=a1)
        self.assertRedirects(r1, reverse("atelier:card_payment_page", args=[pay1.authority]))

        # User 1 can still retry their own checkout without self-blocking
        r1_retry = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "business", "billing_cycle": "monthly", "promo_code": "ONEONLY"},
        )
        pay1_new = SubscriptionPayment.objects.get(atelier=a1, status=SubscriptionPayment.Status.PENDING)
        self.assertRedirects(r1_retry, reverse("atelier:card_payment_page", args=[pay1_new.authority]))

        # User 2 is blocked while User 1 holds the 30-min PENDING slot
        self.client.force_login(u2)
        r2_blocked = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "pro", "billing_cycle": "monthly", "promo_code": "ONEONLY"},
            follow=True,
        )
        self.assertIn("در حال رزرو", r2_blocked.content.decode("utf-8"))
        self.assertFalse(SubscriptionPayment.objects.filter(atelier=a2).exists())

        # If User 1 cancels -> slot is immediately released for User 2
        self.client.force_login(u1)
        self.client.post(reverse("atelier:card_payment_cancel", args=[pay1_new.authority]))
        self.client.force_login(u2)
        r2_ok = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "pro", "billing_cycle": "monthly", "promo_code": "ONEONLY"},
        )
        pay2 = SubscriptionPayment.objects.get(atelier=a2)
        self.assertRedirects(r2_ok, reverse("atelier:card_payment_page", args=[pay2.authority]))

        # If User 2's PENDING is older than 30 min -> slot expires and User 1 can claim it
        SubscriptionPayment.objects.filter(pk=pay2.pk).update(created_at=timezone.now() - timedelta(minutes=35))
        self.client.force_login(u1)
        r1_after_exp = self.client.post(
            reverse("atelier:subscription_checkout"),
            {"plan": "pro", "billing_cycle": "monthly", "promo_code": "ONEONLY"},
        )
        pay1_final = SubscriptionPayment.objects.get(atelier=a1, status=SubscriptionPayment.Status.PENDING)
        self.assertRedirects(r1_after_exp, reverse("atelier:card_payment_page", args=[pay1_final.authority]))

        # Late receipt submission by User 2 after losing the expired slot is rejected
        self.client.force_login(u2)
        r2_late = self.client.post(
            reverse("atelier:card_payment_submit", args=[pay2.authority]),
            {"receipt_note": "123456"},
            follow=True,
        )
        pay2.refresh_from_db()
        self.assertEqual(pay2.status, SubscriptionPayment.Status.FAILED)
        self.assertIn("مهلت ۳۰ دقیقه‌ای", r2_late.content.decode("utf-8"))

    def test_step10_csp_and_track_privacy_headers(self):
        owner = User.objects.create_user("09125550088", password="84927153")
        at = Atelier.objects.create(name="مزون هدر", owner=owner, phone="09125550088")
        cust = Customer.objects.create(atelier=at, full_name="نازنین", phone="09125550089")
        order = Order.objects.create(atelier=at, customer=cust, garment_type="مانتو")

        home = self.client.get(reverse("atelier:landing"))
        self.assertIn("Content-Security-Policy", home)
        self.assertNotIn("Content-Security-Policy-Report-Only", home)
        self.assertIn("form-action 'self' https://www.zarinpal.com", home["Content-Security-Policy"])

        track = self.client.get(reverse("atelier:track_order", args=[order.tracking_code]))
        self.assertEqual(track["X-Robots-Tag"], "noindex, nofollow, noarchive")
        self.assertEqual(track["Referrer-Policy"], "no-referrer")
        self.assertEqual(track["Cache-Control"], "private, no-store")

