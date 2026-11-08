from django.contrib import admin

from .models import Complaint, ComplaintMessage


class ComplaintMessageInline(admin.TabularInline):
    model = ComplaintMessage
    extra = 0
    readonly_fields = ("author_label", "created_at")


@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):
    list_display = ("reference", "subject", "status", "reporter", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("reference", "subject", "body", "reporter__username")
    readonly_fields = ("reference", "created_at", "updated_at")
    inlines = [ComplaintMessageInline]
