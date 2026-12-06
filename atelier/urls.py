from django.urls import path
from . import views

app_name = "atelier"

urlpatterns = [
    path("", views.landing, name="landing"),
    path("consultation/", views.request_consultation, name="consultation"),
    path("auth/", views.auth_page, name="auth"),
    path("login/", views.auth_page, {"default_tab": "login"}, name="login"),
    path("register/", views.auth_page, {"default_tab": "register"}, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("auth/login/", views.login_submit, name="login_submit"),
    path("auth/register/send-otp/", views.register_send_otp, name="register_send_otp"),
    path("auth/register/verify-otp/", views.register_verify_otp, name="register_verify_otp"),
    path("auth/reset/send-otp/", views.reset_send_otp, name="reset_send_otp"),
    path("auth/reset/verify/", views.reset_verify_otp, name="reset_verify_otp"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("dashboard/orders/", views.orders_page, name="orders_page"),
    path("dashboard/customers/", views.customers_page, name="customers_page"),
    path("dashboard/settings/", views.atelier_settings, name="atelier_settings"),
    path("dashboard/subscription/", views.subscription_page, name="subscription_page"),
    path("dashboard/subscription/promo/", views.validate_promo_code, name="validate_promo_code"),
    path("dashboard/subscription/checkout/", views.subscription_checkout, name="subscription_checkout"),
    path("dashboard/subscription/callback/", views.subscription_callback, name="subscription_callback"),
    path("dashboard/customers/add/", views.create_customer, name="create_customer"),
    path("dashboard/customers/<str:public_id>/", views.customer_detail, name="customer_detail"),
    path("dashboard/orders/add/", views.create_order, name="create_order"),
    path("dashboard/orders/<str:tracking_code>/edit/", views.edit_order, name="edit_order"),
    path("dashboard/orders/<str:tracking_code>/delete/", views.delete_order, name="delete_order"),
    path("dashboard/orders/<str:tracking_code>/print/", views.order_print, name="order_print"),
    path("dashboard/orders/<str:tracking_code>/status/", views.update_order_status, name="update_order_status"),
    path("dashboard/orders/<str:tracking_code>/payment/", views.record_order_payment, name="record_order_payment"),
    path("dashboard/orders/<str:tracking_code>/fitting-sms/", views.send_fitting_sms_view, name="send_fitting_sms"),
    path("track/<str:tracking_code>/", views.track_order, name="track_order"),
]
