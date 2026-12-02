from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from .demo import seed_demo


class HomeView(TemplateView):
    template_name = "core/home.html"


@login_required
@require_POST
def demo(request):
    trip, created = seed_demo(request.user)
    if created:
        messages.success(request, "Демопоездка создана в вашем аккаунте.")
    return redirect("trips:detail", pk=trip.pk)
