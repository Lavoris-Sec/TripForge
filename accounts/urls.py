from django.contrib.auth import views as auth_views
from django.urls import path

from .views import ProfileView, RegisterView, TelegramResetConfirmView, TelegramResetRequestView, resend_reset_code

app_name = "accounts"
urlpatterns = [
    path("register/", RegisterView.as_view(), name="register"),
    path("login/", auth_views.LoginView.as_view(template_name="accounts/login.html"), name="login"),
    path("password-reset/", TelegramResetRequestView.as_view(), name="password_reset"),
    path("password-reset/confirm/", TelegramResetConfirmView.as_view(), name="password_reset_confirm"),
    path("password-reset/resend/", resend_reset_code, name="password_reset_resend"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("profile/", ProfileView.as_view(), name="profile"),
]
