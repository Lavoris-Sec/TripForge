from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase as UnitTest

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from trips.models import BudgetMode, Transport, Trip, TripMember, TripRole

from .calculations import equal_shares, net_balances, transfers
from .models import BudgetLine, Expense, Notification, Poll, Vote


class CalculationTests(UnitTest):
    def test_equal_split_preserves_every_cent(self):
        shares = equal_shares(Decimal("10.00"), [8, 2, 5])
        self.assertEqual(shares, {2: Decimal("3.34"), 5: Decimal("3.33"), 8: Decimal("3.33")})
        balances = net_balances([(2, Decimal("10.00"), shares.items())])
        self.assertEqual(balances[2], Decimal("6.66"))
        self.assertEqual(sum(balances.values()), Decimal(0))
        self.assertEqual(set(transfers(balances)), {(5, 2, Decimal("3.33")), (8, 2, Decimal("3.33"))})

    def test_rounding_when_participants_outnumber_cents(self):
        self.assertEqual(
            equal_shares(Decimal("0.01"), [8, 2, 5]),
            {2: Decimal("0.01"), 5: Decimal("0.00"), 8: Decimal("0.00")},
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class CollaborationFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user(username="owner")
        cls.friend = users.create_user(username="friend")
        cls.outside = users.create_user(username="outside")
        cls.trip = Trip.objects.create(
            title="Выходные", origin="Гродно", destination="Брест",
            start_date=date(2027, 1, 2), end_date=date(2027, 1, 4), planned_guests=3,
            budget_mode=BudgetMode.TOTAL, budget=Decimal("700"), housing_budget=Decimal("400"),
            transport=Transport.CAR,
        )
        cls.owner_member = TripMember.objects.create(trip=cls.trip, user=cls.owner, role=TripRole.ORGANIZER)
        cls.friend_member = TripMember.objects.create(trip=cls.trip, user=cls.friend)

    def url(self, action, *ids):
        return reverse(f"collaboration:{action}", args=[self.trip.pk, *ids])

    def expense_data(self, **overrides):
        return {
            "amount": "10.51", "category": "food", "occurred_on": "2027-01-03",
            "description": "Обед", "participants": [self.owner_member.pk, self.friend_member.pk],
            "split_mode": "equal", **overrides,
        }

    def test_budget_and_expense_roles(self):
        self.client.force_login(self.owner)
        invalid_budget = self.client.post(self.url("budget_edit"), {"food": "999"})
        self.assertContains(invalid_budget, "Сумма статей превышает")
        self.assertFalse(BudgetLine.objects.exists())
        self.assertRedirects(self.client.post(self.url("budget_edit"), {"food": "100"}), self.url("budget"))
        self.assertRedirects(
            self.client.post(self.url("expense_create"), self.expense_data()), self.url("expenses"),
        )
        expense = Expense.objects.get()
        self.assertEqual(dict(expense.shares.values_list("member_id", "amount")), {
            self.owner_member.pk: Decimal("5.26"), self.friend_member.pk: Decimal("5.25"),
        })
        self.assertContains(self.client.get(self.url("expense_edit", expense.pk)), "friend")
        self.assertContains(self.client.get(self.url("budget")), "100,00")
        self.assertContains(self.client.get(self.url("settlement")), "5,25")
        self.client.force_login(self.friend)
        self.assertEqual(self.client.post(self.url("expense_edit", expense.pk), self.expense_data()).status_code, 404)
        self.assertEqual(self.client.post(self.url("expense_remove", expense.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url("budget_edit"), {"food": "200"}).status_code, 404)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url("expenses")).status_code, 404)

    def test_custom_shares_must_add_to_expense(self):
        self.client.force_login(self.friend)
        manual = self.expense_data(split_mode="manual", manual="friend=6,01\nowner=4.49")
        page = self.client.post(self.url("expense_create"), manual)
        self.assertContains(page, "Их сумма должна совпасть с расходом")
        self.assertFalse(Expense.objects.exists())
        manual["manual"] = "friend=6,01\nowner=4.50"
        self.assertRedirects(self.client.post(self.url("expense_create"), manual), self.url("expenses"))
        self.assertEqual(Expense.objects.get().payer, self.friend_member)

    def test_poll_one_vote_deadline_and_private_notifications(self):
        self.client.force_login(self.owner)
        ends = timezone.localtime(timezone.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        poll_data = {"question": "Куда пойдём?", "ends_at": ends, "options": "Музей\nПарк"}
        response = self.client.post(self.url("poll_create"), poll_data)
        poll = Poll.objects.get()
        self.assertRedirects(response, self.url("poll", poll.pk))
        notification = Notification.objects.get(member=self.friend_member)
        notice_url = reverse("collaboration_notifications:read", args=[notification.pk])
        self.assertEqual(self.client.post(notice_url).status_code, 404)

        self.client.force_login(self.friend)
        self.assertContains(self.client.get(reverse("collaboration_notifications:list")), "новое голосование")
        self.assertEqual(self.client.post(notice_url).status_code, 302)
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)
        option, alternate = poll.options.all()
        path = self.url("vote", poll.pk)
        self.assertRedirects(self.client.post(path, {"option": option.pk}), self.url("poll", poll.pk))
        self.client.post(path, {"option": alternate.pk})
        self.assertEqual(Vote.objects.get().option, option)
        self.assertEqual(self.client.post(self.url("poll_close", poll.pk)).status_code, 404)

        Poll.objects.filter(pk=poll.pk).update(ends_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(self.owner)
        self.client.post(path, {"option": alternate.pk})
        self.assertEqual(Vote.objects.count(), 1)
