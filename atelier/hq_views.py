import csv
import io
import json
import re
import secrets
from datetime import datetime, time, timedelta
from functools import wraps

from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .gateways import (
    SMS_PACKS,
    SUBSCRIPTION_PLANS,
    get_active_gateway_name,
    get_plan_amount,
    get_sms_pack,
    get_sms_packs,
    get_subscription_plans,
)
from .models import (
    Atelier,
    ConsultationRequest,
    Customer,
    MarketingBanner,
    MarketingCampaign,
    MarketingContact,
    MarketingContactList,
    OTPCode,
    Order,
    PageVisitStat,
    PlatformSettings,
    PromoCode,
    RoadmapItemStatus,
    SeoActionItem,
    SeoAuditSnapshot,
    SubscriptionPayment,
    SupportMessage,
    SupportThread,
)
from .roadmap import ROADMAP_ITEM_MAP, ROADMAP_PHASES
from .seo_audit import list_available_reports, run_seo_audit
from .sms import is_valid_iran_mobile, normalize_phone, send_marketing_sms, send_subscription_sms
from .templatetags.jalali_tags import gregorian_to_jalali, parse_jalali_or_iso, to_jalali


_JALALI_MONTHS = (
    "",
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)


def _parse_int(raw_val, default=0):
    """Parse ASCII/Persian/Arabic comma-formatted integer safely."""
    cleaned = normalize_phone(str(raw_val or "")).replace(",", "").strip()
    if not cleaned:
        return default
    sign = -1 if cleaned.startswith("-") else 1
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    return sign * int(digits) if digits else default


