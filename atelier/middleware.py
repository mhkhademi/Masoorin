import logging
import time
import uuid

from django.conf import settings
from django.http import HttpResponse
from .ratelimit import check_rate_limit, format_wait_fa, get_client_ip, reset_rate_limit

request_logger = logging.getLogger("atelier.request")
error_logger = logging.getLogger("atelier.errors")
security_logger = logging.getLogger("django.security")

SLOW_REQUEST_MS = 1200


class RequestDiagnosticsMiddleware:
    """Attach X-Request-ID, rate-limit Django admin login, time requests, and log security responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw_req_id = (request.META.get("HTTP_X_REQUEST_ID") or "").strip()
        req_id = raw_req_id[:36] if raw_req_id and raw_req_id.replace("-", "").isalnum() else uuid.uuid4().hex[:12]
        request.request_id = req_id

        path = request.path or ""
        admin_prefix = "/" + getattr(settings, "ADMIN_URL", "admin/").lstrip("/")
        if not admin_prefix.endswith("/"):
            admin_prefix += "/"
        is_admin_path = path.startswith(admin_prefix)
        is_admin_login_post = (
            request.method == "POST"
            and path.rstrip("/") == f"{admin_prefix}login"
        )
        admin_acct_key = ""

        if is_admin_login_post:
            ip = get_client_ip(request)
            ok_ip, wait_ip = check_rate_limit("admin_login_ip", ip, limit=10, window_seconds=900)
            raw_username = (request.POST.get("username") or "").strip().lower()
            if not ok_ip:
                security_logger.warning("ADMIN_RL ip=%s req_id=%s path=%s", ip, req_id, path)
                resp = HttpResponse(
                    f"تعداد تلاش‌های ورود به پنل ادمین بیش از حد مجاز است. لطفاً {format_wait_fa(wait_ip)} دیگر تلاش کنید.",
                    status=429,
                    content_type="text/plain; charset=utf-8",
                )
                resp["Retry-After"] = str(wait_ip)
                resp["X-Request-ID"] = req_id
                resp["X-Robots-Tag"] = "noindex, nofollow"
                resp["Cache-Control"] = "no-store"
                return resp
            if raw_username:
                admin_acct_key = raw_username
                ok_acct, wait_acct = check_rate_limit("admin_login_acct", admin_acct_key, limit=5, window_seconds=900)
                if not ok_acct:
                    security_logger.warning("ADMIN_RL acct=%s ip=%s req_id=%s", admin_acct_key[:64], ip, req_id)
                    resp = HttpResponse(
                        f"تعداد تلاش‌های ناموفق برای این حساب بیش از حد مجاز است. لطفاً {format_wait_fa(wait_acct)} دیگر تلاش کنید.",
                        status=429,
                        content_type="text/plain; charset=utf-8",
                    )
                    resp["Retry-After"] = str(wait_acct)
                    resp["X-Request-ID"] = req_id
                    resp["X-Robots-Tag"] = "noindex, nofollow"
                    resp["Cache-Control"] = "no-store"
                    return resp

        start = time.perf_counter()
        response = self.get_response(request)
        duration_ms = int((time.perf_counter() - start) * 1000)

        if is_admin_login_post and admin_acct_key and response.status_code == 302:
            if getattr(request, "user", None) and request.user.is_authenticated:
                reset_rate_limit("admin_login_acct", admin_acct_key)

        response["X-Request-ID"] = req_id
        if is_admin_path:
            response["X-Robots-Tag"] = "noindex, nofollow"
            response["Cache-Control"] = "no-store"
        elif path.startswith("/track/"):
            response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
            response["Referrer-Policy"] = "no-referrer"
            response["Cache-Control"] = "private, no-store"
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self'; "
            "form-action 'self' https://www.zarinpal.com; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )

        if path.startswith(getattr(settings, "STATIC_URL", "/static/")):
            return response

        status = getattr(response, "status_code", 0)
        user_id = request.user.id if getattr(request, "user", None) and request.user.is_authenticated else "-"
        ip = get_client_ip(request)
        method = request.method

        if status >= 500:
            error_logger.error(
                "req_id=%s status=%s method=%s path=%s user=%s ip=%s dur_ms=%d",
                req_id, status, method, path, user_id, ip, duration_ms,
            )
        elif status in (400, 403, 429):
            request_logger.warning(
                "req_id=%s status=%s method=%s path=%s user=%s ip=%s dur_ms=%d",
                req_id, status, method, path, user_id, ip, duration_ms,
            )
        elif status == 404:
            request_logger.info(
                "req_id=%s status=404 method=%s path=%s user=%s ip=%s dur_ms=%d",
                req_id, method, path, user_id, ip, duration_ms,
            )
        elif duration_ms >= SLOW_REQUEST_MS:
            request_logger.warning(
                "SLOW req_id=%s status=%s method=%s path=%s user=%s ip=%s dur_ms=%d",
                req_id, status, method, path, user_id, ip, duration_ms,
            )

        return response

    def process_exception(self, request, exception):
        from django.http import Http404
        from django.core.exceptions import PermissionDenied, SuspiciousOperation

        if isinstance(exception, (Http404, PermissionDenied, SuspiciousOperation)):
            return None
        req_id = getattr(request, "request_id", "-")
        user_id = request.user.id if getattr(request, "user", None) and request.user.is_authenticated else "-"
        ip = get_client_ip(request)
        error_logger.exception(
            "UNHANDLED req_id=%s method=%s path=%s user=%s ip=%s exc=%s",
            req_id,
            request.method,
            request.path,
            user_id,
            ip,
            exception.__class__.__name__,
        )
        return None
