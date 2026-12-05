from __future__ import annotations

import contextlib
import csv
import json
import logging
from datetime import date
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, TypeAdapter, ValidationError

from stock_analysis.data.bars import drop_invalid_bars, sanitize_bars
from stock_analysis.data.technicals import compute_technicals
from stock_analysis.models.agent_reports import AnalystReports
from stock_analysis.models.debate import DebateResult, ResearchVerdict
from stock_analysis.models.market_data import (
    PriceBar,
    TechnicalSeriesPoint,
    TechnicalSnapshot,
    TickerData,
)
from stock_analysis.models.synthesis import Briefing

T = TypeVar("T", bound=BaseModel)

logger = logging.getLogger(__name__)

# Git-ignored per-ticker cache of the chart series; see DataStore.save_technicals.
SERIES_FILE = "technicals_series.json"
_SERIES = TypeAdapter(list[TechnicalSeriesPoint])


class DataStore:
    """Per-ticker flat storage: price_history.csv + JSON snapshots, overwritten daily.

    Layout:
        data/AAPL/
            price_history.csv       # full OHLCV history, overwritten on each fetch
            fundamentals.json       # TickerInfo + financials + news snapshot
            technicals.json         # current computed indicators (no LLM), tracked
            technicals_series.json  # per-bar chart series, git-ignored cache rebuilt from the CSV
            analyst_reports.json
            debate_result.json
            research_verdict.json   # Layer 3.5 adjudication
            briefing.json
            outcomes.jsonl          # append-only outcome log
            calibration.json        # computed track record

    Backtest paths (for_date set) fall back to the legacy per-date subdirectory layout:
        data/AAPL/2026-04-18/market_data.json
    """

    def __init__(self, base_dir: str = "data"):
        self.base = Path(base_dir)

    def _flat_dir(self, ticker: str) -> Path:
        path = self.base / ticker.upper()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _dated_dir(self, ticker: str, for_date: date) -> Path:
        path = self.base / ticker.upper() / for_date.isoformat()
        path.mkdir(parents=True, exist_ok=True)
        return path

    # --- Layer 1 ---

    def _screen(self, ticker: str, bars: list[PriceBar]) -> list[PriceBar]:
        """Gate every bar on its way to disk.

        `price_history.csv` is the only durable copy, so a bar rejected here is
        never seen by the indicator layer, the agents, or the dashboard. The
        rejects are logged rather than raised: one bad row out of 2,600 should
        cost that row, not the whole refresh.
        """
        audit = sanitize_bars(bars)
        if audit.dropped:
            logger.warning(
                "%s: rejected %d price bar(s) before write: %s",
                ticker.upper(),
                len(audit.dropped),
                "; ".join(audit.dropped),
            )
        return audit.bars

    @staticmethod
    def _write_bars(csv_path: Path, bars: list[PriceBar]) -> None:
        with csv_path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["date", "open", "high", "low", "close", "volume"])
            for bar in bars:
                writer.writerow([bar.date, bar.open, bar.high, bar.low, bar.close, bar.volume])

    def save_market_data(self, ticker: str, data: TickerData) -> Path:
        d = self._flat_dir(ticker)

        csv_path = d / "price_history.csv"
        self._write_bars(csv_path, self._screen(ticker, data.price_history))

        fund_dict = json.loads(data.model_dump_json())
        del fund_dict["price_history"]
        (d / "fundamentals.json").write_text(json.dumps(fund_dict, indent=2))

        return csv_path

    def last_price_bar_date(self, ticker: str) -> date | None:
        """Return the most recent bar date in price_history.csv, or None if absent."""
        csv_path = self.base / ticker.upper() / "price_history.csv"
        if not csv_path.exists():
            return None
        last: str | None = None
        with csv_path.open() as f:
            for row in csv.DictReader(f):
                last = row["date"]
        if last is None:
            return None
        return date.fromisoformat(last)

    def merge_market_data(self, ticker: str, data: TickerData) -> list[PriceBar]:
        """Merge new bars into the on-disk CSV (dedup by date; newer wins).

        Always overwrites fundamentals.json with the latest snapshot.
        Returns the full merged price history so callers can feed downstream
        consumers (e.g. technicals) without a second read.
        """
        d = self._flat_dir(ticker)
        csv_path = d / "price_history.csv"

        bars_by_date: dict[date, PriceBar] = {}
        if csv_path.exists():
            with csv_path.open() as f:
                for row in csv.DictReader(f):
                    bd = date.fromisoformat(row["date"])
                    bars_by_date[bd] = PriceBar(
                        date=bd,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=int(row["volume"]),
                    )
        for bar in data.price_history:
            bars_by_date[bar.date] = bar

        # Screened after the merge, not before: the provisional-tail check
        # needs the full history to have a volume baseline, and screening here
        # also heals a bad row written by an earlier version of this code.
        merged = self._screen(ticker, sorted(bars_by_date.values(), key=lambda b: b.date))

        self._write_bars(csv_path, merged)

        fund_dict = json.loads(data.model_dump_json())
        del fund_dict["price_history"]
        (d / "fundamentals.json").write_text(json.dumps(fund_dict, indent=2))

        return merged

    def load_market_data(self, ticker: str) -> TickerData | None:
        d = self.base / ticker.upper()
        csv_path = d / "price_history.csv"
        fund_path = d / "fundamentals.json"
        if not csv_path.exists() or not fund_path.exists():
            return None

        bars = self._read_csv_bars(csv_path)

        # Invalid rows only — a CSV written before the write-side screen
        # existed can still hold a NaN row, and every downstream consumer
        # (agents, RiskChecker, dashboard) reads through here. The
        # provisional-tail check is deliberately not repeated: it belongs to
        # the write path, so readers and `last_price_bar_date` cannot disagree
        # about what the file contains.
        audit = drop_invalid_bars(bars)
        if audit.dropped:
            logger.warning(
                "%s: %d unusable bar(s) in price_history.csv, skipped on load: %s",
                ticker.upper(),
                len(audit.dropped),
                "; ".join(audit.dropped[:5]),
            )

        fund_dict = json.loads(fund_path.read_text())
        fund_dict["price_history"] = [json.loads(b.model_dump_json()) for b in audit.bars]
        return TickerData.model_validate(fund_dict)

    # --- Technicals (computed, no LLM) ---

    @staticmethod
    def _read_csv_bars(csv_path: Path) -> list[PriceBar]:
        with csv_path.open() as f:
            return [
                PriceBar(
                    date=row["date"],
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=int(row["volume"]),
                )
                for row in csv.DictReader(f)
            ]

    def save_technicals(self, ticker: str, snapshot: TechnicalSnapshot) -> Path:
        """Write the current snapshot to the tracked file and the chart series beside it.

        `technicals.json` is committed and holds only today's values, so a daily
        fetch changes a few dozen lines. The per-bar `series` is derived from
        `price_history.csv` and goes to the git-ignored `technicals_series.json`;
        `load_technicals` rebuilds it from the CSV when that cache is missing.
        """
        d = self._flat_dir(ticker)
        path = d / "technicals.json"
        path.write_text(snapshot.model_dump_json(indent=2, exclude={"series"}))
        if snapshot.series:
            (d / SERIES_FILE).write_text(_SERIES.dump_json(snapshot.series).decode())
        return path

    def load_technicals(self, ticker: str) -> TechnicalSnapshot | None:
        d = self.base / ticker.upper()
        path = d / "technicals.json"
        if not path.exists():
            return None
        snapshot = TechnicalSnapshot.model_validate_json(path.read_text())
        if snapshot.series:  # written before the series moved to its own file
            return snapshot
        return snapshot.model_copy(update={"series": self._load_series(d, snapshot)})

    def _load_series(self, d: Path, snapshot: TechnicalSnapshot) -> list[TechnicalSeriesPoint]:
        cache = d / SERIES_FILE
        if cache.exists():
            try:
                series = _SERIES.validate_json(cache.read_text())
            except ValidationError:
                series = []
            if series and series[-1].date == snapshot.as_of_date:
                return series
        csv_path = d / "price_history.csv"
        if not csv_path.exists():
            return []
        bars = [b for b in self._read_csv_bars(csv_path) if b.date <= snapshot.as_of_date]
        try:
            series = compute_technicals(snapshot.ticker, bars).series
        except (ValueError, IndexError) as exc:
            logger.warning("%s: chart series unavailable: %s", snapshot.ticker, exc)
            return []
        if not series or series[-1].date != snapshot.as_of_date:
            return []
        # A read-only checkout still gets the rebuilt series, just uncached.
        with contextlib.suppress(OSError):
            cache.write_text(_SERIES.dump_json(series).decode())
        return series

    # --- Layer 2 ---

    def save_analyst_reports(self, ticker: str, reports: AnalystReports, for_date: date | None = None) -> Path:
        d = self._dated_dir(ticker, for_date) if for_date else self._flat_dir(ticker)
        path = d / "analyst_reports.json"
        path.write_text(reports.model_dump_json(indent=2))
        return path

    def load_analyst_reports(self, ticker: str, for_date: date | None = None) -> AnalystReports | None:
        d = (self.base / ticker.upper() / for_date.isoformat()) if for_date else (self.base / ticker.upper())
        path = d / "analyst_reports.json"
        if not path.exists():
            return None
        return AnalystReports.model_validate_json(path.read_text())

    # --- Layer 3 ---

    def save_debate_result(self, ticker: str, result: DebateResult, for_date: date | None = None) -> Path:
        d = self._dated_dir(ticker, for_date) if for_date else self._flat_dir(ticker)
        path = d / "debate_result.json"
        path.write_text(result.model_dump_json(indent=2))
        return path

    def load_debate_result(self, ticker: str, for_date: date | None = None) -> DebateResult | None:
        d = (self.base / ticker.upper() / for_date.isoformat()) if for_date else (self.base / ticker.upper())
        path = d / "debate_result.json"
        if not path.exists():
            return None
        return DebateResult.model_validate_json(path.read_text())

    # --- Layer 3.5 ---

    def save_research_verdict(
        self, ticker: str, verdict: ResearchVerdict, for_date: date | None = None
    ) -> Path:
        d = self._dated_dir(ticker, for_date) if for_date else self._flat_dir(ticker)
        path = d / "research_verdict.json"
        path.write_text(verdict.model_dump_json(indent=2))
        return path

    def load_research_verdict(
        self, ticker: str, for_date: date | None = None
    ) -> ResearchVerdict | None:
        d = (self.base / ticker.upper() / for_date.isoformat()) if for_date else (self.base / ticker.upper())
        path = d / "research_verdict.json"
        if not path.exists():
            return None
        return ResearchVerdict.model_validate_json(path.read_text())

    # --- Layer 4 ---

    def save_briefing(self, ticker: str, briefing: Briefing, for_date: date | None = None) -> Path:
        d = self._dated_dir(ticker, for_date) if for_date else self._flat_dir(ticker)
        path = d / "briefing.json"
        path.write_text(briefing.model_dump_json(indent=2))
        return path

    def load_briefing(self, ticker: str, for_date: date | None = None) -> Briefing | None:
        d = (self.base / ticker.upper() / for_date.isoformat()) if for_date else (self.base / ticker.upper())
        path = d / "briefing.json"
        if not path.exists():
            return None
        return Briefing.model_validate_json(path.read_text())

    # Cloud-backed stores use these lifecycle hooks to make a run durable. The
    # local backend deliberately keeps them as no-ops so existing offline tests
    # and the human-readable filesystem workflow remain unchanged.

    def begin_run(self, ticker: str, as_of_date: date, settings=None, *, market: str = "US"):
        return None

    def complete_run(self, run_id: str | None = None) -> None:
        return None

    def fail_run(self, run_id: str | None, error: str) -> None:
        return None

    def save_backtest_artifact(self, **kwargs):
        return None

    def upsert_ticker_metadata(self, ticker: str, **metadata) -> None:
        """No-op: locally, ticker metadata lives in fundamentals.json/tickers.txt."""
        return None

    def resume_artifact(self, stage: str, model_type):
        """No-op: the local backend has no durable run to resume into."""
        return None
