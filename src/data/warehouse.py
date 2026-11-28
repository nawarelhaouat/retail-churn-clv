"""Read data from the PostgreSQL warehouse (the dbt marts) into pandas."""

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from src.config import PG


def get_engine() -> Engine:
    """SQLAlchemy engine for the warehouse (pandas works best with SQLAlchemy)."""
    url = (
        f"postgresql+psycopg://{PG['user']}:{PG['password']}"
        f"@{PG['host']}:{PG['port']}/{PG['dbname']}"
    )
    return create_engine(url)


ORDERS_SQL = """
select
    c.customer_id,
    f.invoice_no,
    min(f.invoice_ts)      as order_ts,
    sum(f.revenue)         as order_value,
    sum(f.quantity)        as items,
    count(*)               as lines
from marts.fact_sales   as f
join marts.dim_customer as c on f.customer_key = c.customer_key
where f.customer_key <> -1        -- guests cannot be tracked over time
  and not f.is_cancellation       -- a cancellation is not a purchase
group by c.customer_id, f.invoice_no
"""


def load_orders() -> pd.DataFrame:
    """One row per order (invoice) of a known customer, sorted by customer and time."""
    orders = pd.read_sql(ORDERS_SQL, get_engine(), parse_dates=["order_ts"])
    return orders.sort_values(["customer_id", "order_ts"]).reset_index(drop=True)



LINES_SQL = """
select
    c.customer_id,
    f.invoice_no,
    f.invoice_ts           as order_ts,
    p.stock_code,
    f.quantity,
    f.revenue,
    f.is_cancellation,
    co.is_uk
from marts.fact_sales   as f
join marts.dim_customer as c  on f.customer_key = c.customer_key
join marts.dim_product  as p  on f.product_key  = p.product_key
join marts.dim_country  as co on f.country_key  = co.country_key
where f.customer_key <> -1        -- guests cannot be tracked over time
"""


def load_lines() -> pd.DataFrame:
    """One row per invoice line of a known customer, cancellations included (flagged)."""
    lines = pd.read_sql(LINES_SQL, get_engine(), parse_dates=["order_ts"])
    return lines.sort_values(["customer_id", "order_ts"]).reset_index(drop=True)