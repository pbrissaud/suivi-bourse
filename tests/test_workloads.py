"""Tests for the jobs (:mod:`application.jobs`) and the passes they carry.

Everything here is network-free, and since #700 there is **one** faked edge:
yfinance. The store is real — a DuckDB file in ``tmp_path`` with the DDL
applied — so every assertion below is on what the store *contains* rather than
on what a mock was asked to write. That is the seam spec #695 chose, and the
``MagicMock(spec=InfluxDBWriter)`` it replaces is named in the spec as the
counter-example: it reported what the job *meant* to write, which is not
connected to what ends up in the database.

The ConfigurationManager is still a lightweight in-memory fake, because what is
under test here is the job and not the ledger — but it carries the real store
and hands it out exactly as the production one does, mutex included.

Imports work top-level because the workspace members are installed editable
(same as how packages/app/src/application/main.py imports its own modules).
"""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from application.jobs import backfill
from application import advisories
from application import entries
from application import installation_facts
from application import main
from application import market
from application import quotes
from application import runtime_state
from application import runtime_view
from application import scheduling
from application import settings as settings_module
from application.jobs import registry
from application.events.schemas import Event, EventType
from application.events.validator import EventValidationError
from urllib3.exceptions import NewConnectionError
from conftest import fake_history


# ---------------------------------------------------------------------------
# Local helpers / fakes
# ---------------------------------------------------------------------------

def _valid_shares(symbol="AAPL", name="Apple", quantity=10):
    """A single position dict in the v5 shape (#699)."""
    return {
        "name": name,
        "symbol": symbol,
        "quantity": quantity,
        "cost_basis": 150.0 * quantity + 2.5,
        "realized_gain": 0.0,
        "received_dividend": 2.4,
    }


class FakeConfigManager:
    """In-memory stand-in for main.ConfigurationManager.

    Exposes the surface the jobs rely on since #658: ``current()``
    (the published snapshot — the read path), ``reload()`` (the publisher), plus
    ``get_mode()``. ``_acquisitions`` / ``_exits`` override what the snapshot
    would derive from ``events``, so tests can name a holding window without
    writing an event list (issue #703).

    ``raise_on_load`` fails the *publisher* only, never ``current()``: that is
    the production contract — a failed reload leaves the previously published
    snapshot readable.
    """

    #: Where the two v4 files an installation fact names would sit (issue
    #: #709). ``None`` is *unobservable* rather than *absent*, which is what a
    #: fake that has no directory at all owes them — see
    #: ``installation_facts.UNOBSERVED``.
    config_dir = None

    def __init__(self, shares, opened_store=None, mode="manual",
                 acquisitions=None, exits=None, events=None, accounts=None):
        self._shares = shares
        self._store = opened_store
        self._mode = mode
        self._acquisitions = acquisitions or {}
        self._exits = exits or {}
        self._events = events
        self._accounts = accounts
        self.raise_on_load = False

    @property
    def store(self):
        """The read accessor the jobs use — no mutex, one statement at a time."""
        return self._store

    @contextmanager
    def writing(self):
        """The writers' mutex, which in production keeps a transaction whole."""
        yield self._store

    def current(self):
        return _FakeSnapshot(
            shares=self._shares, events=self._events, accounts=self._accounts,
            cache_key=None, acquisitions=self._acquisitions, exits=self._exits)

    def reload(self, force=False):
        if isinstance(self.raise_on_load, BaseException):
            raise self.raise_on_load
        if self.raise_on_load:
            raise RuntimeError("boom loading shares")
        return self.current()

    def load_shares(self, force=False):
        return self.reload(force=force).shares

    def get_mode(self):
        return self._mode

    def load_accounts(self):
        return self._accounts

    def get_first_acquisition_date(self, symbol):
        return self._acquisitions.get(symbol)

    def get_events(self):
        return self._events


class _FakeSnapshot(main.ConfigSnapshot):
    """A ConfigSnapshot whose holding windows come from dicts, not events.

    ``exits`` names the last sale of a symbol nothing holds any more; a symbol
    absent from it is still held and its window ends today — the same rule
    :meth:`main.ConfigSnapshot.backfill_windows` applies, expressed on data a
    test can write in one line.
    """

    def __init__(self, acquisitions=None, exits=None, **kwargs):
        super().__init__(**kwargs)
        object.__setattr__(self, "_acquisitions", acquisitions or {})
        object.__setattr__(self, "_exits", exits or {})

    def backfill_windows(self):
        # No override: the production rule, over this snapshot's real events.
        # That is what the #703 tests below run on — the windows *are* what is
        # under test there, so naming them in the fake would test the fake.
        if not self._acquisitions:
            # ``events=None`` is this fake's own shorthand for "the ledger is
            # beside the point here"; the real snapshot always carries a list.
            return super().backfill_windows() if self.events else {}
        held = {share["symbol"] for share in self.shares
                if share.get("symbol") and share.get("quantity")}
        return {symbol: (acquired,
                         None if symbol in held else self._exits.get(symbol))
                for symbol, acquired in self._acquisitions.items()}


class _RaisingTicker:
    """Ticker stand-in whose .history() always raises the given exception."""

    def __init__(self, exc):
        self._exc = exc
        self.info = {}

    def history(self, *args, **kwargs):
        raise self._exc


def _build_metrics(shares, store, mode="manual",
                   acquisitions=None, exits=None, events=None):
    """A metrics object over a **real** store, with the positions laid down.

    The two ``INSERT``s are the configuration path's rows the foreign keys ask
    for — the market writer never invents a declaration, which is the schema
    rule (one writer per row) seen from the test's side.
    """
    for share in shares:
        store.execute(
            "INSERT INTO symbol (symbol) VALUES (?) "
            "ON CONFLICT (symbol) DO NOTHING", [share["symbol"]])
        store.execute(
            "INSERT INTO position (account, symbol, name, quantity, cost_basis,"
            "                      realized_gain, received_dividend) "
            "VALUES ('default', ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (account, symbol) DO NOTHING",
            [share["symbol"], share["name"], share["quantity"],
             share["cost_basis"], share["realized_gain"],
             share["received_dividend"]])
    cfg = FakeConfigManager(shares, opened_store=store, mode=mode,
                            acquisitions=acquisitions, exits=exits,
                            events=events)
    metrics = registry.build(cfg)
    return metrics, cfg


def _points(store, symbol="AAPL"):
    """Every stored price of a symbol, oldest first — the assertion surface."""
    return store.query(
        "SELECT ts, price_native FROM price_point WHERE symbol = ? ORDER BY ts",
        [symbol])


def _seed_prices(store, symbol, *instants, price=100.0):
    """Put a symbol's series where a test needs it to start from."""
    quotes.record_history(
        store, symbol, [{"timestamp": at, "price": price} for at in instants])


def _seed_up_to_now(store, symbol, oldest, price=100.0):
    """Seed a series from ``oldest`` **and** a point a minute old.

    The recent point is what makes the *forward* pass a no-op: its guard is "the
    newest point is under a day old", which is exactly the steady state a live
    writer keeps. Without it every backward-pass test would also exercise the
    forward one and count two fetches where it means to count one.
    """
    _seed_prices(store, symbol, oldest,
                 datetime.now(timezone.utc) - timedelta(minutes=1),
                 price=price)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Make every time.sleep in main a no-op so tests are fast/deterministic."""
    monkeypatch.setattr(backfill.time, "sleep", lambda *a, **k: None)


# ---------------------------------------------------------------------------
# Constructor
# ---------------------------------------------------------------------------

def test_constructor_reads_the_published_shares_and_opens_nothing(store):
    """No connection to establish since #700: the manager owns the store.

    The ``InfluxDBWriter`` argument is gone rather than swapped for a store
    one — there is a single store in a process, the manager already holds it
    *and* the mutex that keeps a write whole, and a second handle here would be
    a second answer to "which generation of the ledger is this job on".
    """
    metrics, cfg = _build_metrics([_valid_shares()], store)

    assert metrics.ctx.shares == [_valid_shares()]
    assert metrics.ctx.config_manager.store is store


# ---------------------------------------------------------------------------
# fetch_ticker_data
# ---------------------------------------------------------------------------

def test_fetch_ticker_data_success_and_mapping(store,
                                               fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker())

    last_quote, info = metrics['scrape'].fetch_ticker_data("AAPL")

    assert last_quote == 185.0
    assert info["currency"] == "USD"
    assert info["exchange"] == "NMS"
    assert info["quoteType"] == "EQUITY"
    assert info["dividendYield"] == pytest.approx(0.52)
    # peRatio maps to trailingPE when present
    assert info["peRatio"] == 28.5
    assert info["marketCap"] == 3_000_000_000_000
    # info is cached for backfill reuse
    assert metrics.ctx.info_cache["AAPL"] == info


def test_fetch_ticker_data_pe_ratio_falls_back_to_forward(store,
                                                          fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: fake_ticker(info={"trailingPE": None}))

    _, info = metrics['scrape'].fetch_ticker_data("AAPL")
    assert info["peRatio"] == 26.0  # forwardPE


def test_fetch_ticker_data_none_dividend_yield_preserved(
        store, fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: fake_ticker(info={"dividendYield": None}))

    _, info = metrics['scrape'].fetch_ticker_data("AAPL")
    assert info["dividendYield"] is None


def test_fetch_ticker_data_empty_history_returns_none(
        store, fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    empty = fake_ticker(history_df=pd.DataFrame())
    monkeypatch.setattr(market.yf, "Ticker", lambda s: empty)

    assert metrics['scrape'].fetch_ticker_data("AAPL") == (None, None)


def test_fetch_ticker_data_uses_last_non_nan_close(
        store, fake_ticker, monkeypatch):
    """Yahoo returns the most recent daily bar with a NaN close for a while
    after a session ends (the daily aggregate lags the intraday data). The fetch
    must fall back to the last row that actually has a close — and still cache
    ``.info`` — instead of bailing on ``(None, None)``; otherwise
    ``_ensure_share_info`` defers ALL backfill whenever the market is closed,
    defeating the missed-session gap-fill (#627)."""
    idx = pd.date_range("2024-01-02", periods=3, freq="D", tz=timezone.utc)
    df = pd.DataFrame(
        {
            "Open": [150.0, 151.0, 152.0],
            "High": [151.0, 152.0, 153.0],
            "Low": [149.0, 150.0, 151.0],
            "Close": [175.0, 176.52, float("nan")],  # last daily bar NaN
            "Volume": [1_000_000, 1_010_000, 1_020_000],
        },
        index=idx,
    )
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker(history_df=df))

    last_quote, info = metrics['scrape'].fetch_ticker_data("AAPL")

    # Last non-NaN close, not the NaN tail row.
    assert last_quote == pytest.approx(176.52)
    # .info is still resolved and cached so backfill can proceed while closed.
    assert info is not None
    assert metrics.ctx.info_cache["AAPL"] == info


