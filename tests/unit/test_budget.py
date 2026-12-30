"""What a run may still spend."""

import pytest

from wallet_assistant.agent_runtime.budget import Budget
from wallet_assistant.domain.errors import QuotaExceeded


def test_a_request_that_does_not_fit_is_not_sent() -> None:
    budget = Budget(100, used=40)
    budget.ask(["x" * 90])  # about 30
    budget.done(30, 10)
    with pytest.raises(QuotaExceeded):
        budget.ask(["x" * 90])
    assert budget.spent


def test_an_answer_ends_at_the_limit() -> None:
    budget = Budget(100)
    budget.ask(["x" * 30])
    with pytest.raises(QuotaExceeded):
        for _ in range(100):
            budget.wrote("four words of text ")


def test_the_estimate_follows_what_the_provider_counts() -> None:
    budget = Budget(10_000)
    budget.ask(["x" * 6000])
    budget.done(1000, 0)  # six bytes for each token
    budget.ask(["x" * 50_000])  # with three it would not fit
    with pytest.raises(QuotaExceeded):
        budget.ask(["x" * 60_000])


def test_a_provider_without_numbers_still_counts() -> None:
    budget = Budget(50)
    budget.ask(["x" * 90])
    budget.done(0, 0)
    with pytest.raises(QuotaExceeded):
        budget.ask(["x" * 90])
