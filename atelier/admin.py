from django.contrib import admin
from .models import (
    Atelier,
    AtelierMember,
    ConsultationRequest,
    Customer,
    MarketingBanner,
    MarketingCampaign,
    MarketingContact,
    MarketingContactList,
    Measurement,
    Order,
    PlatformSettings,
    PromoCode,
    SubscriptionPayment,
    SupportMessage,
    SupportThread,
)


@admin.register(Atelier)
class AtelierAdmin(admin.ModelAdmin):
    list_display = ("public_id", "name", "owner", "phone", "plan", "is_active", "created_at")
    search_fields = ("public_id", "name", "phone", "owner__username")
    list_filter = ("is_active", "plan", "province")


@admin.register(AtelierMember)
class AtelierMemberAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone", "role", "atelier", "is_active", "created_at")
    search_fields = ("full_name", "phone", "atelier__name", "atelier__public_id")
    list_filter = ("role", "is_active")


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("public_id", "full_name", "phone", "atelier", "created_at")
    search_fields = ("public_id", "full_name", "phone", "atelier__public_id")
    list_filter = ("atelier",)


@admin.register(Measurement)
class MeasurementAdmin(admin.ModelAdmin):
    list_display = ("customer", "bust", "waist", "hip", "shoulder", "recorded_at")
    search_fields = ("customer__full_name", "customer__phone", "customer__public_id")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("tracking_code", "garment_type", "customer", "atelier", "status", "fitting_date", "delivery_date", "total_price")
    list_filter = ("status", "atelier", "fitting_date")
    search_fields = ("tracking_code", "garment_type", "customer__full_name", "customer__phone", "customer__public_id")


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
    search_fields = ("atelier__name", "atelier__public_id", "authority", "ref_id")


@admin.register(MarketingContactList)
class MarketingContactListAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "created_at")
    search_fields = ("name",)


@admin.register(MarketingContact)
class MarketingContactAdmin(admin.ModelAdmin):
    list_display = ("phone", "full_name", "contact_list", "created_at")
    search_fields = ("phone", "full_name", "contact_list__name")
    list_filter = ("contact_list",)


@admin.register(MarketingCampaign)
class MarketingCampaignAdmin(admin.ModelAdmin):
    list_display = ("title", "target_label", "total_recipients", "sent_count", "failed_count", "created_at")
    search_fields = ("title", "target_label")


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    list_display = ("bank_name", "support_telegram_url", "support_phone", "updated_at")


class SupportMessageInline(admin.TabularInline):
    model = SupportMessage
    extra = 0
    readonly_fields = ("sender", "sender_user", "body", "created_at")


@admin.register(SupportThread)
class SupportThreadAdmin(admin.ModelAdmin):
    list_display = ("public_id", "source", "atelier", "guest_name", "guest_phone", "status", "is_read_by_admin", "last_message_at")
    list_filter = ("source", "status", "is_read_by_admin")
    search_fields = ("public_id", "subject", "atelier__name", "atelier__public_id", "guest_name", "guest_phone")
    inlines = [SupportMessageInline]


@admin.register(MarketingBanner)
class MarketingBannerAdmin(admin.ModelAdmin):
    list_display = ("title", "target_audience", "is_active", "created_at")
    list_filter = ("is_active", "target_audience")
    search_fields = ("title", "message")

