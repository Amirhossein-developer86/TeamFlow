from django.contrib import admin

from .models import Notification



# Register your models here.


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("id", "recipient", "type", "message", "is_read", "created_at")
    list_filter = ("type", "is_read")
    search_fields = ("message", "recipient__email")
    raw_id_fields = ("recipient", "actor", "task", "comment")
