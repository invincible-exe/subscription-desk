from django.contrib import admin

from .models import Plan, Subscriber, Subscription


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ["name", "price", "duration_days", "is_active"]
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "full_name",
        "email",
        "phone",
        "status",
        "created_at",
    ]
    list_filter = ["status"]
    search_fields = ["first_name", "last_name", "email", "phone"]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ["subscriber", "plan", "start_date", "end_date", "status", "source"]
    list_filter = ["status", "plan"]
    search_fields = ["subscriber__first_name", "subscriber__last_name", "subscriber__email"]
