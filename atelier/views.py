from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST
from .models import ConsultationRequest, Customer, Order


def landing(request):
    """Render the public landing page for Masoorin."""
    return render(request, "atelier/landing.html")


@require_POST
def request_consultation(request):
    """Save a callback phone number submitted from the landing page via HTMX."""
    phone = request.POST.get("phone", "").strip()
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 10 or len(digits) > 13:
        return HttpResponse(
            '<div class="consult-msg consult-error">لطفاً یک شماره موبایل معتبر وارد کنید (مثلاً 09123456789).</div>',
            status=200,
        )

    ConsultationRequest.objects.create(phone=phone)
    return HttpResponse(
        '<div class="consult-msg consult-success">شماره شما ثبت شد. همکاران ما در اسرع وقت با شما تماس می‌گیرند.</div>'
    )


def dashboard(request):
    """Render the main atelier dashboard with key metrics and recent orders."""
    orders = Order.objects.select_related("customer").all()[:20]
    context = {
        "total_customers": Customer.objects.count(),
        "active_orders": Order.objects.exclude(status=Order.Status.DELIVERED).count(),
        "ready_for_fitting": Order.objects.filter(status=Order.Status.READY_FOR_FITTING).count(),
        "orders": orders,
    }
    return render(request, "atelier/dashboard.html", context)
