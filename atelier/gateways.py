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
        "subtitle": "مناسب مزون‌های کم‌سفارش — بدون انقضا",
    },
    "pack_100": {
        "key": "pack_100",
        "name": "بسته ۱۰۰ پیامک",
        "count": 100,
        "price": 119_000,
        "featured": True,
        "subtitle": "به‌صرفه‌ترین انتخاب — بدون انقضا",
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


def get_active_gateway_name() -> str:
    """Return 'zarinpal' when merchant ID is configured, otherwise 'sandbox'."""
    merchant_id = getattr(settings, "ZARINPAL_MERCHANT_ID", "").strip()
    if getattr(settings, "PAYMENT_GATEWAY", "") == "zarinpal" and merchant_id:
        return "zarinpal"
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
