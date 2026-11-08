from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from accounts.views import home, role_login

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", home, name="home"),
    path("accounts/login/", role_login, name="login"),
    path("accounts/", include("accounts.urls")),
    path("subscribers/", include("subscriptions.urls")),
    path("support/", include("support.urls")),
    path("news/", include("news.urls")),
    path("", include("payments.urls")),
    path("audit/", include("audit.urls")),
]

# Uploaded article images. runserver serves these in development; the
# web server handles /media/ in production.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