def _superuser_required(view_func):
    """Restrict founder command center views strictly to authenticated superusers."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('atelier:login')}?next={request.path}")
        if not request.user.is_superuser:
            return render(request, "403.html", status=403)
        return view_func(request, *args, **kwargs)

    return _wrapped


def _compute_roadmap_summary():
    """Return phases merged with persisted RoadmapItemStatus rows and overall progress stats."""
    db_rows = {
        row.item_key: row
        for row in RoadmapItemStatus.objects.select_related("updated_by").all()
    }
    phases = []
    total_items = 0
    total_done = 0
    for phase in ROADMAP_PHASES:
        phase_items = []
        phase_done = 0
        for item in phase["items"]:
            row = db_rows.get(item["key"])
            is_done = row.is_done if row is not None else item["default_done"]
            if is_done:
                phase_done += 1
            phase_items.append(
                {
                    **item,
                    "is_done": is_done,
                    "updated_at": row.updated_at if row else None,
                }
            )
        phase_total = len(phase_items)
        total_items += phase_total
        total_done += phase_done
        phases.append(
            {
                "id": phase["id"],
                "version": phase["version"],
                "title": phase["title"],
                "subtitle": phase["subtitle"],
                "items": phase_items,
                "done_count": phase_done,
                "total_count": phase_total,
                "progress_pct": int(round((phase_done / phase_total) * 100)) if phase_total else 0,
            }
        )
    overall_pct = int(round((total_done / total_items) * 100)) if total_items else 0
    return {
        "roadmap_phases": phases,
        "roadmap_done": total_done,
        "roadmap_total": total_items,
        "roadmap_pct": overall_pct,
    }


def _hq_shell_badges():
    """Return live badge counts for the HQ navigation rail."""
    roadmap = _compute_roadmap_summary()
    latest_seo = SeoAuditSnapshot.objects.order_by("-created_at", "-id").first()
    since_30 = timezone.localdate() - timedelta(days=29)
    visits_30d = PageVisitStat.objects.filter(day__gte=since_30).aggregate(total=Sum("hits"))["total"] or 0
    return {
        "hq_total_ateliers": Atelier.objects.count(),
        "hq_pending_consults": ConsultationRequest.objects.filter(is_contacted=False).count(),
        "hq_active_promos": PromoCode.objects.filter(is_active=True).count(),
        "hq_waiting_payments": SubscriptionPayment.objects.filter(
            status=SubscriptionPayment.Status.WAITING_REVIEW
        ).count(),
        "hq_unread_support": SupportThread.objects.filter(is_read_by_admin=False).count(),
        "hq_roadmap_pct": roadmap["roadmap_pct"],
        "hq_seo_score": latest_seo.overall_score if latest_seo else None,
        "hq_visits_30d": visits_30d,
    }


_IRAN_MAP_COORDS = [
    ("west_azerbaijan", 1, 1), ("east_azerbaijan", 1, 2), ("ardabil", 1, 3), ("gilan", 1, 4),
    ("mazandaran", 1, 5), ("golestan", 1, 6), ("north_khorasan", 1, 7),
    ("kurdistan", 2, 1), ("zanjan", 2, 2), ("qazvin", 2, 3), ("alborz", 2, 4),
    ("tehran", 2, 5), ("semnan", 2, 6), ("khorasan_razavi", 2, 7),
    ("kermanshah", 3, 1), ("hamedan", 3, 2), ("markazi", 3, 3), ("qom", 3, 4),
    ("isfahan", 3, 5), ("yazd", 3, 6), ("south_khorasan", 3, 7),
    ("ilam", 4, 1), ("lorestan", 4, 2), ("chaharmahal", 4, 3), ("kohgiluyeh", 4, 4),
    ("fars", 4, 5), ("kerman", 4, 6), ("sistan_baluchestan", 4, 7),
    ("khuzestan", 5, 2), ("bushehr", 5, 4), ("hormozgan", 5, 6),
]


def _build_overview_context():
    now = timezone.now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    ym = timezone.localdate().strftime("%Y-%m")

    ateliers = list(Atelier.objects.select_related("owner").all())
    total_ateliers = len(ateliers)
    active_ateliers = sum(1 for a in ateliers if a.has_active_subscription)

    paid_qs = SubscriptionPayment.objects.filter(status=SubscriptionPayment.Status.PAID)
    total_revenue = paid_qs.aggregate(total=Sum("amount"))["total"] or 0
    month_revenue = paid_qs.filter(paid_at__gte=month_start).aggregate(total=Sum("amount"))["total"] or 0
    total_discounts = paid_qs.aggregate(total=Sum("discount_amount"))["total"] or 0

    sms_used_month = (
        Atelier.objects.filter(sms_quota_month=ym).aggregate(total=Sum("sms_sent_count"))["total"] or 0
    )

    plan_counts = {k: 0 for k, _ in Atelier.Plan.choices}
    for a in ateliers:
        plan_counts[a.plan] = plan_counts.get(a.plan, 0) + 1

    plan_breakdown = []
    for key, label in Atelier.Plan.choices:
        cnt = plan_counts.get(key, 0)
        pct = round((cnt / total_ateliers) * 100) if total_ateliers else 0
        plan_breakdown.append({"key": key, "label": label, "count": cnt, "percent": pct})

    return {
        "total_revenue": total_revenue,
        "month_revenue": month_revenue,
        "total_discounts": total_discounts,
        "total_ateliers": total_ateliers,
        "active_ateliers": active_ateliers,
        "total_customers": Customer.objects.count(),
        "total_orders": Order.objects.count(),
        "active_orders": Order.objects.exclude(status=Order.Status.DELIVERED).count(),
        "sms_used_month": sms_used_month,
        "pending_consults": ConsultationRequest.objects.filter(is_contacted=False).count(),
        "plan_breakdown": plan_breakdown,
        "recent_payments": SubscriptionPayment.objects.select_related("atelier", "promo_code")[:6],
        "recent_ateliers": Atelier.objects.select_related("owner").order_by("-created_at")[:6],
        "recent_consults": ConsultationRequest.objects.filter(is_contacted=False)[:6],
    }


def _build_iran_map_context():
    """Build 31-province counts and top provinces for the interactive Iran SVG map."""
    prov_labels = dict(Atelier.Province.choices)
    prov_counts = {k: 0 for k in prov_labels}
    for prov in Atelier.objects.values_list("province", flat=True):
        if prov in prov_counts:
            prov_counts[prov] += 1
    max_prov = max(prov_counts.values(), default=0) or 1

    tiles = [
        {
            "key": key,
            "label": prov_labels[key],
            "count": prov_counts[key],
            "level": (
                0 if prov_counts[key] == 0
                else 3 if prov_counts[key] >= max(max_prov * 0.7, 2)
                else 2 if prov_counts[key] >= 2
                else 1
            ),
        }
        for key, _, _ in _IRAN_MAP_COORDS
    ]
    iran_map_data = {t["key"]: t for t in tiles}
    top_provinces = sorted(
        [t for t in tiles if t["count"] > 0],
        key=lambda t: t["count"],
        reverse=True,
    )[:5]
    return {"iran_map_data": iran_map_data, "top_provinces": top_provinces}


def _build_ateliers_context(request):
    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    flt = (request.GET.get("filter") or request.POST.get("filter") or "").strip()
    prov = (request.GET.get("province") or request.POST.get("province") or "").strip()

    qs = Atelier.objects.select_related("owner").annotate(
        customers_count=Count("customers", distinct=True),
        orders_count=Count("orders", distinct=True),
    ).order_by("-created_at")

    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(public_id__icontains=q)
            | Q(phone__icontains=q)
            | Q(owner__username__icontains=q)
            | Q(owner__first_name__icontains=q)
        )
    if prov in Atelier.Province.values:
        qs = qs.filter(province=prov)
    if flt in dict(Atelier.Plan.choices):
        qs = qs.filter(plan=flt)
    elif flt == "inactive":
        qs = qs.filter(is_active=False)

    items = list(qs[:60])
    if flt == "expired":
        items = [a for a in items if not a.has_active_subscription]

    all_at = list(Atelier.objects.all())
    total_at = len(all_at)
    active_at = sum(1 for a in all_at if a.has_active_subscription)
    paid_at = sum(1 for a in all_at if a.plan != Atelier.Plan.TRIAL)
    trial_at = sum(1 for a in all_at if a.plan == Atelier.Plan.TRIAL)
    expired_at = sum(1 for a in all_at if not a.has_active_subscription)
    conversion_pct = round((paid_at / total_at) * 100) if total_at else 0
    total_orders_all = Order.objects.count()
    avg_orders = round(total_orders_all / total_at, 1) if total_at else 0

    return {
        "ateliers": items,
        "q": q,
        "active_filter": flt,
        "active_province": prov,
        "active_province_label": dict(Atelier.Province.choices).get(prov, ""),
        "plan_choices": Atelier.Plan.choices,
        "provinces": Atelier.Province.choices,
        "at_stats": {
            "total": total_at,
            "active": active_at,
            "paid": paid_at,
            "trial": trial_at,
            "expired": expired_at,
            "conversion_pct": conversion_pct,
            "avg_orders": avg_orders,
        },
        **_build_iran_map_context(),
    }


def _build_payments_context(request):
    from .views import _expire_stale_pending_payments

    _expire_stale_pending_payments()
    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    status_flt = (request.GET.get("status") or request.POST.get("status") or "").strip()

    qs = SubscriptionPayment.objects.select_related("atelier", "promo_code").all()
    if q:
        qs = qs.filter(
            Q(atelier__name__icontains=q)
            | Q(ref_id__icontains=q)
            | Q(authority__icontains=q)
        )
    if status_flt in dict(SubscriptionPayment.Status.choices):
        qs = qs.filter(status=status_flt)

    now = timezone.now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    paid_qs = SubscriptionPayment.objects.filter(status=SubscriptionPayment.Status.PAID)
    paid_agg = paid_qs.aggregate(total=Sum("amount"), discounts=Sum("discount_amount"))
    total_paid = paid_agg["total"] or 0
    paid_count = paid_qs.count()
    month_paid = paid_qs.filter(paid_at__gte=month_start).aggregate(total=Sum("amount"))["total"] or 0
    plan_rev = paid_qs.filter(sms_pack_count=0).aggregate(total=Sum("amount"))["total"] or 0
    pack_rev = paid_qs.filter(sms_pack_count__gt=0).aggregate(total=Sum("amount"))["total"] or 0
    avg_ticket = round(total_paid / paid_count) if paid_count else 0
    pending_count = SubscriptionPayment.objects.filter(status=SubscriptionPayment.Status.PENDING).count()
    failed_count = SubscriptionPayment.objects.filter(status=SubscriptionPayment.Status.FAILED).count()

    rev_sources = []
    for pkey in ("starter", "pro", "business"):
        amt = paid_qs.filter(sms_pack_count=0, plan=pkey).aggregate(total=Sum("amount"))["total"] or 0
        pct = round((amt / total_paid) * 100) if total_paid else 0
        rev_sources.append({"label": SUBSCRIPTION_PLANS[pkey]["name"], "amount": amt, "percent": pct})
    pack_pct = round((pack_rev / total_paid) * 100) if total_paid else 0

    # Last 6 Jalali months revenue trend
    today = timezone.localdate()
    jy_cur, jm_cur, _ = gregorian_to_jalali(today.year, today.month, today.day)
    month_keys = []
    for _ in range(6):
        month_keys.append((jy_cur, jm_cur))
        jm_cur -= 1
        if jm_cur == 0:
            jm_cur = 12
            jy_cur -= 1
    m_buckets = {
        k: {"label": f"{_JALALI_MONTHS[k[1]]} {k[0]}", "count": 0, "amount": 0}
        for k in month_keys
    }
    for amt, paid_dt in paid_qs.filter(paid_at__isnull=False).values_list("amount", "paid_at"):
        local_d = timezone.localtime(paid_dt).date()
        jy, jm, _ = gregorian_to_jalali(local_d.year, local_d.month, local_d.day)
        if (jy, jm) in m_buckets:
            m_buckets[(jy, jm)]["count"] += 1
            m_buckets[(jy, jm)]["amount"] += amt or 0
    max_month_amt = max((b["amount"] for b in m_buckets.values()), default=0)
    monthly_revenue = []
    for k in reversed(month_keys):
        b = m_buckets[k]
        b["percent"] = round((b["amount"] / max_month_amt) * 100) if max_month_amt else 0
        monthly_revenue.append(b)
    rev_sources.append({"label": "بسته‌های پیامکی", "amount": pack_rev, "percent": pack_pct})

    return {
        "payments": qs[:60],
        "q": q,
        "active_status": status_flt,
        "status_choices": SubscriptionPayment.Status.choices,
        "total_paid": total_paid,
        "total_discounts": paid_agg["discounts"] or 0,
        "pay_stats": {
            "paid_count": paid_count,
            "month_paid": month_paid,
            "plan_rev": plan_rev,
            "pack_rev": pack_rev,
            "avg_ticket": avg_ticket,
            "pending_count": pending_count,
            "failed_count": failed_count,
        },
        "rev_sources": rev_sources,
        "monthly_revenue": monthly_revenue,
        "recent_ateliers": Atelier.objects.order_by("-created_at")[:15],
        "plans_list": list(get_subscription_plans().values()),
        "packs_list": list(get_sms_packs().values()),
    }


def _build_promos_context():
    promos = PromoCode.objects.all()[:50]
    total_promos = PromoCode.objects.count()
    active_promos = PromoCode.objects.filter(is_active=True).count()
    total_uses = PromoCode.objects.aggregate(total=Sum("used_count"))["total"] or 0
    total_promo_disc = (
        SubscriptionPayment.objects.filter(
            status=SubscriptionPayment.Status.PAID, promo_code__isnull=False
        ).aggregate(total=Sum("discount_amount"))["total"]
        or 0
    )
    return {
        "promos": promos,
        "applies_choices": PromoCode.AppliesTo.choices,
        "promo_stats": {
            "total": total_promos,
            "active": active_promos,
            "uses": total_uses,
            "discount": total_promo_disc,
        },
    }


def _build_consultations_context(request):
    flt = (request.GET.get("filter") or request.POST.get("filter") or "pending").strip()
    qs = ConsultationRequest.objects.all()
    if flt == "pending":
        qs = qs.filter(is_contacted=False)
    elif flt == "done":
        qs = qs.filter(is_contacted=True)
    total_c = ConsultationRequest.objects.count()
    pending_c = ConsultationRequest.objects.filter(is_contacted=False).count()
    done_c = total_c - pending_c
    rate_c = round((done_c / total_c) * 100) if total_c else 0
    return {
        "consultations": qs[:60],
        "active_filter": flt,
        "pending_count": pending_c,
        "consult_stats": {
            "total": total_c,
            "pending": pending_c,
            "done": done_c,
            "rate": rate_c,
        },
    }


_ALLOWED_LOG_FILES = {
    "errors": "errors.log",
    "app": "app.log",
    "security": "security.log",
}


def _read_log_tail(filename: str, max_lines: int = 80) -> tuple[list[str], int]:
    """Safely read the last N lines of an allowlisted log file in settings.LOG_DIR."""
    from collections import deque

    log_dir = getattr(settings, "LOG_DIR", None)
    if not log_dir or filename not in _ALLOWED_LOG_FILES.values():
        return [], 0
    path = (log_dir / filename).resolve()
    if not path.exists() or path.parent != log_dir.resolve():
        return [], 0
    try:
        size_kb = max(1, (path.stat().st_size + 1023) // 1024) if path.stat().st_size > 0 else 0
        with path.open("r", encoding="utf-8", errors="replace") as f:
            lines = list(deque((line.rstrip("\r\n") for line in f), maxlen=max_lines))
        return lines, size_kb
    except OSError:
        return [], 0


def _build_system_context(request=None):
    import importlib.util

    log_key = (request.GET.get("log", "errors") if request is not None else "errors").strip()
    if log_key not in _ALLOWED_LOG_FILES:
        log_key = "errors"
    log_lines, log_size_kb = _read_log_tail(_ALLOWED_LOG_FILES[log_key], max_lines=80)
    err_lines, err_size_kb = _read_log_tail("errors.log", max_lines=20)
    otp_qs = OTPCode.objects.all()
    if not settings.DEBUG:
        otp_qs = otp_qs.defer("code")
    return {
        "otp_logs": otp_qs[:30],
        "gateway_name": get_active_gateway_name(),
        "sms_provider": getattr(settings, "SMS_PROVIDER", "") or "dev-console",
        "debug_mode": settings.DEBUG,
        "card_settings": PlatformSettings.get_solo(),
        "has_whitenoise": importlib.util.find_spec("whitenoise") is not None,
        "has_pillow": importlib.util.find_spec("PIL") is not None,
        "active_log": log_key,
        "log_lines": log_lines,
        "log_size_kb": log_size_kb,
        "error_log_count": len(err_lines),
        "error_log_size_kb": err_size_kb,
    }


_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _to_ascii_digits(value: str) -> str:
    return (value or "").translate(_PERSIAN_DIGITS).strip()


def _build_support_context(request):
    raw_q = request.GET.get("q", "").strip()
    code_q = _to_ascii_digits(raw_q)
    upper_q = code_q.upper()
    norm_q = normalize_phone(raw_q).strip()
    orders = []
    customers = []
    ateliers = []
    searched = len(raw_q) >= 2
    scope = "all"

    if searched:
        if upper_q.startswith("M-"):
            scope = "order"
        elif upper_q.startswith("C-"):
            scope = "customer"
        elif upper_q.startswith("A-"):
            scope = "atelier"

        if scope == "order":
            orders = list(
                Order.objects.select_related("atelier", "customer")
                .filter(tracking_code__icontains=code_q)
                .order_by("-created_at")[:15]
            )
        elif scope == "customer":
            customers = list(
                Customer.objects.select_related("atelier")
                .annotate(orders_count=Count("orders"))
                .filter(public_id__icontains=code_q)
                .order_by("-created_at")[:15]
            )
        elif scope == "atelier":
            ateliers = list(
                Atelier.objects.select_related("owner")
                .filter(public_id__icontains=code_q)
                .order_by("-created_at")[:10]
            )
        else:
            orders = list(
                Order.objects.select_related("atelier", "customer")
                .filter(
                    Q(tracking_code__icontains=code_q)
                    | Q(customer__public_id__icontains=code_q)
                    | Q(customer__phone__icontains=norm_q)
                    | Q(customer__full_name__icontains=raw_q)
                    | Q(garment_type__icontains=raw_q)
                )
                .order_by("-created_at")[:15]
            )
            customers = list(
                Customer.objects.select_related("atelier")
                .annotate(orders_count=Count("orders"))
                .filter(
                    Q(public_id__icontains=code_q)
                    | Q(phone__icontains=norm_q)
                    | Q(full_name__icontains=raw_q)
                )
                .order_by("-created_at")[:15]
            )
            ateliers = list(
                Atelier.objects.select_related("owner")
                .filter(
                    Q(public_id__icontains=code_q)
                    | Q(phone__icontains=norm_q)
                    | Q(name__icontains=raw_q)
                )
                .order_by("-created_at")[:10]
            )

    thread_filter = request.GET.get("thread_filter", "all").strip()
    if thread_filter not in {"all", "open", "answered", "closed"}:
        thread_filter = "all"

    thread_q = (request.GET.get("thread_q") or "").replace("\x00", "").strip()[:100]
    thread_q_ascii = _to_ascii_digits(thread_q)
    thread_q_phone = normalize_phone(thread_q).strip()

    try:
        thread_limit = int(request.GET.get("thread_limit", "20"))
    except (TypeError, ValueError):
        thread_limit = 20
    thread_limit = max(20, min(thread_limit, 200))

    threads_qs = SupportThread.objects.select_related("atelier", "user").order_by("-last_message_at")
    if thread_filter != "all":
        threads_qs = threads_qs.filter(status=thread_filter)
    if thread_q:
        search_q = (
            Q(public_id__icontains=thread_q_ascii)
            | Q(subject__icontains=thread_q)
            | Q(atelier__name__icontains=thread_q)
            | Q(atelier__public_id__icontains=thread_q_ascii)
            | Q(guest_name__icontains=thread_q)
            | Q(messages__body__icontains=thread_q)
        )
        if thread_q_phone:
            search_q |= Q(atelier__phone__icontains=thread_q_phone) | Q(guest_phone__icontains=thread_q_phone)
        threads_qs = threads_qs.filter(search_q).distinct()

    support_threads_total = threads_qs.count()
    support_threads = list(threads_qs[:thread_limit])
    support_threads_has_more = support_threads_total > len(support_threads)
    support_threads_remaining = max(0, support_threads_total - len(support_threads))
    next_thread_limit = min(thread_limit + 20, 200)

    selected_thread_id = request.GET.get("thread", "").strip().upper()
    active_thread = None
    if selected_thread_id:
        active_thread = SupportThread.objects.select_related("atelier", "user").filter(
            public_id=selected_thread_id
        ).first()
    elif support_threads:
        active_thread = support_threads[0]

    active_messages = []
    if active_thread is not None:
        if not active_thread.is_read_by_admin:
            active_thread.is_read_by_admin = True
            active_thread.save(update_fields=["is_read_by_admin"])
            for t in support_threads:
                if t.public_id == active_thread.public_id:
                    t.is_read_by_admin = True
        active_messages = list(active_thread.messages.select_related("sender_user", "reply_to").all())

    return {
        "support_q": raw_q,
        "searched": searched,
        "support_scope": scope,
        "support_orders": orders,
        "support_customers": customers,
        "support_ateliers": ateliers,
        "support_threads": support_threads,
        "support_threads_total": support_threads_total,
        "support_threads_has_more": support_threads_has_more,
        "support_threads_remaining": support_threads_remaining,
        "support_thread_limit": thread_limit,
        "support_next_thread_limit": next_thread_limit,
        "support_thread_q": thread_q,
        "support_thread_filter": thread_filter,
        "active_support_thread": active_thread,
        "active_support_messages": active_messages,
        "support_stats": {
            "open": SupportThread.objects.filter(status=SupportThread.Status.OPEN).count(),
            "unread": SupportThread.objects.filter(is_read_by_admin=False).count(),
            "total": SupportThread.objects.count(),
        },
    }


def _get_built_in_marketing_phones(target_key: str) -> tuple[str, list[str]]:
    """Return (Persian label, deduplicated valid phones) for built-in dynamic segments."""
    ateliers = list(Atelier.objects.all())
    if target_key == "all_ateliers":
        phones = [a.phone for a in ateliers]
        label = "همه مزون‌های ثبت‌شده"
    elif target_key == "trial_ateliers":
        phones = [a.phone for a in ateliers if a.plan == Atelier.Plan.TRIAL and a.has_active_subscription]
        label = "مزون‌های در دوره آزمایشی"
    elif target_key == "paid_ateliers":
        phones = [a.phone for a in ateliers if a.plan != Atelier.Plan.TRIAL and a.has_active_subscription]
        label = "مزون‌های اشتراک فعال پولی"
    elif target_key == "expired_ateliers":
        phones = [a.phone for a in ateliers if not a.has_active_subscription]
        label = "مزون‌های منقضی / غیرفعال"
    elif target_key == "consultations":
        phones = list(ConsultationRequest.objects.values_list("phone", flat=True))
        label = "درخواست‌های مشاوره ثبت‌شده"
    else:
        return "", []

    unique_phones = list(
        dict.fromkeys(normalize_phone(p) for p in phones if is_valid_iran_mobile(normalize_phone(p)))
    )
    return label, unique_phones


def _build_marketing_context(request):
    builtin_keys = [
        "all_ateliers",
        "paid_ateliers",
        "trial_ateliers",
        "expired_ateliers",
        "consultations",
    ]
    builtin_banks = []
    for key in builtin_keys:
        label, phones = _get_built_in_marketing_phones(key)
        builtin_banks.append({"key": key, "label": label, "count": len(phones)})

    custom_lists = list(
        MarketingContactList.objects.annotate(contacts_count=Count("contacts")).order_by("-created_at")
    )
    campaigns = list(MarketingCampaign.objects.select_related("contact_list").all()[:20])
    total_custom_contacts = MarketingContact.objects.count()

    # Growth Funnel, Hot Trial Leads & Churn Risk
    now = timezone.now()
    seven_days_ago = now - timedelta(days=7)
    fourteen_days_ago = now - timedelta(days=14)
    ateliers = list(
        Atelier.objects.annotate(
            orders_count=Count("orders"),
            referrals_count=Count("referrals"),
            last_order_at=Max("orders__created_at"),
        ).order_by("-created_at")
    )
    total_consults = ConsultationRequest.objects.count()
    total_ateliers = len(ateliers)
    active_trials = [a for a in ateliers if a.plan == Atelier.Plan.TRIAL and a.has_active_subscription]
    paid_ateliers = [a for a in ateliers if a.plan != Atelier.Plan.TRIAL and a.has_active_subscription]
    conversion_pct = round((len(paid_ateliers) / total_ateliers) * 100) if total_ateliers else 0

    hot_trials = sorted(
        [a for a in active_trials if a.days_remaining <= 5 or a.orders_count > 0],
        key=lambda a: (a.days_remaining <= 5, a.orders_count),
        reverse=True,
    )[:8]

    churn_risk_ateliers = []
    for a in ateliers:
        if not a.is_active:
            continue
        reason = ""
        if a.plan != Atelier.Plan.TRIAL and a.has_active_subscription and a.days_remaining <= 7:
            reason = f"انقضای اشتراک تا {a.days_remaining} روز دیگر"
        elif a.has_active_subscription and a.created_at <= seven_days_ago and (
            a.last_order_at is None or a.last_order_at <= fourteen_days_ago
        ):
            reason = "بدون سفارش جدید در ۱۴ روز اخیر"
        if reason:
            churn_risk_ateliers.append({"atelier": a, "reason": reason})
    churn_risk_ateliers = churn_risk_ateliers[:8]

    # Channel Attribution (acquisition_source)
    channel_map = {}
    for src in ConsultationRequest.objects.exclude(acquisition_source="").values_list(
        "acquisition_source", flat=True
    ):
        row = channel_map.setdefault(src, {"source": src, "consults": 0, "signups": 0, "paid": 0})
        row["consults"] += 1
    for a in ateliers:
        if a.acquisition_source:
            row = channel_map.setdefault(
                a.acquisition_source,
                {"source": a.acquisition_source, "consults": 0, "signups": 0, "paid": 0},
            )
            row["signups"] += 1
            if a.plan != Atelier.Plan.TRIAL and a.has_active_subscription:
                row["paid"] += 1
    channels = sorted(channel_map.values(), key=lambda x: (x["paid"], x["signups"], x["consults"]), reverse=True)[:12]

    top_referrers = sorted(
        [a for a in ateliers if a.referrals_count > 0],
        key=lambda a: a.referrals_count,
        reverse=True,
    )[:8]

    banners = list(MarketingBanner.objects.all()[:10])
    base_register_url = request.build_absolute_uri(reverse("atelier:register"))

    return {
        "builtin_banks": builtin_banks,
        "custom_lists": custom_lists,
        "campaigns": campaigns,
        "total_custom_contacts": total_custom_contacts,
        "funnel": {
            "consults": total_consults,
            "signups": total_ateliers,
            "active_trials": len(active_trials),
            "paid": len(paid_ateliers),
            "conversion_pct": conversion_pct,
        },
        "hot_trials": hot_trials,
        "churn_risk_ateliers": churn_risk_ateliers,
        "channels": channels,
        "top_referrers": top_referrers,
        "banners": banners,
        "banner_targets": MarketingBanner.TargetAudience.choices,
        "base_register_url": base_register_url,
    }


def _build_roadmap_context():
    return _compute_roadmap_summary()


def _persist_seo_scan(user, host="masoorin.ir"):
    """Execute a live SEO/GEO audit, persist snapshot, and sync action queue."""
    result = run_seo_audit(host=host)
    snapshot = SeoAuditSnapshot.objects.create(
        overall_score=result["overall_score"],
        technical_score=result["technical_score"],
        onpage_score=result["onpage_score"],
        geo_score=result["geo_score"],
        perf_score=result["perf_score"],
        pages_checked=result["pages_checked"],
        critical_count=result["critical_count"],
        high_count=result["high_count"],
        medium_count=result["medium_count"],
        pass_count=result["pass_count"],
        pages_json=result["pages"],
        findings_json=result["findings"],
        assets_json=result["assets"],
        created_by=user if user and user.is_authenticated else None,
    )

    for finding in result["findings"]:
        is_passed = finding["status"] == "pass"
        row, created = SeoActionItem.objects.get_or_create(
            item_key=finding["key"],
            defaults={
                "category": finding["category"],
                "severity": finding["severity"],
                "title": finding["title"],
                "detail": finding["detail"],
                "recommendation": finding["recommendation"],
                "is_done": is_passed,
                "is_manual": False,
                "updated_by": user if user and user.is_authenticated else None,
            },
        )
        if not created and not row.is_manual:
            row.category = finding["category"]
            row.severity = finding["severity"]
            row.title = finding["title"]
            row.detail = finding["detail"]
            row.recommendation = finding["recommendation"]
            # Auto-mark passed technical checks done; never silently uncheck manual overrides unless failing
            if is_passed:
                row.is_done = True
            elif not is_passed and row.is_done:
                row.is_done = False
            row.save(update_fields=["category", "severity", "title", "detail", "recommendation", "is_done", "updated_at"])

    return snapshot


def _build_analytics_context():
    """Standalone site visits, daily/monthly trend, landing pages & UTM attribution context."""
    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    since_30 = today - timedelta(days=29)
    since_14 = today - timedelta(days=13)
    all_visits_qs = PageVisitStat.objects.all()
    visits_qs = all_visits_qs.filter(day__gte=since_30)
    total_visits_30d = visits_qs.aggregate(total=Sum("hits"))["total"] or 0
    visits_today = all_visits_qs.filter(day=today).aggregate(total=Sum("hits"))["total"] or 0
    visits_yesterday = all_visits_qs.filter(day=yesterday).aggregate(total=Sum("hits"))["total"] or 0
    visits_all_time = all_visits_qs.aggregate(total=Sum("hits"))["total"] or 0

    daily_raw = list(
        all_visits_qs.filter(day__gte=since_14)
        .values("day")
        .annotate(hits=Sum("hits"))
        .order_by("-day")
    )
    daily_visits_rows = []
    max_daily = max((r["hits"] for r in daily_raw), default=0)
    for r in daily_raw:
        jy, jm, jd = gregorian_to_jalali(r["day"].year, r["day"].month, r["day"].day)
        daily_visits_rows.append({
            "label": f"{jd} {_JALALI_MONTHS[jm]} {jy}",
            "is_today": r["day"] == today,
            "hits": r["hits"],
            "pct": int(round((r["hits"] / max_daily) * 100)) if max_daily else 0,
        })

    monthly_map = {}
    for r in all_visits_qs.values("day").annotate(hits=Sum("hits")):
        jy, jm, _ = gregorian_to_jalali(r["day"].year, r["day"].month, r["day"].day)
        key = (jy, jm)
        monthly_map[key] = monthly_map.get(key, 0) + (r["hits"] or 0)
    max_monthly = max(monthly_map.values(), default=0)
    monthly_visits_rows = [
        {
            "label": f"{_JALALI_MONTHS[jm]} {jy}",
            "hits": hits,
            "pct": int(round((hits / max_monthly) * 100)) if max_monthly else 0,
        }
        for (jy, jm), hits in sorted(monthly_map.items(), reverse=True)[:12]
    ]

    page_visits_rows = list(
        visits_qs.values("path").annotate(hits=Sum("hits")).order_by("-hits")[:15]
    )
    consult_by_lp = {
        r["landing_page"]: r["cnt"]
        for r in ConsultationRequest.objects.exclude(landing_page="").values("landing_page").annotate(cnt=Count("id"))
    }
    atelier_by_lp = {
        r["landing_page"]: r["cnt"]
        for r in Atelier.objects.exclude(landing_page="").values("landing_page").annotate(cnt=Count("id"))
    }
    for row in page_visits_rows:
        p = row["path"]
        row["consults"] = consult_by_lp.get(p, 0)
        row["signups"] = atelier_by_lp.get(p, 0)
        row["share_pct"] = int(round((row["hits"] / total_visits_30d) * 100)) if total_visits_30d else 0

    source_visits_rows = list(
        visits_qs.values("source").annotate(hits=Sum("hits")).order_by("-hits")[:12]
    )
    consult_by_src = {
        (r["acquisition_source"] or "direct"): r["cnt"]
        for r in ConsultationRequest.objects.values("acquisition_source").annotate(cnt=Count("id"))
    }
    atelier_by_src = {
        (r["acquisition_source"] or "direct"): r["cnt"]
        for r in Atelier.objects.values("acquisition_source").annotate(cnt=Count("id"))
    }
    for row in source_visits_rows:
        s = row["source"] or "direct"
        row["consults"] = consult_by_src.get(s, 0)
        row["signups"] = atelier_by_src.get(s, 0)
        row["share_pct"] = int(round((row["hits"] / total_visits_30d) * 100)) if total_visits_30d else 0

    campaign_rows = list(
        Atelier.objects.exclude(utm_campaign="")
        .values("acquisition_source", "utm_medium", "utm_campaign")
        .annotate(signups=Count("id"))
        .order_by("-signups")[:10]
    )

    return {
        "analytics_visits_30d": total_visits_30d,
        "analytics_visits_today": visits_today,
        "analytics_visits_yesterday": visits_yesterday,
        "analytics_visits_all_time": visits_all_time,
        "analytics_daily_visits": daily_visits_rows,
        "analytics_monthly_visits": monthly_visits_rows,
        "analytics_page_visits": page_visits_rows,
        "analytics_source_visits": source_visits_rows,
        "analytics_campaigns": campaign_rows,
    }


def _build_seo_context(request):
    snapshots = list(SeoAuditSnapshot.objects.select_related("created_by").order_by("-created_at", "-id")[:12])
    latest = snapshots[0] if snapshots else None
    previous = snapshots[1] if len(snapshots) > 1 else None
    score_delta = (latest.overall_score - previous.overall_score) if (latest and previous) else None

    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    actions = sorted(
        list(SeoActionItem.objects.select_related("updated_by").all()),
        key=lambda x: (1 if x.is_done else 0, sev_rank.get(x.severity, 9), -x.id),
    )
    actions_open = sum(1 for a in actions if not a.is_done)
    actions_done = sum(1 for a in actions if a.is_done)
    actions_critical = sum(1 for a in actions if not a.is_done and a.severity == "critical")
    actions_high = sum(1 for a in actions if not a.is_done and a.severity == "high")

    reports = list_available_reports()

    score_cards = []
    if latest:
        def _tone(val):
            if val >= 80:
                return "ok"
            if val >= 55:
                return "warn"
            return "bad"

        score_cards = [
            {"label": "سئو تکنیکال", "score": latest.technical_score, "weight": "۳۰٪", "tone": _tone(latest.technical_score)},
            {"label": "سئو آن‌پیج", "score": latest.onpage_score, "weight": "۳۰٪", "tone": _tone(latest.onpage_score)},
            {"label": "هوش مصنوعی (GEO)", "score": latest.geo_score, "weight": "۲۰٪", "tone": _tone(latest.geo_score)},
            {"label": "سرعت و دارایی‌ها", "score": latest.perf_score, "weight": "۲۰٪", "tone": _tone(latest.perf_score)},
        ]

    return {
        "seo_latest": latest,
        "seo_previous": previous,
        "seo_delta": score_delta,
        "seo_snapshots": snapshots,
        "seo_score_cards": score_cards,
        "seo_actions": actions,
        "seo_actions_open": actions_open,
        "seo_actions_done": actions_done,
        "seo_actions_critical": actions_critical,
        "seo_actions_high": actions_high,
        "seo_reports": reports,
        "seo_active_subtab": (request.GET.get("sub") or "overview").strip(),
    }


def _render_hq_tab(request, tab: str, extra_ctx=None):
    builders = {
        "overview": lambda: _build_overview_context(),
        "ateliers": lambda: _build_ateliers_context(request),
        "payments": lambda: _build_payments_context(request),
        "promos": lambda: _build_promos_context(),
        "consultations": lambda: _build_consultations_context(request),
        "marketing": lambda: _build_marketing_context(request),
        "analytics": lambda: _build_analytics_context(),
        "seo": lambda: _build_seo_context(request),
        "support": lambda: _build_support_context(request),
        "system": lambda: _build_system_context(request),
        "roadmap": lambda: _build_roadmap_context(),
    }
    if tab not in builders:
        tab = "overview"

    ctx = {
        "active_tab": tab,
        **_hq_shell_badges(),
        **builders[tab](),
    }
    if extra_ctx:
        ctx.update(extra_ctx)

    partial = f"atelier/hq/partials/{tab}.html"
    if request.headers.get("HX-Request"):
        resp = render(request, partial, ctx)
        toast_msg = (extra_ctx or {}).get("hq_error") or (extra_ctx or {}).get("hq_flash")
        if toast_msg:
            resp["HX-Trigger"] = json.dumps(
                {"masoorinToast": {"message": toast_msg, "isError": bool((extra_ctx or {}).get("hq_error"))}}
            )
        return resp
    ctx["tab_template"] = partial
    return render(request, "atelier/hq/base_hq.html", ctx)


@_superuser_required
def hq_home(request):
    """Founder Command Center entrypoint supporting full page load and HTMX tab swaps."""
    tab = (request.GET.get("tab") or "overview").strip()
    return _render_hq_tab(request, tab)


@_superuser_required
@require_POST
def hq_atelier_update(request, public_id):
    """Update an atelier's plan, subscription days, SMS balance, or active status."""
    import logging
    from .ratelimit import get_client_ip

    sec_logger = logging.getLogger("django.security")
    quick = request.POST.get("quick_action", "").strip()

    with transaction.atomic():
        atelier = get_object_or_404(Atelier.objects.select_for_update(), public_id=public_id.upper())
        if quick == "toggle_active":
            atelier.is_active = not atelier.is_active
            atelier.save(update_fields=["is_active"])
        elif quick in ("add_7_days", "add_30d"):
            days = 30 if quick == "add_30d" else 7
            now = timezone.now()
            if atelier.plan == Atelier.Plan.TRIAL:
                base = atelier.trial_ends_at if (atelier.trial_ends_at and atelier.trial_ends_at > now) else now
                atelier.trial_ends_at = base + timedelta(days=days)
                atelier.save(update_fields=["trial_ends_at"])
            else:
                base = atelier.subscription_ends_at if (atelier.subscription_ends_at and atelier.subscription_ends_at > now) else now
                atelier.subscription_ends_at = base + timedelta(days=days)
                atelier.save(update_fields=["subscription_ends_at"])
        elif quick == "add_50_sms":
            atelier.extra_sms_balance += 50
            atelier.save(update_fields=["extra_sms_balance"])
        elif quick == "reset_monthly_sms":
            atelier.sms_sent_count = 0
            atelier.save(update_fields=["sms_sent_count"])
        elif quick:
            return hq_atelier_detail(
                request,
                atelier.public_id,
                extra_ctx={"hq_error": "عملیات سریع نامعتبر است."},
            )
        else:
            name = request.POST.get("name", "").strip()
            phone = normalize_phone(request.POST.get("phone", ""))
            province = request.POST.get("province", "").strip()
            address = request.POST.get("address", "").strip()
            plan = request.POST.get("plan", "").strip()
            is_active = request.POST.get("is_active") == "1"

            if name:
                atelier.name = name
            if phone:
                atelier.phone = phone
            if province in Atelier.Province.values or province == "":
                atelier.province = province
            atelier.address = address
            atelier.is_active = is_active
            if plan in Atelier.Plan.values:
                atelier.plan = plan

            extra_sms = max(_parse_int(request.POST.get("extra_sms_balance"), 0), 0)
            atelier.extra_sms_balance = extra_sms
            add_days = _parse_int(request.POST.get("add_days"), 0)

            exact_end = parse_jalali_or_iso(request.POST.get("exact_end_date", ""))
            now = timezone.now()
            if exact_end:
                end_dt = timezone.make_aware(datetime.combine(exact_end, time(23, 59, 59)))
                if atelier.plan == Atelier.Plan.TRIAL:
                    atelier.trial_ends_at = end_dt
                else:
                    atelier.subscription_ends_at = end_dt
            elif add_days != 0:
                if atelier.plan == Atelier.Plan.TRIAL:
                    base = atelier.trial_ends_at if (atelier.trial_ends_at and atelier.trial_ends_at > now) else now
                    atelier.trial_ends_at = base + timedelta(days=add_days)
                else:
                    base = atelier.subscription_ends_at if (atelier.subscription_ends_at and atelier.subscription_ends_at > now) else now
                    atelier.subscription_ends_at = base + timedelta(days=add_days)

            atelier.save()

    sec_logger.warning(
        "HQ atelier update: actor_id=%s target_atelier=%s quick=%s plan=%s is_active=%s extra_sms=%s ip=%s",
        request.user.id,
        atelier.public_id,
        quick or "form",
        atelier.plan,
        atelier.is_active,
        atelier.extra_sms_balance,
        get_client_ip(request),
    )

    flash = f"تغییرات مزون «{atelier.name}» ذخیره شد."
    if request.POST.get("return_to") == "detail":
        return hq_atelier_detail(request, atelier.public_id, extra_ctx={"hq_flash": flash})
    return _render_hq_tab(request, "ateliers", {"hq_flash": flash})


