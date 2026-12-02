from django.urls import path
from . import views

app_name = "atelier"

urlpatterns = [
    path("", views.landing, name="landing"),
    path("consultation/", views.request_consultation, name="consultation"),
    path("dashboard/", views.dashboard, name="dashboard"),
]
