"""Compute the 1848–1948 attribution correlations from exact JSON block counts.

Requires SciPy. Also reproduce the estimates from the rounded table as a
cross-check. The table's largest-remainder percentages lose precision.
"""
import sys
from collections import defaultdict
from pathlib import Path

from scipy.stats import pearsonr, spearmanr

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import speeches_stats as ss


def report(title, n, ambiguous, share):
    print(f"{title} ({len(n)} legislatures)")
    for label, (stat, p) in [
        ("Speech and ambiguous counts, Pearson", pearsonr(n, ambiguous)),
        ("Speech and ambiguous counts, Spearman", spearmanr(n, ambiguous)),
        ("Ambiguous share and chronological order, Spearman", spearmanr(range(len(n)), share)),
    ]:
        print(f"  {label}: {stat:.8f}, p={p:.9g}")


def main():
    table = {}
    for line in (ROOT / "speeches_stats.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| "):
            cells = [x.strip() for x in line.strip("|").split("|")]
            if cells[0] in ss.HIST_ORDER:
                table[cells[0]] = int(cells[4].replace(",", "")), float(cells[11].rstrip("%"))
    by_leg = defaultdict(ss.empty)
    ss._init(ss.load_legislatures())
    for path in sorted(Path(ss.JSON_DIR).glob("*.json")):
        leg, result = ss.work(("dir", path.name))
        ss.add(by_leg[leg], result)
    if set(by_leg) != set(ss.HIST_ORDER) or set(table) != set(ss.HIST_ORDER):
        raise ValueError("Legislature coverage differs from the historical series")
    counts, amb, percent = [], [], []
    for leg in ss.HIST_ORDER:
        r = by_leg[leg]
        totals = [r[k] for k in ("unique", "multiple", "unresolved")]
        if (sum(totals), ss.largest_remainder(totals)[1]) != table[leg]:
            raise ValueError(f"Rebuild speeches_stats.md before comparing {leg}")
        counts.append(sum(totals))
        amb.append(r["multiple"])
        percent.append(table[leg][1])
    report("Exact counts", counts, amb, [a/n for a, n in zip(amb, counts)])
    report("Rounded table estimates", counts, [n*p/100 for n, p in zip(counts, percent)], percent)


if __name__ == "__main__":
    main()
