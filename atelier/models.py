import secrets
from datetime import timedelta
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from .sms import normalize_phone


class Atelier(models.Model):
    """Represents a tailoring atelier or fashion maison."""

    class Plan(models.TextChoices):
        TRIAL = "trial", "دوره آزمایشی ۱۴ روزه"
        STARTER = "starter", "پلن شروع"
        PRO = "pro", "پلن حرفه‌ای"
        BUSINESS = "business", "پلن ویژه"

    class Province(models.TextChoices):
        TEHRAN = "tehran", "تهران"
        HAMEDAN = "hamedan", "همدان"
        ISFAHAN = "isfahan", "اصفهان"
        FARS = "fars", "فارس"
        KHORASAN_RAZAVI = "khorasan_razavi", "خراسان رضوی"
        EAST_AZERBAIJAN = "east_azerbaijan", "آذربایجان شرقی"
        WEST_AZERBAIJAN = "west_azerbaijan", "آذربایجان غربی"
        ALBORZ = "alborz", "البرز"
        MAZANDARAN = "mazandaran", "مازندران"
        GILAN = "gilan", "گیلان"
        KHUZESTAN = "khuzestan", "خوزستان"
        KERMANSHAH = "kermanshah", "کرمانشاه"
        KURDISTAN = "kurdistan", "کردستان"
        LORESTAN = "lorestan", "لرستان"
        MARKAZI = "markazi", "مرکزی"
        QOM = "qom", "قم"
        QAZVIN = "qazvin", "قزوین"
        ZANJAN = "zanjan", "زنجان"
        ARDABIL = "ardabil", "اردبیل"
        GOLESTAN = "golestan", "گلستان"
        SEMNAN = "semnan", "سمنان"
        YAZD = "yazd", "یزد"
        KERMAN = "kerman", "کرمان"
        HORMOZGAN = "hormozgan", "هرمزگان"
        BUSHEHR = "bushehr", "بوشهر"
        SISTAN = "sistan_baluchestan", "سیستان و بلوچستان"
        ILAM = "ilam", "ایلام"
        CHAHARMAHAL = "chaharmahal", "چهارمحال و بختیاری"
        KOHGILUYEH = "kohgiluyeh", "کهگیلویه و بویراحمد"
        NORTH_KHORASAN = "north_khorasan", "خراسان شمالی"
        SOUTH_KHORASAN = "south_khorasan", "خراسان جنوبی"

    name = models.CharField(max_length=120, verbose_name="نام مزون")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ateliers",
        verbose_name="مالک",
    )
    phone = models.CharField(max_length=15, verbose_name="شماره تماس")
    public_id = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        verbose_name="شناسه عمومی مزون",
    )
    province = models.CharField(
        max_length=32,
        choices=Province.choices,
        blank=True,
        default="",
        db_index=True,
        verbose_name="استان",
    )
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
    auto_fitting_reminder = models.BooleanField(
        default=True,
        verbose_name="یادآوری خودکار ۲۴ ساعته پرو",
    )
    expiry_reminder_sent_for = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="آخرین یادآوری انقضای اشتراک",
    )
    plan = models.CharField(
        max_length=20,
        choices=Plan.choices,
        default=Plan.TRIAL,
        verbose_name="پلن اشتراک",
    )
    trial_ends_at = models.DateTimeField(
        null=True, blank=True, verbose_name="پایان دوره آزمایشی"
    )
    subscription_ends_at = models.DateTimeField(
        null=True, blank=True, verbose_name="پایان اشتراک"
    )
    sms_sent_count = models.PositiveIntegerField(
        default=0, verbose_name="پیامک‌های ارسالی این ماه"
    )
    sms_quota_month = models.CharField(
        max_length=7, blank=True, default="", verbose_name="ماه سهمیه پیامک"
    )
    extra_sms_balance = models.PositiveIntegerField(
        default=0, verbose_name="موجودی بسته پیامک دائمی"
    )
    acquisition_source = models.CharField(
        max_length=60, blank=True, default="", verbose_name="منبع جذب / کمپین"
    )
    utm_medium = models.CharField(
        max_length=60, blank=True, default="", verbose_name="رسانه (utm_medium)"
    )
    utm_campaign = models.CharField(
        max_length=80, blank=True, default="", verbose_name="کمپین (utm_campaign)"
    )
    landing_page = models.CharField(
        max_length=120, blank=True, default="", verbose_name="صفحه ورودی اول"
    )
    referred_by = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="referrals",
        verbose_name="معرف",
    )
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    admin_notes = models.TextField(
        blank=True, default="", verbose_name="یادداشت داخلی مدیریت"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    SMS_QUOTAS = {
        Plan.TRIAL: 30,
        Plan.STARTER: 50,
        Plan.PRO: 150,
        Plan.BUSINESS: 350,
    }

    class Meta:
        verbose_name = "مزون"
        verbose_name_plural = "مزون‌ها"

    def save(self, *args, **kwargs):
        if not self.public_id:
            while True:
                code = f"A-{secrets.token_hex(4).upper()}"
                if not Atelier.objects.filter(public_id=code).exists():
                    self.public_id = code
                    break
        if not self.pk and not self.trial_ends_at:
            self.trial_ends_at = timezone.now() + timedelta(days=14)
        super().save(*args, **kwargs)

    @property
    def active_until(self):
        """Return expiration datetime for the current paid plan or 14-day trial."""
        if self.plan != self.Plan.TRIAL and self.subscription_ends_at:
            return self.subscription_ends_at
        if self.trial_ends_at:
            return self.trial_ends_at
        if self.created_at:
            return self.created_at + timedelta(days=14)
        return timezone.now() + timedelta(days=14)

    @property
    def has_active_subscription(self) -> bool:
        return bool(self.is_active and self.active_until >= timezone.now())

    @property
    def days_remaining(self) -> int:
        delta = self.active_until - timezone.now()
        return max(delta.days + (1 if delta.seconds > 0 else 0), 0)

    @property
    def sms_quota(self) -> int:
        return self.SMS_QUOTAS.get(self.plan, 30)

    @property
    def current_sms_used(self) -> int:
        ym = timezone.localdate().strftime("%Y-%m")
        return self.sms_sent_count if self.sms_quota_month == ym else 0

    @property
    def sms_remaining(self) -> int:
        return max(self.sms_quota - self.current_sms_used, 0) + self.extra_sms_balance

    @property
    def can_use_payment_tracking(self) -> bool:
        return self.has_active_subscription and self.plan in {
            self.Plan.TRIAL,
            self.Plan.PRO,
            self.Plan.BUSINESS,
        }

    @property
    def can_use_custom_sms_name(self) -> bool:
        return self.has_active_subscription and self.plan in {
            self.Plan.TRIAL,
            self.Plan.PRO,
            self.Plan.BUSINESS,
        }

    @property
    def can_use_multi_user(self) -> bool:
        return self.has_active_subscription and self.plan == self.Plan.BUSINESS

    @property
    def can_export_excel(self) -> bool:
        return self.has_active_subscription and self.plan == self.Plan.BUSINESS

    @property
    def max_users_limit(self) -> int:
        return 5 if self.plan == self.Plan.BUSINESS else 1

    @property
    def total_users_count(self) -> int:
        return 1 + self.members.filter(is_active=True).count()

    def consume_sms_quota(self) -> bool:
        """Consume 1 SMS from monthly plan quota first, then permanent extra_sms_balance."""
        from django.db import transaction

        ym = timezone.localdate().strftime("%Y-%m")
        with transaction.atomic():
            locked = Atelier.objects.select_for_update().get(pk=self.pk)
            if locked.sms_quota_month != ym:
                locked.sms_quota_month = ym
                locked.sms_sent_count = 0
            if locked.sms_sent_count < locked.sms_quota:
                locked.sms_sent_count += 1
                locked.save(update_fields=["sms_quota_month", "sms_sent_count"])
                self.sms_quota_month = locked.sms_quota_month
                self.sms_sent_count = locked.sms_sent_count
                return True
            if locked.extra_sms_balance > 0:
                locked.extra_sms_balance -= 1
                locked.save(update_fields=["sms_quota_month", "sms_sent_count", "extra_sms_balance"])
                self.sms_quota_month = locked.sms_quota_month
                self.sms_sent_count = locked.sms_sent_count
                self.extra_sms_balance = locked.extra_sms_balance
                return True
            return False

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
    public_id = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        verbose_name="شناسه عمومی",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "مشتری"
        verbose_name_plural = "مشتری‌ها"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["atelier", "phone"],
                name="uniq_customer_phone_per_atelier",
            )
        ]

    def clean(self):
        super().clean()
        if self.phone:
            self.phone = normalize_phone(self.phone)
        if self.atelier_id and self.phone:
            owner_phones = {
                normalize_phone(p)
                for p in (
                    self.atelier.phone,
                    getattr(self.atelier.owner, "username", ""),
                )
                if p
            }
            if self.phone in owner_phones:
                raise ValidationError(
                    {"phone": "شماره موبایل مدیر یا خود مزون را نمی‌توانید به‌عنوان مشتری همین مزون ثبت کنید."}
                )

    def save(self, *args, **kwargs):
        if self.phone:
            self.phone = normalize_phone(self.phone)
        if not self.public_id:
            while True:
                code = f"C-{secrets.token_hex(4).upper()}"
                if not Customer.objects.filter(public_id=code).exists():
                    self.public_id = code
                    break
        super().save(*args, **kwargs)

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
        CUTTING = "cutting", "در حال برش"
        SEWING = "sewing", "در حال دوخت"
        READY_FOR_FITTING = "fitting", "آماده پرو"
        ALTERATION = "alteration", "اصلاح پس از پرو"
        READY_FOR_DELIVERY = "ready_delivery", "آماده تحویل"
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
    fitting_booked_at = models.DateTimeField(
        null=True, blank=True, verbose_name="زمان رزرو پرو توسط مشتری"
    )
    fitting_reminder_sent_at = models.DateTimeField(
        null=True, blank=True, verbose_name="زمان ارسال یادآوری ۲۴ ساعته پرو"
    )
    last_delivery_sms_sent_at = models.DateTimeField(
        null=True, blank=True, verbose_name="آخرین پیامک آماده تحویل"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها"
        ordering = ["fitting_date", "-created_at"]
        indexes = [
            models.Index(fields=["atelier", "status"], name="order_at_status_idx"),
            models.Index(fields=["atelier", "fitting_date"], name="order_at_fit_idx"),
            models.Index(fields=["atelier", "delivery_date"], name="order_at_del_idx"),
            models.Index(fields=["atelier", "-created_at"], name="order_at_created_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.tracking_code:
            while True:
                code = f"M-{secrets.token_hex(5).upper()}"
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
            self.Status.SEWING: 3,
            self.Status.READY_FOR_FITTING: 4,
            self.Status.ALTERATION: 4,
            self.Status.READY_FOR_DELIVERY: 5,
            self.Status.DELIVERED: 6,
        }
        return steps.get(self.status, 1)

    @property
    def progress_percent(self) -> int:
        return {1: 15, 2: 35, 3: 55, 4: 75, 5: 90, 6: 100}.get(self.progress_step, 15)

    @property
    def next_status(self) -> str | None:
        transitions = {
            self.Status.REGISTERED: self.Status.CUTTING,
            self.Status.CUTTING: self.Status.SEWING,
            self.Status.SEWING: self.Status.READY_FOR_FITTING,
            self.Status.READY_FOR_FITTING: self.Status.READY_FOR_DELIVERY,
            self.Status.ALTERATION: self.Status.READY_FOR_DELIVERY,
            self.Status.READY_FOR_DELIVERY: self.Status.DELIVERED,
        }
        return transitions.get(self.status)

    @property
    def next_status_label(self) -> str | None:
        nxt = self.next_status
        return dict(self.Status.choices).get(nxt) if nxt else None

    @property
    def prev_status(self) -> str | None:
        transitions = {
            self.Status.CUTTING: self.Status.REGISTERED,
            self.Status.SEWING: self.Status.CUTTING,
            self.Status.READY_FOR_FITTING: self.Status.SEWING,
            self.Status.ALTERATION: self.Status.READY_FOR_FITTING,
            self.Status.READY_FOR_DELIVERY: self.Status.READY_FOR_FITTING,
            self.Status.DELIVERED: self.Status.READY_FOR_DELIVERY,
        }
        return transitions.get(self.status)

    @property
    def prev_status_label(self) -> str | None:
        prv = self.prev_status
        return dict(self.Status.choices).get(prv) if prv else None

    def __str__(self) -> str:
        return f"{self.garment_type} - {self.customer.full_name}"


class ConsultationRequest(models.Model):
    """Stores phone numbers submitted for free consultation callbacks."""

    phone = models.CharField(max_length=15, verbose_name="شماره موبایل")
    acquisition_source = models.CharField(
        max_length=60, blank=True, default="", verbose_name="منبع جذب / کمپین"
    )
    utm_medium = models.CharField(
        max_length=60, blank=True, default="", verbose_name="رسانه (utm_medium)"
    )
    utm_campaign = models.CharField(
        max_length=80, blank=True, default="", verbose_name="کمپین (utm_campaign)"
    )
    landing_page = models.CharField(
        max_length=120, blank=True, default="", verbose_name="صفحه ورودی اول"
    )
    is_contacted = models.BooleanField(default=False, verbose_name="تماس گرفته شد")
    admin_notes = models.CharField(
        max_length=250, blank=True, default="", verbose_name="یادداشت پیگیری"
    )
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
    code = models.CharField(max_length=64, verbose_name="هش کد تایید")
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
        indexes = [
            models.Index(fields=["phone", "purpose", "is_used"], name="otp_lookup_idx"),
            models.Index(fields=["created_at"], name="otp_created_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(minutes=2)
        super().save(*args, **kwargs)

    @staticmethod
    def hash_code(phone: str, purpose: str, raw_code: str) -> str:
        """Compute keyed HMAC-SHA256 digest so raw OTP codes are never stored in DB."""
        import hashlib
        import hmac

        msg = f"{purpose}:{phone}:{raw_code}".encode("utf-8")
        return hmac.new(settings.SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()

    def matches(self, raw_code: str) -> bool:
        """Constant-time verification against stored HMAC-SHA256 OTP digest."""
        return secrets.compare_digest(self.code, self.hash_code(self.phone, self.purpose, raw_code))

    @property
    def is_valid(self) -> bool:
        return not self.is_used and self.attempts < 5 and timezone.now() <= self.expires_at

    def __str__(self) -> str:
        return f"{self.phone} - {self.purpose}"


class PromoCode(models.Model):
    """Marketing discount codes applicable to subscription plans and/or SMS packs."""

    class AppliesTo(models.TextChoices):
        ALL = "all", "همه (اشتراک و بسته پیامک)"
        PLAN = "plan", "فقط اشتراک"
        SMS_PACK = "sms_pack", "فقط بسته پیامک"

    code = models.CharField(max_length=32, unique=True, db_index=True, verbose_name="کد تخفیف")
    discount_percent = models.PositiveSmallIntegerField(default=0, verbose_name="درصد تخفیف")
    discount_amount = models.PositiveIntegerField(default=0, verbose_name="مبلغ ثابت تخفیف (تومان)")
    max_discount_amount = models.PositiveIntegerField(default=0, verbose_name="سقف تخفیف درصدی (تومان)")
    applies_to = models.CharField(
        max_length=15, choices=AppliesTo.choices, default=AppliesTo.ALL, verbose_name="قابل استفاده برای"
    )
    max_uses = models.PositiveIntegerField(default=0, verbose_name="سقف کل استفاده (۰ = نامحدود)")
    used_count = models.PositiveIntegerField(default=0, verbose_name="تعداد استفاده‌شده")
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="تاریخ انقضا")
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")

    class Meta:
        verbose_name = "کد تخفیف"
        verbose_name_plural = "کدهای تخفیف"
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)

    def compute_discount(self, payable_amount: int, target_type: str, atelier=None) -> tuple[bool, int, str]:
        """Validate promo eligibility and return (ok, discount_toman, error_msg)."""
        if not self.is_active:
            return False, 0, "این کد تخفیف غیرفعال شده است."
        if self.expires_at and self.expires_at < timezone.now():
            return False, 0, "مهلت استفاده از این کد تخفیف به پایان رسیده است."
        if self.max_uses > 0:
            pending_cutoff = timezone.now() - timedelta(minutes=30)
            waiting_uses = SubscriptionPayment.objects.filter(
                promo_code=self, status=SubscriptionPayment.Status.WAITING_REVIEW
            ).count()
            pending_qs = SubscriptionPayment.objects.filter(
                promo_code=self,
                status=SubscriptionPayment.Status.PENDING,
                created_at__gte=pending_cutoff,
            )
            if atelier is not None:
                pending_qs = pending_qs.exclude(atelier=atelier)
            if self.used_count + waiting_uses + pending_qs.count() >= self.max_uses:
                return False, 0, "سقف مجاز استفاده از این کد تخفیف تکمیل یا در حال رزرو است."
        if self.applies_to != self.AppliesTo.ALL and self.applies_to != target_type:
            return False, 0, "این کد تخفیف برای این نوع خرید قابل استفاده نیست."
        if atelier and SubscriptionPayment.objects.filter(
            atelier=atelier,
            promo_code=self,
            status__in=[
                SubscriptionPayment.Status.PAID,
                SubscriptionPayment.Status.WAITING_REVIEW,
            ],
        ).exists():
            return False, 0, "شما قبلاً از این کد تخفیف استفاده کرده‌اید یا یک فیش با آن در انتظار بررسی دارید."

        if self.discount_percent > 0:
            disc = int(payable_amount * min(self.discount_percent, 100) / 100)
            if self.max_discount_amount > 0:
                disc = min(disc, self.max_discount_amount)
        else:
            disc = self.discount_amount

        disc = min(max(disc, 0), max(payable_amount - 1_000, 0))
        if disc <= 0:
            return False, 0, "مبلغ تخفیف برای این سفارش قابل اعمال نیست."
        return True, disc, ""

    def __str__(self) -> str:
        return self.code


class SubscriptionPayment(models.Model):
    """Tracks subscription plan checkout and gateway verification records."""

    class BillingCycle(models.TextChoices):
        MONTHLY = "monthly", "ماهانه"
        YEARLY = "yearly", "سالانه"

    class Status(models.TextChoices):
        PENDING = "pending", "در انتظار پرداخت"
        WAITING_REVIEW = "waiting_review", "در انتظار تایید فیش"
        PAID = "paid", "پرداخت شده"
        FAILED = "failed", "ناموفق"

    atelier = models.ForeignKey(
        Atelier,
        on_delete=models.CASCADE,
        related_name="subscription_payments",
        verbose_name="مزون",
    )
    plan = models.CharField(
        max_length=20, choices=Atelier.Plan.choices, verbose_name="پلن"
    )
    billing_cycle = models.CharField(
        max_length=12,
        choices=BillingCycle.choices,
        default=BillingCycle.MONTHLY,
        verbose_name="دوره",
    )
    sms_pack_key = models.CharField(
        max_length=20, blank=True, default="", verbose_name="کلید بسته پیامکی"
    )
    sms_pack_count = models.PositiveIntegerField(
        default=0, verbose_name="تعداد پیامک بسته"
    )
    is_upgrade = models.BooleanField(default=False, verbose_name="ارتقای پلن")
    promo_code = models.ForeignKey(
        PromoCode,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="payments",
        verbose_name="کد تخفیف",
    )
    discount_amount = models.PositiveIntegerField(default=0, verbose_name="مبلغ تخفیف (تومان)")
    amount = models.PositiveIntegerField(verbose_name="مبلغ (تومان)")
    gateway = models.CharField(max_length=30, default="sandbox", verbose_name="درگاه")
    authority = models.CharField(
        max_length=80, blank=True, db_index=True, verbose_name="شناسه تراکنش"
    )
    ref_id = models.CharField(max_length=60, blank=True, verbose_name="کد پیگیری")
    receipt_note = models.CharField(
        max_length=120,
        blank=True,
        default="",
        verbose_name="کد پیگیری / ۴ رقم آخر کارت",
    )
    receipt_image = models.FileField(
        upload_to="receipts/",
        null=True,
        blank=True,
        verbose_name="تصویر فیش واریزی",
    )
    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.PENDING,
        verbose_name="وضعیت",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name="تاریخ پرداخت")

    class Meta:
        verbose_name = "پرداخت اشتراک"
        verbose_name_plural = "پرداخت‌های اشتراک"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["atelier", "status", "-paid_at"], name="subpay_at_st_paid_idx"),
            models.Index(fields=["status", "-created_at"], name="subpay_st_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.atelier.name} - {self.get_plan_display()} ({self.get_status_display()})"


class PlatformSettings(models.Model):
    """Singleton platform-level settings (card-to-card destination & admin SMS alert)."""

    card_number = models.CharField(
        max_length=24, blank=True, default="", verbose_name="شماره کارت مقصد"
    )
    card_holder_name = models.CharField(
        max_length=120, blank=True, default="", verbose_name="نام صاحب حساب"
    )
    bank_name = models.CharField(
        max_length=60, blank=True, default="", verbose_name="نام بانک"
    )
    admin_notify_phone = models.CharField(
        max_length=15,
        blank=True,
        default="",
        verbose_name="شماره موبایل مدیر برای پیامک واریزی",
    )
    starter_monthly_price = models.PositiveIntegerField(
        default=490_000, verbose_name="قیمت ماهانه پلن شروع (تومان)"
    )
    starter_yearly_price = models.PositiveIntegerField(
        default=4_700_000, verbose_name="قیمت سالانه پلن شروع (تومان)"
    )
    pro_monthly_price = models.PositiveIntegerField(
        default=790_000, verbose_name="قیمت ماهانه پلن حرفه‌ای (تومان)"
    )
    pro_yearly_price = models.PositiveIntegerField(
        default=7_500_000, verbose_name="قیمت سالانه پلن حرفه‌ای (تومان)"
    )
    business_monthly_price = models.PositiveIntegerField(
        default=1_490_000, verbose_name="قیمت ماهانه پلن ویژه (تومان)"
    )
    business_yearly_price = models.PositiveIntegerField(
        default=14_200_000, verbose_name="قیمت سالانه پلن ویژه (تومان)"
    )
    sms_pack_50_price = models.PositiveIntegerField(
        default=69_000, verbose_name="قیمت بسته ۵۰ پیامک (تومان)"
    )
    sms_pack_100_price = models.PositiveIntegerField(
        default=119_000, verbose_name="قیمت بسته ۱۰۰ پیامک (تومان)"
    )
    sms_pack_250_price = models.PositiveIntegerField(
        default=299_000, verbose_name="قیمت بسته ۲۵۰ پیامک (تومان)"
    )
    support_telegram_url = models.CharField(
        max_length=200,
        blank=True,
        default="",
        verbose_name="آیدی یا لینک تلگرام پشتیبانی",
    )
    support_phone = models.CharField(
        max_length=20,
        blank=True,
        default="",
        verbose_name="شماره تماس پشتیبانی ویژه",
    )
    support_hours = models.CharField(
        max_length=120,
        blank=True,
        default="",
        verbose_name="ساعت پاسخ‌گویی پشتیبانی",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "تنظیمات پلتفرم"
        verbose_name_plural = "تنظیمات پلتفرم"

    def get_safe_telegram_url(self) -> str:
        """Return a strictly validated https://t.me/... URL or empty string."""
        import re

        raw = (self.support_telegram_url or "").strip()
        if not raw:
            return ""
        if raw.startswith("@"):
            handle = raw[1:]
        else:
            match = re.fullmatch(
                r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,64})/?",
                raw,
                flags=re.IGNORECASE,
            )
            if match:
                handle = match.group(1)
            else:
                handle = raw
        if re.fullmatch(r"[A-Za-z0-9_]{4,64}", handle):
            return f"https://t.me/{handle}"
        return ""

    def get_safe_telegram_handle(self) -> str:
        url = self.get_safe_telegram_url()
        if not url:
            return ""
        return "@" + url.rsplit("/", 1)[-1]

    def get_safe_support_phone_href(self) -> str:
        """Return a sanitized phone string containing only digits and optional leading +."""
        raw = (self.support_phone or "").strip()
        if not raw:
            return ""
        # Normalize Persian/Arabic digits
        trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
        raw = raw.translate(trans)
        prefix = "+" if raw.startswith("+") else ""
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) < 6 or len(digits) > 15:
            return ""
        return f"{prefix}{digits}"

    @classmethod
    def get_solo(cls) -> "PlatformSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def formatted_card_number(self) -> str:
        digits = "".join(ch for ch in (self.card_number or "") if ch.isdigit())
        if len(digits) == 16:
            return f"{digits[:4]}-{digits[4:8]}-{digits[8:12]}-{digits[12:16]}"
        return self.card_number or ""


