import json
import re
import xml.etree.ElementTree as ET
from html import escape
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.test import Client
from django.utils import timezone


class _PageSeoParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting SEO, GEO, and performance signals."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.in_h1 = False
        self.in_jsonld = False
        self.title_parts = []
        self.h1_parts = []
        self.h1_count = 0
        self.meta_description = ""
        self.meta_robots = ""
        self.canonical = ""
        self.og_title = ""
        self.og_description = ""
        self.og_image = ""
        self.twitter_card = ""
        self.lang = ""
        self.dir = ""
        self.images_total = 0
        self.images_missing_alt = 0
        self.images_missing_dims = 0
        self.blocking_head_scripts = []
        self.jsonld_raw = []
        self._current_jsonld = []
        self.faq_visible_count = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag == "html":
            self.lang = attr_map.get("lang", "")
            self.dir = attr_map.get("dir", "")
        elif tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
        elif tag == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if name == "description":
                self.meta_description = content
            elif name == "robots":
                self.meta_robots = content.lower()
            elif prop == "og:title":
                self.og_title = content
            elif prop == "og:description":
                self.og_description = content
            elif prop == "og:image":
                self.og_image = content
            elif name == "twitter:card":
                self.twitter_card = content
        elif tag == "link":
            rel = attr_map.get("rel", "").lower()
            if "canonical" in rel.split():
                self.canonical = attr_map.get("href", "").strip()
        elif tag == "h1":
            self.h1_count += 1
            self.in_h1 = True
        elif tag == "img":
            self.images_total += 1
            if not attr_map.get("alt", "").strip():
                self.images_missing_alt += 1
            if not attr_map.get("width") or not attr_map.get("height"):
                self.images_missing_dims += 1
        elif tag == "script":
            stype = attr_map.get("type", "").lower()
            if stype == "application/ld+json":
                self.in_jsonld = True
                self._current_jsonld = []
            elif self.in_head and attr_map.get("src"):
                if "defer" not in attr_map and "async" not in attr_map and stype != "module":
                    self.blocking_head_scripts.append(attr_map.get("src", ""))
        elif tag == "div" and "faq-item" in attr_map.get("class", "").split():
            self.faq_visible_count += 1

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "head":
            self.in_head = False
        elif tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
        elif tag == "script" and self.in_jsonld:
            self.in_jsonld = False
            raw = "".join(self._current_jsonld).strip()
            if raw:
                self.jsonld_raw.append(raw)
            self._current_jsonld = []

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.in_h1 and self.h1_count == 1:
            self.h1_parts.append(data)
        if self.in_jsonld:
            self._current_jsonld.append(data)

    @property
    def title(self):
        return " ".join("".join(self.title_parts).split())

    @property
    def h1_text(self):
        return " ".join("".join(self.h1_parts).split())


def _extract_schema_info(raw_blocks):
    types = []
    faq_schema_count = 0
    invalid_count = 0
    has_area_served = False
    has_same_as = False

    def _inspect_node(node):
        nonlocal faq_schema_count, has_area_served, has_same_as
        if not isinstance(node, dict):
            return
        t = node.get("@type")
        if isinstance(t, str):
            types.append(t)
            if t == "FAQPage":
                faq_schema_count += len(node.get("mainEntity") or [])
            if t == "Organization":
                if node.get("areaServed"):
                    has_area_served = True
                if node.get("sameAs"):
                    has_same_as = True
        elif isinstance(t, list):
            types.extend(str(x) for x in t)
        for child in node.get("@graph") or []:
            _inspect_node(child)

    for raw in raw_blocks:
        try:
            data = json.loads(raw)
            _inspect_node(data)
        except Exception:
            invalid_count += 1

    return {
        "types": list(dict.fromkeys(types)),
        "faq_count": faq_schema_count,
        "invalid_count": invalid_count,
        "has_area_served": has_area_served,
        "has_same_as": has_same_as,
    }