def test_fetch_ticker_data_all_nan_close_returns_none(
        store, fake_ticker, monkeypatch):
    """A frame with no usable close at all is still rejected as no-data, so a
    NaN price never reaches InfluxDB."""
    idx = pd.date_range("2024-01-02", periods=2, freq="D", tz=timezone.utc)
    df = pd.DataFrame(
        {
            "Open": [150.0, 151.0],
            "High": [151.0, 152.0],
            "Low": [149.0, 150.0],
            "Close": [float("nan"), float("nan")],
            "Volume": [1_000_000, 1_010_000],
        },
        index=idx,
    )
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker(history_df=df))

    assert metrics['scrape'].fetch_ticker_data("AAPL") == (None, None)
    assert "AAPL" not in metrics.ctx.info_cache


def test_fetch_ticker_data_retries_after_rate_limit(
        store, fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    tickers = iter([_RaisingTicker(market.YFRateLimitError()), fake_ticker()])
    monkeypatch.setattr(market.yf, "Ticker", lambda s: next(tickers))

    last_quote, info = metrics['scrape'].fetch_ticker_data("AAPL")
    assert last_quote == 185.0
    assert info is not None


def test_fetch_ticker_data_exhausts_retries_returns_none(
        store, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: _RaisingTicker(market.YFRateLimitError()))

    assert metrics['scrape'].fetch_ticker_data("AAPL", max_retries=3) == (None, None)


def test_fetch_ticker_data_runtime_error_returns_none(
        store, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: _RaisingTicker(RuntimeError("kaboom")))

    assert metrics['scrape'].fetch_ticker_data("AAPL") == (None, None)


def test_fetch_ticker_data_connection_error_returns_none(
        store, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: _RaisingTicker(NewConnectionError(None, "no route")))

    assert metrics['scrape'].fetch_ticker_data("AAPL") == (None, None)


# ---------------------------------------------------------------------------
# scrape_held
# ---------------------------------------------------------------------------

def test_a_scrape_writes_one_price_point_and_refreshes_the_quote_row(
        store, fake_ticker, monkeypatch):
    """The whole of the scrape's write, asserted on the two tables it owns."""
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker())

    metrics['scrape'].scrape_held()

    assert [price for _, price in _points(store)] == [185.0]
    quote = quotes.read_quote(store, "AAPL")
    assert quote["currency"] == "USD"
    assert quote["exchange"] == "NMS"
    assert quote["quote_type"] == "EQUITY"
    # Stored as handed over: yfinance already says 0.52 for a 0,52 % yield.
    assert quote["dividend_yield"] == pytest.approx(0.52)
    assert quote["pe_ratio"] == 28.5
    assert quote["market_cap"] == 3_000_000_000_000
    # The ``latest`` maintenance rule ran in the same transaction.
    assert quote["last_price_native"] == 185.0
    assert quote["last_price_ts"] is not None


def test_a_symbol_held_in_two_accounts_is_written_once(
        store, fake_ticker, monkeypatch):
    """#700's structural decision, on the row.

    A market price belongs to no account, so two holdings of the same share are
    one observation. Writing it twice would inflate the series by the number of
    accounts and make every read of it pick between duplicates.
    """
    shares = [_valid_shares(), dict(_valid_shares(), account="pea")]
    metrics, _ = _build_metrics([_valid_shares()], store)
    metrics.ctx.config_manager._shares = shares
    store.execute("INSERT INTO account (id, label) VALUES "
                  "('pea', 'PEA')")
    store.execute(
        "INSERT INTO position (account, symbol, name, quantity, cost_basis,"
        "                      realized_gain, received_dividend) "
        "VALUES ('pea', 'AAPL', 'Apple', 4, 600.0, 0, 0)")
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker())

    metrics['scrape'].scrape_held()

    assert len(_points(store)) == 1


def test_a_missing_dividend_yield_is_stored_as_null_not_as_zero(
        store, fake_ticker, monkeypatch):
    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker",
                        lambda s: fake_ticker(info={"dividendYield": None}))

    metrics['scrape'].scrape_held()

    assert quotes.read_quote(store, "AAPL")["dividend_yield"] is None


def test_a_payload_that_names_no_unit_writes_no_unit_at_all(
        store, fake_ticker, monkeypatch):
    """The scrape's write, on a payload carrying none of the three text keys.

    Asserted on the **store** because that is where the defect lived (#845): the
    fetch fabricated a word for each of the three, two readers removed it and
    the translation towards these columns did not — so `symbol_quote.currency`
    could hold a string that is not a currency, `fx.normalise` handed it on as
    one, and the pair `UNDEFINEDEUR=X` was named. There is nothing to remove any
    more because there is nothing to make: an absent key is `NULL`, which is
    what a failed fetch has always written and what every reader downstream
    already answers.

    The price is written all the same. A quote is a number **and** a unit
    (#774), and the row without the second is exactly the state the carrying
    convention exists to render — a line the app cannot price, carried at its
    cost once its backfill is terminal, never a quote silently dropped.
    """
    def _bare_ticker(symbol):
        ticker = fake_ticker()
        # Not an override of the three keys: the payload does not **carry**
        # them, which is what the defaulting used to hide.
        ticker.info = {"marketState": "REGULAR"}
        return ticker

    metrics, _ = _build_metrics([_valid_shares()], store)
    monkeypatch.setattr(market.yf, "Ticker", _bare_ticker)

    metrics['scrape'].scrape_held()

    quote = quotes.read_quote(store, "AAPL")
    assert quote["currency"] is None
    assert quote["exchange"] is None
    assert quote["quote_type"] is None
    # The observation itself landed: the absent unit is not a lost price.
    assert [price for _, price in _points(store)] == [185.0]


def test_scrape_held_skips_write_when_fetch_fails(store, mocker):
    metrics, _ = _build_metrics([_valid_shares()], store)
    mocker.patch.object(metrics.ctx.market, "latest_quote", return_value=(None, None))

    metrics['scrape'].scrape_held()

    assert _points(store) == []


def test_a_write_error_on_one_symbol_does_not_abort_the_rest(
        store, fake_ticker, monkeypatch, mocker):
    shares = [_valid_shares("AAPL", "Apple"), _valid_shares("MSFT", "Microsoft")]
    metrics, _ = _build_metrics(shares, store)
    monkeypatch.setattr(market.yf, "Ticker", lambda s: fake_ticker())
    # The first symbol's write raises; the second must still be attempted.
    real = quotes.record_quote
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the store refused the write")
        return real(*args, **kwargs)

    mocker.patch.object(quotes, "record_quote", side_effect=flaky)

    metrics['scrape'].scrape_held()

    assert calls["n"] == 2
    assert [price for _, price in _points(store, "MSFT")] == [185.0]


# ---------------------------------------------------------------------------
# ingest
# ---------------------------------------------------------------------------

def test_ingest_updates_shares_when_valid_and_different(store):
    metrics, cfg = _build_metrics([_valid_shares("AAPL", "Apple")], store)
    new_shares = [_valid_shares("MSFT", "Microsoft")]
    cfg._shares = new_shares

    metrics['ingestion']()

    assert metrics.ctx.shares == new_shares


def test_ingest_keeps_previous_when_publication_fails(store):
    """A refused configuration never reaches this class.

    Since #658 the rejection happens in the manager, before publication, so
    ``ingest`` sees an exception rather than a bad share list — and the snapshot
    every reader holds is still the last valid one. The rejection itself is
    tested against the real manager in ``test_configuration_manager.py``.
    """
    original = [_valid_shares("AAPL", "Apple")]
    metrics, cfg = _build_metrics(original, store)
    cfg.raise_on_load = EventValidationError("row 4: SELL of 40 with 18 owned")

    metrics['ingestion']()

    assert metrics.ctx.shares == original


def test_ingest_swallows_exceptions(store):
    original = [_valid_shares("AAPL", "Apple")]
    metrics, cfg = _build_metrics(original, store)
    cfg.raise_on_load = True

    # Must not raise
    metrics['ingestion']()

    assert metrics.ctx.shares == original


# ---------------------------------------------------------------------------
# One snapshot per cycle (issue #658)
# ---------------------------------------------------------------------------

def test_shares_is_a_read_of_the_published_snapshot(store):
    """Not a copy: a republication is visible without anyone assigning it here.

    The second copy is what let scraping and backfill run on two different
    configurations for a cycle.
    """
    metrics, cfg = _build_metrics([_valid_shares("AAPL")], store)
    cfg._shares = [_valid_shares("MSFT", "Microsoft")]

    assert [s["symbol"] for s in metrics.ctx.shares] == ["MSFT"]


def test_backfill_takes_exactly_one_snapshot_for_the_whole_cycle(
        store, mocker):
    """Shares, events and accounts must come from the same generation.

    They used to be fetched one call at a time (``self.shares``, then
    ``load_accounts()``, then ``get_events()``, then ``get_first_acquisition_date()``
    per share), so a reload landing mid-cycle could pair this cycle's shares
    with the next cycle's events.
    """
    metrics, cfg = _build_metrics(
        [_valid_shares("AAPL"), _valid_shares("MSFT")], store,
        mode="events")
    spy = mocker.spy(cfg, "current")

    metrics['backfill']()

    assert spy.call_count == 1


def test_recompute_perf_reads_no_snapshot_at_all(
        store, mocker, sample_events):
    """The job takes no configuration argument any more (issue #707).

    Its inputs are the store and the clock: the snapshot it used to be handed
    existed so the *gate* and the recompute could not straddle a reload, and the
    gate is gone. Passing one now would tie the cache's freshness to the
    configuration's publication rhythm rather than to what the store holds.
    """
    metrics, cfg = _build_metrics([_valid_shares("AAPL")], store,
                                  mode="events",
                                  events=sample_events)
    recompute = mocker.patch.object(metrics['performance'], "update_account_metrics")
    published = mocker.spy(cfg, "current")

    metrics['performance']()

    recompute.assert_called_once_with()
    assert published.call_count == 0


# ---------------------------------------------------------------------------
# scrape
# ---------------------------------------------------------------------------

def test_scrape_returns_when_no_shares(store, mocker):
    metrics, cfg = _build_metrics([_valid_shares()], store)
    cfg._shares = []
    spy = mocker.spy(metrics['scrape'], "scrape_held")

    metrics['scrape'].scrape()

    spy.assert_not_called()
    assert _points(store) == []


# ---------------------------------------------------------------------------
# backfill
#
# Since #700 the unit is the **symbol**, not the (account, symbol) pair: the
# series it fills has no account dimension, so a share held in three accounts
# would otherwise fetch the same window from Yahoo three times a cycle.
# ---------------------------------------------------------------------------