class AtelierMember(models.Model):
    """Staff member granted access to a Business-plan atelier."""

    class Role(models.TextChoices):
        TAILOR = "tailor", "خیاط"
        CUTTER = "cutter", "برش‌کار"
        SECRETARY = "secretary", "منشی"
        MANAGER = "manager", "مدیر داخلی"

    atelier = models.ForeignKey(
        Atelier,
        on_delete=models.CASCADE,
        related_name="members",
        verbose_name="مزون",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="atelier_memberships",
        verbose_name="کاربر",
    )
    full_name = models.CharField(max_length=120, verbose_name="نام و نام خانوادگی")
    phone = models.CharField(max_length=15, verbose_name="شماره موبایل")
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.TAILOR,
        verbose_name="نقش در کارگاه",
    )
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ افزودن")

    class Meta:
        verbose_name = "همکار مزون"
        verbose_name_plural = "همکاران مزون"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["atelier", "phone"],
                name="uniq_member_phone_per_atelier",
            )
        ]

    def save(self, *args, **kwargs):
        if self.phone:
            self.phone = normalize_phone(self.phone)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.full_name} ({self.get_role_display()} - {self.atelier.name})"


class MarketingContactList(models.Model):
    """Custom phone-number bank for HQ marketing SMS campaigns."""

    name = models.CharField(max_length=120, verbose_name="نام بانک شماره")
    description = models.CharField(max_length=255, blank=True, verbose_name="توضیحات")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")

    class Meta:
        verbose_name = "بانک شماره بازاریابی"
        verbose_name_plural = "بانک‌های شماره بازاریابی"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.name


