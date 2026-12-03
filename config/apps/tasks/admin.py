from django.contrib import admin

from .models import Attachment, Label, Task


@admin.register(Label)
class LabelAdmin(admin.ModelAdmin):
    list_display = ("name", "color", "project", "organization")
    list_filter = ("organization",)
    search_fields = ("name", "project__name")


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "column", "priority", "assignee", "end_date", "organization")
    list_filter = ("organization", "priority")
    search_fields = ("title", "project__name")
    autocomplete_fields = ("assignee",)
    raw_id_fields = ("project", "column", "parent", "created_by")


@admin.register(Attachment)
class AttachmentAdmin(admin.ModelAdmin):
    list_display = ("original_name", "task", "kind", "status", "size", "uploaded_by", "created_at")
    list_filter = ("organization", "kind", "status")
    search_fields = ("original_name", "task__title")
    raw_id_fields = ("task", "uploaded_by")
    readonly_fields = ("checksum", "content_type", "size", "width", "height")
