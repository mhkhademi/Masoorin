import logging
import time
import uuid

from django.conf import settings
from .ratelimit import get_client_ip

request_logger = logging.getLogger("atelier.request")
error_logger = logging.getLogger("atelier.errors")

SLOW_REQUEST_MS = 1200


class RequestDiagnosticsMiddleware:
    """Attach X-Request-ID, time requests, and log slow/error/security responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw_req_id = (request.META.get("HTTP_X_REQUEST_ID") or "").strip()
        req_id = raw_req_id[:36] if raw_req_id and raw_req_id.replace("-", "").isalnum() else uuid.uuid4().hex[:12]
        request.request_id = req_id

        start = time.perf_counter()
        response = self.get_response(request)
        duration_ms = int((time.perf_counter() - start) * 1000)

        response["X-Request-ID"] = req_id
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.setdefault(
            "Content-Security-Policy-Report-Only",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )

        path = request.path or ""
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
