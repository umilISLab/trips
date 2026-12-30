"""Summarise the per-page results of ocr_divergence.py for the paper and R3.3."""
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent


def main():
    dropped, inserted = [], []
    high = high_tables = tables = 0
    with (HERE / "ocr_divergence_pages.tsv").open(encoding="utf-8") as f:
        next(f)
        for line in f:
            _, _, _, nocr, _, d, i, table = line.rstrip("\r\n").split("\t")
            if int(nocr) < 50:
                continue
            dropped.append(float(d))
            if i:
                inserted.append(float(i))
            tables += int(table)
            if float(d) > 0.25 or (i and float(i) > 0.25):
                high += 1
                high_tables += int(table)
    n = len(dropped)
    values = {
        "pages_ge50_words": n,
        "pages_gt25pct": high,
        "pages_gt25pct_with_table": high_tables,
        "share_gt25pct": f"{high/n:.6f}",
        "median_dropped": f"{median(dropped):.4f}",
        "median_inserted": f"{median(inserted):.4f}",
        "pages_gt25pct_without_table": high - high_tables,
        "share_gt25pct_without_table": f"{(high-high_tables)/(n-tables):.6f}",
    }
    summary = "".join(f"{key}\t{value}\n" for key, value in values.items())
    (HERE / "ocr_divergence_summary.tsv").write_text(summary, encoding="utf-8")
    print(summary, end="")


if __name__ == "__main__":
    main()
