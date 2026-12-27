from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Atelier, PlatformSettings, SupportMessage, SupportThread
from .ratelimit import check_rate_limit, format_wait_fa
from .views import _get_user_atelier

MAX_MESSAGE_LENGTH = 2000
MAX_SUBJECT_LENGTH = 140


def _build_support_page_context(request, atelier, active_thread=None, error_msg="", flash_msg=""):
    cfg = PlatformSettings.get_solo()
    threads = list(
        SupportThread.objects.filter(
            atelier=atelier,
            source=SupportThread.Source.PANEL,
        )
        .prefetch_related("messages")
        .order_by("-last_message_at")[:50]
    )

    if active_thread is None:
        requested_id = request.GET.get("thread", "").strip().upper()
        if requested_id:
            active_thread = next((t for t in threads if t.public_id == requested_id), None)
        elif threads:
            active_thread = threads[0]

    thread_messages = []
    if active_thread is not None:
        if not active_thread.is_read_by_user:
            active_thread.is_read_by_user = True
            active_thread.save(update_fields=["is_read_by_user"])
        thread_messages = list(active_thread.messages.select_related("sender_user", "reply_to").all())

    can_call_support = (
        atelier.plan == Atelier.Plan.BUSINESS and atelier.has_active_subscription
    )
    telegram_url = cfg.get_safe_telegram_url()
    telegram_handle = cfg.get_safe_telegram_handle()
    support_phone_href = cfg.get_safe_support_phone_href()

    return {
        "atelier": atelier,
        "threads": threads,
        "active_thread": active_thread,
        "thread_messages": thread_messages,
        "can_call_support": can_call_support,
        "telegram_url": telegram_url,
        "telegram_handle": telegram_handle,
        "support_phone": cfg.support_phone.strip(),
        "support_phone_href": support_phone_href,
        "support_hours": cfg.support_hours.strip(),
        "support_error": error_msg,
        "support_flash": flash_msg,
        "max_message_length": MAX_MESSAGE_LENGTH,
    }


@login_required
def support_page(request):
    """Render the dedicated atelier panel support page (online chat, Telegram, VIP phone)."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")

    ctx = _build_support_page_context(request, atelier)
    return render(request, "atelier/support.html", ctx)


@login_required
def support_thread_partial(request, public_id):
    """Return HTMX partial for a specific support thread owned by the current atelier."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")

    thread = get_object_or_404(
        SupportThread,
        public_id=public_id.upper(),
        atelier=atelier,
        source=SupportThread.Source.PANEL,
    )
    ctx = _build_support_page_context(request, atelier, active_thread=thread)
    if request.headers.get("HX-Request"):
        return render(request, "atelier/partials/support_workspace.html", ctx)
    return render(request, "atelier/support.html", ctx)


@login_required
@require_POST
def support_create_thread(request):
    """Create a new plain-text support conversation automatically linked to the atelier."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")

    subject = (request.POST.get("subject") or "").replace("\x00", "").strip()[:MAX_SUBJECT_LENGTH]
    body = (request.POST.get("body") or "").replace("\x00", "").strip()

    error_msg = ""
    allowed, wait_sec = check_rate_limit(
        "support_new", f"u:{request.user.id}", limit=5, window_seconds=600
    )
    if not allowed:
        error_msg = f"تعداد درخواست‌های جدید زیاد است. لطفاً {format_wait_fa(wait_sec)} دیگر تلاش کنید."
    elif len(body) < 2:
        error_msg = "لطفاً متن پیام خود را وارد کنید."
    elif len(body) > MAX_MESSAGE_LENGTH:
        error_msg = f"متن پیام نباید بیشتر از {MAX_MESSAGE_LENGTH} کاراکتر باشد."

    if error_msg:
        ctx = _build_support_page_context(request, atelier, error_msg=error_msg)
        if request.headers.get("HX-Request"):
            return render(request, "atelier/partials/support_workspace.html", ctx)
        return render(request, "atelier/support.html", ctx, status=400)

    now = timezone.now()
    with transaction.atomic():
        thread = SupportThread.objects.create(
            source=SupportThread.Source.PANEL,
            atelier=atelier,
            user=request.user,
            subject=subject or body[:60],
            status=SupportThread.Status.OPEN,
            is_read_by_admin=False,
            is_read_by_user=True,
            last_message_at=now,
        )
        SupportMessage.objects.create(
            thread=thread,
            sender=SupportMessage.Sender.CUSTOMER,
            sender_user=request.user,
            body=body,
        )

    flash_msg = f"پیام شما با کد {thread.public_id} ثبت شد. پاسخ پشتیبانی همین‌جا نمایش داده می‌شود."
    if request.headers.get("HX-Request"):
        ctx = _build_support_page_context(
            request, atelier, active_thread=thread, flash_msg=flash_msg
        )
        return render(request, "atelier/partials/support_workspace.html", ctx)
    return redirect(f"{reverse('atelier:support_page')}?thread={thread.public_id}")


@login_required
@require_POST
def support_reply_thread(request, public_id):
    """Append a plain-text reply to an existing thread owned by the current atelier."""
    atelier = _get_user_atelier(request.user, request)
    if not atelier:
        return redirect("atelier:dashboard")

    thread = get_object_or_404(
        SupportThread,
        public_id=public_id.upper(),
        atelier=atelier,
        source=SupportThread.Source.PANEL,
    )

    body = (request.POST.get("body") or "").replace("\x00", "").strip()
    error_msg = ""

    if thread.status == SupportThread.Status.CLOSED:
        error_msg = "این گفتگو بسته شده است. برای موضوع جدید یک پیام تازه ارسال کنید."
    else:
        allowed, wait_sec = check_rate_limit(
            "support_reply", f"u:{request.user.id}", limit=15, window_seconds=300
        )
        if not allowed:
            error_msg = f"تعداد پیام‌ها زیاد است. لطفاً {format_wait_fa(wait_sec)} دیگر تلاش کنید."
        elif not body:
            error_msg = "متن پاسخ نمی‌تواند خالی باشد."
        elif len(body) > MAX_MESSAGE_LENGTH:
            error_msg = f"متن پیام نباید بیشتر از {MAX_MESSAGE_LENGTH} کاراکتر باشد."

    if error_msg:
        ctx = _build_support_page_context(
            request, atelier, active_thread=thread, error_msg=error_msg
        )
        if request.headers.get("HX-Request"):
            return render(request, "atelier/partials/support_workspace.html", ctx)
        return render(request, "atelier/support.html", ctx, status=400)

    raw_reply_to = (request.POST.get("reply_to_id") or "").strip()
    reply_to = None
    if raw_reply_to.isdigit():
        reply_to = SupportMessage.objects.filter(id=int(raw_reply_to), thread=thread).first()

    now = timezone.now()
    with transaction.atomic():
        SupportMessage.objects.create(
            thread=thread,
            sender=SupportMessage.Sender.CUSTOMER,
            sender_user=request.user,
            reply_to=reply_to,
            body=body,
        )
        thread.status = SupportThread.Status.OPEN
        thread.is_read_by_admin = False
        thread.is_read_by_user = True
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

    if request.headers.get("HX-Request"):
        ctx = _build_support_page_context(request, atelier, active_thread=thread)
        return render(request, "atelier/partials/support_workspace.html", ctx)
    return redirect(f"{reverse('atelier:support_page')}?thread={thread.public_id}")
