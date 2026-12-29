import csv
import json
import os
import random
import secrets
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.hashers import make_password
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape as html_escape
from django.views.decorators.http import require_POST
from xml.sax.saxutils import escape as xml_escape
from .ratelimit import check_rate_limit, format_wait_fa, get_client_ip, reset_rate_limit
from .feature_pages import ALL_MARKETING_PAGES, COMPARE_PAGE, FEATURE_PAGES
from .guides import GUIDES
from .gateways import (
    SMS_PACKS,
    SUBSCRIPTION_PLANS,
    calculate_plan_checkout,
    get_active_gateway_name,
    get_sms_pack,
    get_sms_packs,
    get_subscription_plans,
    request_gateway_payment,
    verify_gateway_payment,
)
from .models import (
    Atelier,
    AtelierMember,
    ConsultationRequest,
    Customer,
    MarketingBanner,
    Measurement,
    OTPCode,
    Order,
    PageVisitStat,
    PlatformSettings,
    PromoCode,
    SubscriptionPayment,
)
from .sms import (
    is_valid_iran_mobile,
    normalize_phone,
    send_admin_payment_alert_sms,
    send_delivery_ready_sms,
    send_fitting_sms,
    send_otp_sms,
    send_subscription_sms,
)
from .templatetags.jalali_tags import gregorian_to_jalali, parse_jalali_or_iso, to_jalali, to_jalali_short

User = get_user_model()


_BOT_UA_MARKERS = (
    "bot", "spider", "crawl", "slurp", "headless", "lighthouse", "pagespeed",
    "gtmetrix", "curl", "wget", "python", "httpx", "aiohttp", "urllib",
    "go-http-client", "java/", "scrapy", "axios", "node-fetch", "okhttp",
    "libwww", "perl", "ruby", "php/", "postman", "insomnia", "uptime",
    "monitor", "pingdom", "statuscake", "betterstack", "checkly", "probe",
    "scanner", "censys", "shodan", "zgrab", "masscan", "nmap", "nikto",
    "nuclei", "sqlmap", "preview", "whatsapp", "telegram", "facebookexternalhit",
    "twitterbot", "linkedinbot", "discordbot", "slackbot", "archive.org",
    "selenium", "playwright", "puppeteer", "phantomjs", "chrome-lighthouse",
)

def _is_likely_bot(request) -> bool:
    """Filter out empty/non-browser UAs, scanners, uptime checks, and link previewers."""
    ua = (request.META.get("HTTP_USER_AGENT") or "").strip().lower()
    if not ua or len(ua) < 20 or "mozilla/" not in ua:
        return True
    if any(m in ua for m in _BOT_UA_MARKERS):
        return True
    # Skip non-document prefetches/subresource probes when browser sends Sec-Fetch-Dest
    sec_dest = (request.META.get("HTTP_SEC_FETCH_DEST") or "").strip().lower()
    if sec_dest and sec_dest not in ("document", "empty"):
        return True
    return False


def _sanitize_visit_source(raw: str) -> str:
    """Allow only compact, clean attribution labels to prevent DB bloat from random query strings."""
    import re

    cleaned = re.sub(r"[^A-Za-z0-9._-]", "", (raw or "").strip()).lower()
    return cleaned[:40] if cleaned else "direct"


def _capture_acq_source(request, track_visit=False):
    """Capture full UTM attribution, first landing page, and optional daily visit stat."""
    raw_source = (
        request.GET.get("ref")
        or request.GET.get("utm_source")
        or request.GET.get("source")
        or ""
    ).strip()[:60]
    raw_medium = (request.GET.get("utm_medium") or "").strip()[:60]
    raw_campaign = (request.GET.get("utm_campaign") or "").strip()[:80]
    clean_path = (request.path or "/")[:120]

    if raw_source:
        request.session["acq_source"] = raw_source
    if raw_medium:
        request.session["utm_medium"] = raw_medium
    if raw_campaign:
        request.session["utm_campaign"] = raw_campaign
    if not request.session.get("landing_page"):
        request.session["landing_page"] = clean_path

    user = getattr(request, "user", None)
    if track_visit and request.method == "GET" and not (user and user.is_authenticated and user.is_superuser):
        if not _is_likely_bot(request):
            # Classify source cleanly without storing any PII
            if raw_source:
                src_label = _sanitize_visit_source(raw_source)
            elif request.session.get("acq_source"):
                src_label = _sanitize_visit_source(request.session["acq_source"])
            else:
                ref_hdr = (request.META.get("HTTP_REFERER") or "").strip()
                if ref_hdr:
                    ref_host = (urlparse(ref_hdr).hostname or "").lower()
                    own_host = (request.get_host() or "").split(":")[0].lower()
                    if ref_host and ref_host != own_host:
                        if "google." in ref_host:
                            src_label = "google"
                        elif "bing." in ref_host:
                            src_label = "bing"
                        elif "instagram." in ref_host:
                            src_label = "instagram"
                        elif "t.me" in ref_host or "telegram" in ref_host:
                            src_label = "telegram"
                        elif "aparat." in ref_host:
                            src_label = "aparat"
                        else:
                            src_label = _sanitize_visit_source(ref_host)
                    else:
                        src_label = "internal"
                else:
                    src_label = "direct"

            if src_label != "internal":
                today = timezone.localdate()
                # Cap unique sources per day so random ?ref= spam cannot bloat PageVisitStat
                if not PageVisitStat.objects.filter(day=today, source=src_label).exists():
                    distinct_sources = (
                        PageVisitStat.objects.filter(day=today)
                        .values("source")
                        .distinct()
                        .count()
                    )
                    if distinct_sources >= 50:
                        src_label = "other"
                stat, created = PageVisitStat.objects.get_or_create(
                    day=today,
                    path=clean_path,
                    source=src_label,
                    defaults={"hits": 1},
                )
                if not created:
                    PageVisitStat.objects.filter(pk=stat.pk).update(hits=F("hits") + 1)


def landing(request):
    """Render the public landing page for Masoorin."""
    _capture_acq_source(request, track_visit=True)
    plans = get_subscription_plans()
    return render(
        request,
        "atelier/landing.html",
        {
            "plans": plans,
            "low_price_rial": plans["starter"]["monthly_price"] * 10,
            "high_price_rial": plans["business"]["monthly_price"] * 10,
        },
    )


def feature_page(request, slug):
    """Render an SEO-optimized feature landing page."""
    from django.http import Http404

    page = FEATURE_PAGES.get(slug)
    if not page:
        raise Http404("صفحه مورد نظر یافت نشد.")
    _capture_acq_source(request, track_visit=True)
    related = [ALL_MARKETING_PAGES[s] for s in page["related_slugs"] if s in ALL_MARKETING_PAGES]
    return render(request, "atelier/feature_page.html", {"page": page, "related_pages": related})


def compare_notebook_page(request):
    """Render the dedicated comparison page (notebook & WhatsApp vs Masoorin)."""
    _capture_acq_source(request, track_visit=True)
    related = [ALL_MARKETING_PAGES[s] for s in COMPARE_PAGE["related_slugs"] if s in ALL_MARKETING_PAGES]
    return render(request, "atelier/feature_page.html", {"page": COMPARE_PAGE, "related_pages": related})


def guides_index(request):
    """Render the educational guides hub (/guides/)."""
    _capture_acq_source(request, track_visit=True)
    return render(request, "atelier/guides_index.html", {"guides": list(GUIDES.values())})


def guide_detail(request, slug):
    """Render a single practical guide article (/guides/<slug>/)."""
    from django.http import Http404

    guide = GUIDES.get(slug)
    if not guide:
        raise Http404("راهنمای مورد نظر یافت نشد.")
    _capture_acq_source(request, track_visit=True)
    related = [GUIDES[s] for s in guide["related_slugs"] if s in GUIDES]
    return render(request, "atelier/guide_detail.html", {"guide": guide, "related_guides": related})


def privacy_policy(request):
    """Render the dedicated privacy, data security, and terms of service page."""
    _capture_acq_source(request, track_visit=True)
    return render(request, "atelier/privacy.html")


def story_page(request):
    """Render the editorial 'Story of Masoorin' page (/story/)."""
    _capture_acq_source(request, track_visit=True)
    return render(request, "atelier/story.html")


