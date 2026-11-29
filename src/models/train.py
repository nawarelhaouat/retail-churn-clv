"""Train churn models on time-based snapshots and log every run to MLflow.

Usage (from the project root):
    python -m src.models.train
"""

import logging

import joblib
import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
from imblearn.over_sampling import SMOTE
from imblearn.pipeline import Pipeline as ImbPipeline
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, StandardScaler
from xgboost import XGBClassifier

from src.config import PROJECT_ROOT
from src.data.warehouse import load_lines
from src.features.build import TEST_CUTOFF, TRAIN_CUTOFFS, build_dataset

log = logging.getLogger(__name__)

TARGET = "churned"
FEATURES = [
    "recency_days", "frequency", "monetary", "avg_order_value", "avg_items_per_order",
    "tenure_days", "n_products", "mean_gap_days", "recency_vs_gap", "orders_last_90d",
    "revenue_last_90d", "spend_trend", "cancel_rate", "is_uk",
]
# Right-skewed, non-negative features: log1p makes them more "normal" for the linear model
SKEWED = [
    "frequency", "monetary", "avg_order_value", "avg_items_per_order", "n_products",
    "mean_gap_days", "recency_vs_gap", "orders_last_90d", "revenue_last_90d",
]
OTHERS = [c for c in FEATURES if c not in SKEWED]

VALIDATION_CUTOFF = TRAIN_CUTOFFS[-1]       # last training snapshot = validation set
MODEL_PATH = PROJECT_ROOT / "models" / "churn_model.joblib"
SEED = 42


def linear_preprocessing() -> ColumnTransformer:
    """Impute -> log-transform skewed columns -> scale. Needed for logistic regression."""
    skewed = Pipeline([
        ("impute", SimpleImputer(strategy="median", add_indicator=True)),
        ("log", FunctionTransformer(np.log1p)),
        ("scale", StandardScaler()),
    ])
    others = Pipeline([
        ("impute", SimpleImputer(strategy="median")),
        ("scale", StandardScaler()),
    ])
    return ColumnTransformer([("skewed", skewed, SKEWED), ("others", others, OTHERS)])


def make_models(pos_weight: float) -> dict:
    """All candidate models. Each one is a full pipeline: preprocessing + estimator."""
    return {
        "logreg_balanced": Pipeline([
            ("prep", linear_preprocessing()),
            ("model", LogisticRegression(class_weight="balanced", max_iter=1000)),
        ]),
        "logreg_smote": ImbPipeline([
            ("prep", linear_preprocessing()),
            ("smote", SMOTE(random_state=SEED)),
            ("model", LogisticRegression(max_iter=1000)),
        ]),
        "random_forest": Pipeline([
            ("impute", SimpleImputer(strategy="median", add_indicator=True)),
            ("model", RandomForestClassifier(
                n_estimators=400, min_samples_leaf=20, class_weight="balanced",
                n_jobs=-1, random_state=SEED,
            )),
        ]),
        "xgboost": Pipeline([
            ("model", XGBClassifier(
                n_estimators=400, learning_rate=0.03, max_depth=4, min_child_weight=5,
                subsample=0.8, colsample_bytree=0.8, scale_pos_weight=pos_weight,
                eval_metric="logloss", random_state=SEED, n_jobs=-1,
            )),
        ]),
    }


def evaluate(y_true, y_score, prefix: str, is_probability: bool = True) -> dict:
    metrics = {
        f"{prefix}_roc_auc": roc_auc_score(y_true, y_score),
        f"{prefix}_pr_auc": average_precision_score(y_true, y_score),
    }
    if is_probability:  # the Brier score only makes sense for probabilities between 0 and 1
        metrics[f"{prefix}_brier"] = brier_score_loss(y_true, y_score)
    return metrics


def main() -> None:
    # as_posix() writes the path with / even on Windows, which the sqlite URL needs
    mlflow.set_tracking_uri(f"sqlite:///{(PROJECT_ROOT / 'mlflow.db').as_posix()}")
    mlflow.set_experiment("churn")

    lines = load_lines()
    train = build_dataset(lines, TRAIN_CUTOFFS)
    test = build_dataset(lines, [TEST_CUTOFF])
    fit_part = train[train["cutoff"] < VALIDATION_CUTOFF]
    val_part = train[train["cutoff"] == VALIDATION_CUTOFF]
    log.info("fit %d rows, validation %d rows, test %d rows", len(fit_part), len(val_part), len(test))

    # Simplest possible baseline: the longer a customer has been away, the more likely they churned
    with mlflow.start_run(run_name="recency_rule"):
        metrics = {
            **evaluate(val_part[TARGET], val_part["recency_days"], "val", is_probability=False),
            **evaluate(test[TARGET], test["recency_days"], "test", is_probability=False),
        }
        mlflow.log_metrics(metrics)
        log.info("recency_rule: %s", {k: round(v, 3) for k, v in metrics.items()})

    pos_weight = (train[TARGET] == 0).sum() / (train[TARGET] == 1).sum()
    results = {}
    for name, model in make_models(pos_weight).items():
        with mlflow.start_run(run_name=name):
            # 1) Model selection: fit on earlier snapshots, score the validation snapshot
            model.fit(fit_part[FEATURES], fit_part[TARGET])
            val_metrics = evaluate(val_part[TARGET], model.predict_proba(val_part[FEATURES])[:, 1], "val")

            # 2) Refit on all training snapshots, then score the untouched test snapshot
            model.fit(train[FEATURES], train[TARGET])
            test_metrics = evaluate(test[TARGET], model.predict_proba(test[FEATURES])[:, 1], "test")

            mlflow.log_params({"model": name, "n_features": len(FEATURES),
                               **{k: v for k, v in model.get_params().items()
                                  if k.startswith("model__") and isinstance(v, (int, float, str))}})
            mlflow.log_metrics({**val_metrics, **test_metrics})
            # cloudpickle: our pipeline holds types skops does not trust (numpy log1p, XGBoost).
            # Pickle-based files can run code when loaded: only load models you trained yourself.
            mlflow.sklearn.log_model(model, name="model", serialization_format="cloudpickle")
            results[name] = (val_metrics["val_roc_auc"], model)
            log.info("%s: %s", name, {k: round(v, 3) for k, v in {**val_metrics, **test_metrics}.items()})

    # The winner is chosen on VALIDATION, never on test
    best_name = max(results, key=lambda n: results[n][0])
    MODEL_PATH.parent.mkdir(exist_ok=True)
    joblib.dump({"model": results[best_name][1], "features": FEATURES}, MODEL_PATH)
    log.info("Best model on validation: %s -> saved to %s", best_name, MODEL_PATH)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()