from django.contrib import admin
from .models import (
    Atelier,
    ConsultationRequest,
    Customer,
    Measurement,
    Order,
    PromoCode,
    SubscriptionPayment,
)


@admin.register(Atelier)
class AtelierAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "phone", "is_active", "created_at")
    search_fields = ("name", "phone")
    list_filter = ("is_active",)


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone", "atelier", "created_at")
    search_fields = ("full_name", "phone")
    list_filter = ("atelier",)


@admin.register(Measurement)
class MeasurementAdmin(admin.ModelAdmin):
    list_display = ("customer", "bust", "waist", "hip", "shoulder", "recorded_at")
    search_fields = ("customer__full_name", "customer__phone")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("garment_type", "customer", "status", "fitting_date", "delivery_date", "total_price")
    list_filter = ("status", "atelier", "fitting_date")
    search_fields = ("garment_type", "customer__full_name", "customer__phone")


@admin.register(ConsultationRequest)
class ConsultationRequestAdmin(admin.ModelAdmin):
    list_display = ("phone", "is_contacted", "created_at")
    list_filter = ("is_contacted",)
    search_fields = ("phone",)


@admin.register(PromoCode)
class PromoCodeAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "discount_percent",
        "discount_amount",
        "applies_to",
        "used_count",
        "max_uses",
        "is_active",
        "expires_at",
    )
    list_filter = ("is_active", "applies_to")
    search_fields = ("code",)


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(admin.ModelAdmin):
    list_display = ("atelier", "plan", "sms_pack_count", "amount", "discount_amount", "status", "created_at")
    list_filter = ("status", "plan", "gateway")
    search_fields = ("atelier__name", "authority", "ref_id")

