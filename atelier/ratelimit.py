import time
from django.conf import settings
from django.core.cache import cache


def get_client_ip(request) -> str:
    """Return client IP safely; only trust proxy headers when TRUST_X_FORWARDED_FOR is enabled."""
    if getattr(settings, "TRUST_X_FORWARDED_FOR", False):
        x_real_ip = request.META.get("HTTP_X_REAL_IP", "").strip()
        if x_real_ip:
            return x_real_ip
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if xff:
            ip = xff.split(",")[0].strip()
            if ip:
                return ip
    return request.META.get("REMOTE_ADDR", "unknown") or "unknown"


def check_rate_limit(scope: str, identifier: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Check and increment a fixed-window rate limit counter in Django cache.

    Returns (allowed, retry_after_seconds).
    """
    cache_key = f"rl:{scope}:{identifier}"
    now = time.time()
    entry = cache.get(cache_key)
    if not entry or entry.get("reset_at", 0) <= now:
        cache.set(cache_key, {"count": 1, "reset_at": now + window_seconds}, timeout=window_seconds)
        return True, 0

    count = int(entry.get("count", 0)) + 1
    reset_at = float(entry.get("reset_at", now + window_seconds))
    ttl = max(1, int(reset_at - now))
    if count > limit:
        return False, ttl

    cache.set(cache_key, {"count": count, "reset_at": reset_at}, timeout=ttl)
    return True, 0


def reset_rate_limit(scope: str, identifier: str) -> None:
    """Clear a rate limit counter (e.g. after a successful login)."""
    cache.delete(f"rl:{scope}:{identifier}")


def format_wait_fa(seconds: int) -> str:
    """Format retry-after duration in natural Persian."""
    if seconds < 60:
        return f"{max(1, seconds)} ثانیه"
    minutes = (seconds + 59) // 60
    return f"{minutes} دقیقه"