def robots_txt(request):
    """Serve robots.txt instructing search engines and AI crawlers on public vs private routes."""
    sitemap_url = request.build_absolute_uri(reverse("atelier:sitemap_xml"))
    disallows = [
        "Disallow: /dashboard/",
        "Disallow: /hq/",
        "Disallow: /admin/",
        "Disallow: /track/",
        "Disallow: /auth/",
        "Disallow: /pwa-start/",
    ]
    lines = [
        "User-agent: *",
        "Allow: /",
        *disallows,
        "",
        "User-agent: GPTBot",
        "Allow: /",
        *disallows,
        "",
        "User-agent: OAI-SearchBot",
        "Allow: /",
        *disallows,
        "",
        "User-agent: ClaudeBot",
        "Allow: /",
        *disallows,
        "",
        "User-agent: PerplexityBot",
        "Allow: /",
        *disallows,
        "",
        f"Sitemap: {sitemap_url}",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")


def llms_txt(request):
    """Serve /llms.txt so AI answer engines can accurately understand and cite Masoorin."""
    base = f"{request.scheme}://{request.get_host()}"
    plans = get_subscription_plans()
    lines = [
        "# ماسورین (Masoorin)",
        "",
        "> پلتفرم ابری و موبایلی مدیریت هوشمند مزون‌ها و خیاطی‌های سفارشی‌دوز در ایران.",
        "",
        "ماسورین (برگرفته از ماسوره خیاطی) جایگزین دفترچه کاغذی و پیگیری‌های پراکنده در واتساپ برای مزون‌های مانتو، لباس مجلسی، عروس و خیاطان سفارشی‌دوز است. تمام امکانات بدون نیاز به نصب اپلیکیشن روی گوشی و لپ‌تاپ اجرا می‌شوند.",
        "",
        "## امکانات کلیدی",
        "- پرونده دیجیتال مشتریان و ثبت سریع اندازه‌های بدن و یادداشت‌های الگو",
        "- تقویم هوشمند نوبت‌های پرو و موعد تحویل روزانه و هفتگی",
        "- پیوست عکس مدل و پارچه برای هر سفارش و ثبت بیعانه/مانده‌حساب",
        "- ارسال پیامک خودکار اطلاع‌رسانی و یادآوری ۲۴ ساعت قبل از پرو با نام مزون",
        "- کوک‌نما: صفحه اختصاصی پیگیری آنلاین وضعیت دوخت و سفارش توسط مشتری (بدون نیاز به نصب برنامه)",
        "",
        "## تعرفه‌ها (همراه با ۱۴ روز تست رایگان)",
        f"- پلن {plans['starter']['name']}: ماهانه {plans['starter']['monthly_price']:,} تومان",
        f"- پلن {plans['pro']['name']}: ماهانه {plans['pro']['monthly_price']:,} تومان",
        f"- پلن {plans['business']['name']}: ماهانه {plans['business']['monthly_price']:,} تومان",
        "",
        "## لینک‌های مهم",
        f"- [صفحه اصلی و معرفی ماسورین]({base}/)",
        f"- [دفترچه دیجیتال اندازه‌های خیاطی]({base}/features/measurements/)",
        f"- [تقویم هوشمند نوبت پرو و تحویل]({base}/features/fitting-calendar/)",
        f"- [پیامک خودکار و کوک‌نما]({base}/features/sms-tracking/)",
        f"- [مقایسه دفترچه کاغذی در برابر ماسورین]({base}/compare/notebook-vs-masoorin/)",
        f"- [راهنما و آموزش‌های کاربردی مزون‌داری]({base}/guides/)",
        f"- [چک‌لیست ساده اندازه‌گیری مانتو و لباس مجلسی]({base}/guides/measurement-checklist/)",
        f"- [چطور از کنسلی و فراموشی نوبت پرو جلوگیری کنیم؟]({base}/guides/reduce-fitting-no-shows/)",
        f"- [روش ساده ثبت بیعانه و تسویه‌حساب توی مزون]({base}/guides/deposit-tracking-guide/)",
        f"- [شروع ۱۴ روز تست رایگان]({base}/register/)",
        f"- [قوانین، امنیت اطلاعات و حریم خصوصی]({base}/privacy/)",
        f"- [نقشه سایت XML]({base}/sitemap.xml)",
        "",
        "## ارتباط و پشتیبانی",
        "- شماره تماس: 09375944801",
        "- ایمیل: mhkhademi87@gmail.com",
        "- موقعیت: همدان و سراسر ایران (شنبه تا پنج‌شنبه، ۹ تا ۱۸)",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def sitemap_xml(request):
    """Serve dynamic XML sitemap for public indexable Masoorin pages."""
    today = timezone.localdate().isoformat()
    urls = [
        (request.build_absolute_uri(reverse("atelier:landing")), today, "weekly", "1.0"),
        (request.build_absolute_uri(reverse("atelier:feature_measurements")), today, "monthly", "0.9"),
        (request.build_absolute_uri(reverse("atelier:feature_fitting_calendar")), today, "monthly", "0.9"),
        (request.build_absolute_uri(reverse("atelier:feature_sms_tracking")), today, "monthly", "0.9"),
        (request.build_absolute_uri(reverse("atelier:compare_notebook")), today, "monthly", "0.8"),
        (request.build_absolute_uri(reverse("atelier:guides_index")), today, "weekly", "0.8"),
        *[
            (request.build_absolute_uri(reverse("atelier:guide_detail", args=[slug])), g["date_iso"], "monthly", "0.8")
            for slug, g in GUIDES.items()
        ],
        (request.build_absolute_uri(reverse("atelier:register")), today, "monthly", "0.8"),
        (request.build_absolute_uri(reverse("atelier:story")), today, "monthly", "0.7"),
        (request.build_absolute_uri(reverse("atelier:privacy")), today, "monthly", "0.6"),
    ]
    items = "\n".join(
        f"  <url>\n    <loc>{xml_escape(loc)}</loc>\n    <lastmod>{xml_escape(lastmod)}</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for loc, lastmod, freq, prio in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>\n"
    )
    return HttpResponse(xml, content_type="application/xml; charset=utf-8")


def custom_400(request, exception=None):
    """Render branded Persian 400 page."""
    return render(request, "400.html", status=400)


def custom_403(request, exception=None):
    """Render branded Persian 403 page."""
    return render(request, "403.html", status=403)


def custom_404(request, exception=None):
    """Render branded Persian 404 page."""
    return render(request, "404.html", status=404)


def custom_500(request):
    """Render branded Persian 500 page without touching DB/session context."""
    return render(request, "500.html", status=500)


def serve_protected_media(request, rel_path):
    """Serve uploaded media strictly after authentication & ownership checks.

    In production (DEBUG=False), delegates file streaming to Nginx via X-Accel-Redirect
    pointing at the internal /_protected_media/ location.
    """
    import mimetypes
    import posixpath
    from pathlib import Path
    from django.conf import settings
    from django.http import FileResponse, Http404

    # Reject traversal, absolute paths, and unexpected characters
    clean = posixpath.normpath((rel_path or "").replace("\\", "/")).lstrip("/")
    if not clean or clean.startswith("..") or "/../" in f"/{clean}/" or "\x00" in clean:
        raise Http404("File not found")

    media_root = Path(settings.MEDIA_ROOT).resolve()
    file_path = (media_root / clean).resolve()
    if not str(file_path).startswith(str(media_root) + os.sep) or not file_path.is_file():
        raise Http404("File not found")

    authorized = False
    user = request.user
    is_super = bool(user.is_authenticated and user.is_superuser)
    user_atelier = _get_user_atelier(user, request) if user.is_authenticated else None

    if clean.startswith("receipts/"):
        payment = SubscriptionPayment.objects.select_related("atelier").filter(receipt_image=clean).first()
        if not payment:
            raise Http404("File not found")
        if is_super or (user_atelier and payment.atelier_id == user_atelier.id and _is_atelier_owner(user, user_atelier)):
            authorized = True
    elif clean.startswith("orders/models/"):
        order = Order.objects.select_related("atelier").filter(model_image=clean).first()
        if not order:
            raise Http404("File not found")
        viewed = request.session.get("viewed_tracks", [])
        if is_super or (user_atelier and order.atelier_id == user_atelier.id) or order.tracking_code in viewed:
            authorized = True
    else:
        raise Http404("File not found")

    if not authorized:
        return HttpResponse("دسترسی غیرمجاز", status=403)

    safe_inline_types = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    content_type, _ = mimetypes.guess_type(file_path.name)
    is_safe_inline = content_type in safe_inline_types
    if not is_safe_inline:
        content_type = "application/octet-stream"

    if settings.DEBUG:
        resp = FileResponse(file_path.open("rb"), content_type=content_type)
    else:
        resp = HttpResponse(content_type=content_type)
        resp["X-Accel-Redirect"] = f"/_protected_media/{clean}"

    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp["Cache-Control"] = "private, max-age=3600"
    if not is_safe_inline:
        resp["Content-Disposition"] = f'attachment; filename="{file_path.name}"'
    return resp


def pwa_start(request):
    """Route installed PWA launches to dashboard when signed in, else landing."""
    if request.user.is_authenticated:
        return redirect("atelier:dashboard")
    return redirect("atelier:landing")


def manifest_json(request):
    """Serve Web App Manifest for installing Masoorin as a standalone PWA."""
    payload = {
        "name": "ماسورین | مدیریت هوشمند مزون و خیاطی",
        "short_name": "ماسورین",
        "description": "نرم‌افزار ابری و موبایلی مدیریت مزون، اندازه‌های مشتری، نوبت پرو و پیامک خودکار",
        "start_url": reverse("atelier:pwa_start"),
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "dir": "rtl",
        "lang": "fa-IR",
        "background_color": "#141418",
        "theme_color": "#8B263E",
        "icons": [
            {
                "src": static("images/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": static("images/logo.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": static("images/icon-maskable-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "maskable",
            },
            {
                "src": static("images/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    return JsonResponse(payload, content_type="application/manifest+json; charset=utf-8")


def service_worker(request):
    """Serve root-scoped Service Worker for Masoorin PWA."""
    js = """const CACHE_NAME = 'masoorin-pwa-v5';
const STATIC_PREFIX = '/static/';

self.addEventListener('install', (event) => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/track/') || url.pathname.startsWith('/hq/') || url.pathname.startsWith('/admin/')) {
    return;
  }

  if (url.pathname.startsWith(STATIC_PREFIX)) {
    event.respondWith(
      caches.open(CACHE_NAME).then((cache) =>
        cache.match(req).then((cached) => {
          const networkFetch = fetch(req).then((res) => {
            if (res && res.ok) cache.put(req, res.clone());
            return res;
          }).catch(() => cached);
          return cached || networkFetch;
        })
      )
    );
    return;
  }

  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).catch(() =>
        new Promise((resolve) => setTimeout(resolve, 600)).then(() => fetch(req))
      ).catch(() =>
        new Response(
          '<!DOCTYPE html><html lang="fa" dir="rtl"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>آفلاین | ماسورین</title><style>@font-face{font-family:"IRANSansX";src:url("/static/fonts/IRANSansXFaNum-Regular.woff2") format("woff2");font-weight:400;font-display:swap}@font-face{font-family:"IRANSansX";src:url("/static/fonts/IRANSansXFaNum-Bold.woff2") format("woff2");font-weight:700;font-display:swap}@font-face{font-family:"IRANSansX";src:url("/static/fonts/IRANSansXFaNum-ExtraBold.woff2") format("woff2");font-weight:800;font-display:swap}*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}html,body{height:100%;overflow:hidden}body{font-family:"IRANSansX",Tahoma,sans-serif;background:#140b0f;color:#fff8f0;display:flex;align-items:center;justify-content:center;min-height:100dvh;padding:20px;text-align:center}main{width:100%;max-width:420px;background:#221117;border:1px solid rgba(212,175,55,.32);border-radius:20px;padding:28px 24px}h1{font-size:20px;font-weight:800;margin-bottom:10px;color:#d4af37}p{font-size:14px;line-height:1.85;opacity:.88;margin-bottom:20px}button{background:#d4af37;color:#140b0f;border:none;border-radius:10px;padding:10px 24px;font-weight:700;font-size:14px;font-family:inherit;cursor:pointer}</style></head><body><main><h1>اتصال اینترنت برقرار نیست</h1><p>برای مشاهده و ثبت اطلاعات مزون، لطفاً اتصال اینترنت خود را بررسی کنید و دوباره تلاش کنید.</p><button onclick="location.reload()">تلاش مجدد</button></main></body></html>',
          { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
        )
      )
    );
  }
});
"""
    resp = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    resp["Cache-Control"] = "no-cache"
    return resp


def _check_otp_send_limit(request, purpose: str, phone: str) -> str | None:
    """Return Persian error message if OTP sending exceeds cooldown or hourly/IP limits."""
    ip = get_client_ip(request)
    ok_ip, wait_ip = check_rate_limit("otp_ip", ip, limit=10, window_seconds=900)
    if not ok_ip:
        return f"تعداد درخواست‌های شما زیاد است. لطفاً {format_wait_fa(wait_ip)} دیگر تلاش کنید."

    ok_cool, wait_cool = check_rate_limit(f"otp_cool:{purpose}", phone, limit=1, window_seconds=60)
    if not ok_cool:
        return f"کد تایید به‌تازگی ارسال شده است. لطفاً {format_wait_fa(wait_cool)} صبر کنید."

    ok_hour, wait_hour = check_rate_limit(f"otp_hour:{purpose}", phone, limit=5, window_seconds=3600)
    if not ok_hour:
        return f"سقف ارسال کد برای این شماره تکمیل شده است. لطفاً {format_wait_fa(wait_hour)} دیگر تلاش کنید."
    return None


@require_POST
def request_consultation(request):
    """Save a callback phone number submitted from the landing page via HTMX."""
    ip = get_client_ip(request)
    ok_ip, wait_ip = check_rate_limit("consult_ip", ip, limit=5, window_seconds=900)
    if not ok_ip:
        return HttpResponse(
            f'<div class="consult-msg consult-error">تعداد درخواست‌های شما زیاد است. لطفاً {format_wait_fa(wait_ip)} دیگر تلاش کنید.</div>'
        )

    phone = normalize_phone(request.POST.get("phone", ""))
    if not is_valid_iran_mobile(phone):
        return HttpResponse(
            '<div class="consult-msg consult-error">لطفاً یک شماره موبایل معتبر وارد کنید (مثلاً 09123456789).</div>'
        )

    ok_phone, wait_phone = check_rate_limit("consult_phone", phone, limit=2, window_seconds=3600)
    if not ok_phone:
        return HttpResponse(
            f'<div class="consult-msg consult-error">درخواست مشاوره برای این شماره قبلاً ثبت شده است. لطفاً {format_wait_fa(wait_phone)} دیگر تلاش کنید.</div>'
        )

    ConsultationRequest.objects.create(
        phone=phone,
        acquisition_source=request.session.get("acq_source", ""),
        utm_medium=request.session.get("utm_medium", ""),
        utm_campaign=request.session.get("utm_campaign", ""),
        landing_page=request.session.get("landing_page", ""),
    )
    return HttpResponse(
        '<div class="consult-msg consult-success">شماره شما ثبت شد. همکاران ما در اسرع وقت با شما تماس می‌گیرند.</div>'
    )


def auth_page(request, default_tab="login"):
    """Render unified Login, Register, and Forgot Password page."""
    tab = request.GET.get("tab", default_tab)
    _capture_acq_source(request, track_visit=(tab == "register"))
    if request.user.is_authenticated:
        return redirect("atelier:dashboard")
    if tab not in ("login", "register", "forgot"):
        tab = "login"
    return render(
        request,
        "atelier/auth.html",
        {"initial_tab": tab, "provinces": Atelier.Province.choices},
    )


@require_POST
def login_submit(request):
    """Authenticate an atelier owner via mobile number (or admin username) and password (HTMX)."""
    ip = get_client_ip(request)
    ok_ip, wait_ip = check_rate_limit("login_ip", ip, limit=12, window_seconds=300)
    if not ok_ip:
        return HttpResponse(
            f'<div class="auth-alert auth-alert-error">تلاش‌های ناموفق زیاد بوده است. لطفاً {format_wait_fa(wait_ip)} دیگر تلاش کنید.</div>'
        )

    raw_identifier = request.POST.get("phone", "").strip()
    phone = normalize_phone(raw_identifier)
    password = request.POST.get("password", "")

    if not raw_identifier or not password:
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">شماره موبایل و رمز عبور را به درستی وارد کنید.</div>'
        )

    is_phone = is_valid_iran_mobile(phone)
    username = phone if is_phone else raw_identifier
    acct_key = username.lower()
    ok_acct, wait_acct = check_rate_limit("login_acct", acct_key, limit=8, window_seconds=900)
    if not ok_acct:
        return HttpResponse(
            f'<div class="auth-alert auth-alert-error">تلاش‌های ناموفق برای این حساب زیاد بوده است. لطفاً {format_wait_fa(wait_acct)} دیگر تلاش کنید.</div>'
        )

    user = authenticate(request, username=username, password=password)
    if user is None:
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">شماره موبایل یا رمز عبور اشتباه است.</div>'
        )
    if not is_phone and not (user.is_staff or user.is_superuser):
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">لطفاً شماره موبایل معتبر خود را وارد کنید.</div>'
        )

    reset_rate_limit("login_acct", acct_key)
    login(request, user)
    resp = HttpResponse("")
    resp["HX-Redirect"] = "/dashboard/"
    return resp


def _is_weak_password(password: str, phone: str = "") -> str | None:
    """Block trivial passwords while still allowing simple non-trivial numeric/text passwords for staff."""
    from django.contrib.auth.password_validation import CommonPasswordValidator
    from django.core.exceptions import ValidationError

    if len(password) < 8:
        return "رمز عبور باید حداقل ۸ کاراکتر باشد."
    if len(set(password)) <= 2:
        return "رمز عبور خیلی ساده است (تکرار یک یا دو کاراکتر). لطفاً رمز دیگری انتخاب کنید."
    norm_p = normalize_phone(phone) if phone else ""
    pw_lower = password.strip().lower()
    if norm_p and (pw_lower == norm_p or (len(norm_p) >= 8 and norm_p[-8:] in pw_lower)):
        return "رمز عبور نباید شبیه شماره موبایل شما باشد."
    try:
        CommonPasswordValidator().validate(password)
    except ValidationError:
        return "این رمز عبور خیلی رایج و قابل حدس است. لطفاً رمز دیگری انتخاب کنید."
    return None


@require_POST
def register_send_otp(request):
    """Validate registration data, store in session, and send OTP (HTMX)."""
    atelier_name = request.POST.get("atelier_name", "").strip()
    owner_name = request.POST.get("owner_name", "").strip()
    phone = normalize_phone(request.POST.get("phone", ""))
    province = request.POST.get("province", "").strip()
    if province not in Atelier.Province.values:
        province = ""
    password = request.POST.get("password", "")

    if len(atelier_name) < 2 or len(owner_name) < 2:
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">نام مزون و نام و نام خانوادگی را کامل وارد کنید.</div>'
        )
    if not is_valid_iran_mobile(phone):
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">شماره موبایل معتبر نیست (مثال: 09123456789).</div>'
        )
    pw_err = _is_weak_password(password, phone)
    if pw_err:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{pw_err}</div>')
    ok_probe, wait_probe = check_rate_limit("otp_probe_ip", get_client_ip(request), limit=20, window_seconds=600)
    if not ok_probe:
        return HttpResponse(
            f'<div class="auth-alert auth-alert-error">تعداد درخواست‌ها بیش از حد مجاز است. لطفاً {format_wait_fa(wait_probe)} دیگر تلاش کنید.</div>'
        )
    if User.objects.filter(username=phone).exists():
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">این شماره موبایل قبلاً ثبت‌نام کرده است. از تب ورود استفاده کنید.</div>'
        )

    limit_err = _check_otp_send_limit(request, "register", phone)
    if limit_err:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{limit_err}</div>')

    code = f"{10000 + secrets.randbelow(90000)}"
    OTPCode.objects.filter(phone=phone, purpose=OTPCode.Purpose.REGISTER, is_used=False).update(is_used=True)
    OTPCode.objects.create(
        phone=phone,
        code=OTPCode.hash_code(phone, OTPCode.Purpose.REGISTER, code),
        purpose=OTPCode.Purpose.REGISTER,
    )

    ok, mode = send_otp_sms(phone, code)
    if not ok:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{html_escape(mode)}</div>')

    request.session["pending_register"] = {
        "atelier_name": atelier_name,
        "owner_name": owner_name,
        "phone": phone,
        "province": province,
        "password_hash": make_password(password),
    }
    return render(
        request,
        "atelier/partials/otp_verify.html",
        {"phone": phone, "dev_code": code if mode == "dev" else ""},
    )


@require_POST
def register_verify_otp(request):
    """Verify OTP, create User + Atelier, and log in (HTMX)."""
    pending = request.session.get("pending_register")
    if not pending:
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">نشست ثبت‌نام منقضی شده است. لطفاً دوباره اطلاعات را وارد کنید.</div>'
        )

    code_input = normalize_phone(request.POST.get("code", ""))
    phone = pending["phone"]
    with transaction.atomic():
        otp = (
            OTPCode.objects.select_for_update()
            .filter(phone=phone, purpose=OTPCode.Purpose.REGISTER, is_used=False)
            .first()
        )

        if not otp or not otp.is_valid:
            return HttpResponse(
                '<div class="auth-alert auth-alert-error">کد تایید منقضی شده است. لطفاً دوباره کد بگیرید.</div>'
            )

        if not otp.matches(code_input):
            otp.attempts += 1
            if otp.attempts >= 5:
                otp.is_used = True
                otp.save(update_fields=["attempts", "is_used"])
                return HttpResponse(
                    '<div class="auth-alert auth-alert-error">تعداد تلاش‌های اشتباه زیاد بود. لطفاً کد جدید دریافت کنید.</div>'
                )
            otp.save(update_fields=["attempts"])
            return HttpResponse(
                '<div class="auth-alert auth-alert-error">کد وارد شده اشتباه است.</div>'
            )

        otp.is_used = True
        otp.save(update_fields=["is_used"])
        user = User(username=phone, first_name=pending["owner_name"])
        if "password_hash" in pending:
            user.password = pending["password_hash"]
        else:
            user.set_password(pending.get("password", ""))
        user.save()
        pending_invites = list(
            AtelierMember.objects.select_for_update().filter(
                phone=phone,
                is_active=True,
                atelier__is_active=True,
                atelier__plan=Atelier.Plan.BUSINESS,
            )
        )
        if pending_invites:
            for inv in pending_invites:
                if inv.user_id != user.id:
                    inv.user = user
                    inv.save(update_fields=["user"])
        else:
            acq_source = request.session.get("acq_source", "")
            referrer = None
            if acq_source.upper().startswith("A-"):
                referrer = Atelier.objects.filter(public_id=acq_source.upper()).first()
            Atelier.objects.create(
                name=pending["atelier_name"],
                owner=user,
                phone=phone,
                province=pending.get("province", ""),
                acquisition_source=acq_source,
                utm_medium=request.session.get("utm_medium", ""),
                utm_campaign=request.session.get("utm_campaign", ""),
                landing_page=request.session.get("landing_page", ""),
                referred_by=referrer,
            )

    request.session.pop("pending_register", None)
    login(request, user)
    resp = HttpResponse("")
    resp["HX-Redirect"] = "/dashboard/"
    return resp


@require_POST
def reset_send_otp(request):
    """Send password reset OTP (HTMX)."""
    phone = normalize_phone(request.POST.get("phone", ""))
    if not is_valid_iran_mobile(phone):
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">لطفاً شماره موبایل معتبر وارد کنید.</div>'
        )

    ok_probe, wait_probe = check_rate_limit("otp_probe_ip", get_client_ip(request), limit=20, window_seconds=600)
    if not ok_probe:
        return HttpResponse(
            f'<div class="auth-alert auth-alert-error">تعداد درخواست‌ها بیش از حد مجاز است. لطفاً {format_wait_fa(wait_probe)} دیگر تلاش کنید.</div>'
        )
    if not User.objects.filter(username=phone).exists():
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">حسابی با این شماره موبایل پیدا نشد.</div>'
        )

    limit_err = _check_otp_send_limit(request, "reset", phone)
    if limit_err:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{limit_err}</div>')

    code = f"{10000 + secrets.randbelow(90000)}"
    OTPCode.objects.filter(phone=phone, purpose=OTPCode.Purpose.RESET, is_used=False).update(is_used=True)
    OTPCode.objects.create(
        phone=phone,
        code=OTPCode.hash_code(phone, OTPCode.Purpose.RESET, code),
        purpose=OTPCode.Purpose.RESET,
    )

    ok, mode = send_otp_sms(phone, code)
    if not ok:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{html_escape(mode)}</div>')

    request.session["pending_reset_phone"] = phone
    return render(
        request,
        "atelier/partials/reset_verify.html",
        {"phone": phone, "dev_code": code if mode == "dev" else ""},
    )


