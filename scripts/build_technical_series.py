"""Rebuild the git-ignored chart series cache for every ticker under data/.

`technicals.json` is tracked without its per-bar series; the dashboard's file
mode reads `technicals_series.json`, which DataStore.load_technicals rebuilds
from `price_history.csv`. Run once after a fresh clone. No network, no LLM.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from stock_analysis.data.store import DataStore  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    store = DataStore(str(args.data_dir))
    built = 0
    for ticker_dir in sorted(p for p in args.data_dir.iterdir() if p.is_dir()):
        snapshot = store.load_technicals(ticker_dir.name)
        if snapshot and snapshot.series:
            built += 1
    print(f"Chart series ready for {built} ticker(s) in {args.data_dir}")


if __name__ == "__main__":
    main()
