from django.urls import path

from audit.views import audit_log_list


urlpatterns = [
    path("", audit_log_list, name="audit-log"),
]
