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


def _send_smsir_verify(template_id: str, mobile: str, parameters: list[dict]) -> tuple[bool, str]:
    """Dispatch a pattern-based verify SMS via SMS.ir v1 API (supports both live & sandbox)."""
    api_key = getattr(settings, "SMSIR_API_KEY", "").strip()
    if not api_key or not str(template_id or "").strip():
        return False, "تنظیمات الگوی SMS.ir کامل نیست."
    try:
        tid = int(str(template_id).strip())
    except ValueError:
        return False, "شناسه الگوی SMS.ir نامعتبر است."

    safe_params = [
        {"name": p["name"], "value": str(p.get("value") or "-").strip() or "-"}
        for p in parameters
    ]
    body = json.dumps(
        {
            "mobile": mobile,
            "templateId": tid,
            "parameters": safe_params,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.sms.ir/v1/send/verify",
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


def _send_smsir_bulk(mobiles: list[str], message_text: str) -> tuple[bool, str]:
    """Dispatch a promotional/bulk SMS via SMS.ir v1 /send/bulk."""
    api_key = getattr(settings, "SMSIR_API_KEY", "").strip()
    line_number = getattr(settings, "SMSIR_LINE_NUMBER", "").strip()
    if not api_key or not line_number:
        return False, "شماره خط ارسال گروهی SMS.ir تنظیم نشده است."
    try:
        line_int = int(line_number)
    except ValueError:
        line_int = line_number

    body = json.dumps(
        {
            "lineNumber": line_int,
            "messageText": message_text,
            "mobiles": mobiles,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.sms.ir/v1/send/bulk",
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
            return False, data.get("message", "خطا در ارسال گروهی SMS.ir")
    except Exception:
        return False, "ارتباط با سرویس پیامکی SMS.ir برقرار نشد."


def _send_via_smsir(phone: str, code: str) -> tuple[bool, str]:
    template_id = getattr(settings, "SMSIR_TEMPLATE_ID", "").strip()
    return _send_smsir_verify(template_id, phone, [{"name": "Code", "value": code}])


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


def _format_sms_message(lines: list[str], brand_prefix: str = "") -> str:
    """Format a multi-line Persian SMS with a consistent brand signature."""
    clean_lines = [line for line in lines if line]
    prefix = (brand_prefix or "").strip()
    signature = f"{prefix} | ماسورین" if prefix and prefix != "ماسورین" else "ماسورین"
    return "\n".join(clean_lines) + f"\n\n{signature}"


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
        msg = _format_sms_message([f"کد تایید شما: {code}"])
        print(f"\n[SMS DEV MODE - OTP] To: {phone}\n{msg}\n")
        return True, "dev"
    return False, "تنظیمات سرویس پیامکی انجام نشده است."


def send_fitting_sms(
    phone: str,
    customer_name: str,
    atelier_name: str,
    garment_type: str,
    fitting_date_jalali: str = "",
    fitting_slot_display: str = "",
    tracking_url: str = "",
    is_reminder: bool = False,
) -> tuple[bool, str]:
    """Send a 1-click fitting invitation or 24h reminder SMS to a customer."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مشتری معتبر نیست."

    lead_line = (
        f"یادآوری: فردا نوبت پرو سفارش «{garment_type}» شماست."
        if is_reminder
        else f"سفارش «{garment_type}» شما آماده پرو است."
    )
    lines = [
        f"{customer_name} عزیز،",
        lead_line,
    ]
    has_booked_slot = bool(fitting_date_jalali and fitting_slot_display)
    if has_booked_slot:
        lines.append(f"نوبت پرو: {fitting_date_jalali} ({fitting_slot_display})")
    elif fitting_date_jalali:
        lines.append(f"موعد پرو: {fitting_date_jalali}")
    if tracking_url:
        link_label = "پیگیری سفارش:" if has_booked_slot else "انتخاب نوبت پرو:"
        lines.append(f"{link_label}\n{tracking_url}")

    message = _format_sms_message(lines, brand_prefix=atelier_name)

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
        brand_label = atelier_name.strip() or "ماسورین"
        date_slot = (
            f"{fitting_date_jalali} ({fitting_slot_display})"
            if fitting_date_jalali and fitting_slot_display
            else (fitting_date_jalali or "هماهنگی")
        )
        if is_reminder:
            template_id = getattr(settings, "SMSIR_FITTING_REMINDER_TEMPLATE_ID", "").strip()
            if template_id:
                return _send_smsir_verify(
                    template_id,
                    normalized,
                    [
                        {"name": "Name", "value": customer_name},
                        {"name": "Garment", "value": garment_type},
                        {"name": "Atelier", "value": brand_label},
                        {"name": "Date", "value": date_slot},
                        {"name": "Link", "value": tracking_url or "masoorin.ir"},
                    ],
                )
        else:
            template_id = getattr(settings, "SMSIR_FITTING_TEMPLATE_ID", "").strip()
            if template_id:
                return _send_smsir_verify(
                    template_id,
                    normalized,
                    [
                        {"name": "Name", "value": customer_name},
                        {"name": "Garment", "value": garment_type},
                        {"name": "Atelier", "value": brand_label},
                        {"name": "Link", "value": tracking_url or "masoorin.ir"},
                    ],
                )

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
        print(f"\n[SMS DEV MODE - FITTING INVITE] To: {normalized}\n{message}\n")
        return True, "dev"
    return False, "الگوی پیامک دعوت به پرو تنظیم نشده است."


def send_subscription_sms(
    phone: str,
    atelier_name: str,
    plan_name: str,
    cycle_label: str,
    amount_toman: int,
    expires_jalali: str,
    ref_id: str,
) -> tuple[bool, str]:
    """Send a subscription activation/renewal receipt SMS to the atelier owner."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مزون معتبر نیست."

    message = _format_sms_message(
        [
            f"{atelier_name} عزیز،",
            f"اشتراک «{plan_name}» ({cycle_label}) با موفقیت فعال شد.",
            f"مبلغ: {amount_toman:,} تومان",
            f"اعتبار تا: {expires_jalali}",
            f"کد پیگیری: {ref_id}",
        ]
    )

    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()
    if provider == "melipayamak" and getattr(settings, "MELIPAYAMAK_USERNAME", "").strip():
        body_id = getattr(settings, "MELIPAYAMAK_SUB_BODY_ID", "").strip()
        if body_id:
            url = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
            payload = urllib.parse.urlencode(
                {
                    "username": getattr(settings, "MELIPAYAMAK_USERNAME", "").strip(),
                    "password": getattr(settings, "MELIPAYAMAK_PASSWORD", "").strip(),
                    "bodyId": body_id,
                    "text": f"{atelier_name};{plan_name};{amount_toman:,};{expires_jalali};{ref_id}",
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
        template_id = getattr(settings, "SMSIR_SUB_TEMPLATE_ID", "").strip()
        if template_id:
            return _send_smsir_verify(
                template_id,
                normalized,
                [
                    {"name": "Atelier", "value": atelier_name},
                    {"name": "Plan", "value": plan_name},
                    {"name": "Amount", "value": f"{amount_toman:,}"},
                    {"name": "Expires", "value": expires_jalali},
                    {"name": "RefId", "value": ref_id},
                ],
            )

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE - SUBSCRIPTION RECEIPT] To: {normalized}\n{message}\n")
        return True, "dev"
    return False, "الگوی پیامک اشتراک تنظیم نشده است."


def send_expiry_reminder_sms(
    phone: str,
    atelier_name: str,
    days_remaining: int,
    is_trial: bool = False,
) -> tuple[bool, str]:
    """Send a subscription/trial expiry reminder SMS to the atelier owner."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مزون معتبر نیست."

    period_label = "دوره آزمایشی ۱۴ روزه" if is_trial else "اشتراک مزون"
    action_label = (
        "برای جلوگیری از توقف ثبت سفارش و پیامک، پلن خود را فعال کنید."
        if is_trial
        else "برای جلوگیری از وقفه در کارگاه، اشتراک خود را تمدید کنید."
    )
    message = _format_sms_message(
        [
            f"مدیر محترم {atelier_name}،",
            f"تنها {days_remaining} روز تا پایان {period_label} شما باقی مانده است.",
            action_label,
        ]
    )

    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()
    if provider == "melipayamak" and getattr(settings, "MELIPAYAMAK_USERNAME", "").strip():
        body_id = getattr(settings, "MELIPAYAMAK_EXPIRY_BODY_ID", "").strip()
        if body_id:
            url = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
            payload = urllib.parse.urlencode(
                {
                    "username": getattr(settings, "MELIPAYAMAK_USERNAME", "").strip(),
                    "password": getattr(settings, "MELIPAYAMAK_PASSWORD", "").strip(),
                    "bodyId": body_id,
                    "text": f"{atelier_name};{days_remaining};{period_label}",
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
        template_id = getattr(settings, "SMSIR_EXPIRY_TEMPLATE_ID", "").strip()
        if template_id:
            return _send_smsir_verify(
                template_id,
                normalized,
                [
                    {"name": "Atelier", "value": atelier_name},
                    {"name": "Days", "value": str(days_remaining)},
                    {"name": "Period", "value": period_label},
                ],
            )

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE - EXPIRY REMINDER] To: {normalized}\n{message}\n")
        return True, "dev"
    return False, "الگوی پیامک یادآوری اشتراک تنظیم نشده است."


def send_delivery_ready_sms(
    phone: str,
    customer_name: str,
    atelier_name: str,
    garment_type: str,
    remaining_balance: int = 0,
    tracking_url: str = "",
) -> tuple[bool, str]:
    """Send a delivery-ready SMS with remaining balance and VIP tracking link."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مشتری معتبر نیست."

    lines = [
        f"{customer_name} عزیز،",
        f"سفارش «{garment_type}» شما آماده تحویل است.",
    ]
    if remaining_balance > 0:
        lines.append(f"مانده‌حساب: {remaining_balance:,} تومان")
    else:
        lines.append("وضعیت مالی: تسویه کامل")
    if tracking_url:
        lines.append(f"مشاهده سفارش:\n{tracking_url}")

    message = _format_sms_message(lines, brand_prefix=atelier_name)

    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()
    if provider == "melipayamak" and getattr(settings, "MELIPAYAMAK_USERNAME", "").strip():
        body_id = getattr(settings, "MELIPAYAMAK_DELIVERY_BODY_ID", "").strip()
        if body_id:
            url = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
            payload = urllib.parse.urlencode(
                {
                    "username": getattr(settings, "MELIPAYAMAK_USERNAME", "").strip(),
                    "password": getattr(settings, "MELIPAYAMAK_PASSWORD", "").strip(),
                    "bodyId": body_id,
                    "text": f"{customer_name};{garment_type};{atelier_name};{remaining_balance:,}",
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
        template_id = getattr(settings, "SMSIR_DELIVERY_TEMPLATE_ID", "").strip()
        if template_id:
            brand_label = atelier_name.strip() or "ماسورین"
            bal_label = f"{remaining_balance:,} تومان" if remaining_balance > 0 else "تسویه کامل"
            return _send_smsir_verify(
                template_id,
                normalized,
                [
                    {"name": "Name", "value": customer_name},
                    {"name": "Garment", "value": garment_type},
                    {"name": "Atelier", "value": brand_label},
                    {"name": "Balance", "value": bal_label},
                    {"name": "Link", "value": tracking_url or "masoorin.ir"},
                ],
            )

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE - DELIVERY READY] To: {normalized}\n{message}\n")
        return True, "dev"
    return False, "الگوی پیامک آماده تحویل تنظیم نشده است."


def send_marketing_sms(phone: str, message_text: str) -> tuple[bool, str]:
    """Send a promotional/marketing SMS to a single recipient."""
    normalized = normalize_phone(phone)
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل معتبر نیست."
    body_text = (message_text or "").strip()
    if not body_text:
        return False, "متن پیامک خالی است."

    full_message = body_text if "ماسورین" in body_text else _format_sms_message([body_text])
    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()

    if provider == "kavenegar" and getattr(settings, "KAVENEGAR_API_KEY", "").strip():
        api_key = getattr(settings, "KAVENEGAR_API_KEY", "").strip()
        url = f"https://api.kavenegar.com/v1/{api_key}/sms/send.json"
        params = {"receptor": normalized, "message": full_message}
        sender = getattr(settings, "KAVENEGAR_SENDER_LINE", "").strip()
        if sender:
            params["sender"] = sender
        req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode("utf-8"), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("return", {}).get("status") == 200:
                    return True, "sent"
                return False, data.get("return", {}).get("message", "خطا در ارسال پیامک کاوه‌نگار")
        except Exception:
            return False, "ارتباط با سرویس پیامکی کاوه‌نگار برقرار نشد."

    if provider == "smsir" and getattr(settings, "SMSIR_API_KEY", "").strip():
        return _send_smsir_bulk([normalized], full_message)

    if settings.DEBUG:
        print(f"\n[SMS DEV MODE - MARKETING] To: {normalized}\n{full_message}\n")
        return True, "dev"
    return False, "خط ارسال پیامک بازاریابی تنظیم نشده است."


def send_admin_payment_alert_sms(
    admin_phone: str,
    atelier_name: str,
    item_label: str,
    amount_toman: int,
    receipt_note: str,
) -> tuple[bool, str]:
    """Notify platform admin via SMS when an atelier submits a card-to-card receipt."""
    normalized = normalize_phone(admin_phone or "")
    if not is_valid_iran_mobile(normalized):
        return False, "شماره موبایل مدیر معتبر نیست."

    provider = getattr(settings, "SMS_PROVIDER", "").strip().lower()
    template_id = getattr(settings, "SMSIR_ADMIN_PAY_TEMPLATE_ID", "").strip()
    if provider == "smsir" and getattr(settings, "SMSIR_API_KEY", "").strip():
        if template_id:
            return _send_smsir_verify(
                template_id,
                normalized,
                [
                    {"name": "Atelier", "value": atelier_name},
                    {"name": "Item", "value": item_label},
                    {"name": "Amount", "value": f"{amount_toman:,}"},
                    {"name": "Ref", "value": receipt_note or "-"},
                ],
            )
        if getattr(settings, "SMSIR_LINE_NUMBER", "").strip():
            msg = _format_sms_message(
                [
                    "فیش کارت‌به‌کارت جدید در ماسورین ثبت شد:",
                    f"مزون: {atelier_name}",
                    f"بابت: {item_label}",
                    f"مبلغ: {amount_toman:,} تومان",
                    f"پیگیری: {receipt_note or '-'}",
                ]
            )
            return _send_smsir_bulk([normalized], msg)

    if provider == "kavenegar" and getattr(settings, "KAVENEGAR_API_KEY", "").strip():
        msg = _format_sms_message(
            [
                "فیش کارت‌به‌کارت جدید در ماسورین ثبت شد:",
                f"مزون: {atelier_name} | {item_label}",
                f"مبلغ: {amount_toman:,} تومان | پیگیری: {receipt_note or '-'}",
            ]
        )
        return send_marketing_sms(normalized, msg)

    if settings.DEBUG:
        print(
            f"\n[SMS DEV MODE - ADMIN PAYMENT ALERT] To: {normalized}\n"
            f"فیش کارت‌به‌کارت جدید از {atelier_name} ({item_label}) به مبلغ {amount_toman:,} تومان | پیگیری: {receipt_note}\n"
        )
        return True, "dev"
    return False, "سرویس پیامک اطلاع‌رسانی مدیر تنظیم نشده است."