class MarketingContact(models.Model):
    """Individual phone contact stored inside a MarketingContactList."""

    contact_list = models.ForeignKey(
        MarketingContactList,
        on_delete=models.CASCADE,
        related_name="contacts",
        verbose_name="بانک شماره",
    )
    phone = models.CharField(max_length=15, verbose_name="شماره موبایل")
    full_name = models.CharField(max_length=120, blank=True, verbose_name="نام")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ثبت")

    class Meta:
        verbose_name = "مخاطب بازاریابی"
        verbose_name_plural = "مخاطبین بازاریابی"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["contact_list", "phone"],
                name="uniq_marketing_phone_per_list",
            )
        ]

    def __str__(self) -> str:
        return f"{self.phone} ({self.contact_list.name})"


class MarketingCampaign(models.Model):
    """Log of an SMS marketing campaign sent from Founder HQ."""

    title = models.CharField(max_length=140, verbose_name="عنوان کمپین")
    target_key = models.CharField(max_length=40, verbose_name="مخاطبان هدف")
    target_label = models.CharField(max_length=140, verbose_name="نام گروه هدف")
    contact_list = models.ForeignKey(
        MarketingContactList,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="campaigns",
        verbose_name="بانک شماره",
    )
    message = models.TextField(verbose_name="متن پیامک")
    total_recipients = models.PositiveIntegerField(default=0, verbose_name="تعداد گیرندگان")
    sent_count = models.PositiveIntegerField(default=0, verbose_name="ارسال موفق")
    failed_count = models.PositiveIntegerField(default=0, verbose_name="ناموفق")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ارسال")

    class Meta:
        verbose_name = "کمپین پیامکی"
        verbose_name_plural = "کمپین‌های پیامکی"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.title} ({self.sent_count}/{self.total_recipients})"