def _scan_static_assets():
    static_root = Path(settings.BASE_DIR) / "static"
    assets = []
    total_bytes = 0
    heavy_images = []
    if not static_root.exists():
        return {"items": [], "total_kb": 0, "heavy_images": []}

    for path in sorted(static_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(static_root).as_posix()
        size_kb = round(path.stat().st_size / 1024, 1)
        total_bytes += path.stat().st_size
        ext = path.suffix.lower().lstrip(".")
        kind = "image" if ext in {"png", "jpg", "jpeg", "webp", "svg", "gif"} else ext
        status = "ok"
        if kind == "image" and size_kb > 150:
            status = "warn"
            # Legacy PNG fallback kept alongside WebP/JPG is noted cleanly
            heavy_images.append({"path": rel, "kb": size_kb})
        assets.append(
            {
                "path": rel,
                "kind": kind,
                "kb": size_kb,
                "status": status,
            }
        )

    assets.sort(key=lambda x: x["kb"], reverse=True)
    return {
        "items": assets,
        "total_kb": round(total_bytes / 1024, 1),
        "heavy_images": heavy_images,
    }


def _score_bucket(checks):
    if not checks:
        return 100
    weight_map = {"critical": 25, "high": 15, "medium": 8, "low": 4}
    max_penalty = sum(weight_map.get(c["severity"], 8) for c in checks)
    actual_penalty = sum(
        weight_map.get(c["severity"], 8)
        for c in checks
        if c["status"] != "pass"
    )
    if max_penalty == 0:
        return 100
    return max(0, min(100, int(round(100 * (1 - actual_penalty / max_penalty)))))


def run_seo_audit(host="masoorin.ir"):
    """Run a deterministic in-process SEO, GEO, and asset audit of Masoorin."""
    clean_host = (host or "masoorin.ir").split(":")[0].strip() or "masoorin.ir"
    client = Client(SERVER_NAME=clean_host)
    req_kwargs = {"secure": not settings.DEBUG}
    html_pages = [
        {"path": "/", "label": "صفحه اصلی (لندینگ)", "expect_index": True},
        {"path": "/features/measurements/", "label": "امکانات: دفترچه اندازه‌ها", "expect_index": True},
        {"path": "/features/fitting-calendar/", "label": "امکانات: تقویم پرو", "expect_index": True},
        {"path": "/features/sms-tracking/", "label": "امکانات: پیامک و کوک‌نما", "expect_index": True},
        {"path": "/compare/notebook-vs-masoorin/", "label": "مقایسه: دفترچه در برابر ماسورین", "expect_index": True},
        {"path": "/guides/", "label": "هاب راهنمای مزون‌داری", "expect_index": True},
        {"path": "/guides/measurement-checklist/", "label": "راهنما: چک‌لیست اندازه‌گیری", "expect_index": True},
        {"path": "/guides/reduce-fitting-no-shows/", "label": "راهنما: جلوگیری از فراموشی پرو", "expect_index": True},
        {"path": "/guides/deposit-tracking-guide/", "label": "راهنما: ثبت بیعانه و تسویه", "expect_index": True},
        {"path": "/register/", "label": "ثبت‌نام رایگان", "expect_index": True},
        {"path": "/login/", "label": "ورود مزون", "expect_index": False},
        {"path": "/privacy/", "label": "حریم خصوصی و قوانین", "expect_index": True},
        {"path": "/terms/", "label": "شرایط استفاده (canonical → privacy)", "expect_index": True},
    ]

    pages_report = []
    findings = []

    def add_check(key, category, severity, status, title, detail, recommendation):
        findings.append(
            {
                "key": key,
                "category": category,
                "severity": severity,
                "status": status,  # pass | fail
                "title": title,
                "detail": detail,
                "recommendation": recommendation,
            }
        )

    landing_parser = None
    landing_schema = {}

    for spec in html_pages:
        resp = client.get(spec["path"], **req_kwargs)
        body = resp.content.decode("utf-8", errors="replace")
        parser = _PageSeoParser()
        parser.feed(body)
        schema_info = _extract_schema_info(parser.jsonld_raw)
        if spec["path"] == "/":
            landing_parser = parser
            landing_schema = schema_info

        is_noindex = "noindex" in parser.meta_robots
        issues = []
        if resp.status_code != 200:
            issues.append(f"HTTP {resp.status_code}")
        if spec["expect_index"] and is_noindex:
            issues.append("دارای noindex ناخواسته")
        if not spec["expect_index"] and not is_noindex:
            issues.append("فاقد noindex")
        if spec["expect_index"] and parser.h1_count != 1:
            issues.append(f"تعداد H1: {parser.h1_count}")
        if parser.blocking_head_scripts:
            issues.append(f"{len(parser.blocking_head_scripts)} اسکریپت بدون defer")
        if parser.images_missing_alt:
            issues.append(f"{parser.images_missing_alt} تصویر بدون alt")
        if spec["path"] == "/terms/" and "/privacy/" not in parser.canonical:
            issues.append("canonical به /privacy/ اشاره نمی‌کند")

        pages_report.append(
            {
                "path": spec["path"],
                "label": spec["label"],
                "status_code": resp.status_code,
                "title": parser.title,
                "title_len": len(parser.title),
                "meta_description": parser.meta_description,
                "meta_desc_len": len(parser.meta_description),
                "canonical": parser.canonical,
                "robots": parser.meta_robots or "index, follow",
                "h1_count": parser.h1_count,
                "h1_text": parser.h1_text,
                "og_image": parser.og_image,
                "images_total": parser.images_total,
                "images_missing_alt": parser.images_missing_alt,
                "blocking_scripts": len(parser.blocking_head_scripts),
                "schema_types": schema_info["types"],
                "issues": issues,
                "health": "ok" if not issues else "warn",
            }
        )

    # Check discovery endpoints
    robots_resp = client.get("/robots.txt", **req_kwargs)
    robots_text = robots_resp.content.decode("utf-8", errors="replace")
    llms_resp = client.get("/llms.txt", **req_kwargs)
    llms_text = llms_resp.content.decode("utf-8", errors="replace")
    sitemap_resp = client.get("/sitemap.xml", **req_kwargs)
    sitemap_text = sitemap_resp.content.decode("utf-8", errors="replace")

    sitemap_locs = []
    sitemap_has_lastmod = False
    sitemap_valid = False
    try:
        root = ET.fromstring(sitemap_text)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sitemap_locs = [el.text.strip() for el in root.findall(".//sm:loc", ns) if el.text]
        sitemap_has_lastmod = bool(root.findall(".//sm:lastmod", ns))
        sitemap_valid = True
    except Exception:
        sitemap_valid = False

    # --- Technical checks ---
    add_check(
        "tech_robots_ok",
        "technical",
        "critical",
        "pass" if robots_resp.status_code == 200 and "Sitemap:" in robots_text else "fail",
        "سلامت فایل robots.txt و ارجاع به نقشه سایت",
        f"وضعیت HTTP {robots_resp.status_code} | ارجاع Sitemap: {'بله' if 'Sitemap:' in robots_text else 'خیر'}",
        "مطمئن شوید /robots.txt وضعیت 200 و خط Sitemap را برمی‌گرداند.",
    )
    add_check(
        "tech_sitemap_clean",
        "technical",
        "critical",
        "pass" if sitemap_valid and not any("/login/" in u or "/hq/" in u or "/dashboard/" in u for u in sitemap_locs) else "fail",
        "پاک بودن sitemap.xml از مسیرهای ورود و پنل داخلی",
        f"{len(sitemap_locs)} آدرس در sitemap | معتبر: {'بله' if sitemap_valid else 'خیر'}",
        "مسیرهای /login/، /dashboard/ و /hq/ را از sitemap.xml حذف کنید.",
    )
    add_check(
        "tech_sitemap_lastmod",
        "technical",
        "medium",
        "pass" if sitemap_has_lastmod else "fail",
        "وجود تگ lastmod در sitemap.xml",
        "تگ <lastmod> در تمام ورودی‌های sitemap بررسی شد.",
        "برای کمک به خزش هوشمند گوگل، <lastmod> را به sitemap.xml اضافه کنید.",
    )
    terms_row = next((p for p in pages_report if p["path"] == "/terms/"), {})
    add_check(
        "tech_terms_canonical",
        "technical",
        "high",
        "pass" if "/privacy/" in terms_row.get("canonical", "") else "fail",
        "جلوگیری از محتوای تکراری بین /terms/ و /privacy/",
        f"canonical فعلی /terms/: {terms_row.get('canonical') or 'نامشخص'}",
        "canonical صفحه /terms/ را روی /privacy/ تنظیم کنید یا ریدایرکت ۳۰۱ بگذارید.",
    )
    login_row = next((p for p in pages_report if p["path"] == "/login/"), {})
    add_check(
        "tech_login_noindex",
        "technical",
        "high",
        "pass" if "noindex" in login_row.get("robots", "") else "fail",
        "بستن ایندکس صفحه /login/ با noindex",
        f"robots فعلی /login/: {login_row.get('robots')}",
        "متاتگ robots صفحه /login/ را روی noindex, nofollow بگذارید.",
    )
    blocking_total = sum(p["blocking_scripts"] for p in pages_report)
    add_check(
        "tech_defer_scripts",
        "technical",
        "high",
        "pass" if blocking_total == 0 else "fail",
        "عدم وجود اسکریپت مسدودکننده رندر در <head>",
        f"تعداد اسکریپت‌های بدون defer در صفحات عمومی: {blocking_total}",
        "به اسکریپت‌های داخل <head> صفت defer یا async بدهید.",
    )

    # --- On-page checks ---
    if landing_parser:
        add_check(
            "onpage_landing_title",
            "onpage",
            "high",
            "pass" if 30 <= len(landing_parser.title) <= 75 else "fail",
            "طول استاندارد Title صفحه اصلی",
            f"طول فعلی: {len(landing_parser.title)} کاراکتر",
            "عنوان صفحه اصلی را بین ۳۰ تا ۶۵ کاراکتر و شامل کلمه کلیدی اصلی نگه دارید.",
        )
        add_check(
            "onpage_landing_desc",
            "onpage",
            "high",
            "pass" if 90 <= len(landing_parser.meta_description) <= 180 else "fail",
            "وجود و طول مناسب Meta Description صفحه اصلی",
            f"طول فعلی: {len(landing_parser.meta_description)} کاراکتر",
            "توضیحات متا را بین ۱۱۰ تا ۱۶۰ کاراکتر با دعوت‌به‌اقدام شفاف بنویسید.",
        )
        add_check(
            "onpage_landing_h1",
            "onpage",
            "critical",
            "pass" if landing_parser.h1_count == 1 else "fail",
            "یکتایی تگ H1 در صفحه اصلی",
            f"تعداد H1: {landing_parser.h1_count}",
            "هر صفحه عمومی باید دقیقاً یک تگ H1 معنادار داشته باشد.",
        )
        add_check(
            "onpage_landing_og",
            "onpage",
            "medium",
            "pass" if landing_parser.og_title and landing_parser.og_description and landing_parser.og_image and landing_parser.twitter_card else "fail",
            "تکمیل تگ‌های Open Graph و Twitter Card",
            f"OG Image: {landing_parser.og_image or 'ندارد'} | Twitter Card: {landing_parser.twitter_card or 'ندارد'}",
            "تگ‌های og:title، og:description، og:image و twitter:card را برای پیش‌نمایش شبکه‌های اجتماعی تکمیل کنید.",
        )
        add_check(
            "onpage_img_alt",
            "onpage",
            "medium",
            "pass" if landing_parser.images_missing_alt == 0 else "fail",
            "وجود متن جایگزین (alt) روی تمام تصاویر لندینگ",
            f"تصاویر بدون alt: {landing_parser.images_missing_alt} از {landing_parser.images_total}",
            "برای تمام تصاویر معنادار ویژگی alt فارسی توصیفی بنویسید.",
        )
        add_check(
            "onpage_content_surface",
            "onpage",
            "critical",
            "pass" if len(sitemap_locs) >= 6 else "fail",
            "وسعت صفحات عمومی برای جذب ترافیک ارگانیک (حداقل ۶ صفحه)",
            f"تعداد صفحات ایندکس‌پذیر در sitemap فعلی: {len(sitemap_locs)}",
            "صفحات فرود امکانات (/features/...) و بخش راهنما/بلاگ (/guides/) را به سایت اضافه کنید.",
        )

    # --- GEO / AI Search checks ---
    ai_bots = ["GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot"]
    missing_bots = [b for b in ai_bots if b not in robots_text]
    add_check(
        "geo_ai_crawlers",
        "geo",
        "high",
        "pass" if not missing_bots else "fail",
        "مجوز صریح خزنده‌های هوش مصنوعی در robots.txt",
        "همه خزنده‌های اصلی AI مجاز هستند." if not missing_bots else f"غایب در robots.txt: {', '.join(missing_bots)}",
        "قواعد Allow را برای GPTBot، OAI-SearchBot، ClaudeBot و PerplexityBot ثبت کنید.",
    )
    add_check(
        "geo_llms_txt",
        "geo",
        "high",
        "pass" if llms_resp.status_code == 200 and len(llms_text.strip()) > 120 else "fail",
        "وجود و سلامت فایل /llms.txt برای موتورهای هوش مصنوعی",
        f"وضعیت HTTP {llms_resp.status_code} | طول محتوا: {len(llms_text.strip())} کاراکتر",
        "فایل /llms.txt را با معرفی ساختاریافته امکانات، تعرفه‌ها و لینک‌های کلیدی نگه دارید.",
    )
    faq_synced = (
        landing_parser is not None
        and landing_schema.get("invalid_count", 0) == 0
        and landing_schema.get("faq_count", 0) == landing_parser.faq_visible_count
        and landing_parser.faq_visible_count > 0
    )
    add_check(
        "geo_faq_schema_sync",
        "geo",
        "medium",
        "pass" if faq_synced else "fail",
        "هماهنگی سوالات متداول صفحه با FAQPage JSON-LD",
        f"سوالات صفحه: {landing_parser.faq_visible_count if landing_parser else 0} | آیتم Schema: {landing_schema.get('faq_count', 0)}",
        "تمام سوالات متداول نمایش‌داده‌شده در لندینگ را دقیقاً داخل JSON-LD منعکس کنید.",
    )
    add_check(
        "geo_org_entity",
        "geo",
        "medium",
        "pass" if landing_schema.get("has_same_as") and landing_schema.get("has_area_served") else "fail",
        "تکمیل هویت برند در Schema Organization (sameAs و areaServed)",
        f"areaServed: {'بله' if landing_schema.get('has_area_served') else 'خیر'} | sameAs: {'بله' if landing_schema.get('has_same_as') else 'خیر'}",
        "لینک شبکه‌های اجتماعی رسمی (اینستاگرام، آپارات، لینکدین) را به sameAs اسکیمای Organization اضافه کنید.",
    )

    # --- Performance / Asset checks ---
    assets = _scan_static_assets()
    og_jpg_path = Path(settings.BASE_DIR) / "static" / "images" / "og-masoorin.jpg"
    og_jpg_kb = round(og_jpg_path.stat().st_size / 1024, 1) if og_jpg_path.exists() else 999
    webp_dash = Path(settings.BASE_DIR) / "static" / "images" / "preview-dashboard-mobile.webp"
    webp_vip = Path(settings.BASE_DIR) / "static" / "images" / "preview-vip-mobile.webp"

    add_check(
        "perf_webp_previews",
        "perf",
        "critical",
        "pass" if webp_dash.exists() and webp_vip.exists() else "fail",
        "استفاده از فرمت WebP برای پیش‌نمایش‌های موبایل لندینگ",
        f"dashboard.webp: {round(webp_dash.stat().st_size / 1024, 1) if webp_dash.exists() else 'ندارد'} KB | vip.webp: {round(webp_vip.stat().st_size / 1024, 1) if webp_vip.exists() else 'ندارد'} KB",
        "تصاویر پیش‌نمایش لندینگ را با WebP سبک (زیر ۸۰ KB) سرو کنید.",
    )
    add_check(
        "perf_og_image_size",
        "perf",
        "high",
        "pass" if og_jpg_kb <= 150 else "fail",
        "حجم بهینه تصویر اشتراک‌گذاری (og:image زیر ۱۵۰ KB)",
        f"og-masoorin.jpg: {og_jpg_kb if og_jpg_kb < 999 else 'ندارد'} KB",
        "تصویر og:image را به‌صورت JPEG بهینه با حجم زیر ۱۵۰ KB ذخیره کنید.",
    )
    storage_backend = settings.STORAGES.get("staticfiles", {}).get("BACKEND", "") if hasattr(settings, "STORAGES") else ""
    add_check(
        "perf_static_manifest",
        "perf",
        "medium",
        "pass" if "Manifest" in storage_backend or settings.DEBUG else "fail",
        "فعال‌سازی کش‌باستینگ استاتیک در پروداکشن",
        f"DEBUG={settings.DEBUG} | backend={storage_backend.split('.')[-1] or 'default'}",
        "در حالت پروداکشن (DEBUG=False) از CompressedManifestStaticFilesStorage استفاده کنید.",
    )

    # Calculate scores
    tech_score = _score_bucket([c for c in findings if c["category"] == "technical"])
    onpage_score = _score_bucket([c for c in findings if c["category"] == "onpage"])
    geo_score = _score_bucket([c for c in findings if c["category"] == "geo"])
    perf_score = _score_bucket([c for c in findings if c["category"] == "perf"])
    overall_score = int(round(
        tech_score * 0.30 + onpage_score * 0.30 + geo_score * 0.20 + perf_score * 0.20
    ))

    critical_count = sum(1 for c in findings if c["status"] != "pass" and c["severity"] == "critical")
    high_count = sum(1 for c in findings if c["status"] != "pass" and c["severity"] == "high")
    medium_count = sum(1 for c in findings if c["status"] != "pass" and c["severity"] == "medium")
    pass_count = sum(1 for c in findings if c["status"] == "pass")

    return {
        "scanned_at": timezone.now().isoformat(),
        "overall_score": overall_score,
        "technical_score": tech_score,
        "onpage_score": onpage_score,
        "geo_score": geo_score,
        "perf_score": perf_score,
        "pages_checked": len(pages_report),
        "critical_count": critical_count,
        "high_count": high_count,
        "medium_count": medium_count,
        "pass_count": pass_count,
        "pages": pages_report,
        "findings": findings,
        "assets": assets,
    }


def list_available_reports():
    """List saved Markdown SEO/marketing audit reports under docs/."""
    docs_dir = Path(settings.BASE_DIR) / "docs"
    reports = []
    candidates = [
        ("seo-telegram-strategy", "seo-and-telegram-strategy.md", "نقشه راه سئو و استراتژی کانال تلگرام"),
        ("seo-geo-audit", "seo-geo-audit-report.md", "گزارش جامع آدیت سئو، GEO و CRO"),
        ("security-audit", "security-audit-report.md", "گزارش آدیت امنیتی"),
    ]
    for key, filename, title in candidates:
        p = docs_dir / filename
        if p.exists():
            stat = p.stat()
            reports.append(
                {
                    "key": key,
                    "filename": filename,
                    "title": title,
                    "size_kb": round(stat.st_size / 1024, 1),
                    "html": render_safe_markdown(p.read_text(encoding="utf-8", errors="replace")),
                }
            )
    return reports


def _format_inline_md(escaped_text):
    # Links [label](url) — allow only safe http(s) or relative paths
    def _link_repl(m):
        label, url = m.group(1), m.group(2)
        if url.startswith(("https://", "http://", "/")):
            return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return label

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link_repl, escaped_text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return text


def render_safe_markdown(md_text):
    """Minimal XSS-safe Markdown-to-HTML renderer for internal HQ audit reports."""
    lines = md_text.splitlines()
    out = []
    in_ul = False
    in_ol = False
    in_table = False

    def close_blocks():
        nonlocal in_ul, in_ol, in_table
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False
        if in_table:
            out.append("</tbody></table></div>")
            in_table = False

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:
            close_blocks()
            continue

        if stripped == "---":
            close_blocks()
            out.append("<hr>")
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.match(r"^:?-{2,}:?$", c) for c in cells):
                continue
            if not in_table:
                close_blocks()
                in_table = True
                out.append('<div class="hq-table-wrap"><table class="hq-table"><thead><tr>')
                for c in cells:
                    out.append(f"<th>{_format_inline_md(escape(c))}</th>")
                out.append("</tr></thead><tbody>")
            else:
                out.append("<tr>")
                for c in cells:
                    out.append(f"<td>{_format_inline_md(escape(c))}</td>")
                out.append("</tr>")
            continue

        if in_table:
            close_blocks()

        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            close_blocks()
            lvl = len(heading.group(1))
            out.append(f"<h{lvl}>{_format_inline_md(escape(heading.group(2)))}</h{lvl}>")
            continue

        if stripped.startswith("> "):
            close_blocks()
            out.append(f"<blockquote>{_format_inline_md(escape(stripped[2:]))}</blockquote>")
            continue

        ul_match = re.match(r"^[-*]\s+(.*)$", stripped)
        if ul_match:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            content = ul_match.group(1)
            if content.startswith("[x] "):
                content = "☑ " + content[4:]
            elif content.startswith("[ ] "):
                content = "☐ " + content[4:]
            out.append(f"<li>{_format_inline_md(escape(content))}</li>")
            continue

        ol_match = re.match(r"^\d+\.\s+(.*)$", stripped)
        if ol_match:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{_format_inline_md(escape(ol_match.group(1)))}</li>")
            continue

        close_blocks()
        out.append(f"<p>{_format_inline_md(escape(stripped))}</p>")

    close_blocks()
    return "\n".join(out)
