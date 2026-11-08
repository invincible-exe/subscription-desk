from django.urls import path

from .views import audit_trail

urlpatterns = [
    path("", audit_trail, name="audit_trail"),
]
