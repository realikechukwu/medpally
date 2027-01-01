from __future__ import annotations

from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("devices/", views.register_device, name="register_device"),
    path("featured/", views.set_featured, name="set_featured"),
]
