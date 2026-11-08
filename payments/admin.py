from django.contrib import admin

from .models import Payment


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = [
        "reference",
        "subscriber",
        "plan",
        "amount",
        "status",
        "channel",
        "paid_at",
    ]
    list_filter = ["status", "channel"]
    search_fields = ["reference", "subscriber__first_name", "subscriber__last_name"]
    readonly_fields = ["reference", "gateway_data", "created_at", "updated_at"]
