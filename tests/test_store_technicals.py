"""The tracked technicals.json holds only current values; the chart series is a
git-ignored cache that DataStore rebuilds from price_history.csv."""

import json
from datetime import date, timedelta

from stock_analysis.data.store import SERIES_FILE, DataStore
from stock_analysis.data.technicals import compute_technicals
from stock_analysis.models.market_data import PriceBar


def _bars(n: int = 80) -> list[PriceBar]:
    start = date(2026, 1, 1)
    return [
        PriceBar(
            date=start + timedelta(days=i),
            open=100 + i,
            high=102 + i,
            low=99 + i,
            close=101 + i + (i % 3),
            volume=1_000_000 + 1_000 * i,
        )
        for i in range(n)
    ]


def _store_with_csv(tmp_path, bars):
    store = DataStore(str(tmp_path))
    d = tmp_path / "AAA"
    d.mkdir()
    store._write_bars(d / "price_history.csv", bars)
    return store, d


def test_save_keeps_the_series_out_of_the_tracked_file(tmp_path):
    bars = _bars()
    store, d = _store_with_csv(tmp_path, bars)
    snapshot = compute_technicals("AAA", bars)

    store.save_technicals("AAA", snapshot)

    tracked = json.loads((d / "technicals.json").read_text())
    assert "series" not in tracked
    assert tracked["close"] == snapshot.close
    assert len(json.loads((d / SERIES_FILE).read_text())) == len(snapshot.series)


def test_load_returns_the_cached_series(tmp_path):
    bars = _bars()
    store, _ = _store_with_csv(tmp_path, bars)
    snapshot = compute_technicals("AAA", bars)
    store.save_technicals("AAA", snapshot)

    assert store.load_technicals("AAA") == snapshot


def test_load_rebuilds_a_missing_series_from_the_csv_and_caches_it(tmp_path):
    bars = _bars()
    store, d = _store_with_csv(tmp_path, bars)
    snapshot = compute_technicals("AAA", bars)
    store.save_technicals("AAA", snapshot)
    (d / SERIES_FILE).unlink()

    loaded = store.load_technicals("AAA")

    assert loaded.series == snapshot.series
    assert (d / SERIES_FILE).exists()


def test_rebuild_stops_at_the_snapshot_date_when_the_csv_is_newer(tmp_path):
    bars = _bars()
    store, d = _store_with_csv(tmp_path, bars)
    older = compute_technicals("AAA", bars[:-5])
    store.save_technicals("AAA", older)
    (d / SERIES_FILE).write_text(json.dumps([{"date": "2025-01-01"}]))  # stale cache

    loaded = store.load_technicals("AAA")

    assert loaded.series == older.series
    assert loaded.series[-1].date == older.as_of_date


def test_a_legacy_file_with_an_embedded_series_loads_unchanged(tmp_path):
    bars = _bars()
    store, d = _store_with_csv(tmp_path, bars)
    snapshot = compute_technicals("AAA", bars)
    (d / "technicals.json").write_text(snapshot.model_dump_json(indent=2))

    assert store.load_technicals("AAA") == snapshot


def test_no_csv_means_no_series_rather_than_an_error(tmp_path):
    bars = _bars()
    store = DataStore(str(tmp_path))
    snapshot = compute_technicals("AAA", bars)
    store.save_technicals("AAA", snapshot)
    (tmp_path / "AAA" / SERIES_FILE).unlink()

    loaded = store.load_technicals("AAA")

    assert loaded.series == []
    assert loaded.close == snapshot.close
