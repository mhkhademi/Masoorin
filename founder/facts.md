# Founder Facts

## 2026-11-23 (validate-idea)
- Idea: Two-sided marketplace connecting customers and tailors in Iran.
- Verdict: PIVOT (marketplace discarded due to sizing errors, leakage, and heavy operations).

## 2026-11-23 (product-brief / mvp-scope)
- New Pivot Direction: B2B SaaS / Dedicated web app for tailoring ateliers and maisons (ابزار مدیریت مزون و کارگاه خیاطی).
- Target Customer: Owners of independent tailoring maisons, boutique dressmakers, and custom tailors in Iran (مدیران مزون‌های مانتو و لباس مجلسی، خیاطان شخصی‌دوز).
- Geographic Focus (Initial Market): Hamedan (همدان) as the hyper-local testbed and launchpad, expanding to western provinces and Tehran later.
- Core Pain: Scattered measurements in paper notebooks, missed deadlines before events, constant client calls asking "is my dress ready?", and messy deposit tracking across messaging apps.
- Revenue Model: B2B Subscription (monthly / annual plans) + SMS pack add-ons.
- MVP Scope: 6 core features (Digital measurements, photo order attachments, calendar/fitting alerts, simple deposit invoice, client SMS tracking portal, automated SMS). Delivery time: 15 working days.

## 2026-11-23 (pricing-strategy - Revised Profitable Edition)
- Realistic Cost Structure in Iran:
  - Liara Server + Postgres DB + S3: ~2,200,000 to 2,500,000 Tomans/mo (or 600K on private VPS).
  - SMS Cost: Persian messages with link are 2-part messages costing ~280 to 320 Tomans per notification.
  - Critical Rule: Base SMS included is capped; excess SMS is purchased by tailors via add-on packs (no unlimited SMS leak).
- Revised Profitable Pricing Tiers:
  - Starter: 490,000 Tomans/mo (annual 4,700,000) - up to 30 orders/mo, 50 SMS.
  - Pro (Target Tier): 790,000 Tomans/mo (annual 7,500,000) - up to 100 orders/mo, 150 SMS, custom branding.
  - Business: 1,490,000 Tomans/mo (annual 14,200,000) - unlimited orders, 350 SMS, 5 users, Excel export.

## 2026-11-23 (go-to-market - Realistic Staged Funnel)
- Real Step 1: 3 to 5 pilot ateliers in Hamedan (Design partners for product refinement).
- Real Step 2: First 10 paying customers (Month 1-2).
- Real Step 3: 25 customers via Bouali and Mehdiyeh word-of-mouth (Month 3-4).
- Real Step 4: 50 customers as the 6-month local dominance cap.

## 2026-11-24 (brand-identity & design-system)
- Brand Name (Locked): **ماسورین (Masoorin | masoorin.ir)** — Derived from "Masooreh" (sewing bobbin), original, unregistered, luxury couture vibe.
- Brand Vibe: Haute Couture / Luxury Atelier (حس مزونی، لباس شب، اصیل و اشرافی).
- Primary Color: Couture Wine Red (`#8B263E`) - 30% brand presence.
- Accent Color: Muted Champagne Gold (`#D4AF37`) - 10% focal points & progress indicators.
- Base Neutrals: Charcoal Velvet (`#141418`) in dark mode / Soft Ivory (`#FAF8F5`) in light mode - 60% eye comfort.
- Typography: IRANSansX (ایران‌سانس‌اکس یکدست، از وزن Light تا Black با اعداد فارسی).

## 2026-11-25 (tech-stack & integrations)
- Core Backend: Python (Django 5) + PostgreSQL.
- Frontend Architecture: Pure Django Templates + HTMX + Alpine.js + Custom Vanilla CSS3 (`masoorin.css` with CSS Variables, Flexbox/Grid, RTL). Zero Node.js, zero npm, zero Tailwind build dependencies.
- SMS Gateway: Kavenegar (کاوه‌نگار) via official Python SDK and VerifyLookup pattern API.
