import hashlib
import time
from django.conf import settings
from django.core.cache import cache


def _rate_key(scope: str, identifier: str, window_seconds: int, bucket: int) -> str:
    """Build a collision-safe, fixed-window cache key for rate limiting."""
    digest = hashlib.sha256(str(identifier).encode("utf-8")).hexdigest()[:24]
    return f"rl:{scope}:{digest}:{window_seconds}:{bucket}"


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
    """Atomically check and increment a fixed-window rate limit counter in Django cache.

    Returns (allowed, retry_after_seconds).
    """
    now = int(time.time())
    bucket = now // window_seconds
    retry_after = max(1, (bucket + 1) * window_seconds - now)
    cache_key = _rate_key(scope, identifier, window_seconds, bucket)

    # Track the active key for reset_rate_limit()
    active_key = f"rl_act:{scope}:{hashlib.sha256(str(identifier).encode('utf-8')).hexdigest()[:24]}"
    cache.set(active_key, cache_key, timeout=window_seconds)

    if cache.add(cache_key, 1, timeout=window_seconds):
        count = 1
    else:
        try:
            count = cache.incr(cache_key)
        except ValueError:
            cache.add(cache_key, 1, timeout=window_seconds)
            count = 1

    if count > limit:
        return False, retry_after
    return True, 0


def reset_rate_limit(scope: str, identifier: str) -> None:
    """Clear a rate limit counter (e.g. after a successful login)."""
    digest = hashlib.sha256(str(identifier).encode("utf-8")).hexdigest()[:24]
    active_key = f"rl_act:{scope}:{digest}"
    bucket_key = cache.get(active_key)
    if bucket_key:
        cache.delete(bucket_key)
    cache.delete(active_key)


def format_wait_fa(seconds: int) -> str:
    """Format retry-after duration in natural Persian."""
    if seconds < 60:
        return f"{max(1, seconds)} ثانیه"
    minutes = (seconds + 59) // 60
    return f"{minutes} دقیقه"