@require_POST
def reset_verify_otp(request):
    """Verify OTP and set new password (HTMX)."""
    phone = request.session.get("pending_reset_phone")
    if not phone:
        return HttpResponse(
            '<div class="auth-alert auth-alert-error">نشست بازیابی منقضی شده است. لطفاً دوباره شماره را وارد کنید.</div>'
        )

    code_input = normalize_phone(request.POST.get("code", ""))
    new_password = request.POST.get("new_password", "")
    pw_err = _is_weak_password(new_password, phone)
    if pw_err:
        return HttpResponse(f'<div class="auth-alert auth-alert-error">{pw_err}</div>')

    with transaction.atomic():
        otp = (
            OTPCode.objects.select_for_update()
            .filter(phone=phone, purpose=OTPCode.Purpose.RESET, is_used=False)
            .first()
        )
        if not otp or not otp.is_valid:
            return HttpResponse(
                '<div class="auth-alert auth-alert-error">کد تایید منقضی شده است. لطفاً دوباره کد بگیرید.</div>'
            )

        if not otp.matches(code_input):
            otp.attempts += 1
            if otp.attempts >= 5:
                otp.is_used = True
                otp.save(update_fields=["attempts", "is_used"])
                return HttpResponse(
                    '<div class="auth-alert auth-alert-error">تعداد تلاش‌های اشتباه زیاد بود. لطفاً کد جدید دریافت کنید.</div>'
                )
            otp.save(update_fields=["attempts"])
            return HttpResponse(
                '<div class="auth-alert auth-alert-error">کد وارد شده اشتباه است.</div>'
            )

        otp.is_used = True
        otp.save(update_fields=["is_used"])
        user = User.objects.get(username=phone)
        user.set_password(new_password)
        user.save(update_fields=["password"])
    reset_rate_limit("login_acct", phone.lower())
    request.session.pop("pending_reset_phone", None)

    return HttpResponse(
        '<div class="auth-alert auth-alert-success">رمز عبور با موفقیت تغییر کرد. الان می‌توانید وارد شوید.</div>'
        '<button type="button" class="btn btn-gold auth-submit" onclick="switchAuthTab(\'login\')">بازگشت به صفحه ورود</button>'
    )


@require_POST
def logout_view(request):
    """Log out the current user via POST+CSRF and redirect to landing page."""
    logout(request)
    return redirect("atelier:landing")


_WEEKDAY_FA = {
    5: "شنبه",
    6: "یکشنبه",
    0: "دوشنبه",
    1: "سه‌شنبه",
    2: "چهارشنبه",
    3: "پنج‌شنبه",
    4: "جمعه",
}


def _build_fitting_calendar(atelier, current_order):
    """Return next 7 working days (respecting atelier closed weekdays & active slots)."""
    today = timezone.localdate()
    closed_weekdays = atelier.get_closed_weekday_set()
    slot_choices = atelier.get_active_slot_choices()
    days = []
    offset = 1
    while len(days) < 7 and offset <= 30:
        candidate = today + timedelta(days=offset)
        offset += 1
        if candidate.weekday() in closed_weekdays:
            continue
        days.append(candidate)

    taken = set(
        Order.objects.filter(atelier=atelier, fitting_date__in=days)
        .exclude(id=current_order.id)
        .exclude(status=Order.Status.DELIVERED)
        .exclude(fitting_time_slot="")
        .values_list("fitting_date", "fitting_time_slot")
    )

    calendar = []
    for d in days:
        slots = [
            {
                "value": val,
                "label": label,
                "taken": (d, val) in taken,
                "selected": current_order.fitting_date == d and current_order.fitting_time_slot == val,
            }
            for val, label in slot_choices
        ]
        calendar.append(
            {
                "iso": d.isoformat(),
                "jalali": to_jalali(d),
                "weekday": _WEEKDAY_FA[d.weekday()],
                "has_selected": any(s["selected"] for s in slots),
                "slots": slots,
            }
        )
    return calendar


def track_order(request, tracking_code):
    """Public VIP tracking portal for a client's order, including fitting self-booking."""
    ip = get_client_ip(request)
    if request.method == "POST":
        ok_rl, wait_rl = check_rate_limit("track_post_ip", ip, limit=10, window_seconds=300)
    else:
        ok_rl, wait_rl = check_rate_limit("track_get_ip", ip, limit=30, window_seconds=300)
    if not ok_rl:
        resp = HttpResponse(
            f"تعداد درخواست‌ها بیش از حد مجاز است. لطفاً {format_wait_fa(wait_rl)} دیگر تلاش کنید.",
            status=429,
        )
        resp["Retry-After"] = str(wait_rl)
        return resp

    order = get_object_or_404(
        Order.objects.select_related("atelier", "customer"),
        tracking_code=tracking_code.upper(),
    )
    # Authorize viewing this order's model image within the current session
    viewed = list(request.session.get("viewed_tracks", []))
    if order.tracking_code not in viewed:
        viewed.append(order.tracking_code)
        request.session["viewed_tracks"] = viewed[-20:]
    booking_error = ""

    if request.method == "POST":
        if order.status != Order.Status.READY_FOR_FITTING:
            booking_error = "انتخاب زمان پرو فقط در مرحله «آماده پرو» امکان‌پذیر است."
        elif order.fitting_date and order.fitting_time_slot:
            booking_error = "نوبت پرو شما قبلاً ثبت شده است. در صورت نیاز به تغییر، لطفاً با مزون تماس بگیرید."
        else:
            raw_date = request.POST.get("fitting_date", "").strip()
            slot = request.POST.get("fitting_time_slot", "").strip()
            try:
                chosen_date = date.fromisoformat(raw_date)
            except ValueError:
                chosen_date = None

            today = timezone.localdate()
            closed_weekdays = order.atelier.get_closed_weekday_set()
            active_slots = dict(order.atelier.get_active_slot_choices())
            if not chosen_date or chosen_date <= today or chosen_date > today + timedelta(days=14) or chosen_date.weekday() in closed_weekdays:
                booking_error = "تاریخ انتخاب‌شده معتبر نیست یا در روزهای تعطیل مزون قرار دارد."
            elif slot not in active_slots:
                booking_error = "بازه ساعتی انتخاب‌شده معتبر نیست یا فعال نمی‌باشد."
            else:
                with transaction.atomic():
                    Atelier.objects.select_for_update().get(pk=order.atelier_id)
                    locked_order = Order.objects.select_for_update().get(pk=order.pk)
                    if locked_order.status != Order.Status.READY_FOR_FITTING:
                        booking_error = "انتخاب زمان پرو فقط در مرحله «آماده پرو» امکان‌پذیر است."
                    elif locked_order.fitting_date and locked_order.fitting_time_slot:
                        booking_error = "نوبت پرو شما قبلاً ثبت شده است. در صورت نیاز به تغییر، لطفاً با مزون تماس بگیرید."
                    elif (
                        Order.objects.filter(
                            atelier=order.atelier,
                            fitting_date=chosen_date,
                            fitting_time_slot=slot,
                        )
                        .exclude(id=locked_order.id)
                        .exclude(status=Order.Status.DELIVERED)
                        .exists()
                    ):
                        booking_error = "این بازه ساعتی لحظاتی پیش توسط مشتری دیگری رزرو شد. لطفاً ساعت دیگری انتخاب کنید."
                    else:
                        locked_order.fitting_date = chosen_date
                        locked_order.fitting_time_slot = slot
                        locked_order.fitting_booked_at = timezone.now()
                        locked_order.fitting_reminder_sent_at = None
                        locked_order.save(
                            update_fields=[
                                "fitting_date",
                                "fitting_time_slot",
                                "fitting_booked_at",
                                "fitting_reminder_sent_at",
                            ]
                        )
                        return redirect(f"{reverse('atelier:track_order', args=[order.tracking_code])}?booked=1")

    fitting_desc = (
        "در حال اصلاح و تکمیل نهایی پس از پرو"
        if order.status == Order.Status.ALTERATION
        else "لباس آماده پرو در مزون است"
    )
    steps = [
        {"num": 1, "label": "ثبت سفارش", "desc": "اندازه‌ها و جزئیات مدل ثبت شد"},
        {"num": 2, "label": "برش و دوخت", "desc": "لباس در حال برش و دوخت تخصصی است"},
        {"num": 3, "label": "پرو و تکمیل", "desc": fitting_desc},
        {"num": 4, "label": "آماده تحویل", "desc": "لباس آماده تحویل در مزون است"},
        {"num": 5, "label": "تحویل شده", "desc": "سفارش با موفقیت تحویل داده شد"},
    ]
    track_step = {
        Order.Status.REGISTERED: 1,
        Order.Status.CUTTING: 2,
        Order.Status.SEWING: 2,
        Order.Status.READY_FOR_FITTING: 3,
        Order.Status.ALTERATION: 3,
        Order.Status.READY_FOR_DELIVERY: 4,
        Order.Status.DELIVERED: 5,
    }.get(order.status, 1)
    can_book_fitting = (
        order.status == Order.Status.READY_FOR_FITTING
        and not (order.fitting_date and order.fitting_time_slot)
    )
    fitting_days = _build_fitting_calendar(order.atelier, order) if can_book_fitting else []

    return render(
        request,
        "atelier/track.html",
        {
            "order": order,
            "steps": steps,
            "track_step": track_step,
            "fitting_days": fitting_days,
            "booking_error": booking_error,
            "booking_success": request.GET.get("booked") == "1",
        },
    )