def test_backfill_returns_when_no_shares(store, mocker):
    metrics, cfg = _build_metrics([_valid_shares()], store, mode="events")
    cfg._shares = []
    fetch = fake_history(mocker, metrics)

    metrics['backfill']()

    fetch.assert_not_called()
    assert _points(store) == []


def test_backfill_marks_complete_when_the_anchor_reaches_the_acquisition(store, mocker):
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired})
    metrics.ctx.backfill_chunk_days = 365
    # Stored history already predates the first BUY date.
    _seed_up_to_now(store, "AAPL", datetime(2024, 1, 10, tzinfo=timezone.utc))
    fetch = fake_history(mocker, metrics)

    metrics['backfill']()

    fetch.assert_not_called()
    expected = datetime(2024, 1, 15, 0, 0, 0, tzinfo=timezone.utc)
    # The watermark is per symbol since #700 — one series, one answer.
    assert metrics['backfill'].complete["AAPL"] == expected


def test_backfill_fetches_a_chunk_and_the_prices_land(store, mocker):
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired}, events=None)
    metrics.ctx.backfill_chunk_days = 365
    # Oldest stored point well after the first BUY -> a gap to fill.
    _seed_up_to_now(store, "AAPL", datetime(2024, 6, 1, tzinfo=timezone.utc))
    latest_before = quotes.read_quote(store, "AAPL")["last_price_ts"]
    canned = [{"timestamp": datetime(2024, 3, 1, tzinfo=timezone.utc),
               "price": 170.0}]
    fake_history(mocker, metrics, return_value=canned)

    metrics['backfill']()

    assert [price for _, price in _points(store)] == [170.0, 100.0, 100.0]
    # An older chunk leaves the ``latest`` row alone: the maintenance rule only
    # fires on a point at or after the one it already names.
    assert quotes.read_quote(store, "AAPL")["last_price_ts"] == latest_before


def test_a_symbol_held_in_two_accounts_is_backfilled_once(store, mocker):
    """The other half of #700's decision, on the job that costs the most.

    The backfill is the moment the app emits more requests than at any other
    time of its life. Fetching one window per *holding* would multiply that by
    the number of accounts, on a series that would then hold each point twice.
    """
    metrics, cfg = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": date(2024, 1, 15)})
    cfg._shares = [_valid_shares("AAPL", "Apple"),
                   dict(_valid_shares("AAPL", "Apple"), account="pea")]
    metrics.ctx.backfill_chunk_days = 365
    _seed_up_to_now(store, "AAPL", datetime(2024, 6, 1, tzinfo=timezone.utc))
    fetch = fake_history(mocker, metrics, return_value=[{"timestamp": datetime(2024, 3, 1, tzinfo=timezone.utc),
                       "price": 170.0}])

    metrics['backfill']()

    assert fetch.call_count == 1


def test_backfill_does_not_replay_the_ledger_at_all(store, mocker, sample_events):
    """The enrichment left with the shape it fed (issue #700).

    Every chunk used to be walked date by date so each point could be stamped
    with the position held that day, because a price point carried position
    fields. A market observation says nothing about who held what, so the replay
    the backfill used to run every cycle has no subject left.
    """
    from application import main as main_module
    acquired_on = {"AAPL": date(2024, 1, 15), "MSFT": date(2024, 2, 1)}
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple"), _valid_shares("MSFT", "Microsoft")],
        store, mode="events",
        acquisitions=acquired_on, events=sample_events)
    metrics.ctx.backfill_chunk_days = 365
    for symbol in ("AAPL", "MSFT"):
        _seed_up_to_now(store, symbol, datetime(2024, 6, 1, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[
        {"timestamp": datetime(2024, 3, 1, tzinfo=timezone.utc), "price": 170.0}])

    spy = mocker.spy(main_module.EventAggregator, "replay")
    metrics['backfill']()

    assert spy.call_count == 0


def test_a_sold_out_line_is_classified_by_the_backfill(
        store, mocker, monkeypatch, fake_ticker):
    """The hole #968 measured: the only writer of the classification is the scrape.

    And the scrape fetches a **held** symbol, when its market answers. A line
    sold out is never fetched again, so it stayed unclassified for ever — while
    it keeps its realised gain and its history in the portfolio — and a line
    bought on a Friday evening stayed unclassified until its market opened.

    The backfill walks every symbol *ever* held, on its own cadence and with no
    market to wait for, so it is the pass that fills them: one call per symbol,
    once, writing what the instrument is with no price claimed beside it.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple", quantity=0)], store, mode="events",
        acquisitions={"AAPL": date(2024, 1, 15)},
        exits={"AAPL": date(2024, 6, 4)})
    metrics.ctx.backfill_chunk_days = 365
    # Stored history already predates the first BUY: the backward pass is done,
    # so the only fetch left in the cycle is the classification one.
    _seed_up_to_now(store, "AAPL", datetime(2024, 1, 10, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[])
    asked = []

    def _ticker(symbol):
        asked.append(symbol)
        return fake_ticker(info={"sector": "Technology",
                                 "industry": "Consumer Electronics",
                                 "country": "United States"})

    monkeypatch.setattr(market.yf, "Ticker", _ticker)

    metrics['backfill']()

    row = quotes.read_quote(store, "AAPL")
    assert (row["sector"], row["industry"], row["country"]) == (
        "Technology", "Consumer Electronics", "United States")
    # No price claimed beside it: the series is where the seed left it.
    assert row["last_price_native"] == 100.0
    assert len(_points(store)) == 2

    # A sector changes about never, so the answer is kept: the next cycle asks
    # Yahoo nothing at all.
    metrics['backfill']()

    assert asked == ["AAPL"]


def test_a_row_carrying_half_a_classification_is_filled_rather_than_skipped(
        store, mocker, monkeypatch, fake_ticker):
    """Classified is all three columns, not the first one (issue #968).

    The reader is an allocation and it groups on the three together, so a row
    that names a sector and no country is as unusable as an empty one — and a
    guard reading the sector alone would leave it that way for ever, the pass
    never asking again.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple", quantity=0)], store, mode="events",
        acquisitions={"AAPL": date(2024, 1, 15)},
        exits={"AAPL": date(2024, 6, 4)})
    metrics.ctx.backfill_chunk_days = 365
    _seed_up_to_now(store, "AAPL", datetime(2024, 1, 10, tzinfo=timezone.utc))
    quotes.record_attributes(store, "AAPL", datetime(2024, 6, 4, tzinfo=timezone.utc),
                             {"sector": "Technology"})
    fake_history(mocker, metrics, return_value=[])
    monkeypatch.setattr(market.yf, "Ticker", lambda symbol: fake_ticker(
        info={"sector": "Technology", "industry": "Consumer Electronics",
              "country": "United States"}))

    metrics['backfill']()

    row = quotes.read_quote(store, "AAPL")
    assert (row["industry"], row["country"]) == (
        "Consumer Electronics", "United States")


def _sold_out_metrics(store, mocker):
    """AAPL sold out, its history already complete: only classify has work."""
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple", quantity=0)], store, mode="events",
        acquisitions={"AAPL": date(2024, 1, 15)},
        exits={"AAPL": date(2024, 6, 4)})
    metrics.ctx.backfill_chunk_days = 365
    _seed_up_to_now(store, "AAPL", datetime(2024, 1, 10, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[])
    return metrics


def test_a_classified_row_without_a_name_is_asked_again(
        store, mocker, monkeypatch, fake_ticker):
    """Classified is the three columns **and** Yahoo's name (#1386)."""
    metrics = _sold_out_metrics(store, mocker)
    quotes.record_attributes(
        store, "AAPL", datetime(2024, 6, 4, tzinfo=timezone.utc),
        {"sector": "Technology", "industry": "Consumer Electronics",
         "country": "United States"})
    monkeypatch.setattr(market.yf, "Ticker", lambda symbol: fake_ticker(
        info={"sector": "Technology", "industry": "Consumer Electronics",
              "country": "United States", "longName": "Apple Inc."}))

    metrics['backfill']()

    assert quotes.read_quote(store, "AAPL")["long_name"] == "Apple Inc."


def test_a_fund_still_gets_its_name_with_one_ask_per_turn(
        store, mocker, monkeypatch, fake_ticker):
    """Yahoo classifies a fund as nothing, and names it all the same (#1386)."""
    metrics = _sold_out_metrics(store, mocker)
    asked = []

    def _ticker(symbol):
        asked.append(symbol)
        return fake_ticker(info={"longName": "Amundi MSCI World"})

    monkeypatch.setattr(market.yf, "Ticker", _ticker)

    metrics['backfill']()
    metrics['backfill']()

    row = quotes.read_quote(store, "AAPL")
    assert row["long_name"] == "Amundi MSCI World"
    assert (row["sector"], row["industry"], row["country"]) == (None, None, None)
    assert asked == ["AAPL"]


def test_backfill_write_failure_does_not_abort_remaining_symbols(store, mocker):
    acquired_on = {"AAPL": date(2024, 1, 15), "MSFT": date(2024, 1, 15)}
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple"), _valid_shares("MSFT", "Microsoft")],
        store, mode="events", acquisitions=acquired_on, events=None)
    metrics.ctx.backfill_chunk_days = 365
    for symbol in ("AAPL", "MSFT"):
        _seed_up_to_now(store, symbol, datetime(2024, 6, 1, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[
        {"timestamp": datetime(2024, 3, 1, tzinfo=timezone.utc), "price": 170.0}])

    real = quotes.record_history
    calls = {"n": 0}

    def flaky(opened, symbol, points):
        calls["n"] += 1
        if symbol == "AAPL":
            raise RuntimeError("the store refused the write")
        return real(opened, symbol, points)

    mocker.patch.object(quotes, "record_history", side_effect=flaky)

    # Must not propagate the exception out of the per-symbol loop.
    metrics['backfill']()

    assert calls["n"] == 2
    assert [price for _, price in _points(store, "MSFT")] == [
        170.0, 100.0, 100.0]


# ---------------------------------------------------------------------------
# backfill — forward gap-fill pass (issue #627)
# ---------------------------------------------------------------------------

def test_backfill_forward_fills_recent_gap(store, mocker):
    """A session missed while down (old newest) is recovered by the forward pass,
    even when the backward pass is already complete — the two directions are
    independent."""
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired}, events=None)
    metrics.ctx.backfill_chunk_days = 365
    # Backward already complete -> only the forward pass should act.
    metrics['backfill'].complete["AAPL"] = datetime(2024, 1, 15, tzinfo=timezone.utc)
    anchor = datetime.now(timezone.utc) - timedelta(days=30)
    _seed_prices(store, "AAPL", anchor)
    recovered = anchor + timedelta(days=2)
    fake_history(mocker, metrics, return_value=[{"timestamp": recovered, "price": 175.0}])

    metrics['backfill']()

    assert [price for _, price in _points(store)] == [100.0, 175.0]
    # The forward chunk is newer than the anchor, so the maintenance rule moves
    # the ``latest`` row with it — the one case the backward chunk does not.
    assert quotes.read_quote(store, "AAPL")["last_price_native"] == 175.0


