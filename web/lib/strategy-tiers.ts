import type { StrategyComparison, StrategyRow } from "@/lib/allocation-types";

export type TierId = "S" | "A" | "B" | "C" | "D" | "E" | "F";
export type Tier = {id: TierId; caption: string; rule: string; color: string; rows: StrategyRow[]};

// Template palette for the tier labels. These are tier identities, not status colours.
const TIERS: Omit<Tier, "rows">[] = [
  {id: "S", caption: "The best choice", rule: "95% interval of monthly excess entirely above zero", color: "#ff6d8c"},
  {id: "A", caption: "2nd best choice", rule: "Ahead of hold, upper half by excess", color: "#f0d192"},
  {id: "B", caption: "Good but not great", rule: "Ahead of hold, lower half by excess", color: "#fcbd34"},
  {id: "C", caption: "This is average", rule: "The equal-weight hold benchmark", color: "#55aa62"},
  {id: "D", caption: "Slightly below average", rule: "Behind hold, upper half by excess", color: "#5bcddb"},
  {id: "E", caption: "Below average", rule: "Behind hold, lower half by excess", color: "#60b0d6"},
  {id: "F", caption: "The worst choice", rule: "95% interval of monthly excess entirely below zero", color: "#b864c9"},
];

/**
 * Hold-anchored tiers. S and F need the 95% interval to exclude zero, so an empty S
 * is a finding (no rule is statistically better than hold), not a gap to fill.
 * The middle tiers split the observed winners and losers at their median, with
 * the upper half taking the extra row when the count is odd. No new thresholds.
 */
export function tierStrategies(e: StrategyComparison): Tier[] {
  const byExcess = (a: StrategyRow, b: StrategyRow) => b.excess_vs_hold - a.excess_vs_hold;
  const rules = e.rows.filter(r => r.id !== e.benchmark_id).sort(byExcess);
  const s = rules.filter(r => r.log_excess_ci_95 && r.log_excess_ci_95[0] > 0);
  const f = rules.filter(r => r.log_excess_ci_95 && r.log_excess_ci_95[1] < 0);
  const middle = rules.filter(r => !s.includes(r) && !f.includes(r));
  const ahead = middle.filter(r => r.excess_vs_hold > 0);
  const behind = middle.filter(r => r.excess_vs_hold <= 0);
  const half = (rows: StrategyRow[]) => Math.ceil(rows.length / 2);
  const hold = e.rows.filter(r => r.id === e.benchmark_id);
  const members: Record<TierId, StrategyRow[]> = {
    S: s, A: ahead.slice(0, half(ahead)), B: ahead.slice(half(ahead)), C: hold,
    D: behind.slice(0, half(behind)), E: behind.slice(half(behind)), F: f,
  };
  return TIERS.map(t => ({...t, rows: members[t.id]}));
}
