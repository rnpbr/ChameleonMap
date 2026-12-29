from django.urls import path

from .views import csv_upload, index, netbox, replace

urlpatterns = [
    path("", index),
    path("netbox/", netbox),
    path("replace/", replace),
    path("csv/", csv_upload),
]