@_superuser_required
def hq_atelier_search(request):
    """Return top 15 matching ateliers for the searchable picker in HQ modals."""
    q = normalize_phone(request.GET.get("q", "")).strip()
    raw_q = request.GET.get("q", "").strip()
    qs = Atelier.objects.order_by("-created_at")
    if raw_q:
        qs = qs.filter(
            Q(name__icontains=raw_q)
            | Q(public_id__icontains=raw_q)
            | Q(phone__icontains=q)
            | Q(owner__username__icontains=raw_q)
        )
    return render(
        request,
        "atelier/hq/partials/atelier_picker_options.html",
        {"picker_ateliers": qs[:15]},
    )


@_superuser_required
def hq_atelier_detail(request, public_id, extra_ctx=None):
    """Show comprehensive administrative profile, activity metrics, team, notes, and controls for one atelier."""
    atelier = get_object_or_404(Atelier.objects.select_related("owner"), public_id=public_id.upper())
    orders_qs = Order.objects.filter(atelier=atelier)
    orders_agg = orders_qs.aggregate(total_val=Sum("total_price"), total_dep=Sum("deposit"))
    status_counts = {
        row["status"]: row["cnt"]
        for row in orders_qs.values("status").annotate(cnt=Count("id"))
    }
    stage_breakdown = [
        {"label": label, "count": status_counts.get(val, 0)}
        for val, label in Order.Status.choices
    ]
    payments = SubscriptionPayment.objects.filter(atelier=atelier).select_related("promo_code")[:20]
    total_paid = (
        SubscriptionPayment.objects.filter(
            atelier=atelier, status=SubscriptionPayment.Status.PAID
        ).aggregate(total=Sum("amount"))["total"]
        or 0
    )
    last_order = orders_qs.order_by("-created_at").first()
    last_sms_order = orders_qs.filter(last_fitting_sms_sent_at__isnull=False).order_by("-last_fitting_sms_sent_at").first()
    team_members = atelier.members.select_related("user").all()

    ctx = {
        "active_tab": "ateliers",
        **_hq_shell_badges(),
        "item": atelier,
        "plan_choices": Atelier.Plan.choices,
        "team_members": team_members,
        "customers_count": Customer.objects.filter(atelier=atelier).count(),
        "orders_count": orders_qs.count(),
        "active_orders_count": orders_qs.exclude(status=Order.Status.DELIVERED).count(),
        "orders_total_value": orders_agg["total_val"] or 0,
        "orders_collected_value": orders_agg["total_dep"] or 0,
        "stage_breakdown": stage_breakdown,
        "payments": payments,
        "total_paid": total_paid,
        "last_order_at": last_order.created_at if last_order else None,
        "last_sms_at": last_sms_order.last_fitting_sms_sent_at if last_sms_order else None,
    }
    if extra_ctx:
        ctx.update(extra_ctx)
    partial = "atelier/hq/partials/atelier_detail.html"
    if request.headers.get("HX-Request"):
        resp = render(request, partial, ctx)
        toast_msg = (extra_ctx or {}).get("hq_error") or (extra_ctx or {}).get("hq_flash")
        if toast_msg:
            resp["HX-Trigger"] = json.dumps(
                {"masoorinToast": {"message": toast_msg, "isError": bool((extra_ctx or {}).get("hq_error"))}}
            )
        return resp
    ctx["tab_template"] = partial
    return render(request, "atelier/hq/base_hq.html", ctx)