def _is_atelier_owner(user, atelier) -> bool:
    return bool(atelier and user.is_authenticated and (atelier.owner_id == user.id or user.is_superuser))


def _get_user_member(user, atelier):
    if not atelier or not user.is_authenticated or atelier.owner_id == user.id:
        return None
    return (
        AtelierMember.objects.filter(
            Q(user=user) | Q(phone=user.username),
            atelier=atelier,
            is_active=True,
        )
        .first()
    )


def _get_user_atelier(user, request=None):
    atelier = user.ateliers.first()
    if not atelier:
        member = (
            AtelierMember.objects.select_related("atelier")
            .filter(
                Q(user=user) | Q(phone=user.username),
                is_active=True,
                atelier__is_active=True,
                atelier__plan=Atelier.Plan.BUSINESS,
            )
            .first()
        )
        if member:
            if member.user_id != user.id:
                member.user = user
                member.save(update_fields=["user"])
            atelier = member.atelier
    if not atelier and user.is_superuser:
        atelier = Atelier.objects.first()
    return atelier


def _filter_orders_qs(atelier, q="", status_filter="", date_field="created", date_from="", date_to=""):
    qs = Order.objects.filter(atelier=atelier).select_related("customer")
    if q:
        code_q = q.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).strip()
        qs = qs.filter(
            Q(customer__full_name__icontains=q)
            | Q(customer__phone__icontains=normalize_phone(q) or q)
            | Q(garment_type__icontains=q)
            | Q(tracking_code__icontains=code_q)
        )
    if status_filter in dict(Order.Status.choices):
        qs = qs.filter(status=status_filter)

    d_from = parse_jalali_or_iso(date_from) if date_from else None
    d_to = parse_jalali_or_iso(date_to) if date_to else None
    if d_from and d_to and d_to < d_from:
        d_from, d_to = d_to, d_from

    col = {
        "fitting": "fitting_date",
        "delivery": "delivery_date",
    }.get(date_field, "created_at__date")
    if d_from:
        qs = qs.filter(**{f"{col}__gte": d_from})
    if d_to:
        qs = qs.filter(**{f"{col}__lte": d_to})
    return qs


def _dashboard_orders_context(atelier, q="", status_filter="", date_field="created", date_from="", date_to=""):
    if not atelier:
        return {
            "atelier": None,
            "orders": [],
            "status_choices": Order.Status.choices,
            "status_choices_with_counts": [],
            "total_orders_all": 0,
            "active_filter_count": 0,
        }

    base_qs = Order.objects.filter(atelier=atelier)
    counts_map = {
        row["status"]: row["cnt"]
        for row in base_qs.values("status").annotate(cnt=Count("id"))
    }
    status_choices_with_counts = [
        (val, label, counts_map.get(val, 0))
        for val, label in Order.Status.choices
    ]
    total_orders_all = sum(counts_map.values())

    qs = _filter_orders_qs(atelier, q, status_filter, date_field, date_from, date_to)
    active_filter_count = (1 if status_filter in dict(Order.Status.choices) else 0) + (
        1 if (date_from or date_to) else 0
    )

    return {
        "atelier": atelier,
        "orders": qs[:30],
        "status_choices": Order.Status.choices,
        "status_choices_with_counts": status_choices_with_counts,
        "total_orders_all": total_orders_all,
        "active_filter_count": active_filter_count,
        "fitting_slots": Order.FittingSlot.choices,
    }


def _build_weekly_schedule(atelier, start_date=None, days_count=7):
    """Build day-by-day fitting & delivery schedule for the atelier, plus overdue items."""
    today = timezone.localdate()
    base_date = start_date or today
    days = [base_date + timedelta(days=i) for i in range(days_count)]
    if not atelier:
        return {
            "days": [],
            "overdue_fittings": [],
            "overdue_deliveries": [],
            "overdue_count": 0,
            "week_fittings_count": 0,
            "week_deliveries_count": 0,
        }

    end_date = days[-1]
    closed_weekdays = atelier.get_closed_weekday_set()
    slot_order = {val: idx for idx, (val, _) in enumerate(Order.FittingSlot.choices)}
    base_qs = Order.objects.filter(atelier=atelier).select_related("customer")

    fitting_excluded = [Order.Status.DELIVERED, Order.Status.READY_FOR_DELIVERY]
    fittings_qs = (
        base_qs.filter(fitting_date__gte=base_date, fitting_date__lte=end_date)
        .exclude(status__in=fitting_excluded)
    )
    deliveries_qs = (
        base_qs.filter(delivery_date__gte=base_date, delivery_date__lte=end_date)
        .exclude(status=Order.Status.DELIVERED)
    )

    fittings_by_day: dict[date, list[Order]] = {d: [] for d in days}
    for order in fittings_qs:
        if order.fitting_date in fittings_by_day:
            fittings_by_day[order.fitting_date].append(order)

    deliveries_by_day: dict[date, list[Order]] = {d: [] for d in days}
    for order in deliveries_qs:
        if order.delivery_date in deliveries_by_day:
            deliveries_by_day[order.delivery_date].append(order)

    schedule_days = []
    week_fittings_count = 0
    week_deliveries_count = 0
    for d in days:
        day_fittings = sorted(
            fittings_by_day[d],
            key=lambda o: (slot_order.get(o.fitting_time_slot, 999), o.id),
        )
        day_deliveries = sorted(deliveries_by_day[d], key=lambda o: o.id)
        offset = (d - today).days
        if offset == 0:
            relative_label = "امروز"
        elif offset == 1:
            relative_label = "فردا"
        elif offset == 2:
            relative_label = "پس‌فردا"
        else:
            relative_label = _WEEKDAY_FA[d.weekday()]

        week_fittings_count += len(day_fittings)
        week_deliveries_count += len(day_deliveries)
        schedule_days.append(
            {
                "date": d,
                "iso": d.isoformat(),
                "jalali": to_jalali(d),
                "jalali_short": to_jalali_short(d),
                "weekday": _WEEKDAY_FA[d.weekday()],
                "relative_label": relative_label,
                "is_today": d == today,
                "is_closed": d.weekday() in closed_weekdays,
                "fittings": day_fittings,
                "deliveries": day_deliveries,
                "fittings_count": len(day_fittings),
                "deliveries_count": len(day_deliveries),
                "total_count": len(day_fittings) + len(day_deliveries),
            }
        )

    overdue_fittings = list(
        base_qs.filter(fitting_date__lt=today)
        .exclude(
            status__in=[
                Order.Status.ALTERATION,
                Order.Status.READY_FOR_DELIVERY,
                Order.Status.DELIVERED,
            ]
        )
        .order_by("fitting_date", "id")[:30]
    )
    overdue_deliveries = list(
        base_qs.filter(delivery_date__lt=today)
        .exclude(status=Order.Status.DELIVERED)
        .order_by("delivery_date", "id")[:30]
    )
    overdue_count = len(overdue_fittings) + len(overdue_deliveries)

    return {
        "days": schedule_days,
        "overdue_fittings": overdue_fittings,
        "overdue_deliveries": overdue_deliveries,
        "overdue_count": overdue_count,
        "week_fittings_count": week_fittings_count,
        "week_deliveries_count": week_deliveries_count,
    }


def _dashboard_cockpit_stats(atelier):
    """Build shared KPI, upcoming fittings, and pipeline stats for the dashboard cockpit."""
    if not atelier:
        return {
            "customers": [],
            "recent_customers": [],
            "total_customers": 0,
            "active_orders": 0,
            "deliveries_this_week": 0,
            "active_sales_total": 0,
            "pending_balance": 0,
            "upcoming_fittings": [],
            "weekly_schedule": _build_weekly_schedule(None),
            "stage_stats": [
                {"status": val, "label": label, "count": 0}
                for val, label in Order.Status.choices
            ],
            "active_qs": Order.objects.none(),
            "fitting_slots": Order.FittingSlot.choices,
        }

    today = timezone.localdate()
    customers = Customer.objects.filter(atelier=atelier)
    all_orders = Order.objects.filter(atelier=atelier).select_related("customer")
    active_qs = all_orders.exclude(status=Order.Status.DELIVERED)
    active_totals = active_qs.aggregate(
        pending_balance=Sum(F("total_price") - F("deposit")),
        active_sales_total=Sum("total_price"),
    )
    pending_balance = active_totals["pending_balance"] or 0
    active_sales_total = active_totals["active_sales_total"] or 0
    deliveries_this_week = active_qs.filter(
        delivery_date__gte=today,
        delivery_date__lte=today + timedelta(days=7),
    ).count()

    weekly_schedule = _build_weekly_schedule(atelier)

    status_counts = {
        row["status"]: row["cnt"]
        for row in Order.objects.filter(atelier=atelier)
        .values("status")
        .annotate(cnt=Count("id"))
    }
    stage_stats = [
        {
            "status": val,
            "label": label,
            "count": status_counts.get(val, 0),
        }
        for val, label in Order.Status.choices
    ]

    return {
        "customers": customers[:50],
        "recent_customers": customers[:5],
        "total_customers": customers.count(),
        "active_orders": active_qs.count(),
        "deliveries_this_week": deliveries_this_week,
        "active_sales_total": active_sales_total,
        "pending_balance": max(pending_balance, 0),
        "upcoming_fittings": [],
        "weekly_schedule": weekly_schedule,
        "stage_stats": stage_stats,
        "active_qs": active_qs,
        "fitting_slots": Order.FittingSlot.choices,
    }


def _require_active_subscription(request, atelier):
    """Return a blocking response if the atelier's trial/subscription has expired."""
    if atelier and atelier.has_active_subscription:
        return None
    sub_url = reverse("atelier:subscription_page")
    if request.headers.get("HX-Request"):
        return HttpResponse("", status=403, headers={"HX-Redirect": sub_url})
    return redirect(sub_url)


def _send_order_fitting_sms(request, atelier, order):
    """Consume monthly SMS quota and send fitting SMS with plan-appropriate sender name."""
    if not atelier.consume_sms_quota():
        return False, "سهمیه پیامک ماهانه شما به پایان رسیده است. لطفاً پلن خود را ارتقا دهید."
    fitting_jalali = to_jalali(order.fitting_date) if order.fitting_date else ""
    slot_display = order.get_fitting_time_slot_display() if order.fitting_time_slot else ""
    tracking_url = request.build_absolute_uri(
        reverse("atelier:track_order", args=[order.tracking_code])
    )
    sender_name = atelier.name if atelier.can_use_custom_sms_name else ""
    return send_fitting_sms(
        phone=order.customer.phone,
        customer_name=order.customer.full_name,
        atelier_name=sender_name,
        garment_type=order.garment_type,
        fitting_date_jalali=fitting_jalali,
        fitting_slot_display=slot_display,
        tracking_url=tracking_url,
    )


def _send_order_delivery_sms(request, atelier, order):
    """Consume monthly SMS quota and send delivery-ready SMS with remaining balance."""
    if not atelier.consume_sms_quota():
        return False, "سهمیه پیامک ماهانه شما به پایان رسیده است. لطفاً پلن خود را ارتقا دهید."
    tracking_url = request.build_absolute_uri(
        reverse("atelier:track_order", args=[order.tracking_code])
    )
    sender_name = atelier.name if atelier.can_use_custom_sms_name else ""
    return send_delivery_ready_sms(
        phone=order.customer.phone,
        customer_name=order.customer.full_name,
        atelier_name=sender_name,
        garment_type=order.garment_type,
        remaining_balance=order.remaining_balance,
        tracking_url=tracking_url,
    )


def _schedule_page_context(atelier, range_mode="this_week", kind="all"):
    """Build context for the dedicated weekly fitting & delivery schedule view."""
    today = timezone.localdate()
    if range_mode not in {"this_week", "next_week", "overdue"}:
        range_mode = "this_week"
    if kind not in {"all", "fittings", "deliveries"}:
        kind = "all"
    start_date = today + timedelta(days=7) if range_mode == "next_week" else today
    schedule = _build_weekly_schedule(atelier, start_date=start_date, days_count=7)
    return {
        "atelier": atelier,
        "schedule": schedule,
        "range_mode": range_mode,
        "kind": kind,
        "today_jalali": to_jalali(today),
        "today_jalali_short": to_jalali_short(today),
        "today_weekday": _WEEKDAY_FA[today.weekday()],
    }


def _render_orders_mutation(request, atelier, extra_ctx=None):
    """Render updated orders list partial, plus OOB cockpit panels when triggered from /dashboard/."""
    current_path = urlparse(request.headers.get("HX-Current-URL", "")).path
    if "/dashboard/schedule/" in current_path:
        range_mode = (request.POST.get("range") or request.GET.get("range") or "this_week").strip()
        kind = (request.POST.get("kind") or request.GET.get("kind") or "all").strip()
        ctx = _schedule_page_context(atelier, range_mode=range_mode, kind=kind)
        if extra_ctx:
            ctx.update(extra_ctx)
        return render(request, "atelier/partials/schedule_content.html", ctx)
    if "/dashboard/orders/" in current_path:
        q = request.POST.get("q", "").strip()
        status_filter = request.POST.get("status_filter", "").strip()
        date_field = request.POST.get("date_field", "created").strip()
        date_from = request.POST.get("date_from", "").strip()
        date_to = request.POST.get("date_to", "").strip()
        ctx = {
            **_dashboard_orders_context(atelier, q, status_filter, date_field, date_from, date_to),
            "include_oob": False,
        }
    else:
        stats = _dashboard_cockpit_stats(atelier)
        ctx = {
            "atelier": atelier,
            **stats,
            "orders": stats["active_qs"][:4],
            "status_choices": Order.Status.choices,
            "include_oob": True,
        }
    if extra_ctx:
        ctx.update(extra_ctx)
    return render(request, "atelier/partials/orders_list_with_oob.html", ctx)


