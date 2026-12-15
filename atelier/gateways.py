import json
import secrets
import urllib.error
import urllib.request
from django.conf import settings

SUBSCRIPTION_PLANS = {
    "starter": {
        "key": "starter",
        "name": "پلن شروع",
        "subtitle": "جایگزینی سریع و تمیز دفترچه کاغذی",
        "monthly_price": 490_000,
        "yearly_price": 4_700_000,
        "sms_quota": 50,
        "features": [
            "ثبت نامحدود مشتری و پرونده اندازه",
            "پیوست عکس مدل و پارچه برای هر سفارش",
            "تقویم هوشمند موعد پرو و تحویل روزانه",
            "۵۰ پیامک اطلاع‌رسانی در ماه + لینک پیگیری",
        ],
    },
    "pro": {
        "key": "pro",
        "name": "پلن حرفه‌ای",
        "subtitle": "نظم کامل پروها، بیعانه و پیامک اختصاصی",
        "monthly_price": 790_000,
        "yearly_price": 7_500_000,
        "sms_quota": 150,
        "featured": True,
        "features": [
            "تمام امکانات پلن شروع",
            "۱۵۰ پیامک اطلاع‌رسانی در ماه",
            "ثبت و پیگیری بیعانه، مانده‌حساب و تسویه",
            "درج نام اختصاصی مزون شما در پیامک",
        ],
    },
    "business": {
        "key": "business",
        "name": "پلن ویژه",
        "subtitle": "هماهنگی هم‌زمان خیاط، برش‌کار و منشی",
        "monthly_price": 1_490_000,
        "yearly_price": 14_200_000,
        "sms_quota": 350,
        "features": [
            "تمام امکانات پلن حرفه‌ای",
            "دسترسی هم‌زمان تا ۵ کاربر",
            "۳۵۰ پیامک اطلاع‌رسانی در ماه",
            "پشتیبانی اختصاصی تلفنی",
        ],
    },
}

SMS_PACKS = {
    "pack_50": {
        "key": "pack_50",
        "name": "بسته ۵۰ پیامک",
        "count": 50,
        "price": 69_000,
        "subtitle": "مناسب مزون‌های کم‌سفارش",
    },
    "pack_100": {
        "key": "pack_100",
        "name": "بسته ۱۰۰ پیامک",
        "count": 100,
        "price": 119_000,
        "featured": True,
        "subtitle": "به‌صرفه‌ترین انتخاب",
    },
    "pack_250": {
        "key": "pack_250",
        "name": "بسته ۲۵۰ پیامک",
        "count": 250,
        "price": 249_000,
        "subtitle": "مناسب فصل‌های شلوغ و مزون‌های پرحجم",
    },
}


def get_sms_pack(pack_key: str) -> dict | None:
    return SMS_PACKS.get(pack_key)


PLAN_RANK = {"trial": 0, "starter": 1, "pro": 2, "business": 3}