@_superuser_required
@require_POST
def hq_atelier_save_notes(request, public_id):
    """Save internal founder-only notes for an atelier."""
    atelier = get_object_or_404(Atelier, public_id=public_id.upper())
    atelier.admin_notes = request.POST.get("admin_notes", "").strip()
    atelier.save(update_fields=["admin_notes"])
    return hq_atelier_detail(request, atelier.public_id, extra_ctx={"hq_flash": "یادداشت خصوصی مدیریت ذخیره شد."})


@_superuser_required
@require_POST
def hq_atelier_reset_password(request, public_id):
    """Set a new temporary password for an atelier owner from HQ support."""
    import logging
    from .ratelimit import get_client_ip

    atelier = get_object_or_404(Atelier.objects.select_related("owner"), public_id=public_id.upper())
    new_pw = request.POST.get("new_password", "").strip()
    if len(new_pw) < 8:
        return hq_atelier_detail(
            request,
            atelier.public_id,
            extra_ctx={"hq_error": "رمز عبور جدید باید حداقل ۸ کاراکتر باشد."},
        )
    atelier.owner.set_password(new_pw)
    atelier.owner.save(update_fields=["password"])
    logging.getLogger("django.security").warning(
        "HQ password reset: actor_id=%s target_atelier=%s target_user_id=%s ip=%s",
        request.user.id,
        atelier.public_id,
        atelier.owner_id,
        get_client_ip(request),
    )
    return hq_atelier_detail(
        request,
        atelier.public_id,
        extra_ctx={
            "hq_flash": f"رمز عبور جدید برای مالک «{atelier.name}» ثبت شد.",
            "new_temp_password": new_pw,
        },
    )