@login_required
def dashboard(request):
    """Render the focused daily atelier cockpit dashboard (urgent fittings, top 4 active orders, pipeline)."""
    atelier = _get_user_atelier(request.user, request)
    stats = _dashboard_cockpit_stats(atelier)
    member = _get_user_member(request.user, atelier)
    active_banner = None
    if atelier:
        for b in MarketingBanner.objects.filter(is_active=True):
            if b.matches_atelier(atelier):
                active_banner = b
                break
    open_order_for = request.GET.get("open_order_for", "").strip()
    preselect_customer = (
        Customer.objects.filter(atelier=atelier, public_id=open_order_for).first()
        if (atelier and open_order_for)
        else None
    )
    context = {
        "atelier": atelier,
        "is_atelier_owner": _is_atelier_owner(request.user, atelier),
        "member_role_label": member.get_role_display() if member else "",
        "active_banner": active_banner,
        "preselect_customer": preselect_customer,
        **stats,
        "orders": stats["active_qs"][:4],
        "status_choices": Order.Status.choices,
    }
    return render(request, "atelier/dashboard.html", context)


@login_required
def schedule_page(request):
    """Dedicated day-by-day fitting and delivery schedule view for the atelier."""
    atelier = _get_user_atelier(request.user, request)
    range_mode = (request.GET.get("range") or "this_week").strip()
    kind = (request.GET.get("kind") or "all").strip()
    ctx = _schedule_page_context(atelier, range_mode=range_mode, kind=kind)
    ctx["is_atelier_owner"] = _is_atelier_owner(request.user, atelier)
    if request.headers.get("HX-Request"):
        return render(request, "atelier/partials/schedule_content.html", ctx)
    return render(request, "atelier/schedule.html", ctx)


@login_required
def orders_page(request):
    """Dedicated full orders list page with search, status, and date-range filters."""
    atelier = _get_user_atelier(request.user, request)
    q = request.GET.get("q", "").strip()
    status_filter = (request.GET.get("status") or request.GET.get("status_filter") or "").strip()
    date_field = (request.GET.get("date_field") or "created").strip()
    date_from = (request.GET.get("date_from") or "").strip()
    date_to = (request.GET.get("date_to") or "").strip()

    if request.headers.get("HX-Request"):
        return render(
            request,
            "atelier/partials/orders_list.html",
            _dashboard_orders_context(atelier, q, status_filter, date_field, date_from, date_to),
        )

    return render(
        request,
        "atelier/orders.html",
        {
            "atelier": atelier,
            "is_atelier_owner": _is_atelier_owner(request.user, atelier),
            "active_status": status_filter,
            "date_field": date_field,
            "date_from": date_from,
            "date_to": date_to,
            **_dashboard_orders_context(atelier, q, status_filter, date_field, date_from, date_to),
        },
    )


def _csv_safe(value):
    """Neutralize CSV formula injection for spreadsheet applications (Excel/Sheets)."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


@login_required
def orders_export_csv(request):
    """Export filtered atelier orders as UTF-8 BOM CSV (Excel-compatible) for Business plan."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        return HttpResponse("خروجی اکسل فقط برای مالک مزون مجاز است.", status=403)
    if not atelier.can_export_excel:
        return HttpResponse("خروجی اکسل ویژه پلن ویژه است.", status=403)

    q = request.GET.get("q", "").strip()
    status_filter = (request.GET.get("status") or request.GET.get("status_filter") or "").strip()
    date_field = (request.GET.get("date_field") or "created").strip()
    date_from = (request.GET.get("date_from") or "").strip()
    date_to = (request.GET.get("date_to") or "").strip()
    qs = _filter_orders_qs(atelier, q, status_filter, date_field, date_from, date_to)

    response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = 'attachment; filename="masoorin-orders.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        [
            "کد پیگیری",
            "نام مشتری",
            "شماره موبایل",
            "نوع لباس",
            "وضعیت",
            "تاریخ پرو",
            "ساعت پرو",
            "تاریخ تحویل",
            "مبلغ کل (تومان)",
            "بیعانه (تومان)",
            "مانده حساب (تومان)",
            "تاریخ ثبت",
        ]
    )
    for o in qs:
        writer.writerow(
            [
                _csv_safe(o.tracking_code),
                _csv_safe(o.customer.full_name),
                _csv_safe(o.customer.phone),
                _csv_safe(o.garment_type),
                _csv_safe(o.get_status_display()),
                to_jalali(o.fitting_date) if o.fitting_date else "",
                _csv_safe(o.get_fitting_time_slot_display()) if o.fitting_time_slot else "",
                to_jalali(o.delivery_date) if o.delivery_date else "",
                o.total_price,
                o.deposit,
                o.remaining_balance,
                to_jalali(o.created_at),
            ]
        )
    return response


@login_required
def customers_export_csv(request):
    """Export filtered atelier customers and latest measurements as UTF-8 BOM CSV."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        return HttpResponse("خروجی اکسل فقط برای مالک مزون مجاز است.", status=403)
    if not atelier.can_export_excel:
        return HttpResponse("خروجی اکسل ویژه پلن ویژه است.", status=403)

    q = request.GET.get("q", "").strip()
    filter_type = request.GET.get("filter", "").strip()
    qs = (
        Customer.objects.filter(atelier=atelier)
        .prefetch_related("measurements")
        .annotate(orders_count=Count("orders", distinct=True))
        .order_by("-created_at")
    )
    if q:
        qs = qs.filter(Q(full_name__icontains=q) | Q(phone__icontains=q) | Q(notes__icontains=q))
    if filter_type == "active":
        qs = qs.filter(orders__in=Order.objects.filter(atelier=atelier).exclude(status=Order.Status.DELIVERED)).distinct()
    elif filter_type == "measured":
        qs = qs.filter(measurements__isnull=False).distinct()

    response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = 'attachment; filename="masoorin-customers.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        [
            "کد مشتری",
            "نام مشتری",
            "شماره موبایل",
            "تعداد سفارش",
            "دور سینه (cm)",
            "دور کمر (cm)",
            "دور باسن (cm)",
            "سرشانه (cm)",
            "قد آستین (cm)",
            "قد لباس (cm)",
            "یادداشت",
            "تاریخ عضویت",
        ]
    )
    for c in qs:
        ms = list(c.measurements.all())
        m = ms[0] if ms else None
        writer.writerow(
            [
                _csv_safe(c.public_id),
                _csv_safe(c.full_name),
                _csv_safe(c.phone),
                c.orders_count,
                m.bust if m and m.bust is not None else "",
                m.waist if m and m.waist is not None else "",
                m.hip if m and m.hip is not None else "",
                m.shoulder if m and m.shoulder is not None else "",
                m.sleeve_length if m and m.sleeve_length is not None else "",
                m.garment_length if m and m.garment_length is not None else "",
                _csv_safe(c.notes or ""),
                to_jalali(c.created_at),
            ]
        )
    return response


_JALALI_MONTH_NAMES = [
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
]


@login_required
def atelier_finance(request):
    """Dedicated financial report and receivables view for the atelier owner."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        messages.error(request, "گزارش مالی فقط برای مالک مزون قابل مشاهده است.")
        return redirect("atelier:dashboard")

    today = timezone.localdate()
    cur_jy, cur_jm, _ = gregorian_to_jalali(today.year, today.month, today.day)

    all_orders = Order.objects.filter(atelier=atelier).select_related("customer")
    totals = all_orders.aggregate(
        total_value=Sum("total_price"),
        total_collected=Sum("deposit"),
        total_count=Count("id"),
    )
    total_orders_value = totals["total_value"] or 0
    total_collected = totals["total_collected"] or 0
    total_remaining = max(total_orders_value - total_collected, 0)
    total_orders_count = totals["total_count"] or 0

    # Build last 6 Jalali months buckets
    month_keys = []
    jy_cursor, jm_cursor = cur_jy, cur_jm
    for _ in range(6):
        month_keys.append((jy_cursor, jm_cursor))
        jm_cursor -= 1
        if jm_cursor == 0:
            jm_cursor = 12
            jy_cursor -= 1
    buckets = {
        k: {
            "label": f"{_JALALI_MONTH_NAMES[k[1]]} {k[0]}",
            "count": 0,
            "value": 0,
            "collected": 0,
        }
        for k in month_keys
    }

    recent_cutoff_dt = timezone.now() - timedelta(days=200)
    for created_dt, price, dep in all_orders.filter(created_at__gte=recent_cutoff_dt).values_list(
        "created_at", "total_price", "deposit"
    ):
        local_d = timezone.localtime(created_dt).date()
        o_jy, o_jm, _ = gregorian_to_jalali(local_d.year, local_d.month, local_d.day)
        key = (o_jy, o_jm)
        if key in buckets:
            buckets[key]["count"] += 1
            buckets[key]["value"] += price or 0
            buckets[key]["collected"] += dep or 0

    this_month = buckets[(cur_jy, cur_jm)]
    monthly_breakdown = [buckets[k] for k in month_keys]

    unpaid_orders = (
        all_orders.filter(total_price__gt=F("deposit"))
        .annotate(balance=F("total_price") - F("deposit"))
        .order_by("-balance", "fitting_date")[:30]
    )

    return render(
        request,
        "atelier/finance.html",
        {
            "atelier": atelier,
            "total_orders_value": total_orders_value,
            "total_collected": total_collected,
            "total_remaining": total_remaining,
            "total_orders_count": total_orders_count,
            "this_month": this_month,
            "monthly_breakdown": monthly_breakdown,
            "unpaid_orders": unpaid_orders,
        },
    )


def _dashboard_customers_context(atelier, q="", filter_type=""):
    """Build filtered customer directory queryset for the customers page."""
    if not atelier:
        return {"customers": [], "total_customers": 0}

    base_qs = Customer.objects.filter(atelier=atelier)
    qs = base_qs.annotate(
        orders_count=Count("orders", distinct=True),
        active_orders_count=Count(
            "orders", filter=~Q(orders__status=Order.Status.DELIVERED), distinct=True
        ),
        measurements_count=Count("measurements", distinct=True),
    )
    if q:
        qs = qs.filter(
            Q(full_name__icontains=q) | Q(phone__icontains=q) | Q(notes__icontains=q)
        )
    if filter_type == "active":
        qs = qs.filter(active_orders_count__gt=0)
    elif filter_type == "measured":
        qs = qs.filter(measurements_count__gt=0)

    return {"customers": qs[:60], "total_customers": base_qs.count()}


@login_required
def customers_page(request):
    """Dedicated full customers directory page with search and filters."""
    atelier = _get_user_atelier(request.user, request)
    q = request.GET.get("q", "").strip()
    filter_type = (request.GET.get("filter") or "").strip()

    if request.headers.get("HX-Request"):
        return render(
            request,
            "atelier/partials/customers_list.html",
            _dashboard_customers_context(atelier, q, filter_type),
        )

    return render(
        request,
        "atelier/customers.html",
        {
            "atelier": atelier,
            "active_filter": filter_type,
            **_dashboard_customers_context(atelier, q, filter_type),
        },
    )


_PERSIAN_WEEKDAYS_ORDER = [
    (5, "شنبه"),
    (6, "یکشنبه"),
    (0, "دوشنبه"),
    (1, "سه‌شنبه"),
    (2, "چهارشنبه"),
    (3, "پنج‌شنبه"),
    (4, "جمعه"),
]


@login_required
def atelier_settings(request):
    """Manage atelier profile (name, phone, address) and fitting calendar hours/closed days."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        messages.error(request, "دسترسی به تنظیمات مزون فقط برای مالک مزون مجاز است.")
        return redirect("atelier:dashboard")

    saved = False
    error_msg = ""

    if request.method == "POST":
        blocked = _require_active_subscription(request, atelier)
        if blocked:
            return blocked
        name = request.POST.get("name", "").strip()
        phone = normalize_phone(request.POST.get("phone", ""))
        province = request.POST.get("province", "").strip()
        address = request.POST.get("address", "").strip()
        closed_raw = [
            str(int(d))
            for d in request.POST.getlist("closed_weekdays")
            if d.isdigit() and 0 <= int(d) <= 6
        ]
        slots_raw = [
            s for s in request.POST.getlist("active_fitting_slots")
            if s in Order.FittingSlot.values
        ]

        if not name:
            error_msg = "نام مزون نمی‌تواند خالی باشد."
        elif len(closed_raw) >= 7:
            error_msg = "حداقل یک روز در هفته باید برای نوبت‌دهی پرو باز باشد."
        elif not slots_raw:
            error_msg = "حداقل یک بازه ساعتی برای پرو باید فعال باشد."
        else:
            atelier.name = name
            if phone:
                atelier.phone = phone
            if province in Atelier.Province.values or province == "":
                atelier.province = province
            atelier.address = address
            atelier.closed_weekdays = ",".join(dict.fromkeys(closed_raw))
            atelier.active_fitting_slots = ",".join(dict.fromkeys(slots_raw))
            atelier.auto_fitting_reminder = "auto_fitting_reminder" in request.POST
            atelier.save(
                update_fields=[
                    "name",
                    "phone",
                    "province",
                    "address",
                    "closed_weekdays",
                    "active_fitting_slots",
                    "auto_fitting_reminder",
                ]
            )
            saved = True

    return render(
        request,
        "atelier/settings.html",
        {
            "atelier": atelier,
            "provinces": Atelier.Province.choices,
            "weekdays": _PERSIAN_WEEKDAYS_ORDER,
            "closed_set": atelier.get_closed_weekday_set(),
            "slot_choices": Order.FittingSlot.choices,
            "active_slots_set": {val for val, _ in atelier.get_active_slot_choices()},
            "saved": saved,
            "error_msg": error_msg,
            "team_members": atelier.members.all(),
            "role_choices": AtelierMember.Role.choices,
        },
    )


@login_required
@require_POST
def change_password(request):
    """Allow an atelier owner to change their account password while staying signed in."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        messages.error(request, "دسترسی به این بخش مجاز نیست.")
        return redirect("atelier:dashboard")

    current_pw = request.POST.get("current_password", "")
    new_pw = request.POST.get("new_password", "")
    confirm_pw = request.POST.get("confirm_password", "")

    if not request.user.check_password(current_pw):
        messages.error(request, "رمز عبور فعلی اشتباه است.")
        return redirect("atelier:atelier_settings")
    pw_err = _is_weak_password(new_pw, request.user.username)
    if pw_err:
        messages.error(request, pw_err)
        return redirect("atelier:atelier_settings")
    if new_pw != confirm_pw:
        messages.error(request, "رمز عبور جدید و تکرار آن مطابقت ندارند.")
        return redirect("atelier:atelier_settings")
    if new_pw == current_pw:
        messages.error(request, "رمز عبور جدید نباید با رمز عبور فعلی یکسان باشد.")
        return redirect("atelier:atelier_settings")

    request.user.set_password(new_pw)
    request.user.save(update_fields=["password"])
    update_session_auth_hash(request, request.user)
    messages.success(request, "رمز عبور با موفقیت تغییر یافت.")
    return redirect("atelier:atelier_settings")


