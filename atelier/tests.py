from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Atelier, Customer, Order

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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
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
        url = reverse("atelier:update_order_status", args=[self.order.id])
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
        url = reverse("atelier:record_order_payment", args=[self.order.id])
        resp = self.client.post(url, {"action": "settle"})
        self.assertEqual(resp.status_code, 404)

    def test_edit_order_updates_fields_and_returns_oob_from_dashboard(self):
        url = reverse("atelier:edit_order", args=[self.order.id])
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

        url = reverse("atelier:edit_order", args=[self.order.id])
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
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_date, self.order.fitting_date)
        self.assertEqual(self.order.deposit, 4_000_000)
        self.assertEqual(self.order.fitting_time_slot, Order.FittingSlot.S10_12)
        self.assertNotIn('hx-swap-oob="outerHTML"', resp.content.decode("utf-8"))

    def test_delete_order_removes_record_and_updates_dashboard_oob(self):
        url = reverse("atelier:delete_order", args=[self.order.id])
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
            reverse("atelier:edit_order", args=[self.order.id]),
            {"garment_type": "تست"},
        )
        del_resp = self.client.post(
            reverse("atelier:delete_order", args=[self.order.id]),
        )
        self.assertEqual(edit_resp.status_code, 404)
        self.assertEqual(del_resp.status_code, 404)
        self.assertTrue(Order.objects.filter(id=self.order.id).exists())
