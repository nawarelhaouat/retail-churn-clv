import numpy as np

from src.models.evaluate import realized_profit, recall_at_top, should_contact


def test_recall_at_top():
    y = [1, 0, 1, 0, 0, 0, 0, 0, 0, 1]
    score = [0.9, 0.8, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]
    # top 20% = 2 customers (scores 0.9 and 0.8) -> finds 1 of the 3 churners
    assert recall_at_top(y, score, fraction=0.2) == 1 / 3


def test_should_contact_compares_expected_saving_with_cost():
    # 0.5 * 0.25 * 200 = 25 > 15 -> contact ; 0.5 * 0.25 * 100 = 12.5 < 15 -> don't
    assert should_contact([0.5, 0.5], [200, 100], save_rate=0.25, cost=15).tolist() == [True, False]


def test_realized_profit():
    y = np.array([1, 0])
    value = np.array([200.0, 200.0])
    contact = np.array([True, True])
    # churner: 0.25 * 200 - 15 = 35 ; non-churner: -15  -> total 20
    assert realized_profit(y, value, contact, save_rate=0.25, cost=15) == 20.0