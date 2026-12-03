from django.contrib import admin
from django.conf import settings
from django.utils import timezone

from providers import billing
from trips.models import SearchCounter

from .models import ProviderState


@admin.register(ProviderState)
class ProviderStateAdmin(admin.ModelAdmin):
    list_display = ("name", "configured", "enabled", "checked_at", "outcome", "requests", "errors",
                    "local_balance", "provider_balance", "cooldown")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(boolean=True, description="Ключ задан")
    def configured(self, obj):
        return billing.enabled(obj.name)

    @admin.display(boolean=True, description="Доступен приложению")
    def enabled(self, obj):
        return self.configured(obj) and (
            obj.name != "firecrawl" or bool(settings.TRIPFORGE_FIRECRAWL_DOMAINS)
        )

    @admin.display(description="Локальный остаток")
    def local_balance(self, obj):
        now = timezone.localtime()
        dates = {"day": now.strftime("%Y-%m-%d"), "month": now.strftime("%Y-%m"), "lifetime": "all"}
        keys = {period: f"provider:{obj.name}:{dates[period]}" for period in billing.LIMITS[obj.name]}
        spent = dict(SearchCounter.objects.filter(pk__in=keys.values()).values_list("pk", "used"))
        periods = {"day": "сутки", "month": "месяц", "lifetime": "всего"}
        return ", ".join(f"{periods[period]}: {max(0, limit - spent.get(keys[period], 0))}"
                         for period, limit in billing.LIMITS[obj.name].items())

    @admin.display(description="Остаток у провайдера")
    def provider_balance(self, obj):
        if obj.remaining is None or obj.balance_checked_at is None:
            return "Не сообщён"
        return f"{obj.remaining} на {timezone.localtime(obj.balance_checked_at):%d.%m %H:%M}"

    @admin.display(description="Пауза до")
    def cooldown(self, obj):
        if obj.disabled_until and obj.disabled_until > timezone.now():
            return f"{timezone.localtime(obj.disabled_until):%d.%m %H:%M} ({obj.disabled_reason})"
        return "—"
