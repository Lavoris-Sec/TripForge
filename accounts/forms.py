from django import forms
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm, UsernameField

from .models import User


class RegistrationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username",)


class TelegramResetRequestForm(forms.Form):
    username = UsernameField(
        label="Имя пользователя", max_length=User._meta.get_field("username").max_length,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )


class TelegramSetPasswordForm(SetPasswordForm):
    code = forms.CharField(
        label="Код из Telegram", max_length=16, help_text="Шесть цифр из сообщения бота. Пробелы можно не убирать.",
        widget=forms.TextInput(attrs={
            "autocomplete": "one-time-code", "inputmode": "numeric", "spellcheck": "false",
            "autocapitalize": "none", "autofocus": True, "class": "code-input",
        }),
    )
    field_order = ("code", "new_password1", "new_password2")
