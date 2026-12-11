import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_safe

from . import codes, linking, sender
from .models import TelegramCode, TelegramLink

BOT_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{4,31}")


def bot_url(payload=""):
    username = settings.TRIPFORGE_TELEGRAM_BOT_USERNAME
    if not settings.TELEGRAM_BOT_TOKEN or not BOT_NAME.fullmatch(username):
        return ""
    return f"https://t.me/{username}" + (f"?start={payload}" if payload else "")


@never_cache
@login_required
@require_safe
def profile(request):
    enabled = bool(settings.TELEGRAM_BOT_TOKEN)
    link = TelegramLink.objects.filter(user=request.user).first()
    code = linking.active_code(request.user) if enabled and link is None else None
    unlink_code_sent = False
    if link is not None:
        latest = link.codes.filter(purpose=TelegramCode.Purpose.UNLINK).order_by("-created_at").first()
        unlink_code_sent = bool(latest and latest.used_at is None and not codes.expired(latest))
    return render(request, "telegram_bot/profile.html", {
        "enabled": enabled, "link": link, "code": code, "start_url": bot_url(f"link_{code}" if code else "tripforge"),
        "bot_url": bot_url(), "unlink_code_sent": unlink_code_sent,
        "has_password": request.user.has_usable_password(),
    })


@login_required
@require_POST
def create_code(request):
    if settings.TELEGRAM_BOT_TOKEN:
        linking.issue_code(request.user)
    return redirect("telegram_bot:profile")


@login_required
@require_POST
def unlink_code(request):
    link = TelegramLink.objects.filter(user=request.user).first()
    if link is None:
        return redirect("telegram_bot:profile")
    record = codes.issue(link, TelegramCode.Purpose.UNLINK) if settings.TELEGRAM_BOT_TOKEN else None
    if record is not None:
        sender.deliver_code_soon(record)
        messages.info(request, "Бот прислал код. Введите его ниже.")
    elif settings.TELEGRAM_BOT_TOKEN:
        wait = codes.seconds_until_resend(link, TelegramCode.Purpose.UNLINK)
        messages.info(request, f"Код уже отправлен. Новый можно запросить через {wait} с." if wait
                      else "Лимит кодов на этот час исчерпан. Подтвердите отвязку паролем.")
    return redirect("telegram_bot:profile")


@sensitive_post_parameters("password")
@login_required
@require_POST
def unlink(request):
    link = TelegramLink.objects.filter(user=request.user).first()
    if link is None:
        return redirect("telegram_bot:profile")
    code, password = request.POST.get("code", ""), request.POST.get("password", "")
    if code:
        try:
            codes.verify(link, TelegramCode.Purpose.UNLINK, code)
        except ValueError as error:
            messages.error(request, str(error))
            return redirect("telegram_bot:profile")
    elif not (password and request.user.check_password(password)):
        messages.error(request, "Пароль не подошёл. Отвязку можно подтвердить кодом из Telegram или паролем.")
        return redirect("telegram_bot:profile")
    telegram_id = link.telegram_id
    linking.unlink(request.user)
    sender.notify_soon(telegram_id, "Telegram отвязан от аккаунта TripForge. Если это были не вы, "
                                    "смените пароль на сайте.")
    messages.success(request, "Telegram отвязан. Коды и уведомления больше не будут приходить в этот чат.")
    return redirect("telegram_bot:profile")
