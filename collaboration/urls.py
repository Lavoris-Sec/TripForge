from django.urls import path

from . import views

app_name = "collaboration"
urlpatterns = [
    path("budget/", views.budget, name="budget"),
    path("budget/edit/", views.BudgetEditView.as_view(), name="budget_edit"),
    path("expenses/", views.expenses, name="expenses"),
    path("expenses/new/", views.ExpenseEditView.as_view(), name="expense_create"),
    path("expenses/<int:expense_id>/edit/", views.ExpenseEditView.as_view(), name="expense_edit"),
    path("expenses/<int:expense_id>/remove/", views.remove_expense, name="expense_remove"),
    path("settlement/", views.settlement, name="settlement"),
    path("polls/", views.polls, name="polls"),
    path("polls/new/", views.PollCreateView.as_view(), name="poll_create"),
    path("polls/<int:poll_id>/", views.poll_detail, name="poll"),
    path("polls/<int:poll_id>/vote/", views.vote, name="vote"),
    path("polls/<int:poll_id>/close/", views.close_poll, name="poll_close"),
]
