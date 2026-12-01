# Retail Data Warehouse + Customer Churn & CLV Prediction

## 1. The problem

An online retailer loses customers without noticing: a customer simply stops ordering. This project predicts which customers are likely to stop buying, estimates how much each customer is worth over the next 6 months (CLV), and explains why. The output is a ranked list that marketing can act on: high-value customers at high risk of leaving.

## 2. Architecture

```mermaid
flowchart LR
    A[UCI Online Retail II .xlsx] -->|extract.py| B[CSV per sheet]
    B -->|load_raw.py| C[(PostgreSQL raw)]
    C -->|dbt| D[(star schema)]
    D --> E[Power BI]
    D --> F[Churn + CLV models]
```

## 3. Data

Source: [Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) (UCI). Transactions of a UK online gift shop, Dec 2009 – Dec 2011.

## 4. Star schema

```mermaid
erDiagram
    fact_sales }o--|| dim_date : date_key
    fact_sales }o--|| dim_customer : customer_key
    fact_sales }o--|| dim_product : product_key
    fact_sales }o--|| dim_country : country_key

    fact_sales {
        bigint sales_key PK
        text invoice_no
        int date_key FK
        bigint customer_key FK
        bigint product_key FK
        int country_key FK
        timestamp invoice_ts
        int quantity
        numeric unit_price
        numeric revenue
        boolean is_cancellation
    }
    dim_customer {
        bigint customer_key PK
        text customer_id
        date first_purchase_date
    }
    dim_product {
        bigint product_key PK
        text stock_code
        text description
    }
    dim_date {
        int date_key PK
        date full_date
        int year
        int month
        text month_name
        boolean is_weekend
    }
    dim_country {
        int country_key PK
        text country_name
    }
```

**Grain:** one row of `fact_sales` = one invoice line (one product on one invoice).

**Key decisions:**
- Price is stored in the fact, because the same product sells at different prices.
- Guest checkouts (no Customer ID) are linked to an "unknown customer" (`customer_key = -1`) so revenue totals stay correct; the churn model excludes them.
- Cancellations stay in the fact with `is_cancellation = true` and negative quantity, so `SUM(revenue)` is net revenue.
- `dim_date` is generated (one row per calendar day), so days without sales still appear.

## Data cleaning (dbt staging)

| Step | Rows removed | Rows left | Why |
|---|---:|---:|---|
| Raw load | – | 1,067,371 | Both Excel sheets, unchanged |
| Exact duplicates | 34,335 | 1,033,036 | 1–9 Dec 2010 appears in both sheets, plus double-scanned lines |
| Bad-debt adjustments (`A…` invoices) | 6 | 1,033,030 | Accounting entries, not sales |
| Price ≤ 0 after rounding to pence | 6,032 | 1,026,998 | Free items and stock corrections; includes 18 lines priced £0.001 |
| Quantity sign wrong | 1 | 1,026,997 | 1 cancellation with positive quantity (found by a dbt test) |
| **Staging total** | | **1,026,997** | |

Guests (no customer ID) and cancellations are **kept and flagged**, not removed.

![dbt lineage](docs/dbt_lineage.png)

### Orchestration (Airflow)

The DAG `retail_pipeline` runs daily: extract → load → dbt seed → dbt run → dbt test. Each task retries twice; only one run can be active at a time, because the load truncates and reloads the raw table.

![Airflow DAG](docs/airflow_dag.png)

## SQL analysis

Queries are in [`sql/analysis/`](sql/analysis). Key findings:

- **Seasonality:** revenue peaks from September to November (Nov 2010: £1.42M, Nov 2011: £1.46M), when shops stock up for Christmas. December drops sharply because the stock is already bought.
- **Country mix:** the UK brings 84.9% of net revenue. Some export markets are a few large B2B accounts: Ireland generates £610k from only 5 customers.
- **Top products:** REGENCY CAKESTAND 3 TIER leads by revenue (£314k); JUMBO BAG RED RETROSPOT sells the most units (95,963) but at a much lower price per unit (£1.88 vs £12.55).
- **Repeat customers:** 72.4% of customers placed 2+ orders (median: 3 orders), as expected for a mostly wholesale customer base.
- **Basket size:** the average order (£533 in 2011) is far above the median (£305): order values are right-skewed by a few very large orders.
- **Retention:** only ~15–25% of a cohort buys again in the month after their first purchase, but many return later, so a 30-day churn window would be too short. This motivates a longer window (e.g. 90 days) in Part B.
- **Revenue concentration:** the top 10% of customers generate 63.7% of revenue (top 20%: 77.4%). Losing a single high-value customer matters far more than losing a small one, which is why churn risk is combined with CLV.
- **Data caveats:** December 2011 is a partial month (data ends 9 Dec 2011). Dec 2009 counts every customer as new, and some customers have negative total revenue because they cancelled orders placed before the data starts (left-censoring).

