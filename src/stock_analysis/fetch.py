from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from stock_analysis.config import Settings, load_env
from stock_analysis.data.cloud import build_store
from stock_analysis.data.my_market import MYMarketFetcher
from stock_analysis.data.technicals import compute_technicals
from stock_analysis.data.universe import UNIVERSE_LOADERS, resolve_universe
from stock_analysis.data.us_market import USMarketFetcher
from stock_analysis.data.watchlist import WatchlistEntry, load_watchlist_map

logger = logging.getLogger(__name__)
_print_lock = threading.Lock()

# A ticker whose newest bar trails the freshest bar in the run by more than this
# many calendar days is reported stale. Three days absorbs a weekend plus one
# market holiday without a per-exchange trading calendar.
_STALE_LAG_DAYS = 3

# Exchange whose closes decide whether a stored bar already covers the latest
# completed session (see _latest_completed_session).
_EXCHANGES = {"US": "XNYS", "MY": "XKLS"}


def _latest_completed_session(market: str, now: datetime | None = None) -> date | None:
    """Newest session of the market's exchange whose close is at or before `now`.

    None when the calendar cannot answer (unknown market, calendar error), so the
    caller fetches as before instead of trusting a guess.
    """
    exchange = _EXCHANGES.get(market)
    if exchange is None:
        return None
    now = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        import exchange_calendars as xcals

        start, end = now.date() - timedelta(days=14), now.date()
        calendar = xcals.get_calendar(exchange, start=str(start), end=str(end))
        closes = calendar.schedule.loc[str(start) : str(end), "close"]
    except Exception as exc:  # calendar data is advisory here, never fatal
        logger.warning("%s calendar unavailable: %s", exchange, exc)
        return None
    completed = [session.date() for session, close in closes.items() if close <= now]
    return completed[-1] if completed else None


def _fetch_one(
    idx: int,
    total: int,
    ticker: str,
    market: str,
    fetchers: dict,
    store,
    full: bool,
    watch: WatchlistEntry | None = None,
    skip_fresh: bool = False,
) -> tuple[bool, str, date | None]:
    """Fetch, persist, and compute technicals for a single ticker.

    Incremental by default: asks yfinance only for bars from the last stored date
    onward, then merges into the configured storage backend. ``full=True`` forces a
    full history refetch: the monthly backstop, since a split or dividend already
    triggers one for that ticker.

    ``skip_fresh=True`` leaves a ticker untouched when its stored newest bar
    already covers the latest completed session. Local runs use it so they do not
    rewrite the tracked files the scheduled fetch owns (the cause of recurring data
    conflicts); the scheduled fetch passes ``--revise-latest`` to keep picking up
    post-close revisions of the newest bar.

    Returns (ok, symbol_or_ticker, newest_bar_date). Output is serialized via a
    module-level lock.
    """
    fetcher = fetchers[market]
    start_date = None
    if not full:
        storage_symbol = fetcher.resolve_symbol(ticker)
        last = store.last_price_bar_date(storage_symbol)
        latest = _latest_completed_session(market) if skip_fresh and last else None
        if latest is not None and last >= latest:
            with _print_lock:
                print(
                    f"[{idx}/{total}] SKIP {storage_symbol} fresh (newest bar {last}, "
                    f"latest completed session {latest})",
                    flush=True,
                )
            return True, storage_symbol, last
        if last is not None:
            # Deliberately re-request the newest stored bar rather than the day
            # after it. Upstream revises a bar after the close (and the store
            # rejects a provisional intraday bar outright), so a window that
            # starts the day after would leave the last bar frozen at whatever
            # mid-session values it was first seen with, forever.
            start_date = last

    try:
        data = fetcher.fetch(ticker, start_date=start_date)
        symbol = data.info.symbol
        merged = store.merge_market_data(symbol, data)
        snapshot = compute_technicals(symbol, merged)
        store.save_technicals(symbol, snapshot)
        # The cloud `tickers` table is what the dashboard reads for identity,
        # sector, and watchlist theme; merge_market_data only guarantees
        # symbol+market. No-op on the local backend.
        store.upsert_ticker_metadata(
            symbol,
            market=data.info.market.value,
            name=data.info.name,
            sector=data.info.sector,
            industry=data.info.industry,
            currency=data.info.currency,
            theme=watch.theme if watch else None,
        )
        mode = "FULL" if start_date is None else "INC "
        with _print_lock:
            print(
                f"[{idx}/{total}] OK  {symbol} {mode} +{len(data.price_history):>4} new "
                f"(total {len(merged)} bars, "
                f"as_of={snapshot.as_of_date}, "
                f"RSI={snapshot.rsi_14}, "
                f"MACD={'▲' if (snapshot.macd_histogram or 0) > 0 else '▼'})",
                flush=True,
            )
        return True, symbol, snapshot.as_of_date
    except Exception as e:
        with _print_lock:
            print(f"[{idx}/{total}] ERR {ticker}: {e}", file=sys.stderr, flush=True)
        return False, ticker, None


