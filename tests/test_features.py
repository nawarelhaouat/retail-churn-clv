import pandas as pd

from src.features.build import build_features


def make_lines(rows):
    df = pd.DataFrame(
        rows, columns=["customer_id", "invoice_no", "order_ts", "stock_code", "quantity", "revenue", "is_cancellation"]
    )
    return df.assign(order_ts=pd.to_datetime(df["order_ts"]), is_uk=True)


LINES = make_lines([
    (1, "A1", "2011-01-10", "X", 10, 100.0, False),
    (1, "A2", "2011-03-01", "Y", 5, 50.0, False),
    (1, "C1", "2011-03-05", "Y", -5, -50.0, True),   # cancellation
])


def test_features_ignore_data_after_cutoff():
    future = make_lines([(1, "A3", "2011-07-01", "Z", 99, 9999.0, False)])
    before = build_features(LINES, cutoff="2011-06-01")
    after = build_features(pd.concat([LINES, future]), cutoff="2011-06-01")
    pd.testing.assert_frame_equal(before, after)


def test_rfm_values():
    f = build_features(LINES, cutoff="2011-06-01").set_index("customer_id")
    assert f.loc[1, "recency_days"] == 92      # 2011-03-01 -> 2011-06-01
    assert f.loc[1, "frequency"] == 2          # the cancellation is not an order
    assert f.loc[1, "monetary"] == 150.0
    assert f.loc[1, "n_products"] == 2
    assert f.loc[1, "cancel_rate"] == 50.0 / 150.0