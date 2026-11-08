from django.urls import path

from .reports import export_subscribers, export_transactions, reports_index
from .views import (
    complaint_create,
    complaint_detail,
    complaint_list,
    complaint_status,
    support_portal,
    support_record,
    support_record_payment,
    support_record_update,
)

urlpatterns = [
    path("", support_portal, name="support_portal"),
    path("search/", support_portal, name="support_search"),
    path("record/<int:pk>/", support_record, name="support_record"),
    path("record/<int:pk>/update/", support_record_update, name="support_record_update"),
    path("record/<int:pk>/payment/", support_record_payment, name="support_record_payment"),
    # Complaint desk: readers raise and reply, staff work the queue.
    path("complaints/", complaint_list, name="complaint_list"),
    path("complaints/new/", complaint_create, name="complaint_create"),
    path("complaints/<int:pk>/", complaint_detail, name="complaint_detail"),
    path("complaints/<int:pk>/status/", complaint_status, name="complaint_status"),
    # Management reports and CSV exports.
    path("reports/", reports_index, name="reports_index"),
    path("reports/transactions.csv", export_transactions, name="export_transactions"),
    path("reports/subscribers.csv", export_subscribers, name="export_subscribers"),
]
