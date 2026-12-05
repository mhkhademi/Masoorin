import json
import urllib.parse
import urllib.request
from django.conf import settings


def normalize_phone(raw_phone: str) -> str:
    """Convert Persian/Arabic digits to English and normalize 09xxxxxxxxx format."""
    persian_map = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    cleaned = raw_phone.translate(persian_map).strip().replace(" ", "").replace("-", "")
    if cleaned.startswith("+98"):
        cleaned = "0" + cleaned[3:]
    elif cleaned.startswith("0098"):
        cleaned = "0" + cleaned[4:]
    elif cleaned.startswith("98") and len(cleaned) == 12:
        cleaned = "0" + cleaned[2:]
    elif cleaned.startswith("9") and len(cleaned) == 10:
        cleaned = "0" + cleaned
    return cleaned


def is_valid_iran_mobile(phone: str) -> bool:
    """Return True if phone is a valid 11-digit Iranian mobile starting with 09."""
    return len(phone) == 11 and phone.startswith("09") and phone.isdigit()


def _send_via_kavenegar(phone: str, code: str) -> tuple[bool, str]:
    api_key = getattr(settings, "KAVENEGAR_API_KEY", "").strip()
    template = getattr(settings, "KAVENEGAR_OTP_TEMPLATE", "masoorin-otp").strip()
    url = f"https://api.kavenegar.com/v1/{api_key}/verify/lookup.json"
    payload = urllib.parse.urlencode({"receptor": phone, "token": code, "template": template}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("return", {}).get("status") == 200:
                return True, "sent"
            return False, data.get("return", {}).get("message", "خطا در ارسال پیامک کاوه‌نگار")
    except Exception:
        return False, "ارتباط با سرویس پیامکی کاوه‌نگار برقرار نشد."


def _send_via_smsir(phone: str, code: str) -> tuple[bool, str]:
    api_key = getattr(settings, "SMSIR_API_KEY", "").strip()
    template_id = getattr(settings, "SMSIR_TEMPLATE_ID", "").strip()
    url = "https://api.sms.ir/v1/send/verify"
    body = json.dumps(
        {
            "mobile": phone,
            "templateId": int(template_id),
            "parameters": [{"name": "Code", "value": code}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/plain",
            "x-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") == 1:
                return True, "sent"
            return False, data.get("message", "خطا در ارسال پیامک SMS.ir")
    except Exception:
        return False, "ارتباط با سرویس پیامکی SMS.ir برقرار نشد."


def _send_via_melipayamak(phone: str, code: str) -> tuple[bool, str]:
    username = getattr(settings, "MELIPAYAMAK_USERNAME", "").strip()
    password = getattr(settings, "MELIPAYAMAK_PASSWORD", "").strip()
    body_id = getattr(settings, "MELIPAYAMAK_BODY_ID", "").strip()
    url = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
    payload = urllib.parse.urlencode(
        {
            "username": username,
            "password": password,
            "bodyId": body_id,
            "text": code,
            "to": phone,
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if str(data.get("RetStatus")) == "1":
                return True, "sent"
            return False, data.get("StrRetStatus", "خطا در ارسال پیامک ملی‌پیامک")
    except Exception:
        return False, "ارتباط با سرویس پیامکی ملی‌پیامک برقرار نشد."


def send_otp_sms(phone: str, code: str) -> tuple[bool, str]:
    """Send a 5-digit OTP using configured SMS provider, with local DEBUG fallback."""
    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()

    if provider == "melipayamak" and getattr(settings, "MELIPAYAMAK_USERNAME", "").strip():
        return _send_via_melipayamak(phone, code)
    if provider == "smsir" and getattr(settings, "SMSIR_API_KEY", "").strip():
        return _send_via_smsir(phone, code)
    if provider == "kavenegar" and getattr(settings, "KAVENEGAR_API_KEY", "").strip():
        return _send_via_kavenegar(phone, code)

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE] Phone: {phone} | OTP Code: {code}\n")
        return True, "dev"
    return False, "تنظیمات سرویس پیامکی انجام نشده است."


def send_fitting_sms(
    phone: str,
    customer_name: str,
    atelier_name: str,
    garment_type: str,
    fitting_date_jalali: str = "",
    tracking_url: str = "",
) -> tuple[bool, str]:
    """Send a 1-click fitting invitation SMS to a customer."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مشتری معتبر نیست."

    date_part = f" (موعد پرو: {fitting_date_jalali})" if fitting_date_jalali else ""
    link_part = f" انتخاب روز و ساعت پرو: {tracking_url}" if tracking_url else ""
    message = (
        f"{customer_name} عزیز، سفارش «{garment_type}» شما در مزون «{atelier_name}» "
        f"آماده پرو است{date_part}.{link_part}"
    )

    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()
    if provider == "melipayamak" and getattr(settings, "MELIPAYAMAK_USERNAME", "").strip():
        body_id = getattr(settings, "MELIPAYAMAK_FITTING_BODY_ID", "").strip()
        if body_id:
            url = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
            payload = urllib.parse.urlencode(
                {
                    "username": getattr(settings, "MELIPAYAMAK_USERNAME", "").strip(),
                    "password": getattr(settings, "MELIPAYAMAK_PASSWORD", "").strip(),
                    "bodyId": body_id,
                    "text": f"{customer_name};{garment_type};{atelier_name};{fitting_date_jalali or 'هماهنگی تلفنی'}",
                    "to": normalized,
                }
            ).encode("utf-8")
            req = urllib.request.Request(url, data=payload, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    if str(data.get("RetStatus")) == "1":
                        return True, "sent"
                    return False, data.get("StrRetStatus", "خطا در ارسال پیامک ملی‌پیامک")
            except Exception:
                return False, "ارتباط با سرویس پیامکی ملی‌پیامک برقرار نشد."

    if provider == "smsir" and getattr(settings, "SMSIR_API_KEY", "").strip():
        template_id = getattr(settings, "SMSIR_FITTING_TEMPLATE_ID", "").strip()
        if template_id:
            url = "https://api.sms.ir/v1/send/verify"
            body = json.dumps(
                {
                    "mobile": normalized,
                    "templateId": int(template_id),
                    "parameters": [
                        {"name": "Name", "value": customer_name},
                        {"name": "Garment", "value": garment_type},
                        {"name": "Atelier", "value": atelier_name},
                        {"name": "Date", "value": fitting_date_jalali or "هماهنگی"},
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "text/plain",
                    "x-api-key": getattr(settings, "SMSIR_API_KEY", "").strip(),
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    if data.get("status") == 1:
                        return True, "sent"
                    return False, data.get("message", "خطا در ارسال پیامک SMS.ir")
            except Exception:
                return False, "ارتباط با سرویس پیامکی SMS.ir برقرار نشد."

    if provider == "kavenegar" and getattr(settings, "KAVENEGAR_API_KEY", "").strip():
        template = getattr(settings, "KAVENEGAR_FITTING_TEMPLATE", "").strip()
        if template:
            api_key = getattr(settings, "KAVENEGAR_API_KEY", "").strip()
            url = f"https://api.kavenegar.com/v1/{api_key}/verify/lookup.json"
            payload = urllib.parse.urlencode(
                {
                    "receptor": normalized,
                    "token": customer_name.replace(" ", "_"),
                    "token2": garment_type.replace(" ", "_"),
                    "token3": fitting_date_jalali or "هماهنگی",
                    "template": template,
                }
            ).encode("utf-8")
            req = urllib.request.Request(url, data=payload, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    if data.get("return", {}).get("status") == 200:
                        return True, "sent"
                    return False, data.get("return", {}).get("message", "خطا در ارسال پیامک کاوه‌نگار")
            except Exception:
                return False, "ارتباط با سرویس پیامکی کاوه‌نگار برقرار نشد."

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE - FITTING INVITE] To: {normalized} | {message}\n")
        return True, "dev"
    return False, "الگوی پیامک دعوت به پرو تنظیم نشده است."
