import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import linking
from .models import TelegramLink


@never_cache
@login_required
@require_safe
def profile(request):
    enabled = bool(settings.TELEGRAM_BOT_TOKEN)
    link = TelegramLink.objects.filter(user=request.user).first()
    code = linking.active_code(request.user) if enabled and link is None else None
    username = settings.TRIPFORGE_TELEGRAM_BOT_USERNAME
    start_url = ""
    if enabled and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{4,31}", username):
        payload = f"link_{code}" if code else "tripforge"
        start_url = f"https://t.me/{username}?start={payload}"
    return render(request, "telegram_bot/profile.html", {
        "enabled": enabled, "link": link, "code": code, "start_url": start_url,
    })


@login_required
@require_POST
def create_code(request):
    if settings.TELEGRAM_BOT_TOKEN:
        linking.issue_code(request.user)
    return redirect("telegram_bot:profile")


@login_required
@require_POST
def unlink(request):
    linking.unlink(request.user)
    return redirect("telegram_bot:profile")