def _apply_paid_payment(payment: SubscriptionPayment, ref_id: str):
    """Apply a verified/manual SubscriptionPayment to its atelier atomically."""
    now = timezone.now()
    atelier = Atelier.objects.select_for_update().get(pk=payment.atelier_id)
    if payment.sms_pack_count > 0:
        atelier.extra_sms_balance += payment.sms_pack_count
        atelier.save(update_fields=["extra_sms_balance"])
        sms_plan_label = f"بسته {payment.sms_pack_count} پیامک دائمی"
        sms_cycle_label = "بدون انقضا"
        sms_expires_label = "دائمی (بدون انقضا)"
    else:
        days = 365 if payment.billing_cycle == SubscriptionPayment.BillingCycle.YEARLY else 30
        if payment.is_upgrade:
            atelier.subscription_ends_at = now + timedelta(days=days)
        else:
            base = atelier.subscription_ends_at if (atelier.subscription_ends_at and atelier.subscription_ends_at > now) else now
            atelier.subscription_ends_at = base + timedelta(days=days)
        atelier.plan = payment.plan
        atelier.save(update_fields=["plan", "subscription_ends_at"])
        sms_plan_label = payment.get_plan_display()
        sms_cycle_label = payment.get_billing_cycle_display()
        sms_expires_label = to_jalali(atelier.subscription_ends_at)

    payment.status = SubscriptionPayment.Status.PAID
    payment.ref_id = ref_id or payment.ref_id or payment.receipt_note or f"MANUAL-{secrets.token_hex(3).upper()}"
    payment.paid_at = now
    payment.save(update_fields=["status", "ref_id", "paid_at"])

    if payment.promo_code_id:
        from django.db.models import F, Q

        updated_promo = PromoCode.objects.filter(pk=payment.promo_code_id).filter(
            Q(max_uses=0) | Q(used_count__lt=F("max_uses"))
        ).update(used_count=F("used_count") + 1)
        if not updated_promo:
            import logging

            logging.getLogger("django.security").warning(
                "HQ promo code max_uses exhausted during manual approval: promo_id=%s payment_id=%s atelier=%s",
                payment.promo_code_id,
                payment.id,
                atelier.public_id,
            )

    send_subscription_sms(
        atelier.phone,
        atelier.name,
        sms_plan_label,
        sms_cycle_label,
        payment.amount,
        sms_expires_label,
        payment.ref_id,
    )


@_superuser_required
@require_POST
def hq_payment_approve(request, payment_id):
    """Manually approve a pending/waiting_review/failed payment (e.g. card-to-card receipt)."""
    with transaction.atomic():
        payment = get_object_or_404(
            SubscriptionPayment.objects.select_for_update(), id=payment_id
        )
        if payment.status != SubscriptionPayment.Status.PAID:
            ref_id = request.POST.get("ref_id", "").strip()
            _apply_paid_payment(payment, ref_id)
    return _render_hq_tab(request, "payments", {"hq_flash": "پرداخت تایید و اشتراک/بسته مزون فعال شد."})


