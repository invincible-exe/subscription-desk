from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Role, User


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    """Roles are data: this is where they are created, renamed and retired."""

    list_display = [
        "label",
        "name",
        "dashboard",
        "is_administrator",
        "is_support_staff",
        "is_reader",
        "is_default",
        "is_active",
    ]
    list_filter = ["is_active", "is_default", "is_administrator"]
    search_fields = ["name", "label"]
    # Role.clean() refuses a dashboard that does not reverse, and Django's
    # admin runs it, so a broken route cannot be saved from here.
    fields = [
        "name",
        "label",
        "dashboard",
        "is_administrator",
        "is_support_staff",
        "is_reader",
        "is_default",
        "is_active",
    ]


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = ["username", "email", "first_name", "last_name", "role", "is_active"]
    list_filter = ["role", "is_active", "is_staff"]
    fieldsets = UserAdmin.fieldsets + (("Role", {"fields": ("role", "phone")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Role", {"fields": ("role", "email", "phone")}),
    )
