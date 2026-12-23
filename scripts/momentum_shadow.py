"""Record shadow momentum baskets (risk-overlay variants) for the latest month-end.

Research only. Append-only JSONL, idempotent per (decision_date, variant).
Does not touch the published momentum dashboard or any config.

Variants (all 12m momentum, 9-stock universe from config/momentum.json):
  base       top-3, equal weight (the published rule)
  ai_cap2    top-3, at most 2 names from the AI complex
  vol_skip   top-3, slot goes to cash if 20d vol > 1.5x its own 1y median
  combo      ai_cap2 + vol_skip
"""

import argparse
import json
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
AI = {"AVGO", "NVDA", "TSM", "ORCL", "MSFT", "GOOGL"}
VARIANTS = {
    "base": (None, False),
    "ai_cap2": (2, False),
    "vol_skip": (None, True),
    "combo": (2, True),
}


def pick(mom, vol_now, vol_med, n, ai_cap, vol_skip):
    chosen = []
    for t in mom.sort_values(ascending=False).index:
        if ai_cap and t in AI and sum(p in AI for p in chosen) >= ai_cap:
            continue
        chosen.append(t)
        if len(chosen) == n:
            break
    weights = {t: 1 / n for t in chosen}
    skipped = []
    if vol_skip:
        skipped = [t for t in chosen if vol_now[t] > 1.5 * vol_med[t]]
        for t in skipped:
            weights.pop(t)
    return weights, skipped


def score(path: Path):
    """Gross return per recorded basket: next-session open after the decision date
    to the close of the following month-end (or the latest close if still open)."""
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    if not rows:
        print("no recorded baskets yet")
        return
    tickers = sorted({t for r in rows for t in r["weights"]})
    data = yf.download(tickers, period="3y", auto_adjust=True, progress=False)
    close, open_ = data["Close"][tickers], data["Open"][tickers]
    month_ends = close.groupby([close.index.year, close.index.month]).tail(1).index
    print("decision    variant    status  gross return  (cash earns 0)")
    for r in sorted(rows, key=lambda r: (r["decision_date"], r["variant"])):
        d = pd.Timestamp(r["decision_date"])
        later = [m for m in month_ends if m > d]
        # a month-end is only final once a later session exists
        end = later[0] if later and later[0] != close.index[-1] else close.index[-1]
        status = "closed" if later and later[0] < close.index[-1] else "open"
        entry = open_.index[open_.index.get_indexer([d])[0] + 1]
        ret = sum(
            w * (close.loc[end, t] / open_.loc[entry, t] - 1) for t, w in r["weights"].items()
        )
        print(
            f"{r['decision_date']}  {r['variant']:9s}  {status:6s}  {ret:+.2%}  (to {end.date()})"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=ROOT / "reports/momentum_shadow/picks.jsonl")
    parser.add_argument(
        "--score", action="store_true", help="print realized returns of recorded baskets and exit"
    )
    args = parser.parse_args()
    if args.score:
        score(args.output)
        return

    cfg = json.loads((ROOT / "config/momentum.json").read_text())
    universe, n = cfg["universe"], cfg["top_n"]
    px = yf.download(universe, period="3y", auto_adjust=True, progress=False)["Close"][
        universe
    ].dropna()
    month_ends = px.groupby([px.index.year, px.index.month]).tail(1).index
    decision = month_ends[-1]
    # Only record completed months: the last row must not be a partial current month.
    if px.index[-1] == decision and decision.month == pd.Timestamp.now().month:
        decision = month_ends[-2]
    i = px.index.get_indexer([decision])[0]
    mom = px.iloc[i] / px.iloc[i - 252] - 1
    ret = px.pct_change()
    vol_now = ret.iloc[i - 19 : i + 1].std()
    vol_med = ret.rolling(20).std().iloc[i - 252 : i].median()

    done = set()
    if args.output.exists():
        for line in args.output.read_text().splitlines():
            row = json.loads(line)
            done.add((row["decision_date"], row["variant"]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    wrote = 0
    with args.output.open("a") as fh:
        for name, (cap, vs) in VARIANTS.items():
            key = (decision.date().isoformat(), name)
            if key in done:
                continue
            w, skipped = pick(mom, vol_now, vol_med, n, cap, vs)
            fh.write(
                json.dumps(
                    {
                        "decision_date": key[0],
                        "variant": name,
                        "weights": {k: round(v, 4) for k, v in w.items()},
                        "cash_weight": round(1 - sum(w.values()), 4),
                        "vol_skipped": skipped,
                        "strategy": cfg["id"],
                    }
                )
                + "\n"
            )
            wrote += 1
    print(f"decision {decision.date()}: wrote {wrote} new rows -> {args.output}")


if __name__ == "__main__":
    main()