class MarketingBanner(models.Model):
    """In-app promotional or announcement banner displayed on atelier dashboards."""

    class TargetAudience(models.TextChoices):
        ALL = "all", "همه مزون‌ها"
        TRIAL = "trial", "فقط دوره آزمایشی"
        PAID = "paid", "فقط اشتراک‌های پولی"
        EXPIRED = "expired", "فقط اشتراک‌های منقضی"

    title = models.CharField(max_length=120, verbose_name="عنوان بنر")
    message = models.CharField(max_length=280, verbose_name="متن پیام")
    target_audience = models.CharField(
        max_length=15,
        choices=TargetAudience.choices,
        default=TargetAudience.ALL,
        verbose_name="مخاطبان نمایش",
    )
    cta_label = models.CharField(max_length=50, blank=True, verbose_name="متن دکمه (اختیاری)")
    cta_url = models.CharField(max_length=200, blank=True, verbose_name="لینک دکمه (اختیاری)")
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")

    class Meta:
        verbose_name = "بنر داخل پنل"
        verbose_name_plural = "بنرهای داخل پنل"
        ordering = ["-created_at"]

    def matches_atelier(self, atelier: Atelier) -> bool:
        if not self.is_active or not atelier:
            return False
        if self.target_audience == self.TargetAudience.ALL:
            return True
        if self.target_audience == self.TargetAudience.TRIAL:
            return atelier.plan == Atelier.Plan.TRIAL and atelier.has_active_subscription
        if self.target_audience == self.TargetAudience.PAID:
            return atelier.plan != Atelier.Plan.TRIAL and atelier.has_active_subscription
        if self.target_audience == self.TargetAudience.EXPIRED:
            return not atelier.has_active_subscription
        return False

    def __str__(self) -> str:
        return self.title