@_superuser_required
@require_POST
def hq_payment_reject(request, payment_id):
    """Reject a submitted card-to-card receipt."""
    import logging
    from .ratelimit import get_client_ip

    with transaction.atomic():
        payment = get_object_or_404(SubscriptionPayment.objects.select_for_update(), id=payment_id)
        if payment.status == SubscriptionPayment.Status.PAID:
            return _render_hq_tab(request, "payments", {"hq_error": "این تراکنش قبلاً تایید و پرداخت شده است و قابل رد نیست."})
        if payment.status in (SubscriptionPayment.Status.PENDING, SubscriptionPayment.Status.WAITING_REVIEW):
            payment.status = SubscriptionPayment.Status.FAILED
            payment.save(update_fields=["status"])
            logging.getLogger("django.security").warning(
                "HQ payment reject: actor_id=%s payment_id=%s atelier_id=%s amount=%s ip=%s",
                request.user.id,
                payment.id,
                payment.atelier_id,
                payment.amount,
                get_client_ip(request),
            )
    return _render_hq_tab(request, "payments", {"hq_flash": "فیش پرداخت رد شد و وضعیت به ناموفق تغییر یافت."})


@_superuser_required
@require_POST
def hq_save_card_settings(request):
    """Save destination bank card and admin SMS notification phone from HQ."""
    card_raw = normalize_phone(request.POST.get("card_number", "")).replace("-", "").replace(" ", "")
    card_digits = "".join(ch for ch in card_raw if ch.isdigit())
    holder = request.POST.get("card_holder_name", "").strip()
    bank = request.POST.get("bank_name", "").strip()
    admin_phone = normalize_phone(request.POST.get("admin_notify_phone", ""))

    if card_digits and len(card_digits) != 16:
        return _render_hq_tab(request, "system", {"hq_error": "شماره کارت باید دقیقاً ۱۶ رقم باشد."})
    if admin_phone and not is_valid_iran_mobile(admin_phone):
        return _render_hq_tab(request, "system", {"hq_error": "شماره موبایل مدیر معتبر نیست (مثال: 09123456789)."})

    cfg = PlatformSettings.get_solo()
    cfg.card_number = card_digits
    cfg.card_holder_name = holder
    cfg.bank_name = bank
    cfg.admin_notify_phone = admin_phone
    cfg.save(update_fields=["card_number", "card_holder_name", "bank_name", "admin_notify_phone", "updated_at"])
    return _render_hq_tab(request, "system", {"hq_flash": "تنظیمات کارت‌به‌کارت و شماره اطلاع‌رسانی مدیر ذخیره شد."})


@_superuser_required
@require_POST
def hq_save_support_settings(request):
    """Save Telegram support ID/link, VIP phone number, and support hours from HQ."""
    telegram_raw = (request.POST.get("support_telegram_url") or "").strip()
    phone_raw = (request.POST.get("support_phone") or "").strip()
    hours_raw = (request.POST.get("support_hours") or "").strip()[:120]

    cfg = PlatformSettings.get_solo()
    old_tg, old_phone = cfg.support_telegram_url, cfg.support_phone
    cfg.support_telegram_url = telegram_raw
    cfg.support_phone = phone_raw
    cfg.support_hours = hours_raw

    if telegram_raw and not cfg.get_safe_telegram_url():
        cfg.support_telegram_url = old_tg
        cfg.support_phone = old_phone
        return _render_hq_tab(
            request,
            "system",
            {"hq_error": "آیدی یا لینک تلگرام معتبر نیست (مثال: @masoorin_support یا https://t.me/masoorin_support)."},
        )
    if phone_raw and not cfg.get_safe_support_phone_href():
        cfg.support_telegram_url = old_tg
        cfg.support_phone = old_phone
        return _render_hq_tab(
            request,
            "system",
            {"hq_error": "شماره تماس پشتیبانی معتبر نیست (مثلاً 09123456789 یا 02188000000)."},
        )

    cfg.support_telegram_url = cfg.get_safe_telegram_url() if telegram_raw else ""
    cfg.save(update_fields=["support_telegram_url", "support_phone", "support_hours", "updated_at"])
    return _render_hq_tab(request, "system", {"hq_flash": "تنظیمات پشتیبانی (تلگرام، تماس ویژه و ساعت پاسخ‌گویی) ذخیره شد."})


@_superuser_required
@require_POST
def hq_support_reply(request, public_id):
    """Post an admin plain-text reply to a unified SupportThread."""
    thread = get_object_or_404(SupportThread, public_id=public_id.upper())
    body = (request.POST.get("body") or "").replace("\x00", "").strip()

    if not body:
        return _render_hq_tab(request, "support", {"hq_error": "متن پاسخ نمی‌تواند خالی باشد."})
    if len(body) > 2000:
        return _render_hq_tab(request, "support", {"hq_error": "متن پاسخ نباید بیشتر از ۲۰۰۰ کاراکتر باشد."})

    raw_reply_to = (request.POST.get("reply_to_id") or "").strip()
    reply_to = None
    if raw_reply_to.isdigit():
        reply_to = SupportMessage.objects.filter(id=int(raw_reply_to), thread=thread).first()

    now = timezone.now()
    with transaction.atomic():
        SupportMessage.objects.create(
            thread=thread,
            sender=SupportMessage.Sender.ADMIN,
            sender_user=request.user,
            reply_to=reply_to,
            body=body,
        )
        thread.status = SupportThread.Status.ANSWERED
        thread.is_read_by_admin = True
        thread.is_read_by_user = False
        thread.last_message_at = now
        thread.save(
            update_fields=[
                "status",
                "is_read_by_admin",
                "is_read_by_user",
                "last_message_at",
                "updated_at",
            ]
        )

    request.GET = request.GET.copy()
    request.GET["thread"] = thread.public_id
    return _render_hq_tab(request, "support", {"hq_flash": f"پاسخ شما برای گفتگوی {thread.public_id} ثبت شد."})


@_superuser_required
@require_POST
def hq_support_toggle_status(request, public_id):
    """Toggle a SupportThread between closed and open."""
    thread = get_object_or_404(SupportThread, public_id=public_id.upper())
    if thread.status == SupportThread.Status.CLOSED:
        thread.status = SupportThread.Status.OPEN
        msg = f"گفتگوی {thread.public_id} دوباره باز شد."
    else:
        thread.status = SupportThread.Status.CLOSED
        msg = f"گفتگوی {thread.public_id} بسته شد."
    thread.save(update_fields=["status", "updated_at"])

    request.GET = request.GET.copy()
    request.GET["thread"] = thread.public_id
    return _render_hq_tab(request, "support", {"hq_flash": msg})


@_superuser_required
@require_POST
def hq_save_pricing(request):
    """Save subscription plan prices and SMS pack prices from HQ System tab."""
    fields = (
        "starter_monthly_price",
        "starter_yearly_price",
        "pro_monthly_price",
        "pro_yearly_price",
        "business_monthly_price",
        "business_yearly_price",
        "sms_pack_50_price",
        "sms_pack_100_price",
        "sms_pack_250_price",
    )
    parsed = {}
    for field in fields:
        val = _parse_int(request.POST.get(field), 0)
        if val < 1000:
            return _render_hq_tab(
                request,
                "system",
                {"hq_error": "تمام قیمت‌های پلن‌ها و بسته‌های پیامکی باید حداقل ۱٬۰۰۰ تومان باشند."},
            )
        parsed[field] = val

    cfg = PlatformSettings.get_solo()
    for field, val in parsed.items():
        setattr(cfg, field, val)
    cfg.save(update_fields=[*fields, "updated_at"])
    return _render_hq_tab(request, "system", {"hq_flash": "تعرفه‌های پلن‌ها و بسته‌های پیامکی با موفقیت به‌روزرسانی شد."})


@_superuser_required
@require_POST
def hq_test_sms(request):
    """Send a single test SMS from HQ System tab to verify provider connectivity."""
    phone = normalize_phone(request.POST.get("phone", ""))
    if not is_valid_iran_mobile(phone):
        return _render_hq_tab(request, "system", {"hq_error": "شماره موبایل معتبر نیست (مثال: 09123456789)."})

    ok, detail = send_marketing_sms(phone, "این یک پیامک تست از پنل مدیریت کل ماسورین است.")
    if ok:
        mode_note = " (حالت کنسول توسعه)" if detail == "dev" else ""
        return _render_hq_tab(request, "system", {"hq_flash": f"پیامک تست به {phone} ارسال شد{mode_note}."})
    return _render_hq_tab(request, "system", {"hq_error": f"خطا در ارسال پیامک تست: {detail}"})


_REMINDER_STAT_LABELS = {
    "sent": "ارسال‌شده",
    "would_send": "آماده ارسال",
    "failed": "خطا در ارسال",
    "skipped_already_sent": "قبلاً ارسال شده",
    "skipped_not_due": "هنوز موعدش نرسیده",
    "skipped_same_day": "همان روز رزرو شده",
    "skipped_no_quota": "سهمیه پیامک تمام شده",
    "skipped_disabled": "یادآور مزون غیرفعال",
}


def _parse_reminder_report(raw_output: str, label: str, is_dry: bool) -> dict:
    """Strip ANSI escape codes and translate management command counters to readable Persian."""
    clean = re.sub(r"\x1b\[[0-9;]*m", "", raw_output or "").strip()
    stats = []
    for key, val in re.findall(r"([a-z_]+)=(\d+)", clean):
        fa_label = _REMINDER_STAT_LABELS.get(key)
        if fa_label:
            if is_dry and key == "sent":
                fa_label = "در صف ارسال (ارسال نشد)"
            stats.append(
                {
                    "key": key,
                    "label": fa_label,
                    "value": int(val),
                    "tone": "error" if key == "failed" and int(val) > 0 else ("ok" if key in ("sent", "would_send") and int(val) > 0 else "muted"),
                }
            )
    detail_lines = [
        line.strip()
        for line in clean.splitlines()
        if line.strip() and not line.strip().startswith(("Expiry reminders:", "Fitting reminders:"))
    ]
    return {
        "title": label,
        "is_dry": is_dry,
        "mode_label": "پیش‌نمایش صف (بدون ارسال پیامک)" if is_dry else "اجرای واقعی امروز",
        "stats": stats,
        "details": detail_lines,
        "raw": clean,
    }


@_superuser_required
@require_POST
def hq_run_reminders(request):
    """Preview (dry-run) or execute fitting/expiry reminder management commands from HQ."""
    kind = request.POST.get("kind", "").strip()
    is_dry = request.POST.get("dry_run") == "1"
    buf = io.StringIO()

    if kind == "fitting":
        base_url = request.build_absolute_uri("/").rstrip("/")
        call_command("send_fitting_reminders", dry_run=is_dry, base_url=base_url, no_color=True, stdout=buf)
        label = "یادآور نوبت پرو فردا"
    elif kind == "expiry":
        call_command("send_expiry_reminders", dry_run=is_dry, no_color=True, stdout=buf)
        label = "یادآور انقضای اشتراک"
    else:
        return _render_hq_tab(request, "system", {"hq_error": "نوع یادآور معتبر نیست."})

    report = _parse_reminder_report(buf.getvalue(), label, is_dry)
    return _render_hq_tab(
        request,
        "system",
        {
            "hq_flash": f"{report['title']} ({report['mode_label']}) انجام شد.",
            "reminder_report": report,
        },
    )