@login_required
@require_POST
def team_member_add(request):
    """Add a staff member (up to 5 total users) to a Business-plan atelier."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        messages.error(request, "فقط مالک مزون مجاز به مدیریت همکاران است.")
        return redirect("atelier:dashboard")
    if not atelier.can_use_multi_user:
        messages.error(request, "افزودن همکار فقط در پلن ویژه فعال و منقضی‌نشده امکان‌پذیر است.")
        return redirect("atelier:atelier_settings")
    ok_rl, wait_rl = check_rate_limit("team_add", f"u:{request.user.id}", limit=10, window_seconds=900)
    if not ok_rl:
        messages.error(request, f"تعداد درخواست‌ها زیاد است. لطفاً {format_wait_fa(wait_rl)} دیگر تلاش کنید.")
        return redirect("atelier:atelier_settings")
    if atelier.total_users_count >= atelier.max_users_limit:
        messages.error(request, f"سقف هم‌زمان {atelier.max_users_limit} کاربر (مالک + ۴ همکار) تکمیل شده است.")
        return redirect("atelier:atelier_settings")

    full_name = request.POST.get("full_name", "").strip()
    phone = normalize_phone(request.POST.get("phone", ""))
    role = request.POST.get("role", AtelierMember.Role.TAILOR).strip()

    if role not in AtelierMember.Role.values:
        role = AtelierMember.Role.TAILOR
    if len(full_name) < 2 or not is_valid_iran_mobile(phone):
        messages.error(request, "نام همکار و شماره موبایل معتبر را وارد کنید.")
        return redirect("atelier:atelier_settings")

    owner_phones = {
        normalize_phone(p)
        for p in (atelier.phone, getattr(atelier.owner, "username", ""))
        if p
    }
    if phone in owner_phones:
        messages.error(request, "شماره موبایل مالک مزون از قبل دسترسی کامل دارد.")
        return redirect("atelier:atelier_settings")
    if AtelierMember.objects.filter(atelier=atelier, phone=phone).exists():
        messages.error(request, "این شماره موبایل قبلاً در فهرست همکاران مزون ثبت شده است.")
        return redirect("atelier:atelier_settings")

    existing_user = User.objects.filter(username=phone).first()
    if existing_user and (existing_user.is_staff or existing_user.is_superuser):
        messages.error(request, "امکان افزودن این شماره موبایل به‌عنوان همکار وجود ندارد.")
        return redirect("atelier:atelier_settings")

    with transaction.atomic():
        locked_atelier = Atelier.objects.select_for_update().get(pk=atelier.pk)
        if locked_atelier.total_users_count >= locked_atelier.max_users_limit:
            messages.error(request, f"سقف هم‌زمان {locked_atelier.max_users_limit} کاربر (مالک + ۴ همکار) تکمیل شده است.")
            return redirect("atelier:atelier_settings")
        AtelierMember.objects.create(
            atelier=locked_atelier,
            user=existing_user,
            full_name=full_name,
            phone=phone,
            role=role,
            is_active=True,
        )
    messages.success(
        request,
        f"همکار «{full_name}» ثبت شد. اگر از قبل حساب کاربری ندارد، با همین شماره در صفحه ثبت‌نام کد تایید بگیرد تا خودکار به مزون متصل شود.",
    )
    return redirect("atelier:atelier_settings")


@login_required
@require_POST
def team_member_toggle(request, member_id):
    """Enable or disable a team member's access within the 5-user limit."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)
    with transaction.atomic():
        locked_atelier = Atelier.objects.select_for_update().get(pk=atelier.pk)
        member = get_object_or_404(
            AtelierMember.objects.select_for_update(),
            id=member_id,
            atelier=locked_atelier,
        )
        if not member.is_active:
            if not locked_atelier.can_use_multi_user:
                messages.error(request, "فعال‌سازی همکار فقط در پلن ویژه فعال امکان‌پذیر است.")
                return redirect("atelier:atelier_settings")
            if locked_atelier.total_users_count >= locked_atelier.max_users_limit:
                messages.error(request, f"سقف هم‌زمان {locked_atelier.max_users_limit} کاربر فعال تکمیل شده است.")
                return redirect("atelier:atelier_settings")
        member.is_active = not member.is_active
        member.save(update_fields=["is_active"])
    state_label = "فعال" if member.is_active else "غیرفعال"
    messages.success(request, f"دسترسی «{member.full_name}» {state_label} شد.")
    return redirect("atelier:atelier_settings")


@login_required
@require_POST
def team_member_delete(request, member_id):
    """Remove a team member from the atelier."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)
    member = get_object_or_404(AtelierMember, id=member_id, atelier=atelier)
    name = member.full_name
    member.delete()
    messages.success(request, f"همکار «{name}» از فهرست مزون حذف شد.")
    return redirect("atelier:atelier_settings")


def _expire_stale_pending_payments(atelier=None, minutes=30):
    """Mark abandoned PENDING payments older than `minutes` as FAILED."""
    cutoff = timezone.now() - timedelta(minutes=minutes)
    qs = SubscriptionPayment.objects.filter(
        status=SubscriptionPayment.Status.PENDING,
        created_at__lt=cutoff,
    )
    if atelier is not None:
        qs = qs.filter(atelier=atelier)
    qs.update(status=SubscriptionPayment.Status.FAILED)


@login_required
def subscription_page(request):
    """Display current 14-day trial / subscription status, plans, and payment history."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        messages.error(request, "مدیریت اشتراک و پرداخت‌ها فقط برای مالک مزون مجاز است.")
        return redirect("atelier:dashboard")

    _expire_stale_pending_payments(atelier)
    payments = atelier.subscription_payments.all()[:15]
    plans_ctx = []
    for p in get_subscription_plans().values():
        m_info = calculate_plan_checkout(atelier, p["key"], "monthly")
        y_info = calculate_plan_checkout(atelier, p["key"], "yearly")
        plans_ctx.append(
            {
                **p,
                "action": m_info["action"],
                "allowed": m_info["allowed"],
                "m_payable": m_info["payable_amount"],
                "m_credit": m_info["credit"],
                "y_payable": y_info["payable_amount"],
                "y_credit": y_info["credit"],
            }
        )

    upsell_banner = None
    if atelier.plan == Atelier.Plan.STARTER:
        pro_info = calculate_plan_checkout(atelier, Atelier.Plan.PRO, "monthly")
        if pro_info["allowed"]:
            upsell_banner = {
                "target_plan": Atelier.Plan.PRO,
                "target_name": "پلن حرفه‌ای",
                "payable": pro_info["payable_amount"],
                "credit": pro_info["credit"],
                "extra_sms": 100,
                "perks": "ثبت بیعانه و تسویه + درج نام اختصاصی مزون در پیامک",
            }
    elif atelier.plan == Atelier.Plan.PRO:
        bus_info = calculate_plan_checkout(atelier, Atelier.Plan.BUSINESS, "monthly")
        if bus_info["allowed"]:
            upsell_banner = {
                "target_plan": Atelier.Plan.BUSINESS,
                "target_name": "پلن ویژه",
                "payable": bus_info["payable_amount"],
                "credit": bus_info["credit"],
                "extra_sms": 200,
                "perks": "دسترسی هم‌زمان تا ۵ کاربر + پشتیبانی اختصاصی",
            }

    payment_msg = ""
    if request.GET.get("status") == "error":
        queued_msgs = [str(m) for m in messages.get_messages(request) if m.level >= messages.ERROR]
        payment_msg = queued_msgs[-1] if queued_msgs else ""

    return render(
        request,
        "atelier/subscription.html",
        {
            "atelier": atelier,
            "plans": plans_ctx,
            "sms_packs": list(get_sms_packs().values()),
            "upsell_banner": upsell_banner,
            "payments": payments,
            "waiting_review_payment": next(
                (p for p in payments if p.status == SubscriptionPayment.Status.WAITING_REVIEW),
                None,
            ),
            "card_settings": PlatformSettings.get_solo(),
            "gateway_name": get_active_gateway_name(),
            "payment_status": request.GET.get("status", ""),
            "payment_msg": payment_msg,
        },
    )


def _sub_error_redirect(request, msg: str):
    """Redirect to subscription page with error passed via session messages (never raw URL query)."""
    messages.error(request, msg)
    return redirect(f"{reverse('atelier:subscription_page')}?status=error")


@login_required
@require_POST
def validate_promo_code(request):
    """Validate a promo code via fetch/AJAX and return discount details."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return JsonResponse({"ok": False, "error": "مزون یافت نشد."}, status=400)
    if not _is_atelier_owner(request.user, atelier):
        return JsonResponse({"ok": False, "error": "فقط مالک مزون مجاز به بررسی کد تخفیف است."}, status=403)

    raw_code = request.POST.get("code", "").strip().upper()
    if not raw_code:
        return JsonResponse({"ok": False, "error": "لطفاً کد تخفیف را وارد کنید."})

    promo = PromoCode.objects.filter(code=raw_code).first()
    if not promo:
        return JsonResponse({"ok": False, "error": "کد تخفیف واردشده معتبر نیست."})

    # Preview discount against a reference amount (1,000,000) to verify validity/rules
    target_type = PromoCode.AppliesTo.SMS_PACK if promo.applies_to == PromoCode.AppliesTo.SMS_PACK else PromoCode.AppliesTo.PLAN
    ok, _, err = promo.compute_discount(1_000_000, target_type, atelier=atelier)
    if not ok:
        return JsonResponse({"ok": False, "error": err})

    if promo.discount_percent > 0:
        desc = f"{promo.discount_percent}٪ تخفیف"
        if promo.max_discount_amount > 0:
            desc += f" (تا سقف {promo.max_discount_amount:,} تومان)"
    else:
        desc = f"{promo.discount_amount:,} تومان تخفیف"

    scope_label = ""
    if promo.applies_to == PromoCode.AppliesTo.PLAN:
        scope_label = " برای خرید یا ارتقای اشتراک"
    elif promo.applies_to == PromoCode.AppliesTo.SMS_PACK:
        scope_label = " برای خرید بسته پیامکی"

    return JsonResponse(
        {
            "ok": True,
            "code": promo.code,
            "message": f"کد «{promo.code}» با {desc}{scope_label} روی فاکتور شما اعمال می‌شود.",
        }
    )


@login_required
@require_POST
def subscription_checkout(request):
    """Create a pending SubscriptionPayment (plan or SMS pack) and redirect to gateway."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)

    pack_key = request.POST.get("sms_pack", "").strip()
    raw_promo = request.POST.get("promo_code", "").strip().upper()
    gateway = get_active_gateway_name()

    if pack_key:
        pack = get_sms_pack(pack_key)
        if not pack:
            return _sub_error_redirect(request, "بسته پیامکی معتبر نیست.")
        target_type = PromoCode.AppliesTo.SMS_PACK
        base_payable = pack["price"]
        plan_val = atelier.plan
        cycle_val = SubscriptionPayment.BillingCycle.MONTHLY
        pack_count = pack["count"]
        is_upgrade = False
        desc = f"{pack['name']} - {atelier.name}"
    else:
        plan_key = request.POST.get("plan", "").strip()
        billing_cycle = request.POST.get("billing_cycle", "monthly").strip()
        if billing_cycle not in ("monthly", "yearly"):
            billing_cycle = "monthly"

        info = calculate_plan_checkout(atelier, plan_key, billing_cycle)
        if not info["allowed"]:
            return _sub_error_redirect(request, info["error"])

        target_type = PromoCode.AppliesTo.PLAN
        base_payable = info["payable_amount"]
        plan_val = plan_key
        cycle_val = billing_cycle
        pack_count = 0
        is_upgrade = info["action"] == "upgrade"
        desc = f"اشتراک {SUBSCRIPTION_PLANS[plan_key]['name']} - {atelier.name}"

    promo_obj = None
    discount_amount = 0
    with transaction.atomic():
        if raw_promo:
            promo_candidate = PromoCode.objects.select_for_update().filter(code=raw_promo).first()
            if not promo_candidate:
                return _sub_error_redirect(request, "کد تخفیف واردشده معتبر نیست.")
            ok_promo, discount_amount, promo_err = promo_candidate.compute_discount(
                base_payable, target_type, atelier=atelier
            )
            if not ok_promo:
                return _sub_error_redirect(request, promo_err)
            promo_obj = promo_candidate

        final_amount = max(base_payable - discount_amount, 1_000)
        SubscriptionPayment.objects.filter(
            atelier=atelier,
            status=SubscriptionPayment.Status.PENDING,
        ).update(status=SubscriptionPayment.Status.FAILED)

        payment = SubscriptionPayment.objects.create(
            atelier=atelier,
            plan=plan_val,
            billing_cycle=cycle_val,
            sms_pack_key=pack_key,
            sms_pack_count=pack_count,
            amount=final_amount,
            is_upgrade=is_upgrade,
            promo_code=promo_obj,
            discount_amount=discount_amount,
        gateway=gateway,
    )

    if gateway == "card_to_card":
        payment.authority = f"C2C-{secrets.token_hex(6).upper()}"
        payment.save(update_fields=["authority"])
        return redirect("atelier:card_payment_page", authority=payment.authority)

    callback_url = request.build_absolute_uri(reverse("atelier:subscription_callback"))
    ok, authority, redirect_url, err_msg = request_gateway_payment(payment.amount, desc, callback_url)
    if not ok:
        payment.status = SubscriptionPayment.Status.FAILED
        payment.save(update_fields=["status"])
        return _sub_error_redirect(request, err_msg)

    payment.authority = authority
    payment.save(update_fields=["authority"])
    return redirect(redirect_url)


