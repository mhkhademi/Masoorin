from django.conf import settings
from django.db import models


class Atelier(models.Model):
    """Represents a tailoring atelier or fashion maison."""

    name = models.CharField(max_length=120, verbose_name="نام مزون")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ateliers",
        verbose_name="مالک",
    )
    phone = models.CharField(max_length=15, verbose_name="شماره تماس")
    address = models.TextField(blank=True, verbose_name="آدرس")
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "مزون"
        verbose_name_plural = "مزون‌ها"

    def __str__(self) -> str:
        return self.name


class Customer(models.Model):
    """A client belonging to a specific atelier."""

    atelier = models.ForeignKey(
        Atelier,
        on_delete=models.CASCADE,
        related_name="customers",
        verbose_name="مزون",
    )
    full_name = models.CharField(max_length=120, verbose_name="نام و نام خانوادگی")
    phone = models.CharField(max_length=15, verbose_name="شماره موبایل")
    notes = models.TextField(blank=True, verbose_name="یادداشت")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "مشتری"
        verbose_name_plural = "مشتری‌ها"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.phone})"


class Measurement(models.Model):
    """Body measurements recorded for a customer."""

    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="measurements",
        verbose_name="مشتری",
    )
    bust = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="دور سینه (cm)"
    )
    waist = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="دور کمر (cm)"
    )
    hip = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="دور باسن (cm)"
    )
    shoulder = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="سرشانه (cm)"
    )
    sleeve_length = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="قد آستین (cm)"
    )
    garment_length = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="قد لباس (cm)"
    )
    notes = models.TextField(blank=True, verbose_name="توضیحات الگو و فرم بدن")
    recorded_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ اندازه‌گیری")

    class Meta:
        verbose_name = "اندازه"
        verbose_name_plural = "اندازه‌ها"
        ordering = ["-recorded_at"]

    def __str__(self) -> str:
        return f"اندازه‌های {self.customer.full_name}"


class Order(models.Model):
    """A tailoring order with fitting and delivery dates."""

    class Status(models.TextChoices):
        REGISTERED = "registered", "ثبت شده"
        CUTTING = "cutting", "برش و دوخت"
        READY_FOR_FITTING = "fitting", "آماده پرو"
        DELIVERED = "delivered", "تحویل شده"

    atelier = models.ForeignKey(
        Atelier,
        on_delete=models.CASCADE,
        related_name="orders",
        verbose_name="مزون",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="orders",
        verbose_name="مشتری",
    )
    garment_type = models.CharField(max_length=100, verbose_name="نوع لباس")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.REGISTERED,
        verbose_name="وضعیت",
    )
    fitting_date = models.DateField(null=True, blank=True, verbose_name="تاریخ پرو")
    delivery_date = models.DateField(null=True, blank=True, verbose_name="تاریخ تحویل")
    total_price = models.PositiveIntegerField(default=0, verbose_name="مبلغ کل (تومان)")
    deposit = models.PositiveIntegerField(default=0, verbose_name="بیعانه (تومان)")
    notes = models.TextField(blank=True, verbose_name="توضیحات سفارش")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها"
        ordering = ["fitting_date", "-created_at"]

    def __str__(self) -> str:
        return f"{self.garment_type} - {self.customer.full_name}"


class ConsultationRequest(models.Model):
    """Stores phone numbers submitted for free consultation callbacks."""

    phone = models.CharField(max_length=15, verbose_name="شماره موبایل")
    is_contacted = models.BooleanField(default=False, verbose_name="تماس گرفته شد")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "درخواست مشاوره"
        verbose_name_plural = "درخواست‌های مشاوره"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.phone} ({'تماس گرفته شد' if self.is_contacted else 'در انتظار تماس'})"