@_superuser_required
@require_POST
def hq_consultation_save_note(request, req_id):
    """Save internal follow-up note on a consultation lead."""
    req_obj = get_object_or_404(ConsultationRequest, id=req_id)
    req_obj.admin_notes = request.POST.get("admin_notes", "").strip()[:250]
    req_obj.save(update_fields=["admin_notes"])
    return _render_hq_tab(request, "consultations", {"hq_flash": "یادداشت پیگیری ذخیره شد."})


def _csv_safe(value):
    """Neutralize CSV formula injection for spreadsheet applications (Excel/Sheets)."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


@_superuser_required
def hq_export_payments_csv(request):
    """Export platform SubscriptionPayment records as UTF-8 BOM CSV."""
    qs = SubscriptionPayment.objects.select_related("atelier", "promo_code").order_by("-created_at")
    resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    resp["Content-Disposition"] = 'attachment; filename="masoorin-hq-payments.csv"'
    resp.write("\ufeff")
    writer = csv.writer(resp)
    writer.writerow(
        [
            "کد مزون",
            "نام مزون",
            "موبایل",
            "عنوان",
            "دوره",
            "مبلغ (تومان)",
            "تخفیف (تومان)",
            "کد تخفیف",
            "درگاه",
            "کد پیگیری",
            "وضعیت",
            "تاریخ ثبت",
        ]
    )
    for p in qs:
        item_title = f"بسته {p.sms_pack_count} پیامک" if p.sms_pack_count > 0 else p.get_plan_display()
        writer.writerow(
            [
                _csv_safe(p.atelier.public_id),
                _csv_safe(p.atelier.name),
                _csv_safe(p.atelier.phone),
                _csv_safe(item_title),
                "بدون انقضا" if p.sms_pack_count > 0 else _csv_safe(p.get_billing_cycle_display()),
                p.amount,
                p.discount_amount,
                _csv_safe(p.promo_code.code) if p.promo_code else "",
                _csv_safe(p.gateway),
                _csv_safe(p.ref_id or p.receipt_note or p.authority),
                _csv_safe(p.get_status_display()),
                to_jalali(p.created_at),
            ]
        )
    return resp


@_superuser_required
def hq_export_ateliers_csv(request):
    """Export platform Atelier directory and activity metrics as UTF-8 BOM CSV."""
    qs = (
        Atelier.objects.select_related("owner")
        .annotate(orders_count=Count("orders", distinct=True), customers_count=Count("customers", distinct=True))
        .order_by("-created_at")
    )
    resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    resp["Content-Disposition"] = 'attachment; filename="masoorin-hq-ateliers.csv"'
    resp.write("\ufeff")
    writer = csv.writer(resp)
    writer.writerow(
        [
            "کد مزون",
            "نام مزون",
            "مالک",
            "موبایل",
            "استان",
            "پلن",
            "فعال",
            "روز باقی‌مانده",
            "پیامک ماه",
            "بسته دائمی",
            "تعداد سفارش",
            "تعداد مشتری",
            "منبع جذب",
            "تاریخ عضویت",
        ]
    )
    for a in qs:
        writer.writerow(
            [
                _csv_safe(a.public_id),
                _csv_safe(a.name),
                _csv_safe(a.owner.first_name or a.owner.username),
                _csv_safe(a.phone),
                _csv_safe(a.get_province_display()) if a.province else "",
                _csv_safe(a.get_plan_display()),
                "بله" if a.is_active else "خیر",
                a.days_remaining,
                f"{a.current_sms_used}/{a.sms_quota}",
                a.extra_sms_balance,
                a.orders_count,
                a.customers_count,
                _csv_safe(a.acquisition_source),
                to_jalali(a.created_at),
            ]
        )
    return resp


@_superuser_required
@require_POST
def hq_payment_create_manual(request):
    """Record a direct card-to-card / cash payment from HQ and activate immediately."""
    atelier = get_object_or_404(Atelier, id=request.POST.get("atelier_id"))
    target = request.POST.get("target", "").strip()
    cycle = request.POST.get("billing_cycle", "monthly").strip()
    if cycle not in ("monthly", "yearly"):
        cycle = "monthly"
    ref_id = request.POST.get("ref_id", "").strip()

    custom_amount = max(_parse_int(request.POST.get("amount"), 0), 0)

    with transaction.atomic():
        if target in SMS_PACKS:
            pack = get_sms_pack(target)
            amount = custom_amount if custom_amount > 0 else pack["price"]
            payment = SubscriptionPayment.objects.create(
                atelier=atelier,
                plan=atelier.plan,
                billing_cycle=SubscriptionPayment.BillingCycle.MONTHLY,
                sms_pack_key=target,
                sms_pack_count=pack["count"],
                amount=amount,
                gateway="manual",
                authority=f"MAN-{secrets.token_hex(6).upper()}",
            )
        else:
            if target not in SUBSCRIPTION_PLANS:
                return _render_hq_tab(request, "payments", {"hq_error": "پلن یا بسته معتبر نیست."})
            amount = custom_amount if custom_amount > 0 else get_plan_amount(target, cycle)
            payment = SubscriptionPayment.objects.create(
                atelier=atelier,
                plan=target,
                billing_cycle=cycle,
                amount=amount,
                gateway="manual",
                authority=f"MAN-{secrets.token_hex(6).upper()}",
            )
        _apply_paid_payment(payment, ref_id)

    return _render_hq_tab(request, "payments", {"hq_flash": f"پرداخت دستی برای «{atelier.name}» ثبت و فعال شد."})


@_superuser_required
@require_POST
def hq_promo_create(request):
    """Create a new marketing PromoCode from HQ."""
    code = (request.POST.get("code") or "").strip().upper()
    if not code:
        return _render_hq_tab(request, "promos", {"hq_error": "کد تخفیف نمی‌تواند خالی باشد."})
    if PromoCode.objects.filter(code=code).exists():
        return _render_hq_tab(request, "promos", {"hq_error": f"کد «{code}» قبلاً ثبت شده است."})

    discount_percent = min(max(_parse_int(request.POST.get("discount_percent"), 0), 0), 100)
    discount_amount = max(_parse_int(request.POST.get("discount_amount"), 0), 0)
    max_discount = max(_parse_int(request.POST.get("max_discount_amount"), 0), 0)
    max_uses = max(_parse_int(request.POST.get("max_uses"), 0), 0)

    applies_to = request.POST.get("applies_to", PromoCode.AppliesTo.ALL)
    if applies_to not in PromoCode.AppliesTo.values:
        applies_to = PromoCode.AppliesTo.ALL

    exp_date = parse_jalali_or_iso(request.POST.get("expires_at", ""))
    expires_at = (
        timezone.make_aware(datetime.combine(exp_date, time(23, 59, 59))) if exp_date else None
    )

    PromoCode.objects.create(
        code=code,
        discount_percent=discount_percent,
        discount_amount=discount_amount,
        max_discount_amount=max_discount,
        applies_to=applies_to,
        max_uses=max_uses,
        expires_at=expires_at,
    )
    return _render_hq_tab(request, "promos", {"hq_flash": f"کد تخفیف «{code}» ساخته شد."})


@_superuser_required
@require_POST
def hq_promo_toggle(request, promo_id):
    promo = get_object_or_404(PromoCode, id=promo_id)
    promo.is_active = not promo.is_active
    promo.save(update_fields=["is_active"])
    return _render_hq_tab(request, "promos")


@_superuser_required
@require_POST
def hq_promo_delete(request, promo_id):
    promo = get_object_or_404(PromoCode, id=promo_id)
    promo.delete()
    return _render_hq_tab(request, "promos", {"hq_flash": "کد تخفیف حذف شد."})


@_superuser_required
@require_POST
def hq_consultation_toggle(request, req_id):
    item = get_object_or_404(ConsultationRequest, id=req_id)
    item.is_contacted = not item.is_contacted
    item.save(update_fields=["is_contacted"])
    return _render_hq_tab(request, "consultations")


@_superuser_required
@require_POST
def hq_consultation_delete(request, req_id):
    item = get_object_or_404(ConsultationRequest, id=req_id)
    item.delete()
    return _render_hq_tab(request, "consultations", {"hq_flash": "درخواست مشاوره حذف شد."})


@_superuser_required
@require_POST
def hq_marketing_list_create(request):
    name = request.POST.get("name", "").strip()
    description = request.POST.get("description", "").strip()
    if len(name) < 2:
        return _render_hq_tab(request, "marketing", {"hq_error": "نام بانک شماره باید حداقل ۲ کاراکتر باشد."})
    MarketingContactList.objects.create(name=name, description=description)
    return _render_hq_tab(request, "marketing", {"hq_flash": f"بانک شماره «{name}» ایجاد شد."})


@_superuser_required
@require_POST
def hq_marketing_import(request):
    list_id = _parse_int(request.POST.get("list_id"))
    contact_list = get_object_or_404(MarketingContactList, id=list_id)
    raw_text = request.POST.get("raw_numbers", "")
    uploaded = request.FILES.get("numbers_file")
    if uploaded:
        if getattr(uploaded, "size", 0) > 2 * 1024 * 1024:
            return _render_hq_tab(
                request,
                "marketing",
                {"hq_error": "حجم فایل شماره‌ها نباید بیشتر از ۲ مگابایت باشد."},
            )
        try:
            raw_text = f"{raw_text}\n{uploaded.read().decode('utf-8', errors='ignore')}"
        except Exception:
            return _render_hq_tab(
                request,
                "marketing",
                {"hq_error": "خواندن فایل آپلودشده ناموفق بود. لطفاً یک فایل متنی یا CSV با رمزگذاری UTF-8 آپلود کنید."},
            )

    MAX_IMPORT_ROWS = 5000

    existing_phones = set(contact_list.contacts.values_list("phone", flat=True))
    to_create = []
    duplicates = 0
    invalid = 0

    for line in raw_text.replace(";", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        if "," in line or "\t" in line:
            parts = [p.strip() for p in line.replace("\t", ",").split(",") if p.strip()]
            found_phone = ""
            found_name = ""
            for p in parts:
                cand = normalize_phone(p)
                if is_valid_iran_mobile(cand) and not found_phone:
                    found_phone = cand
                elif not found_name:
                    found_name = p[:120]
            if found_phone:
                if found_phone in existing_phones:
                    duplicates += 1
                else:
                    existing_phones.add(found_phone)
                    to_create.append(
                        MarketingContact(contact_list=contact_list, phone=found_phone, full_name=found_name)
                    )
            else:
                invalid += len(parts) or 1
        else:
            for tok in [t.strip() for t in line.split() if t.strip()]:
                cand = normalize_phone(tok)
                if is_valid_iran_mobile(cand):
                    if cand in existing_phones:
                        duplicates += 1
                    else:
                        existing_phones.add(cand)
                        to_create.append(MarketingContact(contact_list=contact_list, phone=cand))
                else:
                    invalid += 1

    if len(to_create) > MAX_IMPORT_ROWS:
        return _render_hq_tab(
            request,
            "marketing",
            {"hq_error": f"در هر بار درون‌ریزی حداکثر {MAX_IMPORT_ROWS} شماره مجاز است (تعداد یافت‌شده: {len(to_create)})."},
        )
    if to_create:
        MarketingContact.objects.bulk_create(to_create, ignore_conflicts=True)

    return _render_hq_tab(
        request,
        "marketing",
        {
            "hq_flash": (
                f"درون‌ریزی در «{contact_list.name}» انجام شد: "
                f"{len(to_create)} شماره جدید، {duplicates} تکراری، {invalid} نامعتبر."
            )
        },
    )


@_superuser_required
@require_POST
def hq_marketing_list_delete(request, list_id):
    contact_list = get_object_or_404(MarketingContactList, id=list_id)
    name = contact_list.name
    contact_list.delete()
    return _render_hq_tab(request, "marketing", {"hq_flash": f"بانک شماره «{name}» حذف شد."})


@_superuser_required
@require_POST
def hq_marketing_send(request):
    title = request.POST.get("title", "").strip()
    target = request.POST.get("target", "").strip()
    message = request.POST.get("message", "").strip()

    if len(title) < 2 or len(message) < 5:
        return _render_hq_tab(request, "marketing", {"hq_error": "عنوان کمپین و متن پیامک را کامل وارد کنید."})

    contact_list = None
    if target.startswith("list:"):
        list_id = _parse_int(target.split(":", 1)[1])
        contact_list = MarketingContactList.objects.filter(id=list_id).first()
        if not contact_list:
            return _render_hq_tab(request, "marketing", {"hq_error": "بانک شماره انتخاب‌شده یافت نشد."})
        target_label = f"بانک شماره: {contact_list.name}"
        raw_phones = list(contact_list.contacts.values_list("phone", flat=True))
        phones = list(
            dict.fromkeys(normalize_phone(p) for p in raw_phones if is_valid_iran_mobile(normalize_phone(p)))
        )
    else:
        target_label, phones = _get_built_in_marketing_phones(target)
        if not target_label:
            return _render_hq_tab(request, "marketing", {"hq_error": "گروه هدف معتبر انتخاب نشده است."})

    if not phones:
        return _render_hq_tab(request, "marketing", {"hq_error": f"هیچ شماره معتبری در «{target_label}» وجود ندارد."})

    MAX_SYNC_RECIPIENTS = 250
    if len(phones) > MAX_SYNC_RECIPIENTS:
        return _render_hq_tab(
            request,
            "marketing",
            {
                "hq_error": (
                    f"برای جلوگیری از تایم‌اوت سرور، حداکثر {MAX_SYNC_RECIPIENTS} مخاطب در هر ارسال هم‌زمان مجاز است "
                    f"(تعداد فعلی: {len(phones)}). لطفاً لیست را به بخش‌های کوچک‌تر تقسیم کنید."
                )
            },
        )

    sent = 0
    failed = 0
    for ph in phones:
        ok, _ = send_marketing_sms(ph, message)
        if ok:
            sent += 1
        else:
            failed += 1

    MarketingCampaign.objects.create(
        title=title,
        target_key=target,
        target_label=target_label,
        contact_list=contact_list,
        message=message,
        total_recipients=len(phones),
        sent_count=sent,
        failed_count=failed,
    )
    return _render_hq_tab(
        request,
        "marketing",
        {"hq_flash": f"کمپین «{title}» برای {len(phones)} مخاطب اجرا شد (موفق: {sent}، ناموفق: {failed})."},
    )


@_superuser_required
@require_POST
def hq_marketing_banner_create(request):
    title = request.POST.get("title", "").strip()
    message = request.POST.get("message", "").strip()
    target = request.POST.get("target_audience", MarketingBanner.TargetAudience.ALL).strip()
    cta_label = request.POST.get("cta_label", "").strip()
    cta_url = request.POST.get("cta_url", "").strip()

    if len(title) < 2 or len(message) < 5:
        return _render_hq_tab(request, "marketing", {"hq_error": "عنوان و متن بنر را کامل وارد کنید."})
    if target not in MarketingBanner.TargetAudience.values:
        target = MarketingBanner.TargetAudience.ALL
    if cta_url and (not cta_url.startswith("/") or cta_url.startswith("//") or "\\" in cta_url):
        cta_url = "/dashboard/subscription/"

    MarketingBanner.objects.create(
        title=title,
        message=message,
        target_audience=target,
        cta_label=cta_label,
        cta_url=cta_url,
        is_active=True,
    )
    return _render_hq_tab(request, "marketing", {"hq_flash": f"بنر «{title}» در پنل مزون‌ها فعال شد."})


@_superuser_required
@require_POST
def hq_marketing_banner_toggle(request, banner_id):
    banner = get_object_or_404(MarketingBanner, id=banner_id)
    banner.is_active = not banner.is_active
    banner.save(update_fields=["is_active"])
    return _render_hq_tab(request, "marketing")


@_superuser_required
@require_POST
def hq_marketing_banner_delete(request, banner_id):
    banner = get_object_or_404(MarketingBanner, id=banner_id)
    banner.delete()
    return _render_hq_tab(request, "marketing", {"hq_flash": "بنر داخل پنل حذف شد."})



@_superuser_required
@require_POST
def hq_roadmap_toggle(request):
    """Toggle completion status of a roadmap item and persist it in RoadmapItemStatus."""
    item_key = (request.POST.get("item_key") or "").strip()
    item_def = ROADMAP_ITEM_MAP.get(item_key)
    if not item_def:
        return _render_hq_tab(request, "roadmap", {"hq_error": "آیتم نقشه راه یافت نشد."})

    row, created = RoadmapItemStatus.objects.get_or_create(
        item_key=item_key,
        defaults={
            "is_done": not item_def["default_done"],
            "updated_by": request.user,
        },
    )
    if not created:
        row.is_done = not row.is_done
        row.updated_by = request.user
        row.save(update_fields=["is_done", "updated_by", "updated_at"])

    state_label = "انجام‌شده" if row.is_done else "در انتظار"
    return _render_hq_tab(
        request,
        "roadmap",
        {"hq_flash": f"«{item_def['title']}» به حالت {state_label} تغییر یافت."},
    )


@_superuser_required
@require_POST
def hq_seo_run_scan(request):
    """Run a fresh in-process SEO/GEO audit and persist the snapshot."""
    prev = SeoAuditSnapshot.objects.order_by("-created_at", "-id").first()
    host = request.get_host().split(":")[0] or "masoorin.ir"
    snap = _persist_seo_scan(request.user, host=host)
    if prev:
        diff = snap.overall_score - prev.overall_score
        diff_label = f"+{diff}" if diff > 0 else str(diff)
        msg = f"اسکن زنده سئو انجام شد: امتیاز {snap.overall_score}/100 ({diff_label} نسبت به اسکن قبل)."
    else:
        msg = f"اولین اسکن زنده سئو با موفقیت انجام شد: امتیاز {snap.overall_score}/100."
    return _render_hq_tab(request, "seo", {"hq_flash": msg})


@_superuser_required
@require_POST
def hq_seo_action_toggle(request):
    """Toggle completion status of an SEO action item."""
    item_id = _parse_int(request.POST.get("item_id"), 0)
    item = get_object_or_404(SeoActionItem, id=item_id)
    item.is_done = not item.is_done
    item.updated_by = request.user
    item.save(update_fields=["is_done", "updated_by", "updated_at"])
    state_label = "انجام‌شده" if item.is_done else "در انتظار"
    return _render_hq_tab(
        request,
        "seo",
        {"hq_flash": f"«{item.title}» به حالت {state_label} تغییر یافت.", "seo_active_subtab": "actions"},
    )


@_superuser_required
@require_POST
def hq_seo_action_add(request):
    """Create a custom SEO or growth task inside HQ."""
    title = (request.POST.get("title") or "").strip()[:220]
    category = (request.POST.get("category") or SeoActionItem.Category.CONTENT).strip()
    severity = (request.POST.get("severity") or SeoActionItem.Severity.MEDIUM).strip()
    recommendation = (request.POST.get("recommendation") or "").strip()[:1000]

    if len(title) < 3:
        return _render_hq_tab(request, "seo", {"hq_error": "عنوان اقدام را حداقل ۳ کاراکتر وارد کنید.", "seo_active_subtab": "actions"})
    if category not in SeoActionItem.Category.values:
        category = SeoActionItem.Category.CONTENT
    if severity not in SeoActionItem.Severity.values:
        severity = SeoActionItem.Severity.MEDIUM

    SeoActionItem.objects.create(
        item_key=f"manual_{secrets.token_hex(6)}",
        category=category,
        severity=severity,
        title=title,
        detail="اقدام ثبت‌شده توسط مدیر کل",
        recommendation=recommendation,
        is_done=False,
        is_manual=True,
        updated_by=request.user,
    )
    return _render_hq_tab(
        request,
        "seo",
        {"hq_flash": f"اقدام «{title}» به چک‌لیست سئو اضافه شد.", "seo_active_subtab": "actions"},
    )


@_superuser_required
@require_POST
def hq_seo_action_delete(request, item_id):
    """Delete a manually added SEO action item."""
    item = get_object_or_404(SeoActionItem, id=item_id, is_manual=True)
    title = item.title
    item.delete()
    return _render_hq_tab(
        request,
        "seo",
        {"hq_flash": f"اقدام دستی «{title}» حذف شد.", "seo_active_subtab": "actions"},
    )
