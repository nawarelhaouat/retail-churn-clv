"""Customer features computed at a cutoff date, using ONLY data before the cutoff."""

import numpy as np
import pandas as pd

from src.features.labels import make_churn_labels

TRAIN_CUTOFFS = ["2010-09-10", "2010-12-10", "2011-03-12", "2011-06-11"]
TEST_CUTOFF = "2011-09-10"


def build_features(lines: pd.DataFrame, cutoff: str | pd.Timestamp) -> pd.DataFrame:
    """One row per customer with at least one purchase before `cutoff`."""
    cutoff = pd.Timestamp(cutoff)
    history = lines[lines["order_ts"] < cutoff]          # <- the anti-leakage line
    purchases = history[~history["is_cancellation"]]
    cancels = history[history["is_cancellation"]]

    # Order level: one row per invoice
    orders = purchases.groupby(["customer_id", "invoice_no"], as_index=False).agg(
        order_ts=("order_ts", "min"),
        order_value=("revenue", "sum"),
        items=("quantity", "sum"),
    )

    # Customer level: RFM, basket, diversity
    f = orders.groupby("customer_id").agg(
        first_order=("order_ts", "min"),
        last_order=("order_ts", "max"),
        frequency=("invoice_no", "nunique"),
        monetary=("order_value", "sum"),
        avg_order_value=("order_value", "mean"),
        avg_items_per_order=("items", "mean"),
    )
    f["recency_days"] = (cutoff - f["last_order"]).dt.days
    f["tenure_days"] = (cutoff - f["first_order"]).dt.days
    f["n_products"] = purchases.groupby("customer_id")["stock_code"].nunique()

    # Time between purchase days (NaN for one-time buyers: the model pipeline imputes it)
    days = orders.assign(day=orders["order_ts"].dt.normalize())[["customer_id", "day"]].drop_duplicates()
    days["gap"] = days.groupby("customer_id")["day"].diff().dt.days
    f["mean_gap_days"] = days.groupby("customer_id")["gap"].mean()
    f["recency_vs_gap"] = f["recency_days"] / f["mean_gap_days"]   # > 1 = "overdue"

    # Recent activity and spending trend: last 90 days vs the 90 days before
    last_90 = orders[orders["order_ts"] >= cutoff - pd.Timedelta(days=90)]
    prev_90 = orders[
        (orders["order_ts"] >= cutoff - pd.Timedelta(days=180))
        & (orders["order_ts"] < cutoff - pd.Timedelta(days=90))
    ]
    f["orders_last_90d"] = last_90.groupby("customer_id").size()
    f["revenue_last_90d"] = last_90.groupby("customer_id")["order_value"].sum()
    revenue_prev_90d = prev_90.groupby("customer_id")["order_value"].sum()
    f[["orders_last_90d", "revenue_last_90d"]] = f[["orders_last_90d", "revenue_last_90d"]].fillna(0)
    recent, previous = f["revenue_last_90d"], revenue_prev_90d.reindex(f.index).fillna(0)
    total = recent + previous
    # -1 = all spending was in the earlier period, +1 = all in the recent one
    f["spend_trend"] = np.where(total > 0, (recent - previous) / total.where(total > 0, 1), 0.0)

    # Cancellations: share of gross purchase value that was cancelled
    cancelled_value = -cancels.groupby("customer_id")["revenue"].sum()
    f["cancel_rate"] = (cancelled_value.reindex(f.index).fillna(0) / f["monetary"]).clip(0, 1)

    # Country of the most recent purchase
    f["is_uk"] = purchases.groupby("customer_id")["is_uk"].last().astype(int)

    return f.drop(columns=["first_order", "last_order"]).reset_index()


def build_dataset(lines: pd.DataFrame, cutoffs: list[str]) -> pd.DataFrame:
    """Labels + features for each cutoff, stacked into one table."""
    purchases = lines[~lines["is_cancellation"]]
    snapshots = []
    for cutoff in cutoffs:
        labels = make_churn_labels(purchases, cutoff)
        features = build_features(lines, cutoff)
        snapshots.append(labels.merge(features, on="customer_id", how="left"))
    return pd.concat(snapshots, ignore_index=True)