def _stale_symbols(as_of: dict[str, date]) -> tuple[list[tuple[str, date]], date | None]:
    """Return tickers whose newest bar trails the freshest bar in the run.

    A fetch call that succeeds proves the network round-trip worked, not that
    the data moved — an incremental window returning zero bars is "OK" and
    leaves the ticker sitting on a week-old close. Rather than carry a trading
    calendar per exchange, the run's own freshest bar is the reference: if 32
    tickers reached Tuesday and one stopped at the previous Wednesday, that one
    is the anomaly.
    """
    if not as_of:
        return [], None
    freshest = max(as_of.values())
    stale = sorted(
        (
            (symbol, bar_date)
            for symbol, bar_date in as_of.items()
            if (freshest - bar_date).days > _STALE_LAG_DAYS
        ),
        key=lambda item: item[1],
    )
    return stale, freshest


def _parse_tickers(lines: list[str]) -> list[tuple[str, str]]:
    """Return list of (ticker, market) from tickers.txt lines.

    Lines may be bare tickers (US assumed), prefixed with MY: for Bursa,
    or @universe-name directives (e.g. @us-major, @my-klci) which expand
    to the constituent list.
    """
    result: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            try:
                pairs = resolve_universe(line)
            except Exception as e:
                print(f"WARN could not expand {line}: {e}", file=sys.stderr)
                continue
        elif line.upper().startswith("MY:"):
            pairs = [(line[3:].upper(), "MY")]
        else:
            pairs = [(line.upper(), "US")]
        for pair in pairs:
            if pair not in seen:
                seen.add(pair)
                result.append(pair)
    return result


