"""Evaluate the churn model as a business decision: who should marketing contact?

Usage (from the project root, after src.models.train):
    python -m src.models.evaluate
"""

import logging

import joblib
import matplotlib

matplotlib.use("Agg")  # draw charts to files, no window needed
import matplotlib.pyplot as plt
import mlflow
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.calibration import calibration_curve

from src.config import PROJECT_ROOT
from src.data.warehouse import load_lines
from src.features.build import TEST_CUTOFF, TRAIN_CUTOFFS, build_dataset
from src.models.train import MODEL_PATH, TARGET, VALIDATION_CUTOFF

log = logging.getLogger(__name__)
DOCS = PROJECT_ROOT / "docs"

# --- Business assumptions (not in the data: state them, and test how sensitive the result is) ---
GROSS_MARGIN = 0.30      # profit on £1 of revenue
SAVE_RATE = 0.25         # share of contacted churners that the offer keeps
CONTACT_COST = 15.0      # £ per contacted customer: discount voucher + handling


def recall_at_top(y_true, y_score, fraction: float = 0.10) -> float:
    """Share of all churners found among the `fraction` highest-scored customers."""
    y_true, y_score = np.asarray(y_true), np.asarray(y_score)
    k = int(len(y_score) * fraction)
    top = np.argsort(-y_score)[:k]
    return y_true[top].sum() / y_true.sum()


def customer_value(df: pd.DataFrame) -> np.ndarray:
    """Margin a customer brings in 90 days, from their history before the cutoff."""
    quarterly_revenue = df["monetary"] * 90 / np.maximum(df["tenure_days"], 90)
    return (GROSS_MARGIN * quarterly_revenue).to_numpy()


def should_contact(p_churn, value, save_rate=SAVE_RATE, cost=CONTACT_COST) -> np.ndarray:
    """Contact a customer when the expected saved margin is larger than the cost.

    Equivalent to a per-customer probability threshold: p > cost / (save_rate * value).
    """
    return np.asarray(p_churn) * save_rate * np.asarray(value) > cost


def realized_profit(y_true, value, contact, save_rate=SAVE_RATE, cost=CONTACT_COST) -> float:
    """Profit of a contact list, using what really happened (the churn labels)."""
    y_true, value, contact = np.asarray(y_true), np.asarray(value), np.asarray(contact)
    return float((y_true[contact] * save_rate * value[contact] - cost).sum())


def strategies(df: pd.DataFrame, p: np.ndarray) -> dict:
    """Contact lists to compare. Each is a boolean array: True = contact."""
    n, k = len(df), int(len(df) * 0.10)
    value = customer_value(df)
    top = lambda score: np.isin(np.arange(n), np.argsort(-np.asarray(score))[:k])
    return {
        "contact everyone": np.ones(n, dtype=bool),
        "top 10% by recency": top(df["recency_days"]),
        "top 10% by churn risk": top(p),
        "expected profit > 0": should_contact(p, value),
    }


def plot_calibration(y_true, p, path) -> plt.Figure:
    frac_pos, mean_pred = calibration_curve(y_true, p, n_bins=10, strategy="quantile")
    fig, ax = plt.subplots(figsize=(5, 5))
    ax.plot([0, 1], [0, 1], linestyle="--", color="grey", label="perfect calibration")
    ax.plot(mean_pred, frac_pos, marker="o", color="#4C72B0", label="model (test)")
    ax.set(title="Calibration on the test snapshot", xlabel="Predicted churn probability",
           ylabel="Observed churn rate", xlim=(0, 1), ylim=(0, 1))
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    return fig


def plot_profit(profits: dict, path) -> plt.Figure:
    fig, ax = plt.subplots(figsize=(7, 3.5))
    names, values = list(profits), list(profits.values())
    ax.barh(names, values, color=["#C44E52" if v < 0 else "#55A868" for v in values])
    ax.axvline(0, color="black", linewidth=0.8)
    ax.set(title="Profit of each contact strategy (test snapshot)", xlabel="Profit (£)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    return fig


def main() -> None:
    mlflow.set_tracking_uri(f"sqlite:///{(PROJECT_ROOT / 'mlflow.db').as_posix()}")
    mlflow.set_experiment("churn")
    DOCS.mkdir(exist_ok=True)

    bundle = joblib.load(MODEL_PATH)
    model, features = bundle["model"], bundle["features"]

    lines = load_lines()
    train = build_dataset(lines, TRAIN_CUTOFFS)
    test = build_dataset(lines, [TEST_CUTOFF])
    fit_part = train[train["cutoff"] < VALIDATION_CUTOFF]
    val_part = train[train["cutoff"] == VALIDATION_CUTOFF]

    # Validation predictions must come from a model that did NOT see the validation snapshot
    p_val = clone(model).fit(fit_part[features], fit_part[TARGET]).predict_proba(val_part[features])[:, 1]
    p_test = model.predict_proba(test[features])[:, 1]

    with mlflow.start_run(run_name="evaluation"):
        metrics = {}
        for name, df, p in [("val", val_part, p_val), ("test", test, p_test)]:
            y = df[TARGET].to_numpy()
            metrics[f"{name}_base_rate"] = y.mean()
            metrics[f"{name}_mean_predicted"] = p.mean()
            metrics[f"{name}_recall_top10"] = recall_at_top(y, p)
            metrics[f"{name}_max_recall_top10"] = min(1.0, 0.10 * len(y) / y.sum())
            metrics[f"{name}_precision_top10"] = y[np.argsort(-p)[: int(len(y) * 0.10)]].mean()
            value = customer_value(df)
            for strategy, contact in strategies(df, p).items():
                key = strategy.replace(" ", "_").replace("%", "pct").replace(">", "gt")
                metrics[f"{name}_profit_{key}"] = realized_profit(y, value, contact)
                metrics[f"{name}_contacted_{key}"] = int(contact.sum())

        # Sensitivity: does the conclusion survive other save rates?
        y_test, v_test = test[TARGET].to_numpy(), customer_value(test)
        for rate in [0.10, 0.25, 0.40]:
            contact = should_contact(p_test, v_test, save_rate=rate)
            metrics[f"test_profit_save_rate_{int(rate * 100)}"] = realized_profit(y_test, v_test, contact, save_rate=rate)

        test_profits = {s: realized_profit(y_test, v_test, c) for s, c in strategies(test, p_test).items()}
        mlflow.log_params({"gross_margin": GROSS_MARGIN, "save_rate": SAVE_RATE, "contact_cost": CONTACT_COST})
        mlflow.log_metrics(metrics)
        mlflow.log_figure(plot_calibration(y_test, p_test, DOCS / "calibration.png"), "calibration.png")
        mlflow.log_figure(plot_profit(test_profits, DOCS / "profit_by_strategy.png"), "profit_by_strategy.png")

    for key, val in metrics.items():
        log.info("%-40s %12.3f", key, val)
    log.info("Risk vs value correlation (test): %.2f", np.corrcoef(p_test, np.log1p(v_test))[0, 1])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()