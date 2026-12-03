from django.contrib import admin

from .models import Column, Project


class ColumnInline(admin.TabularInline):
    model = Column
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "team", "status", "organization", "created_at")
    list_filter = ("organization", "status")
    search_fields = ("name", "team__name")
    inlines = [ColumnInline]


@admin.register(Column)
class ColumnAdmin(admin.ModelAdmin):
    list_display = ("name", "project", "position", "is_done")
    list_filter = ("organization", "is_done")
    search_fields = ("name", "project__name")
