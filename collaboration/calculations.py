"""Arithmetic for exact shares, balances and suggested transfers."""

from collections import defaultdict
from decimal import Decimal

CENT = Decimal("0.01")


def equal_shares(amount, members):
    """Allocate leftover cents in ascending member ID order."""
    identifiers = sorted(set(members))
    if not identifiers or not amount.is_finite() or amount < 0 or amount % CENT:
        raise ValueError("Нужны участники и неотрицательная сумма с точностью до копейки.")
    base, remainder = divmod(int(amount / CENT), len(identifiers))
    return {
        identifier: CENT * (base + (index < remainder))
        for index, identifier in enumerate(identifiers)
    }


def net_balances(payments):
    """Each payment is a payer ID, amount and iterable of member shares."""
    result = defaultdict(Decimal)
    for payer_id, amount, shares in payments:
        result[payer_id] += amount
        for member_id, share in shares:
            result[member_id] -= share
    return dict(result)


def transfers(balances):
    """Settle largest balances first. Leave no payments or changes in storage."""
    if sum(balances.values(), Decimal(0)):
        raise ValueError("Сумма балансов группы должна быть равна нулю.")
    debtors = sorted(((-value, identifier) for identifier, value in balances.items() if value < 0), reverse=True)
    creditors = sorted(((value, identifier) for identifier, value in balances.items() if value > 0), reverse=True)
    settlements = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        debit, debtor = debtors[i]
        credit, creditor = creditors[j]
        amount = min(debit, credit)
        settlements.append((debtor, creditor, amount))
        debtors[i] = debit - amount, debtor
        creditors[j] = credit - amount, creditor
        i += debit == amount
        j += credit == amount
    return settlements
