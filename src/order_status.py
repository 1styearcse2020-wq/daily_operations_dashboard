"""Order Status page: the status of one or many orders in Siebel, Atom, Nokia and Airtel Works.

The systems, their SQL and their connections are in config/order_status.yaml and
config/databases.yaml. In CSV mode (data_source_mode: csv) each system is read from a
CSV file in the CSV folder instead, so the page works without a database.

The order numbers are never pasted into the SQL: {order_numbers} in a system's SQL is
replaced by bind variables (:o1, :o2, ...), one per order.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from src.config import AppConfig, ConfigError, _read_yaml, resolve_path
from src.logger import get_logger

log = get_logger("order_status")

ORDER_STATUS_FILE = "config/order_status.yaml"
PLACEHOLDER = "{order_numbers}"
ORDER_COL, STATUS_COL, UPDATED_COL = "ORDER_NUMBER", "STATUS", "UPDATED_AT"

NOT_FOUND = "Not found"
NOT_SET_UP = "Not set up"

# Order numbers: letters, digits and _ - . / (e.g. 21-183452052555, 382PAJF1SRB,
# CUTOVER_START_VIN_7TT_VVL_03122026155302010, 21-197337723969_2)
_ORDER_RE = re.compile(r"^[A-Za-z0-9_\-./]{1,100}$")
_SPLIT_RE = re.compile(r"[,;\s]+")
_QUOTES = "'\"`‘’“”"


# ------------------------------------------------------------------ input
@dataclass
class ParsedOrders:
    orders: list[str] = field(default_factory=list)      # unique, in the order typed
    invalid: list[str] = field(default_factory=list)     # entries that are not order numbers
    duplicates: int = 0                                  # entries dropped as repeats


def parse_orders(text: str) -> ParsedOrders:
    """Split the text box into order numbers.

    Separators: comma, semicolon, space, tab or new line. Quotes around a number are
    optional ('21-183452052555' or 21-183452052555). Repeats are dropped (first one kept).
    """
    out = ParsedOrders()
    seen: set[str] = set()
    for token in _SPLIT_RE.split(text or ""):
        value = token.strip().strip(_QUOTES).strip()
        if not value:
            continue
        if not _ORDER_RE.match(value):
            out.invalid.append(value)
            continue
        if value in seen:
            out.duplicates += 1
            continue
        seen.add(value)
        out.orders.append(value)
    return out


def limit_error(count: int, max_orders: int) -> str | None:
    """The message shown when more than max_orders orders are entered, else None."""
    if count > max_orders:
        return (f"{count} orders entered. You can look up at most {max_orders} orders at a "
                f"time: remove {count - max_orders}.")
    return None


# ------------------------------------------------------------------ configuration
@dataclass(frozen=True)
class SystemConfig:
    key: str
    title: str
    source: str
    sql: str
    enabled: bool = False
    csv: str = ""


@dataclass(frozen=True)
class OrderStatusConfig:
    systems: tuple[SystemConfig, ...]
    max_orders: int = 50
    query_timeout_seconds: int = 60

    @property
    def titles(self) -> list[str]:
        return [s.title for s in self.systems]


def _first_word(sql: str) -> str:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    body = "\n".join(lines).lstrip("( \n\t")
    return body.split(None, 1)[0].upper() if body.strip() else ""


def parse_order_status(raw: dict | None, cfg: AppConfig | None = None) -> OrderStatusConfig:
    raw = raw or {}
    where = "config/order_status.yaml"
    systems_raw = raw.get("systems") or {}
    if not isinstance(systems_raw, dict) or not systems_raw:
        raise ConfigError(f"{where}: 'systems' must list at least one system")
    systems = []
    for key, body in systems_raw.items():
        body = body or {}
        title = str(body.get("title") or key)
        source = str(body.get("source") or "")
        sql = str(body.get("sql") or "").strip().rstrip(";").strip()
        if not source:
            raise ConfigError(f"{where}: systems.{key} needs 'source: <database id>'")
        if cfg is not None and source not in cfg.databases:
            raise ConfigError(f"{where}: systems.{key}.source '{source}' is not in "
                              "config/databases.yaml")
        if _first_word(sql) not in {"SELECT", "WITH"}:
            raise ConfigError(f"{where}: systems.{key}.sql must be one read-only SELECT/WITH")
        if ";" in sql:
            raise ConfigError(f"{where}: systems.{key}.sql must contain a single statement")
        if PLACEHOLDER not in sql:
            raise ConfigError(f"{where}: systems.{key}.sql must contain {PLACEHOLDER} "
                              "where the order numbers go")
        systems.append(SystemConfig(str(key), title, source, sql, bool(body.get("enabled", False)),
                                    str(body.get("csv") or f"order_status/{key}.csv")))
    max_orders = int(raw.get("max_orders", 50))
    if not 1 <= max_orders <= 1000:    # Oracle allows at most 1000 values in an IN list
        raise ConfigError(f"{where}: max_orders must be between 1 and 1000")
    return OrderStatusConfig(tuple(systems), max_orders, int(raw.get("query_timeout_seconds", 60)))


def load_order_status(cfg: AppConfig | None = None, path: str | None = None) -> OrderStatusConfig:
    file = resolve_path(path or ORDER_STATUS_FILE)
    if not file.is_file():
        raise ConfigError(f"{ORDER_STATUS_FILE} is missing")
    return parse_order_status(_read_yaml(file), cfg)


# ------------------------------------------------------------------ lookup
def build_sql(system: SystemConfig, orders: list[str]) -> tuple[str, dict[str, str]]:
    """The system's SQL with {order_numbers} replaced by :o1, :o2, ... and their values."""
    if not orders:
        raise ValueError("no orders")
    binds = {f"o{i}": o for i, o in enumerate(orders, 1)}
    return system.sql.replace(PLACEHOLDER, ", ".join(f":{k}" for k in binds)), binds


