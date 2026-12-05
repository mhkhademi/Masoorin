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

    def test_partial_payment_caps_at_total_price(self):
        url = reverse("atelier:record_order_payment", args=[self.order.id])
        resp = self.client.post(
            url,
            {"amount": "9,999,999"},
            HTTP_HX_REQUEST="true",
            HTTP_HX_CURRENT_URL="http://testserver/dashboard/",
        )
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deposit, 5_000_000)
        self.assertEqual(self.order.remaining_balance, 0)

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