def _payment_item_label(payment: SubscriptionPayment) -> str:
    if payment.sms_pack_count > 0:
        return f"بسته {payment.sms_pack_count} پیامک دائمی"
    return f"{payment.get_plan_display()} ({payment.get_billing_cycle_display()})"


@login_required
def card_payment_page(request, authority):
    """Display destination bank card and receipt submission form for card-to-card checkout."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return redirect("atelier:dashboard")

    payment = get_object_or_404(SubscriptionPayment, atelier=atelier, authority=authority, gateway="card_to_card")
    if payment.status == SubscriptionPayment.Status.PAID:
        return redirect(f"{reverse('atelier:subscription_page')}?status=ok")

    return render(
        request,
        "atelier/card_payment.html",
        {
            "atelier": atelier,
            "payment": payment,
            "item_label": _payment_item_label(payment),
            "card_settings": PlatformSettings.get_solo(),
        },
    )


@login_required
@require_POST
def card_payment_submit(request, authority):
    """Save card-to-card receipt details, mark waiting_review, and SMS notify admin."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)

    payment = get_object_or_404(SubscriptionPayment, atelier=atelier, authority=authority, gateway="card_to_card")
    if payment.status == SubscriptionPayment.Status.PAID:
        return redirect(f"{reverse('atelier:subscription_page')}?status=ok")
    if payment.status != SubscriptionPayment.Status.PENDING:
        return (
            redirect(f"{reverse('atelier:subscription_page')}?status=review")
            if payment.status == SubscriptionPayment.Status.WAITING_REVIEW
            else _sub_error_redirect(request, "این تراکنش قابل ویرایش نیست.")
        )

    receipt_note = request.POST.get("receipt_note", "").strip()
    if len(receipt_note) < 3:
        return render(
            request,
            "atelier/card_payment.html",
            {
                "atelier": atelier,
                "payment": payment,
                "item_label": _payment_item_label(payment),
                "card_settings": PlatformSettings.get_solo(),
                "error_msg": "لطفاً کد پیگیری یا ۴ رقم آخر کارت مبدا را وارد کنید.",
            },
        )

    compressed_receipt = None
    receipt_file = request.FILES.get("receipt_image")
    if receipt_file:
        ext = os.path.splitext(receipt_file.name)[1].lower()
        if ext not in {".jpg", ".jpeg", ".png", ".webp"} or receipt_file.size > 5 * 1024 * 1024 or not _is_valid_image_bytes(receipt_file):
            return render(
                request,
                "atelier/card_payment.html",
                {
                    "atelier": atelier,
                    "payment": payment,
                    "item_label": _payment_item_label(payment),
                    "card_settings": PlatformSettings.get_solo(),
                    "error_msg": "فرمت تصویر فیش باید JPG، PNG یا WebP معتبر و حداکثر ۵ مگابایت باشد.",
                },
            )
        from .images import compress_uploaded_image

        compressed_receipt = compress_uploaded_image(receipt_file, max_side=1400, quality=82)
        if not compressed_receipt:
            return render(
                request,
                "atelier/card_payment.html",
                {
                    "atelier": atelier,
                    "payment": payment,
                    "item_label": _payment_item_label(payment),
                    "card_settings": PlatformSettings.get_solo(),
                    "error_msg": "فایل تصویر فیش قابل پردازش نیست. لطفاً یک تصویر سالم JPG، PNG یا WebP انتخاب کنید.",
                },
            )

    with transaction.atomic():
        locked_payment = get_object_or_404(
            SubscriptionPayment.objects.select_for_update(),
            atelier=atelier,
            authority=authority,
            gateway="card_to_card",
        )
        if locked_payment.status == SubscriptionPayment.Status.PAID:
            return redirect(f"{reverse('atelier:subscription_page')}?status=ok")
        if locked_payment.status != SubscriptionPayment.Status.PENDING:
            return (
                redirect(f"{reverse('atelier:subscription_page')}?status=review")
                if locked_payment.status == SubscriptionPayment.Status.WAITING_REVIEW
                else _sub_error_redirect(request, "این تراکنش قابل ویرایش نیست.")
            )
        if locked_payment.promo_code_id and locked_payment.created_at < timezone.now() - timedelta(minutes=30):
            promo = PromoCode.objects.select_for_update().filter(pk=locked_payment.promo_code_id).first()
            if promo and promo.max_uses > 0:
                pending_cutoff = timezone.now() - timedelta(minutes=30)
                waiting_uses = SubscriptionPayment.objects.filter(
                    promo_code=promo, status=SubscriptionPayment.Status.WAITING_REVIEW
                ).count()
                other_pending = SubscriptionPayment.objects.filter(
                    promo_code=promo,
                    status=SubscriptionPayment.Status.PENDING,
                    created_at__gte=pending_cutoff,
                ).exclude(pk=locked_payment.pk).count()
                if promo.used_count + waiting_uses + other_pending >= promo.max_uses:
                    locked_payment.status = SubscriptionPayment.Status.FAILED
                    locked_payment.save(update_fields=["status"])
                    return _sub_error_redirect(
                        request,
                        "مهلت ۳۰ دقیقه‌ای رزرو کد تخفیف به پایان رسیده و ظرفیت آن تکمیل شده است. لطفاً سفارش پرداخت جدید ثبت کنید.",
                    )
        if compressed_receipt:
            if locked_payment.receipt_image:
                locked_payment.receipt_image.delete(save=False)
            locked_payment.receipt_image = compressed_receipt
        locked_payment.receipt_note = receipt_note[:120]
        locked_payment.status = SubscriptionPayment.Status.WAITING_REVIEW
        locked_payment.save(update_fields=["receipt_note", "receipt_image", "status"])
        payment = locked_payment

    card_settings = PlatformSettings.get_solo()
    if card_settings.admin_notify_phone:
        send_admin_payment_alert_sms(
            card_settings.admin_notify_phone,
            atelier.name,
            _payment_item_label(payment),
            payment.amount,
            payment.receipt_note,
        )

    return redirect(f"{reverse('atelier:subscription_page')}?status=review")


@login_required
@require_POST
def card_payment_cancel(request, authority):
    """Cancel an unpaid PENDING card-to-card payment when the user backs out."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)

    with transaction.atomic():
        payment = get_object_or_404(
            SubscriptionPayment.objects.select_for_update(),
            atelier=atelier,
            authority=authority,
            gateway="card_to_card",
        )
        if payment.status == SubscriptionPayment.Status.PENDING:
            payment.status = SubscriptionPayment.Status.FAILED
            payment.save(update_fields=["status"])
    return _sub_error_redirect(request, "سفارش پرداخت لغو شد.")


@login_required
def subscription_callback(request):
    """Verify gateway callback, mark payment paid, and extend atelier subscription."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    if not _is_atelier_owner(request.user, atelier):
        return HttpResponse(status=403)

    authority = request.GET.get("Authority", "").strip()
    gw_status = request.GET.get("Status", "").strip()
    if not authority:
        return _sub_error_redirect(request, "کد پیگیری تراکنش نامعتبر است.")

    with transaction.atomic():
        payment = (
            SubscriptionPayment.objects.select_for_update()
            .filter(atelier=atelier, authority=authority)
            .first()
        )
        if not payment:
            return _sub_error_redirect(request, "تراکنش یافت نشد.")

        if payment.status == SubscriptionPayment.Status.PAID:
            return redirect(f"{reverse('atelier:subscription_page')}?status=ok")
        if payment.status != SubscriptionPayment.Status.PENDING:
            return _sub_error_redirect(request, "این تراکنش در وضعیت قابل تایید نیست.")
        if payment.gateway not in {"zarinpal", "sandbox"}:
            return _sub_error_redirect(request, "روش پرداخت این تراکنش آنلاین نیست.")

        if gw_status != "OK":
            payment.status = SubscriptionPayment.Status.FAILED
            payment.save(update_fields=["status"])
            return _sub_error_redirect(request, "پرداخت لغو شد.")

        ok, ref_id, err_msg = verify_gateway_payment(payment.amount, authority, gateway=payment.gateway)
        if not ok:
            payment.status = SubscriptionPayment.Status.FAILED
            payment.save(update_fields=["status"])
            return _sub_error_redirect(request, err_msg)

        now = timezone.now()
        if payment.sms_pack_count > 0:
            locked_atelier = Atelier.objects.select_for_update().get(pk=atelier.pk)
            locked_atelier.extra_sms_balance += payment.sms_pack_count
            locked_atelier.save(update_fields=["extra_sms_balance"])
            atelier.extra_sms_balance = locked_atelier.extra_sms_balance
            sms_plan_label = f"بسته {payment.sms_pack_count} پیامک دائمی"
            sms_cycle_label = "بدون انقضا"
            sms_expires_label = "دائمی (بدون انقضا)"
        else:
            from .gateways import PLAN_RANK

            locked_atelier = Atelier.objects.select_for_update().get(pk=atelier.pk)
            days = 365 if payment.billing_cycle == SubscriptionPayment.BillingCycle.YEARLY else 30
            is_active_sub = bool(locked_atelier.subscription_ends_at and locked_atelier.subscription_ends_at > now)
            cur_rank = PLAN_RANK.get(locked_atelier.plan, 0)
            target_rank = PLAN_RANK.get(payment.plan, 0)

            if payment.is_upgrade and (not is_active_sub or target_rank > cur_rank):
                # Prorated credit already discounted remaining days, so new period starts now
                locked_atelier.subscription_ends_at = now + timedelta(days=days)
            else:
                base_end = locked_atelier.subscription_ends_at if is_active_sub else now
                locked_atelier.subscription_ends_at = base_end + timedelta(days=days)

            if not is_active_sub or target_rank >= cur_rank:
                locked_atelier.plan = payment.plan

            locked_atelier.save(update_fields=["plan", "subscription_ends_at"])
            atelier.plan = locked_atelier.plan
            atelier.subscription_ends_at = locked_atelier.subscription_ends_at
            sms_plan_label = atelier.get_plan_display()
            sms_cycle_label = payment.get_billing_cycle_display()
            sms_expires_label = to_jalali(atelier.subscription_ends_at.date())

        payment.status = SubscriptionPayment.Status.PAID
        payment.ref_id = ref_id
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
                    "Promo code max_uses exhausted during settlement: promo_id=%s payment_id=%s atelier=%s",
                    payment.promo_code_id,
                    payment.id,
                    atelier.public_id,
                )

    send_subscription_sms(
        phone=atelier.phone,
        atelier_name=atelier.name,
        plan_name=sms_plan_label,
        cycle_label=sms_cycle_label,
        amount_toman=payment.amount,
        expires_jalali=sms_expires_label,
        ref_id=ref_id,
    )

    return redirect(f"{reverse('atelier:subscription_page')}?status=ok")


def _parse_measurement(raw_value):
    """Parse a Persian/ASCII decimal measurement in cm (0..999.9) or return None."""
    if raw_value is None:
        return None
    cleaned = (
        str(raw_value)
        .translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫،", "01234567890123456789.."))
        .strip()
    )
    if not cleaned:
        return None
    try:
        val = Decimal(cleaned).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError):
        return None
    if val < Decimal("0") or val > Decimal("999.9"):
        return None
    return val


@login_required
@require_POST
def create_customer(request):
    """Create a customer and optional initial measurements from dashboard modal."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    full_name = request.POST.get("full_name", "").strip()
    phone = normalize_phone(request.POST.get("phone", ""))
    notes = request.POST.get("notes", "").strip()

    if not full_name or not phone:
        messages.error(request, "نام و شماره موبایل مشتری الزامی است.")
        return redirect("atelier:dashboard")

    owner_phones = {
        normalize_phone(p)
        for p in (atelier.phone, getattr(atelier.owner, "username", ""))
        if p
    }
    if phone in owner_phones:
        messages.error(request, "شماره موبایل خود مزون یا مدیر مزون را نمی‌توانید به‌عنوان مشتری همین مزون ثبت کنید.")
        return redirect("atelier:dashboard")

    if Customer.objects.filter(atelier=atelier, phone=phone).exists():
        messages.error(request, "مشتری با این شماره موبایل قبلاً در مزون شما ثبت شده است.")
        return redirect("atelier:dashboard")

    customer = Customer.objects.create(
        atelier=atelier,
        full_name=full_name,
        phone=phone,
        notes=notes,
    )
    measure_fields = {
        f: _parse_measurement(request.POST.get(f))
        for f in ("bust", "waist", "hip", "shoulder", "sleeve_length", "garment_length")
    }
    if any(measure_fields.values()) or notes:
        Measurement.objects.create(customer=customer, notes=notes, **measure_fields)

    if request.POST.get("next_action") == "create_order":
        messages.success(request, f"پرونده «{customer.full_name}» ثبت شد؛ حالا جزئیات سفارش را وارد کنید.")
        return redirect(f"{reverse('atelier:dashboard')}?open_order_for={customer.public_id}")

    messages.success(request, f"پرونده مشتری «{customer.full_name}» ثبت شد.")
    return redirect("atelier:dashboard")


def _parse_toman_amount(raw_value):
    """Parse a formatted/Persian-digit Toman string into a non-negative integer."""
    cleaned = normalize_phone(raw_value or "0").replace(",", "")
    return max(int("".join(ch for ch in cleaned if ch.isdigit()) or 0), 0)


_ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _is_valid_image_bytes(uploaded_file) -> bool:
    """Verify file magic bytes match JPEG, PNG, GIF, or WEBP headers."""
    try:
        pos = uploaded_file.tell()
        uploaded_file.seek(0)
        head = uploaded_file.read(16)
        uploaded_file.seek(pos)
    except Exception:
        return False
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith((b"GIF87a", b"GIF89a")):
        return True
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    return False


def _extract_valid_image(uploaded_file):
    """Return uploaded_file if it is a valid image within size limits and magic bytes, else None."""
    if not uploaded_file:
        return None
    name = (getattr(uploaded_file, "name", "") or "").lower()
    if not any(name.endswith(ext) for ext in _ALLOWED_IMAGE_EXTS):
        return None
    if getattr(uploaded_file, "size", 0) > _MAX_IMAGE_BYTES:
        return None
    if not _is_valid_image_bytes(uploaded_file):
        return None
    from .images import compress_uploaded_image

    return compress_uploaded_image(uploaded_file, max_side=1400, quality=82)


@login_required
@require_POST
def create_order(request):
    """Create a new tailoring order from dashboard modal."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    customer_id = request.POST.get("customer_id")
    garment_type = request.POST.get("garment_type", "").strip()
    today = timezone.localdate()
    fitting_date = parse_jalali_or_iso(request.POST.get("fitting_date", ""))
    delivery_date = parse_jalali_or_iso(request.POST.get("delivery_date", ""))

    if fitting_date and fitting_date < today:
        fitting_date = today
    if delivery_date and delivery_date < today:
        delivery_date = today
    if fitting_date and delivery_date and delivery_date < fitting_date:
        delivery_date = fitting_date

    total_price = _parse_toman_amount(request.POST.get("total_price"))
    deposit = (
        min(_parse_toman_amount(request.POST.get("deposit")), total_price)
        if atelier.can_use_payment_tracking
        else 0
    )
    notes = request.POST.get("notes", "").strip()
    model_image = _extract_valid_image(request.FILES.get("model_image"))

    customer = Customer.objects.filter(id=customer_id, atelier=atelier).first()
    if customer and garment_type:
        Order.objects.create(
            atelier=atelier,
            customer=customer,
            garment_type=garment_type,
            fitting_date=fitting_date,
            delivery_date=delivery_date,
            total_price=total_price,
            deposit=deposit,
            notes=notes,
            model_image=model_image,
        )
        messages.success(request, f"سفارش «{garment_type}» برای {customer.full_name} ثبت شد.")

    next_url = request.POST.get("next_url", "").strip()
    if next_url.startswith("/") and not next_url.startswith("//") and "\\" not in next_url:
        return redirect(next_url)
    return redirect("atelier:dashboard")


