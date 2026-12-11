from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django.views.generic import FormView, TemplateView

from telegram_bot import codes, sender
from telegram_bot.models import TelegramCode
from telegram_bot.password_reset import link_for, request_reset
from telegram_bot.views import bot_url

from .forms import RegistrationForm, TelegramResetRequestForm, TelegramSetPasswordForm
from .models import User

RESET_USERNAME = "telegram_reset_username"


class RegisterView(FormView):
    template_name = "accounts/register.html"
    form_class = RegistrationForm
    success_url = reverse_lazy("accounts:login")

    def form_valid(self, form):
        form.save()
        return super().form_valid(form)


class ProfileView(LoginRequiredMixin, TemplateView):
    template_name = "accounts/profile.html"


@method_decorator(never_cache, name="dispatch")
class TelegramResetRequestView(FormView):
    template_name = "accounts/password_reset_request.html"
    form_class = TelegramResetRequestForm
    success_url = reverse_lazy("accounts:password_reset_confirm")

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "enabled": bool(settings.TELEGRAM_BOT_TOKEN)}

    def form_valid(self, form):
        username = form.cleaned_data["username"]
        if settings.TELEGRAM_BOT_TOKEN:
            request_reset(username)
        self.request.session[RESET_USERNAME] = username
        return super().form_valid(form)


@never_cache
@require_POST
def resend_reset_code(request):
    username = request.session.get(RESET_USERNAME)
    if not username:
        return redirect("accounts:password_reset")
    if settings.TELEGRAM_BOT_TOKEN:
        request_reset(username)
    # The same words whatever happened, so the page does not reveal which accounts have Telegram.
    messages.info(request, "Если к аккаунту привязан Telegram, бот прислал новый код. "
                           "Новый код можно запрашивать не чаще раза в минуту, прежний после этого не действует.")
    return redirect("accounts:password_reset_confirm")


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_post_parameters(), name="dispatch")
class TelegramResetConfirmView(FormView):
    template_name = "accounts/password_reset_confirm.html"
    form_class = TelegramSetPasswordForm
    success_url = reverse_lazy("accounts:login")

    def dispatch(self, request, *args, **kwargs):
        self.username = request.session.get(RESET_USERNAME)
        if not self.username:
            return redirect("accounts:password_reset")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": None}

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "bot_url": bot_url(), "username": self.username}

    def form_valid(self, form):
        with transaction.atomic():
            # Binding changes take the same user lock, as do concurrent resets.
            user = User.objects.select_for_update().filter(username=self.username, is_active=True).first()
            link = link_for(self.username) if user else None
            if link is None:
                form.add_error("code", codes.EXPIRED)
                return self.form_invalid(form)
            form.user = user
            # Apply account-aware validators before spending an attempt on the code.
            form.validate_password_for_user(user, "new_password2")
            if form.errors:
                return self.form_invalid(form)
            try:
                codes.verify(link, TelegramCode.Purpose.RESET, form.cleaned_data["code"])
            except ValueError as error:
                failure = str(error)
            else:
                failure = None
                form.save()
                sender.notify_soon(link.telegram_id, "Пароль TripForge изменён. Если это были не вы, сразу "
                                                     "сбросьте пароль на сайте через «Забыли пароль?».")
        if failure:
            # Outside the atomic block, so the spent attempt is kept.
            form.add_error("code", failure)
            return self.form_invalid(form)
        self.request.session.pop(RESET_USERNAME, None)
        messages.success(self.request, "Пароль изменён. Войдите с новым паролем.")
        return super().form_valid(form)
