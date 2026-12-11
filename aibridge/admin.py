from django.contrib import admin

from .models import AIRequest, ConsoleHeartbeat


@admin.register(AIRequest)
class AIRequestAdmin(admin.ModelAdmin):
    list_display = ("title", "kind", "status", "created_at", "deadline_at", "claimed_by", "rejected_answers")
    list_filter = ("kind", "status")
    search_fields = ("title",)
    readonly_fields = ("id", "created_at", "answered_at", "claimed_at")


@admin.register(ConsoleHeartbeat)
class ConsoleHeartbeatAdmin(admin.ModelAdmin):
    list_display = ("name", "seen_at", "autopilot", "version")