@dataclass
class SystemResult:
    key: str
    title: str
    statuses: dict[str, str] = field(default_factory=dict)   # order -> status
    error: str = ""                                          # whole system failed / not set up

    def status_of(self, order: str) -> str:
        if self.error:
            return self.error
        return self.statuses.get(order, NOT_FOUND)


def statuses_from_frame(df: pd.DataFrame, orders: list[str]) -> dict[str, str]:
    """order -> status. Several rows for one order: newest UPDATED_AT, else all statuses."""
    if df is None or df.empty:
        return {}
    cols = {str(c).upper(): c for c in df.columns}
    if ORDER_COL not in cols or STATUS_COL not in cols:
        raise ValueError(f"the query must return {ORDER_COL} and {STATUS_COL} "
                         f"(got {', '.join(map(str, df.columns))})")
    data = pd.DataFrame({
        "order": df[cols[ORDER_COL]].astype(str).str.strip(),
        "status": df[cols[STATUS_COL]].fillna("").astype(str).str.strip(),
    })
    wanted = set(orders)
    data = data[data["order"].isin(wanted)]
    out: dict[str, str] = {}
    if UPDATED_COL in cols:
        data["updated"] = pd.to_datetime(df.loc[data.index, cols[UPDATED_COL]], errors="coerce")
        data = data.sort_values("updated", na_position="first", kind="stable")
        for order, group in data.groupby("order", sort=False):
            out[order] = group["status"].iloc[-1] or "(blank)"
    else:
        for order, group in data.groupby("order", sort=False):
            values = list(dict.fromkeys(s for s in group["status"] if s))
            out[order] = ", ".join(values) or "(blank)"
    return out


_db_lock = threading.Lock()
_db_manager: tuple[int, object] | None = None


def _database_manager(cfg: AppConfig):
    """One DatabaseManager (connection pools) per loaded configuration."""
    global _db_manager
    from src.backend.connection_manager import ConnectionManager
    from src.backend.database_manager import DatabaseManager
    with _db_lock:
        if _db_manager is None or _db_manager[0] != id(cfg):
            _db_manager = (id(cfg), DatabaseManager(ConnectionManager(cfg.databases)))
        return _db_manager[1]


def _lookup_csv(system: SystemConfig, orders: list[str], cfg: AppConfig) -> SystemResult:
    res = SystemResult(system.key, system.title)
    path = Path(resolve_path(cfg.settings.csv_folder)) / system.csv
    if not path.is_file():
        res.error = "No CSV file"
        return res
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        res.statuses = statuses_from_frame(df, orders)
    except Exception as exc:
        log.warning("Order status CSV for '%s' could not be read: %s", system.key, exc)
        res.error = "Error: could not read the CSV file"
    return res


def _lookup_db(system: SystemConfig, orders: list[str], cfg: AppConfig,
               timeout: int, db=None) -> SystemResult:
    from src.backend.connection_manager import missing_env_vars
    from src.backend.errors import sanitize_error
    res = SystemResult(system.key, system.title)
    db_cfg = cfg.databases.get(system.source)
    if not system.enabled or db_cfg is None or not db_cfg.enabled:
        res.error = NOT_SET_UP
        return res
    if missing_env_vars(db_cfg):
        res.error = "Not set up (connection)"
        return res
    try:
        sql, binds = build_sql(system, orders)
        out = (db or _database_manager(cfg)).execute(system.source, sql, binds,
                                                     max_rows=len(orders) * 200,
                                                     timeout_seconds=timeout)
        res.statuses = statuses_from_frame(out.frame, orders)
    except Exception as exc:     # one system failing never stops the others
        log.exception("Order status lookup in '%s' failed", system.key)
        res.error = f"Error: {sanitize_error(exc)}"
    return res


def lookup(orders: list[str], cfg: AppConfig, os_cfg: OrderStatusConfig, db=None) -> list[SystemResult]:
    """The status of every order in every system, one SystemResult per system.

    CSV mode reads the CSV files; database mode runs each enabled system's SQL. The
    systems are queried one after the other (at most four short queries).
    """
    if not orders:
        return []
    csv_mode = cfg.settings.data_source_mode == "csv"
    return [_lookup_csv(s, orders, cfg) if csv_mode
            else _lookup_db(s, orders, cfg, os_cfg.query_timeout_seconds, db)
            for s in os_cfg.systems]


def result_table(orders: list[str], results: list[SystemResult]) -> pd.DataFrame:
    """Order Number, then one status column per system, one row per order (in input order)."""
    table = {"Order Number": orders}
    for r in results:
        table[r.title] = [r.status_of(o) for o in orders]
    return pd.DataFrame(table)