def calculate_plan_checkout(atelier, target_plan_key: str, billing_cycle: str) -> dict:
    """Calculate upgrade/renewal eligibility, prorated credit, and final payable amount."""
    base_price = get_plan_amount(target_plan_key, billing_cycle)
    if base_price <= 0 or target_plan_key not in PLAN_RANK:
        return {
            "allowed": False,
            "action": "blocked",
            "base_price": 0,
            "credit": 0,
            "payable_amount": 0,
            "error": "پلن انتخاب‌شده معتبر نیست.",
        }

    cur_plan = getattr(atelier, "plan", "trial")
    has_active = bool(getattr(atelier, "has_active_subscription", False))
    cur_rank = PLAN_RANK.get(cur_plan, 0)
    target_rank = PLAN_RANK[target_plan_key]

    if has_active and cur_plan != "trial":
        if target_rank < cur_rank:
            return {
                "allowed": False,
                "action": "blocked",
                "base_price": base_price,
                "credit": 0,
                "payable_amount": base_price,
                "error": "تغییر به پلن پایین‌تر تا پایان دوره فعلی امکان‌پذیر نیست.",
            }
        if target_rank == cur_rank:
            return {
                "allowed": True,
                "action": "renew",
                "base_price": base_price,
                "credit": 0,
                "payable_amount": base_price,
                "error": "",
            }
        # Upgrade from active paid plan: prorate remaining days as cash credit
        last_paid = (
            atelier.subscription_payments.filter(status="paid", sms_pack_count=0)
            .order_by("-paid_at")
            .first()
        )
        cur_plan_info = SUBSCRIPTION_PLANS.get(cur_plan, {})
        if last_paid and last_paid.billing_cycle == "yearly":
            daily_rate = last_paid.amount / 365
            max_credit = last_paid.amount
        else:
            default_monthly = cur_plan_info.get("monthly_price", 0)
            paid_base = last_paid.amount if last_paid else default_monthly
            daily_rate = default_monthly / 30 if default_monthly else (paid_base / 30)
            max_credit = paid_base

        credit = min(
            int(daily_rate * atelier.days_remaining),
            max_credit,
            max(base_price - 1_000, 0),
        )
        return {
            "allowed": True,
            "action": "upgrade",
            "base_price": base_price,
            "credit": credit,
            "payable_amount": base_price - credit,
            "error": "",
        }

    return {
        "allowed": True,
        "action": "activate",
        "base_price": base_price,
        "credit": 0,
        "payable_amount": base_price,
        "error": "",
    }


def get_active_gateway_name() -> str:
    """Return 'zarinpal', 'card_to_card', or 'sandbox'."""
    merchant_id = getattr(settings, "ZARINPAL_MERCHANT_ID", "").strip()
    gw = getattr(settings, "PAYMENT_GATEWAY", "").strip().lower()
    if gw == "zarinpal" and merchant_id:
        return "zarinpal"
    if gw == "card_to_card":
        return "card_to_card"
    try:
        from .models import PlatformSettings

        if PlatformSettings.get_solo().card_number.strip():
            return "card_to_card"
    except Exception:
        pass
    return "sandbox"


def get_plan_amount(plan_key: str, billing_cycle: str) -> int:
    plan = SUBSCRIPTION_PLANS.get(plan_key)
    if not plan:
        return 0
    return plan["yearly_price"] if billing_cycle == "yearly" else plan["monthly_price"]


def request_gateway_payment(amount_toman: int, description: str, callback_url: str):
    """Initialize a payment transaction and return (ok, authority, redirect_url, error_msg)."""
    gateway = get_active_gateway_name()
    if gateway == "sandbox":
        authority = f"SBX-{secrets.token_hex(8).upper()}"
        sep = "&" if "?" in callback_url else "?"
        return True, authority, f"{callback_url}{sep}Authority={authority}&Status=OK", ""

    merchant_id = settings.ZARINPAL_MERCHANT_ID.strip()
    payload = json.dumps(
        {
            "merchant_id": merchant_id,
            "amount": amount_toman * 10,  # Rials
            "description": description,
            "callback_url": callback_url,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.zarinpal.com/pg/v4/payment/request.json",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8")).get("data", {})
            authority = data.get("authority", "")
            if data.get("code") == 100 and authority:
                return True, authority, f"https://www.zarinpal.com/pg/StartPay/{authority}", ""
            return False, "", "", "خطا در ایجاد تراکنش بانکی."
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False, "", "", "امکان برقراری ارتباط با درگاه پرداخت وجود ندارد."


def verify_gateway_payment(amount_toman: int, authority: str):
    """Verify a completed gateway transaction and return (ok, ref_id, error_msg)."""
    gateway = get_active_gateway_name()
    if gateway == "sandbox":
        return True, f"TEST-{secrets.token_hex(4).upper()}", ""

    merchant_id = settings.ZARINPAL_MERCHANT_ID.strip()
    payload = json.dumps(
        {
            "merchant_id": merchant_id,
            "amount": amount_toman * 10,
            "authority": authority,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.zarinpal.com/pg/v4/payment/verify.json",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8")).get("data", {})
            if data.get("code") in (100, 101):
                return True, str(data.get("ref_id", "")), ""
            return False, "", "تراکنش توسط بانک تایید نشد."
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False, "", "خطا در تایید نهایی تراکنش بانکی."