## Power BI dashboard

Connected to the `marts` schema (Import mode). The model mirrors the star schema with one-to-many, single-direction relationships and a marked date table. DAX measures: Total Revenue, Gross Sales, Cancellation Rate, Orders, Average Basket, Active Customers, MoM Growth %, Revenue YTD.

![Power BI dashboard](docs/powerbi_dashboard.png)

## Churn definition

- **Churn** = an active customer places no order in the 90 days after the cutoff date.
- **Why 90 days:** 80.7% of repeat purchases happen within 90 days of the previous one (30 days would cover only 49.3%). A shorter window would label regular customers as churned.
- **Population:** customers with at least one order in the 365 days before the cutoff.
- **Cutoffs:** train = 2011-06-11, test = 2011-09-10 (the latest cutoff that still has a full 90-day window before the data ends on 2011-12-09).
- **Churn rate:** 64.2% at the train cutoff, 49.4% at the test cutoff.

![Days between purchases](docs/purchase_gaps.png)

## Features

All features are computed from data **before** the cutoff (a unit test proves that adding future orders changes nothing). One row per customer per snapshot.

- **RFM:** recency, frequency, monetary
- **Behaviour:** average order value, items per order, product diversity, tenure
- **Rhythm:** mean days between purchases, recency ÷ usual gap ("overdue" ratio)
- **Trend:** orders and revenue in the last 90 days, spend trend vs. the previous 90 days
- **Other:** cancellation rate, UK vs. export

**Train/test split by time:** 4 training snapshots spread over a year (cutoffs 2010-09-10 → 2011-06-11) so the model sees every season, and one test snapshot (2011-09-10). All training label windows end before the test cutoff.

| Snapshot | Customers | Churn rate |
|---|---:|---:|
| 2010-09-10 | 3373	| 42.7% |
| 2010-12-10 | 4248	| 69.1% |
| 2011-03-12 | 4303	| 63.0% |
| 2011-06-11 | 4338	| 64.2% |
| 2011-09-10 | 4317	| 49.4% |


![Churn by recency](docs/churn_by_recency.png)

## Results (churn model)

Model selected on the validation snapshot (cutoff 2011-06-11); scores below are on the untouched test snapshot (cutoff 2011-09-10, churn rate 49.4%).

| Model | Test ROC-AUC | Test PR-AUC | Test Brier |
|---|---:|---:|---:|
| Random guess (reference) | 0.500 | 0.494 | – |
| Recency rule (baseline) | 0.708 | 0.662 | – |
| **Logistic regression (class weights) — selected** | **0.762** | **0.722** | **0.199** |
| Logistic regression (SMOTE) | 0.763 | 0.723 | 0.199 |
| Random Forest | 0.760 | 0.721 | 0.200 |
| XGBoost | 0.762 | 0.725 | 0.199 |

**Interpretation:**
- All four models beat the recency-only rule by about 5 ROC-AUC points, but they are within 0.003 of each other — a difference smaller than the noise. With well-designed RFM and behaviour features the signal is mostly linear, so tree ensembles add nothing. I kept **logistic regression**: same accuracy, faster, more stable, and directly interpretable.
- SMOTE and class weights give identical results: the classes are only mildly imbalanced (~61% churners in training), so resampling adds nothing.
- Test scores are lower than validation scores because the test window covers a different season (Sep–Dec peak) and because validation was used for model selection. PR-AUC must be read against the base rate (0.494 on test, 0.642 on validation).

## Evaluation as a business decision

**Ranking quality (test):** recall in the top 10% = 16.0% of all churners (maximum possible: 20.3%, because half of the customers churn); precision in the top 10% = 79.4% vs a 49.4% base rate.

**Calibration:** close to the diagonal on the test snapshot, slightly over-predicting the highest risks (mean predicted 53.8% vs 49.4% observed) — the test window is the low-churn autumn season.

**Who should marketing contact?** Assumptions (to be agreed with the business): 30% gross margin, a £15 offer, 25% of contacted churners saved. A customer is contacted when `P(churn) × 25% × 90-day margin > £15`, i.e. a per-customer probability threshold of `£15 / (0.25 × value)`.

| Strategy (test snapshot) | Customers contacted | Profit |
|---|---:|---:|
| Contact everyone | 4,317 | −£14,671 |
| Top 10% by recency | 431 | −£2,302 |
| Top 10% by churn risk | 431 | −£4,812 |
| **Expected profit > 0** | **895** | **+£13,911** |

The riskiest customers are mostly small accounts (risk and value correlate at −0.81), so ranking by risk alone loses money. Combining risk with value is what makes the model profitable. The rule stays profitable for save rates from 10% (+£3,231) to 40% (+£31,622).

![Profit by strategy](docs/profit_by_strategy.png)
![Calibration](docs/calibration.png)