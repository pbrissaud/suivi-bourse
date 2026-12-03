"""Unit tests for main.ConfigurationManager.

These tests exercise ConfigurationManager in isolation:
  * the ledger stamp the snapshot is keyed on (the store's stamp, and no file
    at all)
  * the caching contract of the snapshot build (identity reuse, force reload,
    invalidation on file change)
  * the snapshot: first_acquisition_date / events
  * publication (issue #658): one immutable snapshot, validated before it is
    published, swapped by a single rebind — the null window and the split-brain

Every ConfigurationManager is built with ``config_dir=str(tmp_path)`` so
nothing ever touches the real ~/.config/SuiviBourse. No network, no real
InfluxDB, no yfinance.

There is **one loading path** since #711 — the event ledger — so no test here
selects a mode, and none can.

``seeded`` below is how a test that wants a populated ledger gets one.
"""

import threading
import time
from datetime import date

import pytest

from application import entries
from application import ledger
from application import main
from application.events.loader import EventLoader
from application.main import ConfigurationManager
from application.events.validator import EventValidationError


def seeded(config_dir, drop=None):
    """A manager over its own store, holding whatever ``drop`` contains.

    Which door wrote the rows is not this file's subject — every test below is
    about what a snapshot does with a ledger that is there.
    """
    cm = ConfigurationManager(config_dir=str(config_dir))
    if drop is not None:
        for path in sorted(drop.iterdir()):
            entries.create_many(cm.store, EventLoader(str(path)).load())
    return cm


def _correct_one_row(cm, symbol='AAPL', quantity=11.0):
    """Rewrite the ledger's first row of ``symbol``, as ``PATCH`` would.

    The gesture that replaced *re-drop the corrected file*: a
    correction addresses **one row by its key** now, whatever laid it down.
    """
    from application import ledger as ledger_module
    row = next(event for event in ledger_module.read_events(cm.store)
               if event.symbol == symbol)
    from dataclasses import replace
    entries.update(cm.store, row.id, replace(row, quantity=quantity))


# --------------------------------------------------------------------------- #
# the cache key: ledger.stamp
# --------------------------------------------------------------------------- #
def test_cache_key_reflects_the_ledger_not_the_files(tmp_path, events_dir):
    """The key fingerprints the **store** now (issue #697).

    Its subject moved with the truth. An mtime key described the files, which
    are no longer what a snapshot is built from — so a key that still named
    them would invalidate on a ``touch`` and miss a re-drop that changed
    content under an older timestamp.
    """
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()

    key = ledger.stamp(cm.store)
    assert key is not None
    assert str(events_dir / "2024.csv") not in key
    # And no file at all is named in it: the store alone decides whether a
    # published snapshot is stale.
    assert str(tmp_path) not in key


def test_cache_key_follows_the_rows_and_nothing_else(tmp_path, events_dir):
    """A rebuild that wrote nothing changes nothing; **one edited cell does**.

    The second half is what #816 makes load-bearing: a correction in place moves
    no count and no source, so a key built from either would republish the ledger
    as it was. It is built from the rows.
    """
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()
    key_before = ledger.stamp(cm.store)

    cm.reload()
    assert ledger.stamp(cm.store) == key_before

    _correct_one_row(cm)
    cm.reload()
    assert ledger.stamp(cm.store) != key_before


def test_cache_key_none_when_the_ledger_is_empty(tmp_path):
    """Nothing imported yields a None key."""
    cm = ConfigurationManager(config_dir=str(tmp_path))
    # Nothing was ever written to this store, so there is nothing to fingerprint.
    assert ledger.stamp(cm.store) is None


# --------------------------------------------------------------------------- #
# Caching contract of _load_from_store (real loader/validator/aggregator run)
# --------------------------------------------------------------------------- #
def test_events_load_produces_expected_shares(tmp_path, events_dir):
    """The real events pipeline runs and yields AAPL + MSFT shares."""
    cm = seeded(tmp_path, events_dir)

    shares = cm.load_shares()
    assert isinstance(shares, list)
    assert {s["symbol"] for s in shares} == {"AAPL", "MSFT"}


def test_second_load_returns_same_cached_object(tmp_path, events_dir):
    """A second load with no ledger change returns the identical cached object."""
    cm = seeded(tmp_path, events_dir)

    first = cm.load_shares()
    second = cm.load_shares()
    assert second is first


def test_force_reload_bypasses_cache(tmp_path, events_dir):
    """force=True re-runs the pipeline, returning a fresh (equal) object."""
    cm = seeded(tmp_path, events_dir)

    first = cm.load_shares()
    forced = cm.load_shares(force=True)
    assert forced is not first
    assert forced == first


