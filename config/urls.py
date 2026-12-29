from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from atelier import views as atelier_views

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("media/<path:rel_path>", atelier_views.serve_protected_media, name="protected_media"),
    path("", include("atelier.urls")),
]

handler400 = "atelier.views.custom_400"
handler403 = "atelier.views.custom_403"
handler404 = "atelier.views.custom_404"
handler500 = "atelier.views.custom_500"
