from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.generic import FormView, TemplateView
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from telegram_bot.models import TelegramLink
from telegram_bot.password_reset import request_reset, reset_token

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

    def form_valid(self, form):
        username = form.cleaned_data["username"]
        if settings.TELEGRAM_BOT_TOKEN:
            request_reset(username)
        self.request.session[RESET_USERNAME] = username
        return super().form_valid(form)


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

    @transaction.atomic
    def form_valid(self, form):
        # Binding changes take the same user lock, as do concurrent resets.
        user = User.objects.select_for_update().filter(username=self.username, is_active=True).first()
        link = TelegramLink.objects.filter(user=user).first() if user else None
        if link is None or not user.has_usable_password() or not reset_token.check_token(link, form.cleaned_data["code"]):
            form.add_error("code", "Код недействителен, уже использован или истёк.")
            return self.form_invalid(form)
        form.user = user
        # Apply account-aware validators once the recovery code is verified.
        form.validate_password_for_user(user, "new_password2")
        if form.errors:
            return self.form_invalid(form)
        form.save()
        TelegramLink.objects.filter(pk=link.pk, password_reset_pending=True).update(password_reset_pending=False)
        self.request.session.pop(RESET_USERNAME, None)
        messages.success(self.request, "Пароль изменён. Войдите с новым паролем.")
        return super().form_valid(form)
