from __future__ import annotations

from django.contrib import admin

from .models import Device, FeaturedNotification


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("user", "environment", "updated_at")
    list_filter = ("environment",)
    raw_id_fields = ("user",)


@admin.register(FeaturedNotification)
class FeaturedNotificationAdmin(admin.ModelAdmin):
    list_display = ("user", "week_start", "sent_at")
    raw_id_fields = ("user",)