def test_a_corrected_row_invalidates_the_cache(tmp_path, events_dir):
    """One row rewritten in place, and the next load rebuilds on it.

    This is *re-drop the corrected file* after #816: a typo is repaired where it
    is, so the cache has to notice a change that moves neither the row count nor
    anything about a source.
    """
    cm = seeded(tmp_path, events_dir)

    first = cm.load_shares()
    aapl_before = next(s for s in first if s["symbol"] == "AAPL")

    _correct_one_row(cm)

    second = cm.load_shares()
    assert second is not first
    aapl_after = next(s for s in second if s["symbol"] == "AAPL")
    # Corrected, not doubled: 10 BUY + 5 BUY + 1 GRANT - 3 SELL = 13 became 14.
    assert aapl_before["quantity"] == 13.0
    assert aapl_after["quantity"] == 14.0


# --------------------------------------------------------------------------- #
# current().first_acquisition_date
# --------------------------------------------------------------------------- #
def test_get_first_acquisition_date_earliest_acquisition(tmp_path, events_dir):
    """Returns the earliest acquisition date for a symbol (ignores later ones)."""
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()

    # AAPL has BUYs on 2024-01-15 and 2024-06-15 -> earliest is 2024-01-15.
    assert cm.current().first_acquisition_date("AAPL") == date(2024, 1, 15)
    assert cm.current().first_acquisition_date("MSFT") == date(2024, 2, 1)


def test_get_first_acquisition_date_none_for_absent_symbol(tmp_path, events_dir):
    """A symbol the ledger never acquired returns None."""
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()
    assert cm.current().first_acquisition_date("GOOG") is None


def test_a_grant_is_an_acquisition_and_opens_the_window(tmp_path):
    """``BUY`` **and** ``GRANT`` (issue #703).

    A granted share is held from the day it lands, so it has a history to
    reconstruct. Reading only ``BUY`` left a portfolio held entirely by grant
    with no backfill target at all — which is the state the retired ``no_buy``
    terminal was reporting rather than fixing.
    """
    events = tmp_path / "events"
    events.mkdir()
    (events / "grants.csv").write_text(
        "date,event_type,symbol,name,quantity,unit_price,fee,amount,notes\n"
        "2021-03-04,GRANT,GRT,Granted Co,10,,,,\n",
        encoding="utf-8")
    cm = seeded(tmp_path, events)
    cm.load_shares()

    assert cm.current().first_acquisition_date("GRT") == date(2021, 3, 4)


# --------------------------------------------------------------------------- #
# current().events
# --------------------------------------------------------------------------- #


def test_get_events_returns_cached_events(tmp_path, events_dir):
    """After an events load, get_events returns the published snapshot's events."""
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()

    assert len(cm.current().events) == 7  # matches the canonical events CSV in conftest


# --------------------------------------------------------------------------- #
# Publication: the snapshot is built off-line and published by one rebind
# (issue #658, design #653)
# --------------------------------------------------------------------------- #
def test_current_publishes_on_first_use_and_then_returns_the_same_object(tmp_path, events_dir):
    """The read path is one attribute read, so it must be stable between loads."""
    cm = seeded(tmp_path, events_dir)

    first = cm.current()
    assert first is cm.current()
    assert {s["symbol"] for s in first.shares} == {"AAPL", "MSFT"}
    assert len(first.events) == 7
    assert first.cache_key is not None


def test_snapshot_is_swapped_whole_when_the_ledger_changes(tmp_path, events_dir):
    """A reload replaces the snapshot; it never edits the published one."""
    cm = seeded(tmp_path, events_dir)

    before = cm.current()
    after = cm.reload(force=True)
    assert after is not before
    assert after.shares == before.shares
    # The old snapshot is untouched — whoever still holds it holds a whole,
    # coherent configuration.
    assert before.events is not after.events
    assert len(before.events) == 7


def test_a_reload_never_exposes_a_half_built_configuration(tmp_path, events_dir):
    """The null window: shares and events are published together or not at all.

    ``invalidate_cache()`` used to null the three cache fields *before*
    ``ingest()`` refilled them. A backfill cycle landing in that window read
    ``events = None``, so ``first_acquisition_date`` returned ``None`` and the whole
    backward pass was silently skipped for that cycle — no crash, no log. Here a
    reader hammers the read path while a writer rebuilds; every observation must
    be a complete configuration.
    """
    cm = seeded(tmp_path, events_dir)
    cm.current()  # first publication

    # Make the rebuild slow enough that the reader is guaranteed to observe the
    # window during which the candidate is being assembled.
    real_load = cm._load_from_store

    def slow_load(opened_store):
        time.sleep(0.005)
        return real_load(opened_store)

    cm._load_from_store = slow_load

    observations = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            snap = cm.current()
            observations.append(
                (len(snap.shares), snap.events,
                 snap.first_acquisition_date("AAPL")))

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for _ in range(20):
            cm.reload(force=True)
    finally:
        stop.set()
        thread.join(timeout=5)

    assert observations
    for share_count, events, first_acquisition in observations:
        assert share_count == 2
        assert events is not None and len(events) == 7
        assert first_acquisition == date(2024, 1, 15)


