from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from spendnudge.domain.models import COUNTED_KINDS, Kind


@dataclass(frozen=True)
class SpendRow:
    amount_paise: int
    kind: str
    category: str | None
    status: str


@dataclass(frozen=True)
class Summary:
    total_paise: int
    payments: int
    by_category: tuple[tuple[str, int], ...]
    unreviewed_paise: int
    unreviewed_count: int


def summarize(rows: Iterable[SpendRow]) -> Summary:
    """Net spend for a period. Unreviewed amounts count in the total (the amount is reliable even when
    the category is not) but are reported separately."""
    total = payments = unreviewed = unreviewed_count = 0
    by_category: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.status == "rejected" or Kind(row.kind) not in COUNTED_KINDS:
            continue
        total += row.amount_paise
        payments += row.kind == Kind.SPEND
        if row.status == "needs_review":
            unreviewed += row.amount_paise
            unreviewed_count += 1
        else:
            by_category[row.category] += row.amount_paise
    ordered = sorted(((c, p) for c, p in by_category.items() if p), key=lambda item: (-item[1], item[0]))
    return Summary(total, payments, tuple(ordered), unreviewed, unreviewed_count)


def food_orders(rows: Iterable[SpendRow]) -> int:
    """Live food-delivery spends; an unreviewed payment has no category yet, so it is not counted."""
    return sum(
        1 for r in rows if r.kind == Kind.SPEND and r.category == "food_delivery" and r.status != "rejected"
    )


def budget_percent(spent_paise: int, budget_paise: int | None) -> int | None:
    if budget_paise is None:
        return None
    return max(spent_paise, 0) * 100 // budget_paise