class RoadmapItemStatus(models.Model):
    """Persistent completion state for founder HQ product roadmap checklist items."""

    item_key = models.CharField(max_length=80, unique=True, verbose_name="شناسه آیتم")
    is_done = models.BooleanField(default=False, verbose_name="انجام شده")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="به‌روزرسانی توسط",
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین تغییر")

    class Meta:
        verbose_name = "وضعیت آیتم نقشه راه"
        verbose_name_plural = "وضعیت آیتم‌های نقشه راه"
        ordering = ["item_key"]

    def __str__(self) -> str:
        return f"{self.item_key} ({'done' if self.is_done else 'pending'})"


def _generate_support_public_id() -> str:
    return f"S-{secrets.token_hex(4).upper()}"


class SupportThread(models.Model):
    """Unified support conversation model for both atelier panel and landing page."""

    class Source(models.TextChoices):
        PANEL = "panel", "پنل مزون"
        LANDING = "landing", "صفحه لندینگ"

    class Status(models.TextChoices):
        OPEN = "open", "در انتظار پاسخ"
        ANSWERED = "answered", "پاسخ داده شده"
        CLOSED = "closed", "بسته شده"

    public_id = models.CharField(
        max_length=16,
        unique=True,
        editable=False,
        default=_generate_support_public_id,
        verbose_name="کد گفتگو",
    )
    source = models.CharField(
        max_length=12,
        choices=Source.choices,
        default=Source.PANEL,
        verbose_name="مبدا پیام",
    )
    atelier = models.ForeignKey(
        Atelier,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_threads",
        verbose_name="مزون",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_threads",
        verbose_name="کاربر",
    )
    guest_name = models.CharField(
        max_length=120, blank=True, default="", verbose_name="نام مهمان"
    )
    guest_phone = models.CharField(
        max_length=20, blank=True, default="", verbose_name="شماره تماس مهمان"
    )
    subject = models.CharField(
        max_length=140, blank=True, default="", verbose_name="موضوع"
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.OPEN,
        verbose_name="وضعیت",
    )
    is_read_by_admin = models.BooleanField(default=False, verbose_name="خوانده‌شده توسط مدیر")
    is_read_by_user = models.BooleanField(default=True, verbose_name="خوانده‌شده توسط کاربر")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین تغییر")
    last_message_at = models.DateTimeField(auto_now_add=True, verbose_name="آخرین پیام")

    class Meta:
        verbose_name = "گفتگوی پشتیبانی"
        verbose_name_plural = "گفتگوهای پشتیبانی"
        ordering = ["-last_message_at"]

    def __str__(self) -> str:
        owner = self.atelier.name if self.atelier else (self.guest_name or self.guest_phone or "مهمان")
        return f"{self.public_id} - {owner}"


