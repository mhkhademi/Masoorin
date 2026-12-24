from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("atelier.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

handler400 = "atelier.views.custom_400"
handler403 = "atelier.views.custom_403"
handler404 = "atelier.views.custom_404"
handler500 = "atelier.views.custom_500"
