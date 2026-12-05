import secrets
from datetime import timedelta
from django.conf import settings
from django.db import models
from django.utils import timezone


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
    closed_weekdays = models.CharField(
        max_length=20,
        default="4",
        blank=True,
        verbose_name="روزهای تعطیل هفته",
    )
    active_fitting_slots = models.CharField(
        max_length=60,
        default="10-12,12-14,16-18,18-20",
        blank=True,
        verbose_name="بازه‌های ساعت کاری پرو",
    )
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "مزون"
        verbose_name_plural = "مزون‌ها"

    def get_closed_weekday_set(self) -> set[int]:
        """Return set of Python weekday ints (0=Mon..6=Sun) when the atelier is closed."""
        result = set()
        for part in (self.closed_weekdays or "").split(","):
            part = part.strip()
            if part.isdigit():
                val = int(part)
                if 0 <= val <= 6:
                    result.add(val)
        return result

    def get_active_slot_choices(self) -> list[tuple[str, str]]:
        """Return enabled (value, label) tuples from Order.FittingSlot.choices."""
        enabled = {s.strip() for s in (self.active_fitting_slots or "").split(",") if s.strip()}
        choices = [(val, label) for val, label in Order.FittingSlot.choices if val in enabled]
        return choices or list(Order.FittingSlot.choices)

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

    class FittingSlot(models.TextChoices):
        S10_12 = "10-12", "۱۰:۰۰ تا ۱۲:۰۰"
        S12_14 = "12-14", "۱۲:۰۰ تا ۱۴:۰۰"
        S16_18 = "16-18", "۱۶:۰۰ تا ۱۸:۰۰"
        S18_20 = "18-20", "۱۸:۰۰ تا ۲۰:۰۰"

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
    fitting_time_slot = models.CharField(
        max_length=12,
        choices=FittingSlot.choices,
        blank=True,
        default="",
        verbose_name="ساعت پرو",
    )
    delivery_date = models.DateField(null=True, blank=True, verbose_name="تاریخ تحویل")
    total_price = models.PositiveIntegerField(default=0, verbose_name="مبلغ کل (تومان)")
    deposit = models.PositiveIntegerField(default=0, verbose_name="بیعانه (تومان)")
    notes = models.TextField(blank=True, verbose_name="توضیحات سفارش")
    model_image = models.FileField(
        upload_to="orders/models/",
        null=True,
        blank=True,
        verbose_name="عکس مدل / پارچه",
    )
    tracking_code = models.CharField(
        max_length=12, unique=True, blank=True, editable=False, verbose_name="کد پیگیری"
    )
    last_fitting_sms_sent_at = models.DateTimeField(
        null=True, blank=True, verbose_name="آخرین پیامک پرو"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها"
        ordering = ["fitting_date", "-created_at"]

    def save(self, *args, **kwargs):
        if not self.tracking_code:
            while True:
                code = f"M-{secrets.token_hex(3).upper()}"
                if not Order.objects.filter(tracking_code=code).exists():
                    self.tracking_code = code
                    break
        super().save(*args, **kwargs)

    @property
    def remaining_balance(self) -> int:
        return max(self.total_price - self.deposit, 0)

    @property
    def progress_step(self) -> int:
        steps = {
            self.Status.REGISTERED: 1,
            self.Status.CUTTING: 2,
            self.Status.READY_FOR_FITTING: 3,
            self.Status.DELIVERED: 4,
        }
        return steps.get(self.status, 1)

    @property
    def progress_percent(self) -> int:
        return {1: 25, 2: 55, 3: 80, 4: 100}.get(self.progress_step, 25)

    @property
    def next_status(self) -> str | None:
        transitions = {
            self.Status.REGISTERED: self.Status.CUTTING,
            self.Status.CUTTING: self.Status.READY_FOR_FITTING,
            self.Status.READY_FOR_FITTING: self.Status.DELIVERED,
        }
        return transitions.get(self.status)

    @property
    def next_status_label(self) -> str | None:
        nxt = self.next_status
        return dict(self.Status.choices).get(nxt) if nxt else None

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


class OTPCode(models.Model):
    """Stores short-lived SMS verification codes for registration and password reset."""

    class Purpose(models.TextChoices):
        REGISTER = "register", "ثبت‌نام"
        RESET = "reset", "بازیابی رمز عبور"

    phone = models.CharField(max_length=15, db_index=True, verbose_name="شماره موبایل")
    code = models.CharField(max_length=6, verbose_name="کد تایید")
    purpose = models.CharField(
        max_length=12, choices=Purpose.choices, default=Purpose.REGISTER, verbose_name="نوع"
    )
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="تعداد تلاش")
    is_used = models.BooleanField(default=False, verbose_name="استفاده شده")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    expires_at = models.DateTimeField(verbose_name="انقضا")

    class Meta:
        verbose_name = "کد تایید پیامکی"
        verbose_name_plural = "کدهای تایید پیامکی"
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(minutes=2)
        super().save(*args, **kwargs)

    @property
    def is_valid(self) -> bool:
        return not self.is_used and self.attempts < 5 and timezone.now() <= self.expires_at

    def __str__(self) -> str:
        return f"{self.phone} - {self.purpose}"