class SupportMessage(models.Model):
    """Plain-text message belonging to a unified SupportThread."""

    class Sender(models.TextChoices):
        CUSTOMER = "customer", "مشتری"
        ADMIN = "admin", "پشتیبانی ماسورین"

    thread = models.ForeignKey(
        SupportThread,
        on_delete=models.CASCADE,
        related_name="messages",
        verbose_name="گفتگو",
    )
    sender = models.CharField(
        max_length=12,
        choices=Sender.choices,
        default=Sender.CUSTOMER,
        verbose_name="فرستنده",
    )
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_messages",
        verbose_name="کاربر فرستنده",
    )
    reply_to = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="replies",
        verbose_name="در پاسخ به",
    )
    body = models.TextField(max_length=2000, verbose_name="متن پیام")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ارسال")

    class Meta:
        verbose_name = "پیام پشتیبانی"
        verbose_name_plural = "پیام‌های پشتیبانی"
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.thread.public_id} ({self.sender})"


class SeoAuditSnapshot(models.Model):
    """Persisted snapshot of an in-process SEO, GEO, and asset audit run from /hq/."""

    overall_score = models.PositiveSmallIntegerField(default=0, verbose_name="امتیاز کل")
    technical_score = models.PositiveSmallIntegerField(default=0, verbose_name="امتیاز تکنیکال")
    onpage_score = models.PositiveSmallIntegerField(default=0, verbose_name="امتیاز آن‌پیج")
    geo_score = models.PositiveSmallIntegerField(default=0, verbose_name="امتیاز GEO")
    perf_score = models.PositiveSmallIntegerField(default=0, verbose_name="امتیاز سرعت و دارایی")
    pages_checked = models.PositiveSmallIntegerField(default=0, verbose_name="تعداد صفحات بررسی‌شده")
    critical_count = models.PositiveSmallIntegerField(default=0, verbose_name="خطای بحرانی")
    high_count = models.PositiveSmallIntegerField(default=0, verbose_name="اولویت بالا")
    medium_count = models.PositiveSmallIntegerField(default=0, verbose_name="اولویت متوسط")
    pass_count = models.PositiveSmallIntegerField(default=0, verbose_name="موارد قبول‌شده")
    pages_json = models.JSONField(default=list, blank=True, verbose_name="جزئیات صفحات")
    findings_json = models.JSONField(default=list, blank=True, verbose_name="یافته‌ها")
    assets_json = models.JSONField(default=dict, blank=True, verbose_name="دارایی‌های استاتیک")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="seo_snapshots",
        verbose_name="اجرا شده توسط",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان اسکن")

    class Meta:
        verbose_name = "اسنپ‌شات آدیت سئو"
        verbose_name_plural = "اسنپ‌شات‌های آدیت سئو"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"SEO {self.overall_score}/100 ({self.created_at:%Y-%m-%d %H:%M})"