# --------------------------------------------------------------------------- #
# One published state: a rejected configuration changes nothing, anywhere
# --------------------------------------------------------------------------- #
def test_a_rejected_config_changes_nothing_anywhere(tmp_path, events_dir):
    """The split-brain, closed.

    The cache used to be written by the loader and validated afterwards by
    ``ingest()``, so a refused configuration was already sitting in it: scraping
    kept the old shares while **backfill and the performance recompute** read
    the very config the validator had just rejected. Everything fallible now
    happens on the candidate, before the rebind, so a rejected one is never
    published and there is nothing for anyone to read.

    The rejection is a refused *ledger* since #696 — the schema that checked the
    aggregated share list left with Cerberus — and the assertion is unchanged,
    because it was never about which check said no. Since #697 the refusal is
    reached with ``force``: the ledger's own fingerprint is what invalidates a
    snapshot now, and this test is about the rebind, not about the key.
    """
    cm = seeded(tmp_path, events_dir)
    published = cm.current()

    def _refuse(opened_store):
        raise EventValidationError("row 4: SELL of 40 with 18 owned")

    cm._load_from_store = _refuse

    with pytest.raises(EventValidationError):
        cm.reload(force=True)

    # Every read path — not just the one ingest() used to guard — still sees the
    # previous generation, and sees the *same* object.
    assert cm.current() is published


def test_nothing_is_published_when_the_first_build_fails(tmp_path):
    """A candidate that raises leaves ``_config`` untouched — here, at ``None``."""
    cm = ConfigurationManager(config_dir=str(tmp_path))

    def _refuse(opened_store):
        raise EventValidationError("row 2: unknown event_type")

    cm._load_from_store = _refuse

    with pytest.raises(EventValidationError):
        cm.reload()
    assert cm._config is None  # nothing was published


def test_an_empty_portfolio_is_not_a_rejection(tmp_path):
    """A fresh install runs on nothing rather than refusing to boot.

    An install starts life with an empty events/ directory — the app is
    expected to run, warn, and pick up the first file that lands. (What used to
    make this worth a test was ``schema.yaml``'s ``empty: False``, written for a
    hand-edited share list; the schema is gone and the property is not.)
    """
    (tmp_path / "events").mkdir()
    cm = ConfigurationManager(config_dir=str(tmp_path))

    snap = cm.current()
    assert snap.shares == []
    assert snap.events == []


# --------------------------------------------------------------------------- #
# current().tracked_windows: the reference ticker nobody bought (issue #982)
# --------------------------------------------------------------------------- #
def test_naming_no_reference_tracks_exactly_what_is_held(tmp_path, events_dir):
    """The perimeter only widens when something widens it.

    ``tracked_windows`` is what the backfill walks now, so a portfolio with no
    comparison must walk the same set it always did — and an unset dial reaches
    this method as the empty string as readily as as ``None`` (a blank field
    unsets it), so both have to mean *nothing named*.
    """
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()
    snapshot = cm.current()

    assert snapshot.tracked_windows() == snapshot.backfill_windows()
    assert snapshot.tracked_windows("") == snapshot.backfill_windows()


def test_a_named_reference_is_tracked_from_the_ledgers_first_day(tmp_path, events_dir):
    """The two curves are only comparable if they start on the same day.

    Nobody bought the reference, so it has no acquisition to start from and the
    day picked here is the ledger's own origin — deliberately the same
    expression ``perf_job`` sizes the portfolio curve with. Any other choice
    (today, a fixed horizon) plots a comparison whose first point is not the
    portfolio's first point.
    """
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()
    snapshot = cm.current()

    windows = snapshot.tracked_windows("CW8.PA")

    assert windows["CW8.PA"] == (min(e.date for e in snapshot.events), None)
    assert windows["CW8.PA"] == (date(2024, 1, 15), None)
    # And it is an addition, not a replacement: everything held is still walked.
    assert set(windows) == set(snapshot.backfill_windows()) | {"CW8.PA"}


def test_a_reference_that_is_also_held_keeps_its_acquisition_date(tmp_path, events_dir):
    """Owning your own benchmark must not rewrite when you bought it.

    The ledger's origin is a *stand-in* for an acquisition date, used only for a
    symbol that has none. MSFT here has one — 2024-02-01, two weeks after the
    ledger starts — and overwriting it with the origin would make the backfill
    reconstruct, and the position report, a holding from a day it was not held.
    """
    cm = seeded(tmp_path, events_dir)
    cm.load_shares()
    snapshot = cm.current()

    held_window = snapshot.backfill_windows()["MSFT"]

    assert held_window[0] == date(2024, 2, 1) != min(e.date for e in snapshot.events)
    assert snapshot.tracked_windows("MSFT") == snapshot.backfill_windows()
    assert snapshot.tracked_windows("MSFT")["MSFT"] == held_window


def test_an_empty_ledger_tracks_nothing_even_with_a_reference_named(tmp_path):
    """There is no first day to share, so there is no window to open.

    A reference named on a fresh install would otherwise be tracked from
    ``min()`` of nothing. It starts being tracked when the first event lands,
    which is also when there is something to compare it to.
    """
    (tmp_path / "events").mkdir()
    cm = ConfigurationManager(config_dir=str(tmp_path))
    snapshot = cm.current()

    assert snapshot.events == []
    assert snapshot.tracked_windows("CW8.PA") == {}
