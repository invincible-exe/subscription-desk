from django.urls import path

from .views import (
    subscriber_add,
    subscriber_deactivate,
    subscriber_detail,
    subscriber_edit,
    subscriber_list,
)

urlpatterns = [
    path("", subscriber_list, name="subscriber_list"),
    path("add/", subscriber_add, name="subscriber_add"),
    path("<int:pk>/", subscriber_detail, name="subscriber_detail"),
    path("<int:pk>/edit/", subscriber_edit, name="subscriber_edit"),
    path("<int:pk>/toggle/", subscriber_deactivate, name="subscriber_toggle"),
]
