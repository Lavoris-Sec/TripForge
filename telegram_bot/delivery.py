from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from collaboration.models import Notification
from trips.models import MemberStatus

from .models import TelegramLink


def _pending():
    return Notification.objects.filter(
        member__status=MemberStatus.ACTIVE, member__user__is_active=True,
        member__user__telegram_link__isnull=False, telegram_sent_at__isnull=True,
    ).filter(
        Q(telegram_attempted_at__isnull=True)
        | Q(telegram_attempted_at__lte=timezone.now() - timedelta(minutes=10)),
    )


def pending_ids():
    return list(_pending().order_by("pk").values_list("pk", flat=True)[:20])


def prepare(notice_id):
    notice = _pending().filter(pk=notice_id).select_related("member").first()
    if notice is None:
        return None
    if not _pending().filter(pk=notice_id).update(telegram_attempted_at=timezone.now()):
        return None
    link = TelegramLink.objects.filter(user_id=notice.member.user_id).first()
    return (link.telegram_id, notice.text) if link else None


def mark_sent(notice_id):
    Notification.objects.filter(pk=notice_id).update(telegram_sent_at=timezone.now())