@login_required
@require_POST
def edit_order(request, tracking_code):
    """Update an existing order's details, fitting slot, pricing, or notes via HTMX."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    garment_type = request.POST.get("garment_type", "").strip()
    if garment_type:
        order.garment_type = garment_type

    fitting_date = parse_jalali_or_iso(request.POST.get("fitting_date", ""))
    delivery_date = parse_jalali_or_iso(request.POST.get("delivery_date", ""))
    if fitting_date and delivery_date and delivery_date < fitting_date:
        delivery_date = fitting_date
    if order.fitting_date != fitting_date:
        order.fitting_reminder_sent_at = None
    order.fitting_date = fitting_date
    order.delivery_date = delivery_date

    slot = request.POST.get("fitting_time_slot", "").strip()
    if slot in Order.FittingSlot.values or slot == "":
        order.fitting_time_slot = slot

    total_price = _parse_toman_amount(request.POST.get("total_price"))
    if atelier.can_use_payment_tracking:
        submitted_deposit = _parse_toman_amount(request.POST.get("deposit"))
        if submitted_deposit > total_price:
            resp = _render_orders_mutation(request, atelier)
            resp["HX-Trigger"] = json.dumps(
                {"masoorinToast": {"message": "مبلغ بیعانه نمی‌تواند بیشتر از مبلغ کل سفارش باشد.", "isError": True}}
            )
            return resp
        order.total_price = total_price
        order.deposit = submitted_deposit
    else:
        if total_price < order.deposit:
            resp = _render_orders_mutation(request, atelier)
            resp["HX-Trigger"] = json.dumps(
                {"masoorinToast": {"message": "مبلغ کل نمی‌تواند کمتر از بیعانه ثبت‌شده قبلی باشد.", "isError": True}}
            )
            return resp
        order.total_price = total_price
    order.notes = request.POST.get("notes", "").strip()

    update_fields = [
        "garment_type",
        "fitting_date",
        "fitting_time_slot",
        "delivery_date",
        "total_price",
        "deposit",
        "notes",
    ]
    if request.POST.get("remove_model_image") == "1" and order.model_image:
        order.model_image.delete(save=False)
        order.model_image = None
        update_fields.append("model_image")
    new_image = _extract_valid_image(request.FILES.get("model_image"))
    if new_image:
        if order.model_image:
            order.model_image.delete(save=False)
        order.model_image = new_image
        if "model_image" not in update_fields:
            update_fields.append("model_image")

    order.save(update_fields=update_fields)
    resp = _render_orders_mutation(request, atelier)
    resp["HX-Trigger"] = json.dumps({"masoorinToast": {"message": "تغییرات سفارش ذخیره شد ✓"}})
    return resp


@login_required
@require_POST
def delete_order(request, tracking_code):
    """Delete/cancel an order belonging to the user's atelier via HTMX."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse("حذف سفارش فقط برای مالک مزون مجاز است.", status=403)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked
    if order.model_image:
        order.model_image.delete(save=False)
    order.delete()
    resp = _render_orders_mutation(request, atelier)
    resp["HX-Trigger"] = json.dumps({"masoorinToast": {"message": "سفارش حذف شد"}})
    return resp


@login_required
def order_print(request, tracking_code):
    """Render a clean, print-ready workshop job ticket for an order."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(
        Order.objects.select_related("customer"),
        tracking_code=tracking_code.upper(),
        atelier=atelier,
    )
    measurement = order.customer.measurements.first()
    return render(
        request,
        "atelier/order_print.html",
        {"atelier": atelier, "order": order, "measurement": measurement},
    )


@login_required
@require_POST
def update_order_status(request, tracking_code):
    """Advance an order strictly to its next sequential status via HTMX."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked
    new_status = request.POST.get("status", "")
    is_fitting_branch = (
        order.status == Order.Status.READY_FOR_FITTING
        and new_status in {Order.Status.ALTERATION, Order.Status.DELIVERED}
    )
    if order.next_status and new_status == order.next_status:
        order.status = new_status
        update_fields = ["status"]
        if new_status == Order.Status.READY_FOR_FITTING:
            ok, _ = _send_order_fitting_sms(request, atelier, order)
            if ok:
                order.last_fitting_sms_sent_at = timezone.now()
                update_fields.append("last_fitting_sms_sent_at")
        elif new_status == Order.Status.READY_FOR_DELIVERY:
            ok, _ = _send_order_delivery_sms(request, atelier, order)
            if ok:
                order.last_delivery_sms_sent_at = timezone.now()
                update_fields.append("last_delivery_sms_sent_at")
        order.save(update_fields=update_fields)
    elif is_fitting_branch or (order.prev_status and new_status == order.prev_status):
        order.status = new_status
        order.save(update_fields=["status"])

    resp = _render_orders_mutation(request, atelier)
    resp["HX-Trigger"] = json.dumps(
        {"masoorinToast": {"message": f"وضعیت سفارش به «{order.get_status_display()}» تغییر یافت ✓"}}
    )
    return resp


@login_required
@require_POST
def record_order_payment(request, tracking_code):
    """Record a partial payment or full settlement for an order via HTMX."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked
    if not atelier.can_use_payment_tracking:
        return HttpResponse(
            "ثبت پرداخت و تسویه حساب ویژه پلن حرفه‌ای و ویژه است.", status=403
        )
    action = request.POST.get("action", "").strip()

    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update(),
            tracking_code=tracking_code.upper(),
            atelier=atelier,
        )
        if action == "settle":
            order.deposit = order.total_price
            order.save(update_fields=["deposit"])
        else:
            amount = _parse_toman_amount(request.POST.get("amount"))
            if amount <= 0:
                return _render_orders_mutation(
                    request,
                    atelier,
                    {
                        "payment_error_order_id": order.id,
                        "payment_error": "مبلغ پرداختی باید بیشتر از صفر باشد.",
                    },
                )
            if amount > order.remaining_balance:
                return _render_orders_mutation(
                    request,
                    atelier,
                    {
                        "payment_error_order_id": order.id,
                        "payment_error": f"حداکثر مبلغ قابل ثبت: {order.remaining_balance:,} تومان",
                    },
                )
            order.deposit += amount
            order.save(update_fields=["deposit"])

    resp = _render_orders_mutation(request, atelier)
    resp["HX-Trigger"] = json.dumps(
        {"masoorinToast": {"message": "پرداخت ثبت و مانده‌حساب بروزرسانی شد ✓"}}
    )
    return resp


@login_required
@require_POST
def send_fitting_sms_view(request, tracking_code):
    """Send or resend a 1-click fitting invitation SMS when an order is ready for fitting."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    if order.status != Order.Status.READY_FOR_FITTING:
        return HttpResponse("")

    if order.last_fitting_sms_sent_at:
        elapsed = (timezone.now() - order.last_fitting_sms_sent_at).total_seconds()
        if elapsed < 300:
            wait_sec = int(300 - elapsed)
            return render(
                request,
                "atelier/partials/fitting_sms_button.html",
                {
                    "order": order,
                    "sms_just_sent": False,
                    "sms_error": f"پیامک پرو به‌تازگی ارسال شده است. لطفاً {format_wait_fa(wait_sec)} دیگر تلاش کنید.",
                },
            )

    ok, msg = _send_order_fitting_sms(request, atelier, order)
    if ok:
        order.last_fitting_sms_sent_at = timezone.now()
        order.save(update_fields=["last_fitting_sms_sent_at"])

    return render(
        request,
        "atelier/partials/fitting_sms_button.html",
        {
            "order": order,
            "sms_just_sent": ok,
            "sms_error": "" if ok else msg,
        },
    )


@login_required
@require_POST
def send_delivery_sms_view(request, tracking_code):
    """Send or resend a 1-click delivery-ready SMS when an order is ready for delivery."""
    atelier = _get_user_atelier(request.user, request)
    order = get_object_or_404(Order, tracking_code=tracking_code.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    if order.status != Order.Status.READY_FOR_DELIVERY:
        return HttpResponse("")

    if order.last_delivery_sms_sent_at:
        elapsed = (timezone.now() - order.last_delivery_sms_sent_at).total_seconds()
        if elapsed < 300:
            wait_sec = int(300 - elapsed)
            return render(
                request,
                "atelier/partials/fitting_sms_button.html",
                {
                    "order": order,
                    "sms_just_sent": False,
                    "sms_error": f"پیامک تحویل به‌تازگی ارسال شده است. لطفاً {format_wait_fa(wait_sec)} دیگر تلاش کنید.",
                },
            )

    ok, msg = _send_order_delivery_sms(request, atelier, order)
    if ok:
        order.last_delivery_sms_sent_at = timezone.now()
        order.save(update_fields=["last_delivery_sms_sent_at"])

    return render(
        request,
        "atelier/partials/fitting_sms_button.html",
        {
            "order": order,
            "sms_just_sent": ok,
            "sms_error": "" if ok else msg,
        },
    )


@login_required
def customer_detail(request, public_id):
    """Display and update a single customer's mannequin measurements and order history."""
    atelier = _get_user_atelier(request.user, request)
    customer = get_object_or_404(Customer, public_id=public_id.upper(), atelier=atelier)

    if request.method == "POST":
        blocked = _require_active_subscription(request, atelier)
        if blocked:
            return blocked

        full_name = request.POST.get("full_name", customer.full_name).strip()
        raw_phone = request.POST.get("phone", customer.phone)
        phone = normalize_phone(raw_phone)
        notes = request.POST.get("notes", "").strip()

        if not full_name or not is_valid_iran_mobile(phone):
            messages.error(request, "نام مشتری و شماره موبایل معتبر را وارد کنید.")
            return redirect("atelier:customer_detail", public_id=customer.public_id)

        owner_phones = {
            normalize_phone(p)
            for p in (atelier.phone, getattr(atelier.owner, "username", ""))
            if p
        }
        if phone in owner_phones:
            messages.error(request, "شماره موبایل خود مزون یا مدیر مزون را نمی‌توانید به‌عنوان مشتری همین مزون ثبت کنید.")
            return redirect("atelier:customer_detail", public_id=customer.public_id)

        if Customer.objects.filter(atelier=atelier, phone=phone).exclude(id=customer.id).exists():
            messages.error(request, "مشتری دیگری با این شماره موبایل قبلاً در مزون شما ثبت شده است.")
            return redirect("atelier:customer_detail", public_id=customer.public_id)

        measure_fields = {
            f: _parse_measurement(request.POST.get(f))
            for f in ("bust", "waist", "hip", "shoulder", "sleeve_length", "garment_length")
        }
        latest_m = customer.measurements.first()
        has_values = any(v is not None for v in measure_fields.values()) or bool(notes)
        is_changed = latest_m is None or any(
            getattr(latest_m, f) != measure_fields[f] for f in measure_fields
        ) or (latest_m.notes or "") != notes
        if has_values and is_changed:
            Measurement.objects.create(customer=customer, notes=notes, **measure_fields)
        customer.full_name = full_name
        customer.phone = phone
        customer.notes = notes
        customer.save(update_fields=["full_name", "phone", "notes"])
        messages.success(request, "اطلاعات و اندازه‌های مشتری به‌روزرسانی شد.")
        return redirect("atelier:customer_detail", public_id=customer.public_id)

    measurements_history = list(customer.measurements.all()[:10])
    measurement = measurements_history[0] if measurements_history else None
    orders = customer.orders.all()
    return render(
        request,
        "atelier/customer_detail.html",
        {
            "atelier": atelier,
            "customer": customer,
            "measurement": measurement,
            "measurements_history": measurements_history,
            "orders": orders,
        },
    )


@login_required
@require_POST
def delete_customer(request, public_id):
    """Safely delete a customer only if they have zero orders."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier or not _is_atelier_owner(request.user, atelier):
        return HttpResponse("حذف مشتری فقط برای مالک مزون مجاز است.", status=403)
    customer = get_object_or_404(Customer, public_id=public_id.upper(), atelier=atelier)
    blocked = _require_active_subscription(request, atelier)
    if blocked:
        return blocked

    if customer.orders.exists():
        messages.error(request, "برای این مشتری سفارش ثبت شده است و امکان حذف پرونده وجود ندارد.")
        return redirect("atelier:customer_detail", public_id=customer.public_id)

    name = customer.full_name
    customer.delete()
    messages.success(request, f"پرونده مشتری «{name}» حذف شد.")
    return redirect("atelier:customers_page")