def cli():
    load_env()
    parser = argparse.ArgumentParser(
        description="Layer 1 only: fetch market data into the configured backend (no LLM)."
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        help=(
            "Ticker symbols, e.g. AAPL MSFT MY:MAYBANK, or @universe "
            "(e.g. @us-major, @my-klci); omit to read from --from-file"
        ),
    )
    parser.add_argument(
        "--from-file",
        metavar="FILE",
        default="tickers.txt",
        help="Read tickers from a text file, one per line (default: tickers.txt)",
    )
    parser.add_argument(
        "--market",
        choices=["US", "MY"],
        default="US",
        help="Default market for bare tickers passed as CLI args (default: US)",
    )
    parser.add_argument(
        "--universe",
        action="append",
        default=[],
        choices=sorted(UNIVERSE_LOADERS),
        help="Expand a named universe; repeatable (e.g. --universe us-major --universe my-klci)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Parallel fetch workers (default: 8)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help=(
            "Force a full history refetch instead of the default incremental append. "
            "Splits and dividends already trigger one per ticker; scheduled monthly as a backstop."
        ),
    )
    parser.add_argument(
        "--revise-latest",
        action="store_true",
        help=(
            "Re-request the newest stored bar even when it already covers the latest "
            "completed session, to pick up post-close revisions. The scheduled fetch "
            "uses this; local runs skip fresh tickers so they leave the tracked data "
            "to that job."
        ),
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",
    )

    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _extend(new_pairs: list[tuple[str, str]]) -> None:
        for p in new_pairs:
            if p not in seen:
                seen.add(p)
                pairs.append(p)

    def _safe_resolve(name: str) -> list[tuple[str, str]]:
        try:
            return resolve_universe(name)
        except Exception as e:
            print(f"WARN could not expand {name}: {e}", file=sys.stderr)
            return []

    for name in args.universe:
        _extend(_safe_resolve(name))

    if args.tickers:
        for raw in args.tickers:
            token = raw.strip()
            if not token:
                continue
            if token.startswith("@"):
                _extend(_safe_resolve(token))
            elif token.upper().startswith("MY:"):
                _extend([(token[3:].upper(), "MY")])
            elif ":" in token:
                _extend(_parse_tickers([token]))
            else:
                _extend([(token.upper(), args.market)])
    elif not args.universe:
        ticker_file = Path(args.from_file)
        if not ticker_file.exists():
            print(f"ERR no tickers given and {ticker_file} not found", file=sys.stderr)
            sys.exit(1)
        _extend(_parse_tickers(ticker_file.read_text().splitlines()))

    if not pairs:
        print("ERR no tickers resolved (all universe expansions failed?)", file=sys.stderr)
        sys.exit(1)

    settings = Settings.from_env()
    store = build_store(settings)
    # Themes live only in tickers.txt markers, so they are read here even when
    # the tickers came from CLI args or a universe — a ticker that happens to be
    # on the hand-curated watchlist keeps its theme either way.
    watch_map = load_watchlist_map(args.from_file)
    fetchers = {
        "US": USMarketFetcher(period=settings.price_history_period),
        "MY": MYMarketFetcher(period=settings.price_history_period),
    }

    total = len(pairs)
    mode_label = "full refetch" if args.full else "incremental"
    print(
        f"Fetching {total} tickers ({sum(1 for _, m in pairs if m == 'US')} US, "
        f"{sum(1 for _, m in pairs if m == 'MY')} MY) "
        f"with {max(1, args.workers)} workers [{mode_label}]"
    )

    failures: list[str] = []
    successes: list[str] = []
    as_of: dict[str, date] = {}
    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futures = [
                ex.submit(
                    _fetch_one,
                    i,
                    total,
                    ticker,
                    market,
                    fetchers,
                    store,
                    args.full,
                    watch_map.get(ticker.upper()),
                    skip_fresh=not (args.full or args.revise_latest),
                )
                for i, (ticker, market) in enumerate(pairs, 1)
            ]
            for fut in as_completed(futures):
                ok, name, newest_bar = fut.result()
                (successes if ok else failures).append(name)
                if ok and newest_bar is not None:
                    as_of[name] = newest_bar
    finally:
        close = getattr(store, "close", None)
        if close:
            close()

    stale, freshest = _stale_symbols(as_of)

    summary = f"Fetched {len(successes)}/{total} tickers"
    if freshest is not None:
        summary += f" (newest bar {freshest})"
    if failures:
        shown = ", ".join(failures[:20])
        more = " ..." if len(failures) > 20 else ""
        summary += f"; {len(failures)} failed: {shown}{more}"
    if stale:
        shown = ", ".join(f"{sym}@{bar}" for sym, bar in stale[:20])
        more = " ..." if len(stale) > 20 else ""
        summary += f"; {len(stale)} STALE: {shown}{more}"
    print(summary, file=sys.stderr)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as f:
            f.write(
                f"## Fetch summary\n\n- OK: {len(successes)}\n"
                f"- Failed: {len(failures)}\n"
                f"- Stale: {len(stale)}\n"
                f"- Newest bar: {freshest}\n"
            )
            if failures:
                f.write(f"- Failures: {', '.join(failures[:50])}\n")
            if stale:
                f.write(
                    "- Stale tickers: "
                    f"{', '.join(f'{sym} @ {bar}' for sym, bar in stale[:50])}\n"
                )

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a") as f:
            f.write(f"success_count={len(successes)}\n")
            f.write(f"failure_count={len(failures)}\n")
            f.write(f"total_count={total}\n")
            f.write(f"stale_count={len(stale)}\n")
            f.write(f"newest_bar_date={freshest or ''}\n")

    # Exit non-zero only when nothing succeeded — partial failures shouldn't
    # block the workflow's commit step from saving good data.
    if not successes:
        sys.exit(1)


if __name__ == "__main__":
    cli()
