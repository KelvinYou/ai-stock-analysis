import Link from "next/link";
import { CopyCommand } from "@/components/shared/copy-command";
import { fmtDateShort } from "@/lib/format";
import { isStale, STALE_DAYS } from "@/lib/screener";
import { cn } from "@/lib/utils";
import type { TickerSummary, WatchlistEntry } from "@/lib/types";

/**
 * Freshness and coverage of the whole desk, stated up front. Without this the
 * dashboard silently implies "you are looking at everything, as of now" — which
 * is wrong on both counts whenever the pipeline has not been run.
 *
 * Warnings are drawn as a `halt`-coloured left rule *plus* the word "Warning".
 * The hue is additive — it makes the row findable in a scan, but the text label
 * is what carries the meaning, so nothing is lost without the colour.
 */
export function DataStatus({
  tickers,
  watchlist,
}: {
  tickers: TickerSummary[];
  watchlist: WatchlistEntry[];
}) {
  const max = (values: (string | null)[]) =>
    values.filter((v): v is string => !!v).sort().at(-1) ?? null;

  const priceAsOf = max(tickers.map((t) => t.asOfDate));
  const briefedTickers = tickers.filter((t) => t.signal != null);
  const briefingAsOf = max(briefedTickers.map((t) => t.briefingDate));
  const staleCount = tickers.filter(isStale).length;

  const haveData = new Set(tickers.map((t) => t.symbol));
  const notFetched = watchlist.filter((w) => !haveData.has(w.symbol));

  // When every briefing is stale the per-card warning stops meaning anything —
  // it is true of the whole book. Say it once, as the headline, with the gap.
  const allStale = briefedTickers.length > 0 && briefedTickers.every(isStale);
  const lagDays =
    priceAsOf && briefingAsOf
      ? Math.round((Date.parse(priceAsOf) - Date.parse(briefingAsOf)) / 86_400_000)
      : null;

  return (
    <div className="space-y-3">
      {allStale && (
        <div role="status" className="border-l-2 border-halt bg-card px-4 py-3 text-sm">
          <p>
            <span className="font-semibold text-halt">
              Research snapshot, not live signals.
            </span>{" "}
            <span className="text-graphite">
              Prices update on trading days and run to{" "}
              <span className="num text-ink">{priceAsOf ? fmtDateShort(priceAsOf) : "—"}</span>
              . Briefings are written on demand; the newest is from{" "}
              <span className="num text-ink">
                {briefingAsOf ? fmtDateShort(briefingAsOf) : "—"}
              </span>
              {lagDays != null && lagDays > 0 && (
                <>
                  {" "}
                  (<span className="num">{lagDays}</span> days earlier)
                </>
              )}
              , so every signal below is a record of a past call.
            </span>
          </p>
        </div>
      )}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat
          label="Price data"
          value={priceAsOf ? fmtDateShort(priceAsOf) : "—"}
          hint={priceAsOf ?? "no price history"}
        />
        <Stat
          label="Newest briefing"
          value={briefingAsOf ? fmtDateShort(briefingAsOf) : "—"}
          hint={briefingAsOf ?? "no briefings yet"}
        />
        <Stat
          label="Briefed"
          value={`${briefedTickers.length}/${tickers.length}`}
          hint={`${tickers.length - briefedTickers.length} ticker(s) have Layer-1 data only`}
          tone={briefedTickers.length < tickers.length ? "warn" : undefined}
        />
        <Stat
          label={`Stale >${STALE_DAYS}d`}
          value={String(staleCount)}
          hint="Briefings the tape may have outrun"
          // Already the headline when it covers the whole book.
          tone={staleCount > 0 && !allStale ? "warn" : undefined}
        />
      </div>

      {notFetched.length > 0 && (
        <Gap
          title={`${notFetched.length} watchlist ticker${
            notFetched.length > 1 ? "s" : ""
          } have no data at all`}
          entries={notFetched}
          fetchOnly
        />
      )}
    </div>
  );
}

function Stat({
  label,
  value,
  hint,
  tone,
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "warn";
}) {
  return (
    <div
      className={cn(
        "rounded-lg border bg-card p-4",
        tone === "warn" && "border-l-2 border-l-halt",
      )}
      title={hint}
    >
      <div className="eyebrow">{label}</div>
      <div className="num mt-2 text-2xl leading-none text-ink">{value}</div>
      {tone === "warn" && (
        <div className="mt-2 text-micro font-medium text-halt">Needs attention</div>
      )}
    </div>
  );
}

function Gap({
  title,
  entries,
  fetchOnly,
}: {
  title: string;
  entries: WatchlistEntry[];
  fetchOnly?: boolean;
}) {
  const cmd = fetchOnly
    ? `stock-fetch ${entries.map((e) => (e.market === "MY" ? `MY:${e.symbol}` : e.symbol)).join(" ")}`
    : entries
        .map((e) => `stock-analysis ${e.symbol} --market ${e.market}`)
        .join(" && ");

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-l-2 border-halt bg-card px-3 py-2.5 text-xs">
      <span className="font-medium text-ink">
        <span className="eyebrow mr-2 text-halt">Warning</span>
        {title}
      </span>
      <span className="flex flex-wrap gap-1">
        {entries.map((e) =>
          // A ticker with no data has no page to open — don't link into a 404.
          fetchOnly ? (
            <span
              key={e.symbol}
              className="num rounded border bg-background px-1.5 py-0.5 text-micro text-graphite"
            >
              {e.symbol}
            </span>
          ) : (
            <Link
              key={e.symbol}
              href={`/${e.symbol}`}
              className="num rounded border bg-background px-1.5 py-0.5 text-micro text-ink transition-colors hover:border-action hover:text-action"
            >
              {e.symbol}
            </Link>
          ),
        )}
      </span>
      <CopyCommand command={cmd} className="ml-auto" />
    </div>
  );
}