class SeoActionItem(models.Model):
    """Actionable SEO/GEO task synced from audit runs or added manually in /hq/."""

    class Category(models.TextChoices):
        TECHNICAL = "technical", "تکنیکال"
        ONPAGE = "onpage", "آن‌پیج"
        GEO = "geo", "GEO / هوش مصنوعی"
        PERF = "perf", "سرعت و دارایی‌ها"
        CONTENT = "content", "محتوا و کلمات کلیدی"
        OFFPAGE = "offpage", "آف‌پیج و اعتمادسازی"

    class Severity(models.TextChoices):
        CRITICAL = "critical", "بحرانی"
        HIGH = "high", "مهم"
        MEDIUM = "medium", "فرصت رشد"
        LOW = "low", "بهبود تکمیلی"

    item_key = models.CharField(max_length=100, unique=True, verbose_name="شناسه یکتا")
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.ONPAGE,
        verbose_name="دسته‌بندی",
    )
    severity = models.CharField(
        max_length=16,
        choices=Severity.choices,
        default=Severity.MEDIUM,
        verbose_name="اولویت",
    )
    title = models.CharField(max_length=220, verbose_name="عنوان اقدام")
    detail = models.TextField(blank=True, default="", verbose_name="شرح وضعیت")
    recommendation = models.TextField(blank=True, default="", verbose_name="پیشنهاد اجرایی")
    is_done = models.BooleanField(default=False, verbose_name="انجام‌شده")
    is_manual = models.BooleanField(default=False, verbose_name="ثبت دستی")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="seo_action_updates",
        verbose_name="آخرین ویرایش توسط",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین تغییر")

    class Meta:
        verbose_name = "اقدام سئو"
        verbose_name_plural = "اقدامات سئو"
        ordering = ["is_done", "severity", "-updated_at"]

    def __str__(self) -> str:
        return f"[{self.severity}] {self.title}"


class PageVisitStat(models.Model):
    """Privacy-friendly daily aggregated visit counter per public page and source."""

    day = models.DateField(db_index=True, verbose_name="تاریخ")
    path = models.CharField(max_length=120, db_index=True, verbose_name="مسیر صفحه")
    source = models.CharField(max_length=60, blank=True, default="direct", verbose_name="منبع")
    hits = models.PositiveIntegerField(default=0, verbose_name="تعداد بازدید")

    class Meta:
        verbose_name = "آمار بازدید صفحه"
        verbose_name_plural = "آمار بازدید صفحات"
        unique_together = (("day", "path", "source"),)
        ordering = ["-day", "-hits"]

    def __str__(self) -> str:
        return f"{self.day} {self.path} ({self.source}): {self.hits}"
