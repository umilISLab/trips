"""Rows of the revised Table 2 (per-legislature overview, 1848-2026), in LaTeX.

Joins speeches_stats.md (sittings, speech blocks, objects, % multiple,
% unresolved, words) with legislature_profile.tsv (TEI utterances, distinct
speakers, knowledge-base members, party share). Periods are the official term
dates: for 1848-1948 as in the submitted Table 2, for the Republic the
TERM.repubblica_NN events of the TEI listOrg; XIX runs to the last sitting in
the corpus. Sitt./day = sittings / days of the period, both ends included.
Prints the rows; read-only.
"""
import csv
import datetime as dt
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
XIX_LAST_SITTING = "2026-11-05"   # last sitting in the corpus (Table 3 caption)
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

HIST_PERIOD = {  # submitted Table 2
    "regno_01": "08.05.1848--30.12.1848", "regno_02": "01.02.1849--30.03.1849",
    "regno_03": "30.07.1849--20.11.1849", "regno_04": "20.12.1849--20.11.1853",
    "regno_05": "19.12.1853--25.10.1857", "regno_06": "14.12.1857--21.01.1860",
    "regno_07": "02.04.1860--17.12.1860", "regno_08": "18.02.1861--07.09.1865",
    "regno_09": "18.11.1865--13.02.1867", "regno_10": "22.03.1867--02.11.1870",
    "regno_11": "05.12.1870--20.09.1874", "regno_12": "23.11.1874--03.10.1876",
    "regno_13": "20.11.1876--02.05.1880", "regno_14": "26.05.1880--02.10.1882",
    "regno_15": "22.11.1882--27.04.1886", "regno_16": "10.06.1886--22.10.1890",
    "regno_17": "10.12.1890--27.09.1892", "regno_18": "23.11.1892--08.05.1895",
    "regno_19": "10.06.1895--02.03.1897", "regno_20": "05.04.1897--17.05.1900",
    "regno_21": "16.06.1900--18.10.1904", "regno_22": "30.11.1904--08.02.1909",
    "regno_23": "24.03.1909--29.09.1913", "regno_24": "27.11.1913--29.09.1919",
    "regno_25": "01.12.1919--07.04.1921", "regno_26": "11.06.1921--25.01.1924",
    "regno_27": "24.05.1924--21.01.1929", "regno_28": "20.04.1929--19.01.1934",
    "regno_29": "28.04.1934--02.03.1939", "regno_30": "23.03.1939--02.08.1943",
    "consulta_nazionale": "25.09.1945--24.06.1946", "costituente": "25.06.1946--31.01.1948",
}
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII", "XIV",
         "XV", "XVI", "XVII", "XVIII", "XIX", "XX", "XXI", "XXII", "XXIII", "XXIV", "XXV", "XXVI",
         "XXVII", "XXVIII", "XXIX", "XXX"]


def num(s):
    return int(s.replace(",", "").replace("*", ""))


def fmt(n):
    return f"{n:,}"


def main():
    stats = {}
    for line in open(os.path.join(ROOT, "speeches_stats.md"), encoding="utf-8"):
        if not line.startswith("| ") or line.startswith("| legislature") or line.startswith("|---"):
            continue
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        stats[c[0].strip("*")] = dict(sit=num(c[1]), obj=num(c[2]), sp=num(c[4]),
                                      amb=c[11].strip("*%"), unres=c[12].strip("*%"), words=num(c[13]))
    prof = {r["legislature"]: r for r in csv.DictReader(
        open(os.path.join(HERE, "legislature_profile.tsv"), encoding="utf-8"), delimiter="\t")}
    # the merged corpus once it exists, the Republican one before
    listorg_path = os.path.join(ROOT, "ParlaMint-IT-CD.TEI", "ParlaMint-IT-CD-listOrg.xml")
    if "TERM.repubblica_01" not in open(listorg_path, encoding="utf-8").read():
        listorg_path = os.path.join(ROOT, "ParlaMint-IT-CD.TEI-rep", "ParlaMint-IT-CD-listOrg.xml")
    listorg = open(listorg_path, encoding="utf-8").read()
    # XIX is open-ended (no @to): its density runs to the last sitting
    rep_period = {m.group(1): (m.group(2), m.group(3) or XIX_LAST_SITTING) for m in re.finditer(
        r'<event xml:id="TERM\.(repubblica_\d\d)"[^>]*?from="([\d-]+)"(?: to="([\d-]+)")?', listorg)}

    def d(s):
        if "." in s:
            a, b, c = s.split(".")
            return dt.date(int(c), int(b), int(a))
        return dt.date.fromisoformat(s)

    def row(leg, label):
        s, p = stats[leg], prof[leg]
        if leg in HIST_PERIOD:
            a, b = HIST_PERIOD[leg].split("--")
            period = HIST_PERIOD[leg]
        else:
            a, b = rep_period[leg]
            period = f"{d(a):%d.%m.%Y}--" + ("" if leg == "repubblica_19" else f"{d(b):%d.%m.%Y}")
        days = (d(b) - d(a)).days + 1
        members = num(p["kb_members"])
        party = f"{float(p['party_share']) * 100:.0f}"
        return " & ".join([label, period, fmt(s["sit"]), f"{s['sit'] / days:.2f}", fmt(s["sp"]),
                           fmt(num(p["u_tei"])), fmt(s["obj"] - s["sp"]), s["amb"].rstrip("0").rstrip(".") if False else f"{float(s['amb']):.1f}",
                           f"{float(s['unres']):.1f}", fmt(num(p["speakers"])),
                           fmt(members) if members > 0 or leg == "consulta_nazionale" else "--",
                           party, fmt(s["words"])]) + r"\\"

    groups = [("Regno di Sardegna", [f"regno_{i:02d}" for i in range(1, 8)]),
              ("Regno d'Italia", [f"regno_{i:02d}" for i in range(8, 31)]),
              ("Transizione costituzionale", ["consulta_nazionale", "costituente"]),
              ("Repubblica Italiana", [f"repubblica_{i:02d}" for i in range(1, 20)])]
    for title, legs in groups:
        print(r"\addlinespace")
        print(r"\multicolumn{13}{@{}l}{\textit{" + title + r"}}\\")
        for leg in legs:
            if leg.startswith("regno"):
                lab = ROMAN[int(leg[-2:]) - 1]
            elif leg.startswith("repubblica"):
                lab = ROMAN[int(leg[-2:]) - 1]
            else:
                lab = "Consulta" if leg.startswith("consulta") else "Costituente"
            print(row(leg, lab))
    u = {k: sum(num(r["u_tei"]) for l, r in prof.items() if k(l)) for k in ()}
    print("% totals")
    for name, key in (("1848--1948", "Subtotal 1848-1948"), ("1948--2026", "Subtotal 1948-2026"), ("Total", "TOTAL")):
        s = stats[key]
        sel = (lambda l: not l.startswith("repubblica")) if "1848" in key else (
            (lambda l: l.startswith("repubblica")) if "1948-2026" in key else (lambda l: True))
        turns = sum(num(r["u_tei"]) for l, r in prof.items() if sel(l))
        print(" & ".join([name, "", fmt(s["sit"]), "---", fmt(s["sp"]), fmt(turns), fmt(s["obj"] - s["sp"]),
                          f"{float(s['amb']):.1f}", f"{float(s['unres']):.1f}", "", "", "", fmt(s["words"])]) + r"\\")


if __name__ == "__main__":
    main()