def test_a_sold_position_keeps_its_history_but_stops_chasing_the_present(
        store, mocker):
    """The two directions part company at the sale (#699, #672 D5).

    The backward pass still runs — the chart wants the history of a line the
    user held, and the watermark bounds it. The forward pass stops: it exists
    to catch a live writer up, that writer has just been removed, and its own
    no-op guard ("the newest point is under a day old") is the very thing the
    writer was keeping true — so left running it would refetch
    ``[newest → now]`` from Yahoo every day, forever.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("ALO", "Alstom", quantity=0)], store,
        mode="events", acquisitions={"ALO": date(2021, 10, 5)}, events=None)
    _seed_prices(store, "ALO", datetime(2022, 1, 1, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    assert metrics.ctx.recorder.backfill_of(
        "ALO", main.runtime_state.BACKWARD) is not None
    assert metrics.ctx.recorder.backfill_of(
        "ALO", main.runtime_state.FORWARD) is None


def test_backfill_forward_empty_window_writes_nothing(store, mocker):
    """A weekend/holiday gap: yfinance returns no rows for the forward window, so
    nothing is written (self-classifying, no calendar logic)."""
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired}, events=None)
    metrics.ctx.backfill_chunk_days = 365
    metrics['backfill'].complete["AAPL"] = datetime(2024, 1, 15, tzinfo=timezone.utc)
    _seed_prices(store, "AAPL", datetime.now(timezone.utc) - timedelta(days=30))
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    assert len(_points(store)) == 1


def test_backfill_forward_noop_when_series_empty(store, mocker):
    """No stored point yet: the forward pass has no anchor and the backward pass
    owns seeding the series, so no forward fetch happens."""
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired}, events=None)
    metrics.ctx.backfill_chunk_days = 365
    # The backward pass is out of the way: with nothing stored, `complete`
    # alone no longer keeps it from running (#1635).
    mocker.patch.object(metrics['backfill'], 'backward', return_value=0)
    fetch = fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    fetch.assert_not_called()
    assert _points(store) == []
    assert metrics.ctx.recorder.backfill_of(
        "AAPL", main.runtime_state.FORWARD).skipped == \
        main.runtime_state.SKIP_NO_SERIES


def test_backfill_runs_both_directions_in_one_cycle(store, mocker):
    """When both an older gap (backward) and a recent gap (forward) exist, a
    single cycle fills both for the same symbol."""
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired}, events=None)
    metrics.ctx.backfill_chunk_days = 365
    anchor = datetime.now(timezone.utc) - timedelta(days=30)
    _seed_prices(store, "AAPL", anchor)
    fetch = fake_history(mocker, metrics, return_value=[{"timestamp": anchor - timedelta(days=1),
                       "price": 170.0}])

    metrics['backfill']()

    # One fetch for the backward chunk, one for the forward chunk.
    assert fetch.call_count == 2
    # Backward pass never marked complete (the older gap remains open).
    assert "AAPL" not in metrics['backfill'].complete


def test_backfill_empty_window_marks_complete(store, mocker):
    acquired = date(2024, 1, 15)
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store,
        mode="events", acquisitions={"AAPL": acquired})
    metrics.ctx.backfill_chunk_days = 365
    # end_date=2024-03-01, chunk clamps start_date to the acquisition (2024-01-15).
    _seed_up_to_now(store, "AAPL", datetime(2024, 3, 1, tzinfo=timezone.utc))
    # Empty (but non-None) window: the fetch succeeded with no rows.
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    assert len(_points(store)) == 2
    expected = datetime(2024, 1, 15, 0, 0, 0, tzinfo=timezone.utc)
    assert metrics['backfill'].complete["AAPL"] == expected


# ---------------------------------------------------------------------------
# backfill — driven by the replay, over holding windows (issue #703)
# ---------------------------------------------------------------------------

def _window_recorder(metrics, mocker, prices=None):
    """Patch the fetch and remember every ``(start, end)`` it was asked for."""
    windows = []

    def fetch(symbol, start, end, **kwargs):
        windows.append((start, end))
        return [] if prices is None else prices(symbol, start, end)

    fake_history(mocker, metrics, side_effect=fetch)
    return windows


def test_a_share_bought_in_2020_and_sold_in_2022_is_reconstructed(store, mocker):
    """The permanent wrong figure #703 exists to fix.

    The backfill used to iterate over *current* positions, so a line bought in
    2020 and sold in 2022 had no reconstructed price at all and the account's
    ``xirr`` / ``twr_index`` were wrong **for ever** — not for the duration of
    the reconstruction. It is driven by the replay now: the set is the union
    over the whole timeline, and this symbol's window is its own holding period,
    ending at the sale rather than at today.
    """
    events = [
        Event(date(2020, 3, 2), EventType.BUY, "ALO", "Alstom",
              quantity=10, unit_price=30.0),
        Event(date(2022, 5, 4), EventType.SELL, "ALO", "Alstom",
              quantity=10, unit_price=25.0),
    ]
    metrics, _ = _build_metrics(
        [_valid_shares("ALO", "Alstom", quantity=0)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    windows = _window_recorder(
        metrics, mocker,
        prices=lambda s, start, end: [
            {"timestamp": start + timedelta(days=1), "price": 42.0}])

    for _ in range(4):
        metrics['backfill']()

    # The window is the holding period: it opens at the sale (the day after,
    # yfinance reading the end of a range as exclusive) and not at today, and it
    # closes on the first acquisition.
    assert windows[0][1].date() == date(2022, 5, 5)
    assert windows[-1][0].date() == date(2020, 3, 2)
    # Prices landed *inside* the period the owner held the line.
    stored = [ts.date() for ts, _ in _points(store, "ALO")]
    assert stored and all(date(2020, 3, 2) <= day <= date(2022, 5, 5)
                          for day in stored)
    assert metrics['backfill'].complete["ALO"] == datetime(
        2020, 3, 2, tzinfo=timezone.utc)


def test_the_published_progress_measures_the_holding_window_not_today(
        store, mocker):
    """The bar of a sold line is drawn against ``[acquisition, exit]``.

    #703 gave every symbol a window bounded above by its last exit, and the
    progress ``/api/runtime`` publishes has to divide by *that* span. Measured
    against *now*, the same ALO — bought 2020-03-02, sold 2022-05-04, one chunk
    of its three walked down — reports **0,82** where it has covered **0,46**,
    and the older the sale the wider the gap. The ceiling therefore rides on the
    record: it is what the reader would otherwise have to invent.
    """
    events = [
        Event(date(2020, 3, 2), EventType.BUY, "ALO", "Alstom",
              quantity=10, unit_price=30.0),
        Event(date(2022, 5, 4), EventType.SELL, "ALO", "Alstom",
              quantity=10, unit_price=25.0),
    ]
    metrics, _ = _build_metrics(
        [_valid_shares("ALO", "Alstom", quantity=0)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    _window_recorder(
        metrics, mocker,
        prices=lambda s, start, end: [
            {"timestamp": start + timedelta(days=1), "price": 42.0}])

    # Two cycles: the first seeds the series, the second observes an ``oldest``.
    metrics['backfill']()
    metrics['backfill']()

    record = metrics.ctx.recorder.backfill_of("ALO", main.runtime_state.BACKWARD)
    assert record.ceiling.date() == date(2022, 5, 5)

    now = datetime(2026, 8, 10, tzinfo=timezone.utc)
    progress = runtime_view.backfill_progress(
        record, main.runtime_state.BACKWARD, now)
    assert progress.ratio == pytest.approx(0.458, abs=0.01)
    # What the pass would have reported measured against today.
    assert (now - record.oldest) / (now - record.target) == pytest.approx(
        0.817, abs=0.01)


def test_the_backfill_takes_the_whole_timeline_and_the_scrape_only_holdings(
        store, mocker):
    """The first place the two sets part company (spec #695 § 7).

    *What do we poll live* and *whose history do we need* stop being the same
    question the moment a position can close.
    """
    events = [
        Event(date(2021, 2, 1), EventType.BUY, "ALO", "Alstom",
              quantity=10, unit_price=30.0),
        Event(date(2022, 2, 1), EventType.SELL, "ALO", "Alstom",
              quantity=10, unit_price=35.0),
        Event(date(2023, 2, 1), EventType.BUY, "AAPL", "Apple",
              quantity=4, unit_price=150.0),
    ]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple", quantity=4),
         _valid_shares("ALO", "Alstom", quantity=0)],
        store, mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    windows = _window_recorder(metrics, mocker)

    metrics['backfill']()

    backward = {
        symbol for symbol in ("AAPL", "ALO")
        if metrics.ctx.recorder.backfill_of(
            symbol, main.runtime_state.BACKWARD) is not None
    }
    assert backward == {"AAPL", "ALO"}
    assert len(windows) == 2
    # And the scrape keeps its own set, filtered on ``quantity``.
    assert metrics['scrape'].held_symbols() == {"AAPL"}


def test_a_mute_symbol_walks_back_to_its_acquisition_and_stops_asking(
        store, mocker):
    """The silent infinite loop, closed (issue #703).

    A delisted symbol stores no point, so an anchor read off the *series* never
    moves: the stop condition is never reached and the same window is asked of
    Yahoo every 60 s, for ever. Neither guard catches it — an empty return is
    classified as a gap and not a failure, deliberately (#606), so the
    consecutive-failure counter stays at zero too.

    With the anchor being the oldest window **tried**, it walks back one chunk
    per cycle, reaches its acquisition with **zero point**, and stops walking.

    What it reaches is no longer ``complete`` (#1635): not one price under that
    name is a failure, and the back-off is what keeps the loop closed.
    """
    acquired = (datetime.now(timezone.utc) - timedelta(days=1125)).date()
    events = [Event(acquired, EventType.BUY, "DEAD", "Delisted Co",
                    quantity=5, unit_price=10.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("DEAD", "Delisted Co", quantity=5)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    fetch = fake_history(mocker, metrics, return_value=[])

    for _ in range(10):
        metrics['backfill']()

    # 1125 days over 365-day chunks: four windows, then the wait of a failure.
    assert fetch.call_count == 4
    assert _points(store, "DEAD") == []
    record = metrics.ctx.recorder.backfill_of("DEAD", main.runtime_state.BACKWARD)
    assert (record.terminal, record.failed, record.failures) == (None, True, 1)
    assert "DEAD" not in metrics['backfill'].complete


def test_the_anchor_is_persisted_so_a_restart_does_not_start_asking_again(
        store, mocker):
    """The one named exception to *watermarks stay derived* (spec #695 § 4).

    The argument for deriving a watermark is that it recomputes itself from the
    rows — which is exactly what a symbol with no rows cannot do. So this one is
    written on ``symbol_quote``, by the module that owns the row, and a process
    that restarts mid-reconstruction resumes where it left off.

    A symbol that arrived with nothing stored is asked **one** window again,
    the one on its acquisition, and not the four it walked (#1635): the restart
    forgot the failure, and the store is what says there was one.
    """
    acquired = (datetime.now(timezone.utc) - timedelta(days=1125)).date()
    events = [Event(acquired, EventType.BUY, "DEAD", "Delisted Co",
                    quantity=5, unit_price=10.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("DEAD", "Delisted Co", quantity=5)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    fake_history(mocker, metrics, return_value=[])

    for _ in range(4):
        metrics['backfill']()

    assert quotes.oldest_window_tried(store, "DEAD") == acquired

    # A fresh process over the same store: no in-memory watermark at all.
    revived, _ = _build_metrics(
        [_valid_shares("DEAD", "Delisted Co", quantity=5)], store,
        mode="events", events=events)
    revived.ctx.backfill_chunk_days = 365
    again = fake_history(mocker, revived, return_value=[])

    revived['backfill']()
    revived['backfill']()

    (_, start, end), _ = again.call_args
    assert again.call_count == 1
    assert (start.date(), end.date()) == (acquired, acquired + timedelta(days=365))
    record = revived.ctx.recorder.backfill_of("DEAD", main.runtime_state.BACKWARD)
    assert (record.terminal, record.failed) == (None, True)


def test_a_failed_fetch_leaves_the_anchor_where_it_was(store, mocker):
    """*Tried* means the fetch completed, empty or not.

    A failure has attempted nothing the app is entitled to skip: persisting it
    would let one Yahoo hiccup erase a year of history the pass never comes back
    to, and the backward pass has no second chance at a window it walked past.
    """
    events = [Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    fake_history(mocker, metrics, return_value=None)

    metrics['backfill']()

    assert quotes.oldest_window_tried(store, "AAPL") is None


def test_the_backward_pass_never_reaches_into_the_stored_series(store, mocker):
    """The geometry ``price_point`` has instead of a uniqueness key.

    The backward pass works strictly before the oldest stored point and the
    forward one only starts past a day of anchor, so a range writer that deletes
    its own span then inserts cannot lose a point another pass owns.
    """
    events = [Event(date(2020, 1, 6), EventType.BUY, "AAPL", "Apple",
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    _seed_up_to_now(store, "AAPL", datetime(2023, 6, 1, tzinfo=timezone.utc))
    windows = _window_recorder(metrics, mocker)

    for _ in range(3):
        metrics['backfill']()

    oldest = quotes.oldest_ts(store, "AAPL")
    assert windows
    assert all(end <= oldest for _, end in windows)


def test_the_forward_pass_fills_the_gap_of_a_position_bought_back(
        store, mocker):
    """Free, and it only needed the symbol to be in the backfill's set (#695 § 7).

    Sold, then bought back nine months later: nothing was written in between
    because there was no live writer, so the forward pass's anchor is nine
    months old, the window is sized, and one chunk lands per cycle. It stays a
    no-op while the anchor is under a day old — the live writer's own steady
    state.
    """
    events = [
        Event(date(2022, 1, 10), EventType.BUY, "AAPL", "Apple",
              quantity=10, unit_price=150.0),
        Event(date(2023, 1, 10), EventType.SELL, "AAPL", "Apple",
              quantity=10, unit_price=160.0),
        Event(date(2023, 10, 10), EventType.BUY, "AAPL", "Apple",
              quantity=5, unit_price=170.0),
    ]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple", quantity=5)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    # Backward already done, so only the forward pass can act.
    metrics['backfill'].complete["AAPL"] = datetime(
        2022, 1, 10, tzinfo=timezone.utc)
    anchor = datetime.now(timezone.utc) - timedelta(days=270)
    _seed_prices(store, "AAPL", anchor)
    recovered = anchor + timedelta(days=2)
    fake_history(mocker, metrics, return_value=[{"timestamp": recovered, "price": 175.0}])

    metrics['backfill']()

    assert [price for _, price in _points(store)] == [100.0, 175.0]
    record = metrics.ctx.recorder.backfill_of("AAPL", main.runtime_state.FORWARD)
    assert record.written == 1

    # And the no-op guard is intact: a point a minute old sizes no window.
    _seed_prices(store, "AAPL", datetime.now(timezone.utc) - timedelta(minutes=1))
    metrics['backfill']()

    assert metrics.ctx.recorder.backfill_of(
        "AAPL", main.runtime_state.FORWARD).skipped == \
        main.runtime_state.SKIP_TOO_RECENT


# ---------------------------------------------------------------------------
# The forward pass's persisted anchor (issue #854)
# ---------------------------------------------------------------------------

def _held_since(store, symbol, acquired, seeded):
    """A held line whose backward pass is already terminal, so only forward acts.

    The oldest stored point *is* the first acquisition, so ``backward_anchor``
    reaches the target on the first cycle and returns without fetching — the
    same state ``_backfill_complete`` names, reached through the store rather
    than poked into memory.
    """
    events = [Event(acquired, EventType.BUY, symbol, symbol,
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares(symbol, symbol, quantity=10)], store,
        mode="events", events=events)
    _seed_prices(store, symbol, seeded)
    return metrics


def test_a_shut_market_is_asked_once_a_day_and_not_once_a_cycle(store, mocker):
    """The weekend, which is every weekend (issue #854).

    The live scrape writes nothing while a market is shut, so ``newest_ts``
    stays at Friday's last point and, from a day after it until Monday's open,
    ``forward_backfill_window`` sizes a window on **every** cycle. The answer is
    ``[]`` — it is a weekend — and an empty answer is a gap and not a failure
    (#606), so nothing backs off and, with nothing persisted, the next cycle
    60 s later asks for the very same window. That is a few hundred requests per
    symbol per weekend, for rows that cannot exist, and the door Yahoo shuts on
    the app afterwards never presents itself as one.

    Note the assertion is on the **count** and on the window's *start*: the end
    of the window travels with ``now``, so two cycles a day apart do not ask the
    same window — they ask from the same place.
    """
    friday = datetime(2024, 3, 1, 16, 0, tzinfo=timezone.utc)
    metrics = _held_since(store, "AAPL", date(2024, 3, 1), friday)
    windows = _window_recorder(metrics, mocker)

    for day in (2, 3):
        for hour in (0, 6, 12, 18, 23):
            metrics['backfill'](datetime(2024, 3, day, hour, 30,
                                      tzinfo=timezone.utc))

    # Ten cycles across two shut days: one fetch each, not one per cycle.
    assert len(windows) == 2
    assert [start for start, _ in windows] == [
        friday, datetime(2024, 3, 2, tzinfo=timezone.utc)]
    assert quotes.newest_window_tried(store, "AAPL") == date(2024, 3, 3)


def test_a_held_symbol_yahoo_stopped_answering_about_stops_being_asked(
        store, mocker):
    """The unbounded case, and it is ADR-0009's word for word on the other pass.

    A security delisted but still held never advances ``newest_ts``, so an
    anchor read off the series is pinned for the life of the process. With the
    window **tried** persisted, the pass walks forward one chunk per cycle,
    reaches the day the "under a day old" guard covers, and stops asking.
    """
    now = datetime(2024, 6, 3, 12, 0, tzinfo=timezone.utc)
    metrics = _held_since(store, "DEAD", date(2024, 2, 4),
                          datetime(2024, 2, 4, 12, 0, tzinfo=timezone.utc))
    metrics.ctx.backfill_chunk_days = 30
    fetch = fake_history(mocker, metrics, return_value=[])

    for _ in range(20):
        metrics['backfill'](now)

    # 120 days over 30-day chunks: four windows, then nothing, for ever.
    assert fetch.call_count == 4
    # And not one row came back, which is the whole of the symbol being mute.
    assert len(_points(store, "DEAD")) == 1
    assert quotes.newest_window_tried(store, "DEAD") == date(2024, 6, 3)
    assert metrics.ctx.recorder.backfill_of(
        "DEAD", main.runtime_state.FORWARD).skipped == \
        main.runtime_state.SKIP_TOO_RECENT


def test_the_forward_anchor_survives_the_process_that_wrote_it(store, mocker):
    """Asserted on the store, because the store is the point.

    An anchor kept in a dict is one a restart erases, and a restart is exactly
    what the weekend gives it — the pass would come back on Sunday morning and
    ask Saturday's window all over again.
    """
    friday = datetime(2024, 3, 1, 16, 0, tzinfo=timezone.utc)
    metrics = _held_since(store, "AAPL", date(2024, 3, 1), friday)
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill'](datetime(2024, 3, 2, 18, 0, tzinfo=timezone.utc))
    assert quotes.newest_window_tried(store, "AAPL") == date(2024, 3, 2)

    # A fresh process over the same store: no in-memory watermark at all.
    revived = _held_since(store, "AAPL", date(2024, 3, 1), friday)
    again = fake_history(mocker, revived, return_value=[])

    revived['backfill'](datetime(2024, 3, 2, 23, 0, tzinfo=timezone.utc))

    again.assert_not_called()
    assert revived.ctx.recorder.backfill_of(
        "AAPL", main.runtime_state.FORWARD).skipped == \
        main.runtime_state.SKIP_TOO_RECENT


def test_neither_a_failed_fetch_nor_a_failed_write_moves_the_forward_anchor(
        store, mocker):
    """*Tried* means the window was fetched **and** landed.

    A failure has attempted nothing the app is entitled to skip: persisting it
    would let one Yahoo hiccup — or one store that refused the write — make the
    pass walk past a session it never got, and the forward pass has no second
    chance at a window it has stepped over.
    """
    friday = datetime(2024, 3, 1, 16, 0, tzinfo=timezone.utc)
    saturday = datetime(2024, 3, 2, 18, 0, tzinfo=timezone.utc)
    metrics = _held_since(store, "AAPL", date(2024, 3, 1), friday)

    fake_history(mocker, metrics, return_value=None)
    metrics['backfill'](saturday)
    assert quotes.newest_window_tried(store, "AAPL") is None

    # Fetched, but nothing of it reached the store (#853).
    mocker.patch.object(
        metrics['backfill'], "fetch_and_store",
        return_value=([{"timestamp": saturday, "price": 175.0}], None))
    metrics['backfill'](saturday)
    assert quotes.newest_window_tried(store, "AAPL") is None


# ---------------------------------------------------------------------------
# A failing history fetch backs off, and the backward pass gives up counting (#1288)
# ---------------------------------------------------------------------------

_T0 = datetime.now(timezone.utc)
_ACQUIRED = datetime(2020, 1, 15, tzinfo=timezone.utc)


def _failing_history(store, mocker, symbols=("AAPL",)):
    """A held line whose backward pass has a long way to go, and a provider that answers ``None``."""
    events = [Event(_ACQUIRED.date(), EventType.BUY, symbol, symbol,
                    quantity=10, unit_price=150.0) for symbol in symbols]
    metrics, _ = _build_metrics(
        [_valid_shares(symbol, symbol, quantity=10) for symbol in symbols],
        store, mode="events", events=events)
    metrics.ctx.regular_interval = 120
    for symbol in symbols:
        _seed_up_to_now(store, symbol, datetime(2024, 1, 10, tzinfo=timezone.utc))
    return metrics, fake_history(mocker, metrics, return_value=None)


def _fetch_instants(metrics, fetch, seconds):
    """The offsets at which stepping ``now`` by hand actually reaches the provider."""
    reached = []
    for second in seconds:
        before = fetch.call_count
        metrics['backfill'](_T0 + timedelta(seconds=second))
        if fetch.call_count > before:
            reached.append(second)
    return reached


def test_a_failing_backward_fetch_backs_off_then_stops_counting_toward_the_reconstruction(
        store, mocker):
    metrics, fetch = _failing_history(store, mocker)

    reached = _fetch_instants(metrics, fetch, range(0, 7801, 60))

    assert reached == [0, 120, 240, 360, 600, 1080, 2040, 3960, 7800]
    record = metrics.ctx.recorder.backfill_of("AAPL", runtime_state.BACKWARD)
    assert (record.terminal, record.failed, record.failures) == (
        runtime_state.TERMINAL_UNREACHABLE, True, 9)
    assert metrics['backfill'].unreachable["AAPL"] == _ACQUIRED
    assert metrics['ingestion'].reconstruction_state() == (1, 1)


def test_the_wait_after_each_backward_failure_is_the_617_formula(store, mocker):
    metrics, fetch = _failing_history(store, mocker)

    for failures in range(1, 12):
        at = _T0 + timedelta(days=failures)
        metrics['backfill'].backward_retry_at.clear()
        metrics['backfill'](at)
        waited = metrics['backfill'].backward_retry_at["AAPL"] - at
        assert waited.total_seconds() == pytest.approx(
            scheduling.backoff_delay(120, failures))
    assert waited.total_seconds() > scheduling.backoff_delay(120, 9)


def test_one_complete_and_one_unreachable_series_settle_the_reconstruction(
        store, mocker):
    metrics, fetch = _failing_history(store, mocker, symbols=("AAPL", "MSFT"))
    metrics['backfill'].complete["MSFT"] = _ACQUIRED
    assert metrics['ingestion'].reconstruction_state() == (1, 2)

    _fetch_instants(metrics, fetch, range(0, 7801, 60))

    assert metrics['ingestion'].reconstruction_state() == (2, 2)


def test_a_fetch_that_lands_after_the_give_up_brings_the_symbol_back(store, mocker):
    metrics, fetch = _failing_history(store, mocker)
    _fetch_instants(metrics, fetch, range(0, 7801, 60))
    assert metrics['backfill'].unreachable

    fetch.return_value = [
        {"timestamp": datetime(2024, 1, 5, tzinfo=timezone.utc), "price": 90.0}]
    metrics['backfill'](_T0 + timedelta(days=2))

    record = metrics.ctx.recorder.backfill_of("AAPL", runtime_state.BACKWARD)
    assert (record.terminal, record.failures) == (None, 0)
    assert "AAPL" not in metrics['backfill'].backward_retry_at
    assert "AAPL" not in metrics['backfill'].unreachable
    assert metrics['ingestion'].reconstruction_state() == (0, 1)


def test_a_failed_store_write_backs_off_and_counts_toward_the_give_up(
        store, mocker):
    metrics, _ = _failing_history(store, mocker)
    mocker.patch.object(
        metrics['backfill'], "fetch_and_store",
        return_value=([{"timestamp": _T0, "price": 175.0}], None))

    reached = []
    for second in range(0, 7801, 60):
        before = metrics['backfill'].fetch_and_store.call_count
        metrics['backfill'](_T0 + timedelta(seconds=second))
        if metrics['backfill'].fetch_and_store.call_count > before:
            reached.append(second)

    assert reached == [0, 120, 240, 360, 600, 1080, 2040, 3960, 7800]
    record = metrics.ctx.recorder.backfill_of("AAPL", runtime_state.BACKWARD)
    assert record.terminal == runtime_state.TERMINAL_UNREACHABLE


# ---------------------------------------------------------------------------
# A ticker the market does not know is a failure, not `complete` (#1635)
#
# A BUY of `ZZQX.PA` answered every window empty, the walk reached the
# acquisition, and the record read `complete` with nothing stored. Nothing in
# the app said a word: no error, no advisory, a silent bell.
# ---------------------------------------------------------------------------

def _unknown_ticker(store, mocker, symbol="ZZQX.PA"):
    """A held line bought three weeks ago, one chunk wide, and a provider that answers it empty."""
    # Process memory, and a test before this one may have given the symbol up.
    quotes.take_back(symbol)
    events = [Event((_T0 - timedelta(days=20)).date(), EventType.BUY, symbol,
                    "Mistyped", quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares(symbol, "Mistyped", quantity=10)], store,
        mode="events", events=events)
    metrics.ctx.regular_interval = 120
    metrics.ctx.backfill_chunk_days = 365
    return metrics, fake_history(mocker, metrics, return_value=[])


def _backward(metrics, symbol="ZZQX.PA"):
    return metrics.ctx.recorder.backfill_of(symbol, runtime_state.BACKWARD)


def test_a_ticker_the_market_does_not_know_is_a_failure_the_app_says(
        store, mocker):
    """One cycle, and the three places that were silent all name the symbol."""
    metrics, _ = _unknown_ticker(store, mocker)

    metrics['backfill'](_T0)

    record = _backward(metrics)
    assert (record.terminal, record.failed, record.failures) == (None, True, 1)
    assert "ZZQX.PA" not in metrics['backfill'].complete

    # The bell, by the rule it already had: asked, and not one price.
    raised = [one.key for one in advisories.listing(
        store, _T0, register=advisories.REGISTER_USER,
        recorder=metrics.ctx.recorder)]
    assert "no_price:ZZQX.PA" in raised

    # The System page and the agent's `get_system_status` read this list.
    shares = metrics.ctx.config_manager.current().shares
    scrape, backfilled = metrics.ctx.recorder.records_for(shares)
    error, = runtime_view.build_errors(
        runtime_view.build_symbols(shares, scrape, backfilled, {}, _T0),
        None, None)
    assert (error['source'], error['key']) == ('backfill:backward', "ZZQX.PA")
    assert "knows no price for ZZQX.PA" in error['message']
    assert "check the ticker" in error['message']


def test_the_unknown_ticker_backs_off_and_is_given_up_on_like_a_failed_fetch(
        store, mocker):
    """Each retry is a request, on #617's formula, and the ninth gives up (#1288)."""
    metrics, fetch = _unknown_ticker(store, mocker)

    reached = _fetch_instants(metrics, fetch, range(0, 7801, 60))

    assert reached == [0, 120, 240, 360, 600, 1080, 2040, 3960, 7800]
    record = _backward(metrics)
    assert (record.terminal, record.failed, record.failures) == (
        runtime_state.TERMINAL_UNREACHABLE, True, 9)
    assert "ZZQX.PA" in quotes.given_up()
    assert metrics['ingestion'].reconstruction_state() == (1, 1)


def test_a_price_that_finally_arrives_brings_the_unknown_ticker_back(
        store, mocker):
    metrics, fetch = _unknown_ticker(store, mocker)
    _fetch_instants(metrics, fetch, range(0, 7801, 60))

    fetch.return_value = [
        {"timestamp": _T0 - timedelta(days=5), "price": 90.0}]
    metrics['backfill'](_T0 + timedelta(days=2))

    record = _backward(metrics)
    assert (record.terminal, record.failures, record.written) == (None, 0, 1)
    assert "ZZQX.PA" not in metrics['backfill'].unreachable
    assert "ZZQX.PA" not in quotes.given_up()

    # Priced now, with the anchor already on the acquisition: the walk is over.
    metrics['backfill'](_T0 + timedelta(days=2, minutes=5))

    assert _backward(metrics).terminal == runtime_state.TERMINAL_COMPLETE


def test_the_retry_of_an_old_unknown_ticker_asks_its_own_first_days(
        store, mocker):
    """Past the hourly ceiling, the retry stops on it rather than skipping the target's days."""
    quotes.take_back("ZZQX.PA")
    acquired = (_T0 - timedelta(days=800)).date()
    metrics, _ = _build_metrics(
        [_valid_shares("ZZQX.PA", "Mistyped", quantity=10)], store,
        mode="events", events=[Event(acquired, EventType.BUY, "ZZQX.PA",
                                     "Mistyped", quantity=10, unit_price=1.0)])
    metrics.ctx.regular_interval = 120
    metrics.ctx.backfill_chunk_days = 365
    windows = _window_recorder(metrics, mocker)
    quotes.record_window_tried(store, "ZZQX.PA", acquired)

    metrics['backfill'](_T0)

    (start, end), = windows
    assert start.date() == acquired
    assert end <= _T0 - timedelta(days=scheduling.HOURLY_CEILING_DAYS - 1)
    assert _backward(metrics).failed


def test_a_fund_completed_unpriced_as_a_reference_is_decided_again_once_bought(
        store, mocker):
    metrics, fetch = _unknown_ticker(store, mocker)
    target = datetime.combine((_T0 - timedelta(days=20)).date(),
                              datetime.min.time(), tzinfo=timezone.utc)
    metrics['backfill'].complete["ZZQX.PA"] = target
    quotes.record_window_tried(store, "ZZQX.PA", target.date())

    metrics['backfill'](_T0)

    fetch.assert_called_once()
    assert _backward(metrics).failed


def test_a_priced_symbol_whose_earlier_window_is_empty_still_ends_complete(
        store, mocker):
    """Bought before the market quoted it: prices stored, nothing earlier.

    That is where a walk legitimately ends, and the only thing that tells it
    from a mistyped ticker is the series the store already holds.
    """
    metrics, fetch = _unknown_ticker(store, mocker, symbol="AAPL")
    _seed_up_to_now(store, "AAPL", _T0 - timedelta(days=5))

    metrics['backfill']()

    fetch.assert_called_once()
    record = _backward(metrics, "AAPL")
    assert (record.terminal, record.failed, record.failures) == (
        runtime_state.TERMINAL_COMPLETE, False, 0)
    assert not [one for one in advisories.listing(
        store, register=advisories.REGISTER_USER,
        recorder=metrics.ctx.recorder) if one.kind == advisories.NO_PRICE]


def test_a_line_bought_today_is_complete_before_anything_was_asked(
        store, mocker):
    """**The request is part of the fact.** No window, so nothing came back empty."""
    today = datetime.now(timezone.utc)
    events = [Event(today.date(), EventType.BUY, "ZZQX.PA", "Mistyped",
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("ZZQX.PA", "Mistyped", quantity=10)], store,
        mode="events", events=events)
    fetch = fake_history(mocker, metrics, return_value=[])

    metrics['backfill'](today)

    fetch.assert_not_called()
    record = _backward(metrics)
    assert (record.terminal, record.failed) == (
        runtime_state.TERMINAL_COMPLETE, False)


def test_a_followed_fund_nobody_bought_keeps_its_own_word_for_an_empty_series(
        store, mocker):
    """The Benchmark page already says *never priced* (#1510), and steps over it.

    Nothing would retry that record, so a failure there would stand for ever
    beside the advisory that names the same fact.
    """
    metrics, _ = _unknown_ticker(store, mocker, symbol="AAPL")
    _seed_up_to_now(store, "AAPL", _T0 - timedelta(days=5))
    _names_a_reference(store, "CW8.PA")

    metrics['backfill']()

    record = _backward(metrics, "CW8.PA")
    assert (record.terminal, record.failed) == (
        runtime_state.TERMINAL_COMPLETE, False)
    assert not quotes.backward_failed(store, "CW8.PA")


def test_a_failing_forward_fetch_backs_off_without_a_terminal_and_one_success_resets_it(
        store, mocker):
    friday = datetime(2024, 3, 1, 16, 0, tzinfo=timezone.utc)
    metrics = _held_since(store, "AAPL", date(2024, 3, 1), friday)
    metrics.ctx.regular_interval = 120
    fetch = fake_history(mocker, metrics, return_value=None)
    t0 = datetime(2024, 3, 4, 12, 0, tzinfo=timezone.utc)

    reached = []
    for second in range(0, 1081, 60):
        before = fetch.call_count
        metrics['backfill'](t0 + timedelta(seconds=second))
        if fetch.call_count > before:
            reached.append(second)

    assert reached == [0, 120, 240, 360, 600, 1080]
    record = metrics.ctx.recorder.backfill_of("AAPL", runtime_state.FORWARD)
    assert (record.failed, record.terminal, record.failures) == (True, None, 6)

    fetch.return_value = [{"timestamp": t0, "price": 175.0}]
    metrics['backfill'](t0 + timedelta(days=1))

    assert metrics.ctx.recorder.backfill_of(
        "AAPL", runtime_state.FORWARD).failures == 0
    assert "AAPL" not in metrics['backfill'].forward_retry_at


# ---------------------------------------------------------------------------
# The installation facts, and the one the reconstruction produces (issue #709)
# ---------------------------------------------------------------------------

def test_the_reconstruction_state_is_process_memory(store):
    """``_backfill_complete`` is where "this pass has reached its target" lives.

    No row says it: a symbol Yahoo answers nothing about ends with a completed
    pass and an empty series, so a count read off ``price_point`` would report a
    reconstruction that never finishes.
    """
    events = [
        Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
              quantity=10, unit_price=150.0),
        Event(date(2022, 1, 3), EventType.BUY, "MSFT", "Microsoft",
              quantity=5, unit_price=380.0),
    ]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple"), _valid_shares("MSFT", "Microsoft")],
        store, mode="events", events=events)

    assert metrics['ingestion'].reconstruction_state() == (0, 2)

    metrics['backfill'].complete["AAPL"] = datetime(2022, 1, 3, tzinfo=timezone.utc)
    assert metrics['ingestion'].reconstruction_state() == (1, 2)


def test_nothing_ever_held_is_an_observation_and_not_an_absence(store):
    """``(0, 0)``, never ``None``: *nothing to reconstruct* is an answer.

    ``None`` across this seam means ``UNOBSERVED`` — *this process cannot see
    the scheduler* — and a runtime that holds one always can. Answering it here
    made the two indistinguishable, and the installation fact read it as "do
    not touch": see the regression below.
    """
    metrics, _ = _build_metrics([], store, mode="events", events=[])

    assert metrics['ingestion'].reconstruction_state() == (0, 0)


def test_forgetting_every_import_takes_the_reconstruction_fact_with_it(
        store, mocker):
    """The notice cannot outlive the portfolio it describes.

    The composition the two halves used to make: a reconstruction is armed, the
    owner forgets every import, ``backfill_windows()`` empties — and because
    "nothing was ever held" was spelt ``None``, the installation fact read it as
    *unobservable* and left the row standing for ever, on an install that names
    no symbol at all. That is exactly the permanent noise #709 exists against.
    """
    acquired = (datetime.now(timezone.utc) - timedelta(days=800)).date()
    events = [Event(acquired, EventType.BUY, "DEAD", "Delisted Co",
                    quantity=5, unit_price=10.0)]
    metrics, config_manager = _build_metrics(
        [_valid_shares("DEAD", "Delisted Co", quantity=5)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()
    assert [row[0] for row in store.query("SELECT key FROM installation_fact")] == \
        [installation_facts.RECONSTRUCTION_RUNNING]

    # Every import forgotten: the ledger names nothing, so no symbol has a
    # holding window any more.
    config_manager._events = []
    config_manager._shares = []
    assert metrics.ctx.config_manager.current().backfill_windows() == {}
    assert metrics['ingestion'].reconstruction_state() == (0, 0)

    metrics['ingestion'].review_installation_facts()

    assert store.query("SELECT count(*) FROM installation_fact")[0][0] == 0


def test_a_running_reconstruction_is_advised_and_stands_down_when_it_ends(
        store, mocker):
    acquired = (datetime.now(timezone.utc) - timedelta(days=800)).date()
    events = [Event(acquired, EventType.BUY, "DEAD", "Delisted Co",
                    quantity=5, unit_price=10.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("DEAD", "Delisted Co", quantity=5)], store,
        mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    # A line the market did quote, lately: with not one price stored the empty
    # windows would be a failure and not the end of the walk (#1635).
    _seed_up_to_now(store, "DEAD",
                    datetime.now(timezone.utc) - timedelta(days=30))
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    assert [row[0] for row in store.query("SELECT key FROM installation_fact")] == \
        [installation_facts.RECONSTRUCTION_RUNNING]

    # Two chunks later the backward pass has reached its acquisition, and the
    # installation fact has no subject left.
    for _ in range(3):
        metrics['backfill']()

    assert store.query("SELECT count(*) FROM installation_fact")[0][0] == 0


def test_the_end_of_the_reconstruction_produces_the_assumed_currency_fact(
        store, mocker):
    """The one installation fact that is an event, born where the
    comparison first can be.

    At import time no symbol has been fetched, so the app does not know what a
    line is quoted in; the last backward pass reaching its first acquisition is
    the earliest instant at which it does.
    """
    store.execute(
        "INSERT INTO setting (key, value) VALUES ('base_currency', 'EUR') "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value")
    acquired = (datetime.now(timezone.utc) - timedelta(days=300)).date()
    events = [Event(acquired, EventType.BUY, "AAPL", "Apple",
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events", events=events)
    metrics.ctx.backfill_chunk_days = 365
    store.execute(
        "INSERT INTO event (id, date, event_type, account, symbol, quantity, "
        "                   unit_price) "
        "VALUES (1, ?, 'BUY', 'default', 'AAPL', 10, 150.0)", [acquired])
    quotes.record_quote(store, "AAPL", datetime.now(timezone.utc), 190.0,
                        attributes={"currency": "USD"})
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    keys = {row[0] for row in store.query("SELECT key FROM installation_fact")}
    assert installation_facts.ASSUMED_BASE_CURRENCY in keys
    # And it is produced once, however many cycles conclude the same way.
    metrics['backfill']()
    metrics['backfill']()
    assert store.query(
        "SELECT count(*) FROM installation_fact WHERE key = ?",
        [installation_facts.ASSUMED_BASE_CURRENCY])[0][0] == 1


def test_the_ingest_and_the_backfill_read_the_same_memory(store):
    """Both callers see all four sources, so neither drops what the other armed.

    The ingest is the *boot's* review — it runs before the first backfill cycle —
    and it reads ``_backfill_complete`` from the same object, so it arms the
    reconstruction installation fact rather than saying nothing about it.
    """
    events = [Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                    quantity=10, unit_price=150.0)]
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events", events=events)

    metrics['ingestion']()

    assert [row[0] for row in store.query("SELECT key FROM installation_fact")] == \
        [installation_facts.RECONSTRUCTION_RUNNING]

    metrics['backfill'].complete["AAPL"] = datetime(2022, 1, 3, tzinfo=timezone.utc)
    metrics['ingestion']()

    assert store.query("SELECT count(*) FROM installation_fact")[0][0] == 0


def test_a_store_failure_never_takes_a_job_with_the_facts(store, mocker):
    """A missed review costs one cycle; the next one re-observes from scratch."""
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events", events=[])
    mocker.patch.object(installation_facts, "refresh",
                        side_effect=RuntimeError("the file is gone"))

    metrics['ingestion'].review_installation_facts()  # must not raise


# ---------------------------------------------------------------------------
# The reference ticker: tracked without being held (issue #982)
#
# A symbol reaches the backfill by being named by an acquisition event. The
# reference has none — nobody bought it — so both things an event would have
# done for it have to be done here: its ``symbol`` row, and its place in the
# perimeter the cycle walks.
# ---------------------------------------------------------------------------

def _names_a_reference(store, symbol="CW8.PA"):
    """Name a reference ticker, through the write path the settings form uses."""
    settings_module.save(store, {"benchmark_symbols": [symbol]})


def _reference_row(store, symbol="CW8.PA"):
    """The security's declaration row — the one a quote's foreign key needs."""
    return store.query("SELECT symbol FROM symbol WHERE symbol = ?", [symbol])


def test_the_reference_is_declared_at_the_top_of_every_cycle(store, mocker):
    """Nothing else will ever declare it, and its first quote cannot wait.

    ``price_point`` and ``symbol_quote`` reference ``symbol(symbol)``, and the
    only writer of that row is the import path — which is driven by events. A
    symbol that is followed *because a setting names it* would therefore have
    every write of its series refused by the foreign key. The declaration is
    idempotent, so the second cycle, and a store restored from a backup that
    already carries the row, converge rather than aborting the cycle.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events",
        events=[Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                      quantity=10, unit_price=150.0)])
    _names_a_reference(store)
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()
    metrics['backfill']()

    assert _reference_row(store) == [("CW8.PA",)]


def test_a_reference_named_between_two_cycles_is_seen_by_the_next_one(store, mocker):
    """The dial's effect is ``next_cycle``, so the cycle is where it is read.

    The snapshot is a view of the **ledger**, cached on the ledger's stamp — a
    reference read off it would stay invisible until an event moved, which on a
    portfolio nobody is importing into is never. Naming a comparison and seeing
    nothing happen until the next import is the bug this shape avoids.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events",
        events=[Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                      quantity=10, unit_price=150.0)])
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()
    assert _reference_row(store) == []

    _names_a_reference(store)
    metrics['backfill']()

    assert _reference_row(store) == [("CW8.PA",)]


def test_a_reference_nobody_holds_is_still_walked_up_to_today(store, mocker):
    """The forward pass is what keeps a series current, and this one is current.

    ``advancing`` used to mean *held*, which is the right rule for a line whose
    live writer is the scrape: when the position goes, so does the writer, and
    the pass would refetch ``[newest → now]`` for ever. A reference has no live
    writer at all — the scrape only ever fetches what is held — so the backfill
    is the only thing that can advance it, and without this the comparison
    curve simply stops at the day it was first filled.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events",
        events=[Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                      quantity=10, unit_price=150.0)])
    _names_a_reference(store)
    # The row the cycle would declare anyway (see above), laid down here so the
    # series can be seeded: the forward pass resumes from a stored point.
    entries.declare_symbol(store, "CW8.PA")
    _seed_prices(store, "CW8.PA", datetime(2022, 1, 3, tzinfo=timezone.utc))
    windows = _window_recorder(metrics, mocker)

    metrics['backfill']()

    forward = metrics.ctx.recorder.backfill_of("CW8.PA", main.runtime_state.FORWARD)
    assert forward is not None and forward.skipped is None
    # And it asked Yahoo for the days since the series stops, not for nothing.
    assert any(end.date() >= datetime.now(timezone.utc).date() - timedelta(days=1)
               for start, end in windows)


def test_followed_references_download_one_at_a_time_in_click_order(
        store, mocker):
    """#1312: the first incomplete ETF is the only one walked backwards.

    A second one waits its turn, so the provider is asked for one history at a
    time, in the order the owner turned them on. The ready ones keep their
    forward pass, which is what keeps them current.
    """
    metrics, _ = _build_metrics(
        [_valid_shares("AAPL", "Apple")], store, mode="events",
        events=[Event(date(2022, 1, 3), EventType.BUY, "AAPL", "Apple",
                      quantity=10, unit_price=150.0)])
    settings_module.save(store, {"benchmark_symbols": ["CSPX.AS", "CW8.PA"]})
    walked = []
    fake_history(mocker, metrics, side_effect=lambda symbol, *_: walked.append(symbol) or [])

    metrics['backfill']()

    assert "CSPX.AS" in walked
    assert "CW8.PA" not in walked
    assert _reference_row(store, "CW8.PA") == []      # not even declared yet


def _three_held_and_a_late_reference(store, mocker, on_fetch=None, held=None):
    """Three held lines and a reference that sorts after all of them.

    Returns ``(metrics, visited)`` — ``visited`` lists the symbol of every fetch
    in order, and ``on_fetch(symbol)`` runs inside each one.
    """
    held = held or ["AAPL", "ACA.PA", "BNP.PA"]
    metrics, _ = _build_metrics(
        [_valid_shares(symbol, symbol) for symbol in held], store,
        mode="events",
        events=[Event(date(2022, 1, 3), EventType.BUY, symbol, symbol,
                      quantity=10, unit_price=150.0) for symbol in held])
    visited = []

    def fetch(symbol, start, end, **kwargs):
        visited.append(symbol)
        if on_fetch:
            on_fetch(symbol)
        return []

    fake_history(mocker, metrics, side_effect=fetch)
    return metrics, visited


def test_the_reference_is_fetched_before_any_held_symbol(store, mocker):
    """#1336: a fresh install walks 15 symbols for minutes; the reference is not one of the queue."""
    metrics, visited = _three_held_and_a_late_reference(store, mocker)
    _names_a_reference(store, "CW8.PA")

    metrics['backfill']()

    assert visited[0] == "CW8.PA"
    assert visited[1:4] == ["AAPL", "ACA.PA", "BNP.PA"]


def test_a_reference_named_mid_cycle_is_visited_next(store, mocker):
    """The setting is read again before each symbol, not once for the cycle."""
    metrics, visited = _three_held_and_a_late_reference(
        store, mocker,
        on_fetch=lambda symbol: symbol == "AAPL" and _names_a_reference(
            store, "CW8.PA"))

    metrics['backfill']()

    assert visited[:2] == ["AAPL", "CW8.PA"]
    assert _reference_row(store, "CW8.PA") == [("CW8.PA",)]
    assert visited.count("CW8.PA") == 1


def test_with_no_reference_the_held_symbols_keep_their_order(store, mocker):
    metrics, visited = _three_held_and_a_late_reference(store, mocker)

    metrics['backfill']()

    assert visited == ["AAPL", "ACA.PA", "BNP.PA"]


def test_a_held_reference_is_visited_once_per_cycle(store, mocker):
    metrics, visited = _three_held_and_a_late_reference(
        store, mocker, held=["AAPL", "CW8.PA", "MSFT"])
    _names_a_reference(store, "CW8.PA")

    metrics['backfill']()

    assert visited == ["CW8.PA", "AAPL", "MSFT"]


def test_a_reference_that_was_held_and_sold_keeps_its_own_first_day(store, mocker):
    """Two rules meet on one symbol, and each keeps the half it owns.

    Its acquisition date is a fact of the ledger, so the ledger's origin must
    not overwrite it — the backward pass still stops at the day it was bought.
    But it is named as the comparison, so it advances all the same, unlike the
    sold line above it which stops chasing the present. Read either rule as
    "held or tracked, pick one" and one of the two halves is lost.
    """
    acquired = date(2021, 10, 5)
    metrics, _ = _build_metrics(
        [_valid_shares("CW8.PA", "Amundi MSCI World", quantity=0)], store,
        mode="events", acquisitions={"CW8.PA": acquired},
        exits={"CW8.PA": date(2022, 6, 1)}, events=None)
    _names_a_reference(store)
    _seed_prices(store, "CW8.PA", datetime(2021, 10, 5, tzinfo=timezone.utc))
    fake_history(mocker, metrics, return_value=[])

    metrics['backfill']()

    assert metrics['backfill'].complete["CW8.PA"] == datetime(
        2021, 10, 5, tzinfo=timezone.utc)
    forward = metrics.ctx.recorder.backfill_of("CW8.PA", main.runtime_state.FORWARD)
    assert forward is not None and forward.skipped is None


def test_each_job_records_a_timed_pass_with_its_outcome(
        store, mocker, sample_events):
    """#1236: the façade times every pass; the classifier names its outcome."""
    metrics, _ = _build_metrics([_valid_shares("AAPL")], store,
                                mode="events", events=sample_events)
    mocker.patch.object(metrics['performance'], "update_account_metrics",
                        side_effect=RuntimeError("store gone"))
    mocker.patch.object(metrics['backfill'], "run")

    metrics['performance']()
    metrics['backfill']()

    history = metrics.ctx.recorder.history.read(datetime.now(timezone.utc), registry.history_jobs())
    perf = history['jobs']['performance']['passes'][0]
    assert perf['outcome'] == 'error'
    assert perf['error'] == 'store gone'
    assert perf['lines'][0]['message'].startswith('Failed to update account')
    assert history['jobs']['backfill']['passes'][0]['outcome'] == 'idle'


def test_a_raising_scrape_and_a_failed_replay_are_errors_in_the_history(
        store, mocker):
    """#1236: the scrape keeps a track per symbol; a failed replay is an error."""
    metrics, cfg = _build_metrics([_valid_shares("AAPL")], store)
    mocker.patch.object(metrics.ctx.market, "latest_quote",
                        side_effect=RuntimeError("yahoo down"))
    mocker.patch.object(cfg, "reload", side_effect=RuntimeError("bad ledger"))

    metrics['scrape']("AAPL")
    metrics['ingestion']()

    history = metrics.ctx.recorder.history.read(datetime.now(timezone.utc), registry.history_jobs())
    scrape = history['scrape']['AAPL']['passes'][0]
    assert scrape['outcome'] == 'error'
    assert scrape['error'] == 'RuntimeError: yahoo down'
    ingestion = history['jobs']['ingestion']['passes'][0]
    assert (ingestion['outcome'], ingestion['error']) == ('error', 'bad ledger')


def test_a_backfill_cycle_reads_only_the_passes_it_published(store, mocker):
    """A record older than the cycle is not this cycle's: it stays idle."""
    metrics, _ = _build_metrics([_valid_shares("AAPL")], store)
    metrics.ctx.recorder.record_backfill(runtime_state.BackfillRecord(
        symbol="AAPL", direction=runtime_state.BACKWARD,
        at=datetime.now(timezone.utc) - timedelta(minutes=5), failed=True))
    run = mocker.patch.object(metrics['backfill'], "run")

    metrics['backfill']()
    run.side_effect = lambda now=None: metrics.ctx.recorder.record_backfill(
        runtime_state.BackfillRecord(
            symbol="AAPL", direction=runtime_state.FORWARD,
            at=datetime.now(timezone.utc), failed=True, error="timeout"))
    metrics['backfill']()

    passes = metrics.ctx.recorder.history.read(
        datetime.now(timezone.utc), registry.history_jobs())['jobs']['backfill']['passes']
    assert [(one['outcome'], one['error']) for one in passes] == [
        ('error', 'timeout'), ('idle', None)]


def test_a_pass_that_ends_after_its_symbol_was_sold_leaves_no_track(
        store, mocker):
    """The reconciliation forgot it mid-pass; the pass's record must not revive it."""
    metrics, _ = _build_metrics([_valid_shares("AAPL")], store)
    mocker.patch.object(metrics.ctx.market, "latest_quote", return_value=(None, None))
    mocker.patch.object(metrics['scrape'], "held_symbols", return_value=set())

    metrics['scrape']("AAPL")

    assert metrics.ctx.recorder.history.read(
        datetime.now(timezone.utc), registry.history_jobs())['scrape'] == {}
