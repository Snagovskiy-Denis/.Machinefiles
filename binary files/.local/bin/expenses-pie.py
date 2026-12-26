#!/usr/bin/env python3
"""Pie (donut) chart of expenses, read straight out of hledger.

hledger is only ever invoked read-only: `hledger balance -O csv`. The journal
is never written to.

Examples
    expenses-pie.py                          # this month, auto currency
    expenses-pie.py -p 'last month'
    expenses-pie.py -p 'last year'
    expenses-pie.py -p '2026-01..2026-06' --currency '$rub'
    expenses-pie.py -p 'this year' --depth 3 --top 9 --theme dark
    expenses-pie.py -p 'last year' --exclude transfers --exclude investments
    expenses-pie.py -p 'this year' --list-currencies
    expenses-pie.py -p 'last year' --convert gel   # every currency, one pie
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

# ---------------------------------------------------------------- palette ---
# dataviz reference palette; categorical slots in fixed order (never cycled).
# Validated with scripts/validate_palette.js: all checks pass, both modes.
THEMES = {
    "light": {
        "series": ["#2a78d6", "#eb6834", "#1baf7a", "#eda100",
                   "#e87ba4", "#008300", "#4a3aa7", "#e34948"],
        "other": "#898781",
        "surface": "#fcfcfb",
        "ink": "#0b0b0b",
        "ink2": "#52514e",
        "muted": "#898781",
    },
    "dark": {
        "series": ["#3987e5", "#d95926", "#199e70", "#c98500",
                   "#d55181", "#008300", "#9085e9", "#e66767"],
        "other": "#898781",
        "surface": "#1a1a19",
        "ink": "#ffffff",
        "ink2": "#c3c2b7",
        "muted": "#898781",
    },
}


# ----------------------------------------------------------------- hledger ---
def hledger(journal: str, args: list[str]) -> str:
    """Run a read-only hledger query and return stdout."""
    cmd = ["hledger", "--file", journal, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"hledger failed:\n{proc.stderr.strip()}\n  cmd: {' '.join(cmd)}")
    return proc.stdout


def fetch(journal: str, period: str, depth: int, query: list[str]) -> pd.DataFrame:
    """One row per (account, commodity) for the period, as a tidy frame."""
    args = ["balance", "expenses", "--depth", str(depth),
            "--flat", "--layout", "bare", "--no-total", "--output-format", "csv"]
    if period:
        args += ["--period", period]
    args += query
    out = hledger(journal, args)
    rows = list(csv.DictReader(io.StringIO(out)))
    if not rows:
        return pd.DataFrame(columns=["account", "commodity", "amount"])
    df = pd.DataFrame(rows)
    df["amount"] = (df["balance"].str.replace(",", "", regex=False)
                    .astype(float))
    return df[["account", "commodity", "amount"]]


# -------------------------------------------------------------------- rates ---
# The National Bank of Georgia publishes GEL per foreign unit, daily, back to
# 2022. GEL is the hub: any pair is one rate divided by another. ECB/Frankfurter
# would not do — they dropped RUB in 2022 and never carried GEL.
NBG_URL = "https://nbg.gov.ge/gw/api/ct/monetarypolicy/currencies/en/json"
CONVERTIBLE = ("GEL", "USD", "EUR", "RUB")


def canon(commodity: str) -> str:
    """'$rub' / 'rub' / 'RUB' all name the same currency."""
    return commodity.strip().lstrip("$").strip().upper()


def rates_cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(os.path.expandvars(base)).expanduser() / "expenses-pie" / "nbg-rates.json"


def read_rates_cache() -> dict[str, dict[str, float]]:
    path = rates_cache_path()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}                            # a corrupt cache is a cold cache


def write_rates_cache(rates: dict[str, dict[str, float]]) -> None:
    path = rates_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rates, sort_keys=True, indent=0))
    except OSError as exc:                   # a read-only cache is not fatal
        print(f"warning: could not write {path}: {exc}", file=sys.stderr)


def download_rates(date: str) -> dict[str, float]:
    """GEL per one unit of each convertible currency, as published for `date`.

    NBG answers a weekend or holiday with the last working day's rate, so every
    calendar date resolves.
    """
    query = "&".join(f"currencies={c}" for c in CONVERTIBLE if c != "GEL")
    with urllib.request.urlopen(f"{NBG_URL}?{query}&date={date}", timeout=20) as resp:
        payload = json.loads(resp.read().decode())
    if not payload or not payload[0].get("currencies"):
        raise ValueError(f"no rates published for {date}")
    day = {"GEL": 1.0}
    for entry in payload[0]["currencies"]:
        day[entry["code"]] = float(entry["rate"]) / float(entry["quantity"] or 1)
    missing = [c for c in CONVERTIBLE if c not in day]
    if missing:
        raise ValueError(f"{date} is missing {', '.join(missing)}")
    return day


def rate_table(dates: set[str]) -> dict[str, dict[str, float]]:
    """Rates for every date, from cache first and the network only as needed."""
    cache = read_rates_cache()
    today = dt.date.today().isoformat()
    wanted = sorted(d for d in dates if d not in cache)

    failures: dict[str, str] = {}
    if wanted:
        print(f"fetching {len(wanted)} daily rate(s) from nbg.gov.ge…",
              file=sys.stderr)

        def grab(date: str):
            try:
                return date, download_rates(date), None
            except (urllib.error.URLError, OSError, ValueError,
                    json.JSONDecodeError) as exc:
                return date, None, str(exc)

        with ThreadPoolExecutor(max_workers=8) as pool:
            for date, day, error in pool.map(grab, wanted):
                if day is None:
                    failures[date] = error
                else:
                    cache[date] = day

        # today's rate may still be provisional; everything older is final
        write_rates_cache({d: r for d, r in cache.items() if d < today})

    if failures:
        sample = "; ".join(f"{d}: {e}" for d, e in list(failures.items())[:3])
        sys.exit(f"cannot convert: no cached rate for {len(failures)} date(s) "
                 f"and the download failed ({sample}).\n"
                 f"  cache: {rates_cache_path()}")
    return {d: cache[d] for d in dates}


def converted(journal: str, period: str, depth: int, query: list[str],
              target: str) -> tuple[pd.DataFrame, set[str], int]:
    """Every posting valued in `target` at its own date's rate.

    Returns (frame, skipped non-convertible commodities, postings converted).
    """
    args = ["register", "expenses", "--depth", str(depth),
            "--output-format", "csv"]
    if period:
        args += ["--period", period]
    args += query
    rows = list(csv.DictReader(io.StringIO(hledger(journal, args))))

    postings, skipped = [], set()
    for row in rows:
        amount = row.get("amount", "")
        number = re.search(r"-?[\d,]*\.?\d+", amount)
        if not number:
            continue
        value = float(number.group().replace(",", ""))
        commodity = canon(amount[:number.start()] + amount[number.end():])
        if commodity not in CONVERTIBLE:
            if value:                        # a bare "0" has no currency to skip
                skipped.add(commodity or "(no commodity)")
            continue
        postings.append((row["date"], row["account"], commodity, value))

    if not postings:
        sys.exit(f"Nothing convertible to {target} in that period"
                 + (f" (skipped: {', '.join(sorted(skipped))})" if skipped else ""))

    rates = rate_table({date for date, _, _, _ in postings})
    df = pd.DataFrame(
        [(account, target,
          value * rates[date][commodity] / rates[date][target])
         for date, account, commodity, value in postings],
        columns=["account", "commodity", "amount"])
    return (df.groupby(["account", "commodity"], as_index=False)["amount"].sum(),
            skipped, len(postings))


# ------------------------------------------------------------------ shaping ---
def posting_counts(journal: str, period: str, query: list[str]) -> pd.Series:
    """Postings per commodity — amounts in different currencies aren't
    comparable, so activity, not magnitude, picks the default currency."""
    args = ["register", "expenses", "--output-format", "csv"]
    if period:
        args += ["--period", period]
    args += query
    rows = list(csv.DictReader(io.StringIO(hledger(journal, args))))
    coms = [re.sub(r"[-\d.,\s]", "", r.get("amount", "")) for r in rows]
    return pd.Series([c for c in coms if c]).value_counts()


def pick_currency(df: pd.DataFrame, wanted: str | None,
                  counts: pd.Series) -> str:
    totals = (df[df.amount > 0].groupby("commodity")["amount"].sum()
              .sort_values(ascending=False))
    if totals.empty:
        sys.exit("No positive expense amounts in that period.")
    if wanted:
        if wanted not in set(df.commodity):
            sys.exit(f"No {wanted} expenses in that period. "
                     f"Available: {', '.join(totals.index)}")
        return wanted
    ranked = [c for c in counts.index if c in set(totals.index)]
    return str(ranked[0]) if ranked else str(totals.index[0])


def shape(df: pd.DataFrame, currency: str, top: int, excludes: list[str],
          sub_top: int) -> tuple[pd.Series, list[list[tuple[str, float]]],
                                 pd.Series, float]:
    """Return (parent slices, per-parent children, dropped negatives, total).

    Children are the sub-accounts below the first level — they exist only when
    --depth > 2, and they drive the outer ring. A parent with no sub-accounts
    gets a single child spanning its whole arc, so the outer ring stays solid.
    """
    cur = df[df.commodity == currency].copy()
    cur["label"] = cur.account.str.replace(r"^expenses:?", "", regex=True)
    cur.loc[cur.label == "", "label"] = "(unclassified)"

    for pat in excludes:
        cur = cur[~cur.label.str.contains(pat, case=False, regex=True)]

    leaves = cur.groupby("label")["amount"].sum().sort_values(ascending=False)
    negatives = leaves[leaves <= 0]          # refunds/reimbursements: not slices
    leaves = leaves[leaves > 0]
    if leaves.empty:
        sys.exit(f"No positive {currency} expenses left after filtering.")

    kids: dict[str, list[tuple[str, float]]] = {}
    for label, value in leaves.items():
        parent, _, rest = label.partition(":")
        kids.setdefault(parent, []).append((rest, float(value)))

    parents = (pd.Series({p: sum(v for _, v in ks) for p, ks in kids.items()})
               .sort_values(ascending=False))

    # the outer ring exists only where real sub-accounts do (--depth 3+);
    # the fold-in bucket must not conjure one on its own at depth 2
    nested = any(":" in str(label) for label in leaves.index)

    if len(parents) > top:
        head, tail = parents.iloc[: top - 1], parents.iloc[top - 1:]
        bucket = f"Other ({len(tail)})"
        kids[bucket] = (sorted(((p, float(v)) for p, v in tail.items()),
                               key=lambda kv: -kv[1])
                        if nested else [("", float(tail.sum()))])
        parents = pd.concat([head, pd.Series({bucket: tail.sum()})])

    children = []
    for parent in parents.index:
        ks = [(name, v) for name, v in sorted(kids[parent], key=lambda kv: -kv[1])]
        if len(ks) == 1 and not ks[0][0]:
            ks = [("", ks[0][1])]            # no sub-accounts: one solid arc
        elif len(ks) > sub_top:
            head, tail = ks[: sub_top - 1], ks[sub_top - 1:]
            ks = head + [(f"+{len(tail)} more", sum(v for _, v in tail))]
        children.append(ks)

    return parents, children, negatives, float(parents.sum())


# ----------------------------------------------------------------- rendering ---
def money(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".") if abs(x) < 1000 else f"{x:,.0f}"


def tint(hex_color: str, surface: str, amount: float) -> str:
    """Step one hue toward the surface — a one-hue ramp within a category."""
    c = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    s = [int(surface[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(
        round(ci + (si - ci) * amount) for ci, si in zip(c, s))


def render(series: pd.Series, children: list[list[tuple[str, float]]],
           total: float, currency: str, period: str,
           theme: dict, out: Path, title: str) -> None:
    import math

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # fixed slot order, never cycled; the fold-in bucket is always gray
    colors = [theme["other"] if lbl.startswith("Other") else theme["series"][i]
              for i, lbl in enumerate(series.index)]
    nested = any(len(ks) > 1 or ks[0][0] for ks in children)
    gap = dict(edgecolor=theme["surface"], linewidth=2)

    fig, ax = plt.subplots(figsize=(11, 6.6), dpi=160)
    fig.patch.set_facecolor(theme["surface"])
    ax.set_facecolor(theme["surface"])

    inner_r, inner_w = (0.70, 0.30) if nested else (1.0, 0.42)
    wedges, _ = ax.pie(
        series.values, colors=colors, startangle=90, counterclock=False,
        radius=inner_r, wedgeprops=dict(width=inner_w, **gap),
    )
    ax.set_position([0.02, 0.06, 0.52, 0.86])

    sub_wedges: list = []
    if nested:
        # outer ring: sub-accounts, each a step of its parent's own hue
        vals, cols, labels = [], [], []
        for color, ks in zip(colors, children):
            solo = len(ks) == 1
            for i, (name, value) in enumerate(ks):
                vals.append(value)
                cols.append(tint(color, theme["surface"],
                                 0.0 if solo else min(0.14 * i, 0.56)))
                # a lone unsplit arc repeats its parent — leave it unlabelled
                labels.append("" if solo else (name or "(direct)"))
        sub_wedges = ax.pie(
            vals, colors=cols, startangle=90, counterclock=False,
            radius=1.0, wedgeprops=dict(width=0.22, **gap),
        )[0]
        sub_wedges = list(zip(sub_wedges, labels, vals))

    # hero figure in the hole
    hole = inner_r - inner_w
    ax.text(0, 0.1 * hole / 0.58, f"{money(total)}", ha="center", va="center",
            fontsize=25 if not nested else 19, color=theme["ink"], weight="bold")
    ax.text(0, -0.22 * hole / 0.58, currency, ha="center", va="center",
            fontsize=12 if not nested else 10, color=theme["ink2"])

    def place(wedge, text: str, radius: float, size: float) -> None:
        ang = math.radians((wedge.theta1 + wedge.theta2) / 2)
        ax.text(radius * math.cos(ang), radius * math.sin(ang), text,
                ha="center", va="center", fontsize=size, color=theme["ink2"],
                linespacing=1.3)

    # direct labels (relief for sub-3:1 fills in light mode)
    if nested:
        # only the outer ring is labelled: an inner label would have to sit on
        # top of a fill, and ink-on-series never clears contrast reliably.
        # The legend carries every parent name, share and amount.
        for wedge, label, value in sub_wedges:
            if label and value / total * 100 >= 2.5:
                place(wedge, label, 1.14, 7.5)
    else:
        for wedge, (label, value) in zip(wedges, series.items()):
            if value / total * 100 >= 4:
                place(wedge, f"{label}\n{value / total * 100:.0f}%", 1.17, 8.5)

    # legend: colour chip + account + amount + share, in text ink
    y = 0.84
    fig.text(0.60, 0.93, title, fontsize=14, color=theme["ink"], weight="bold")
    fig.text(0.60, 0.885, f"{period} · {len(series)} categories",
             fontsize=9.5, color=theme["muted"])
    for color, (label, value) in zip(colors, series.items()):
        fig.patches.append(plt.Rectangle(
            (0.60, y - 0.005), 0.014, 0.018, color=color,
            transform=fig.transFigure, figure=fig))
        fig.text(0.625, y, label, fontsize=10, color=theme["ink"], va="baseline")
        fig.text(0.955, y, f"{money(value)}", fontsize=10, color=theme["ink2"],
                 va="baseline", ha="right", family="monospace")
        fig.text(0.885, y, f"{value / total * 100:5.1f}%", fontsize=10,
                 color=theme["muted"], va="baseline", ha="right",
                 family="monospace")
        y -= 0.062

    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, facecolor=theme["surface"])
    plt.close(fig)


# --------------------------------------------------------------------- main ---
def temp_png(slug: str) -> Path:
    """A throwaway PNG the viewer can open; the OS reaps it, not us."""
    fd, name = tempfile.mkstemp(prefix=f"expenses-{slug}-", suffix=".png")
    os.close(fd)
    return Path(name)


def main() -> None:
    default_journal = os.environ.get("LEDGER_FILE", str(Path.home() / ".hledger.journal"))
    p = argparse.ArgumentParser(
        description="Pie chart of hledger expenses (hledger is read-only).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Period accepts any hledger period expression: 'this month',\n"
               "'last month', 'last year', 'this year', '2026', 'jan..mar',\n"
               "'2026-01..2026-06', 'last 3 months' is NOT valid hledger —\n"
               "use 'from 2026-09' or an explicit range instead.")
    p.add_argument("-f", "--file", default=default_journal, help="journal file")
    p.add_argument("-p", "--period", default="this month",
                   help="hledger period expression (default: this month)")
    p.add_argument("-c", "--currency", help="commodity, e.g. '$gel' (default: biggest)")
    p.add_argument("-C", "--convert", metavar="CUR",
                   help="value every posting in CUR at its own date's rate and "
                        f"chart them together ({', '.join(CONVERTIBLE)})")
    p.add_argument("-d", "--depth", type=int, default=2, help="account depth (default 2)")
    p.add_argument("-t", "--top", type=int, default=7,
                   help="max slices; the rest fold into Other (default 7, max 8)")
    p.add_argument("-x", "--exclude", action="append", default=[], metavar="REGEX",
                   help="drop matching accounts (repeatable), e.g. -x transfers")
    p.add_argument("-s", "--sub-top", type=int, default=5, metavar="N",
                   help="max sub-slices per category on the outer ring "
                        "(only with --depth 3+; default 5)")
    p.add_argument("--theme", choices=("light", "dark"), default="light")
    p.add_argument("-o", "--output",
                   help="PNG path (default: a temp file, opened for you)")
    p.add_argument("--list-currencies", action="store_true",
                   help="print per-commodity totals for the period and exit")
    p.add_argument("--open", action=argparse.BooleanOptionalAction, default=True,
                   help="open the PNG when done (default: yes; --no-open to skip)")
    p.add_argument("query", nargs="*",
                   help="extra hledger query terms, e.g. 'not:tag:planned'")
    a = p.parse_args()

    if not shutil.which("hledger"):
        sys.exit("hledger not found on PATH")
    if not Path(a.file).is_file():
        sys.exit(f"journal not found: {a.file}")

    target = canon(a.convert) if a.convert else None
    if target and target not in CONVERTIBLE:
        sys.exit(f"cannot convert to {a.convert!r}; "
                 f"supported: {', '.join(CONVERTIBLE)}")

    skipped: set[str] = set()
    if target and not a.list_currencies:
        df, skipped, n = converted(a.file, a.period, a.depth, a.query, target)
        print(f"valued {n} postings in {target} at each posting's own date",
              file=sys.stderr)
    else:
        df = fetch(a.file, a.period, a.depth, a.query)
    if df.empty:
        sys.exit(f"No expenses found for period {a.period!r}.")

    if a.list_currencies:
        tot = df.groupby("commodity")["amount"].sum().sort_values(ascending=False)
        cnt = posting_counts(a.file, a.period, a.query)
        print(f"{a.period}:")
        for com, val in tot.items():
            print(f"  {com:>6}  {val:>16,.2f}  ({int(cnt.get(com, 0))} postings)")
        return

    currency = target or pick_currency(
        df, a.currency, posting_counts(a.file, a.period, a.query))
    series, children, negatives, total = shape(
        df, currency, min(a.top, 8), a.exclude, max(a.sub_top, 2))

    caption = a.period + (" · all currencies at historical rates" if target else "")
    slug = re.sub(r"[^a-z0-9]+", "-", f"{a.period} {currency}".lower()).strip("-")
    out = Path(a.output) if a.output else temp_png(slug)
    render(series, children, total, currency, caption, THEMES[a.theme], out,
           "Expenses by category")

    # table view — required relief, and handy on its own
    print(f"Expenses by category · {a.period} · {currency}")
    for (label, value), kids in zip(series.items(), children):
        print(f"  {label:<24} {value:>14,.2f} {value / total * 100:>6.1f}%")
        if len(kids) > 1 or kids[0][0]:
            for name, kv in kids:
                print(f"    {name or '(direct)':<22} {kv:>14,.2f}"
                      f" {kv / total * 100:>6.1f}%")
    print(f"  {'TOTAL':<24} {total:>14,.2f}")
    if target:
        if skipped:
            print(f"\n  not convertible, left out: {', '.join(sorted(skipped))}")
        print(f"  rates: nbg.gov.ge, per posting date, cached in"
              f" {rates_cache_path()}")
    elif others := sorted(set(df.commodity) - {currency}):
        print(f"\n  not charted (other commodities): {', '.join(others)}"
              f" — rerun with --currency or --convert")
    if not negatives.empty:
        print("\n  excluded (net negative, i.e. refunds/reimbursements):")
        for label, value in negatives.items():
            print(f"    {label:<22} {value:>14,.2f}")
    print(f"\n  → {out}")

    if a.open:
        subprocess.run(["xdg-open", str(out)], check=False)


# -------------------------------------------------------------------- tests ---
BAL_CSV = (
    '"account","commodity","balance"\n'
    '"expenses:groceries","$gel","5,093.28"\n'
    '"expenses:rent","$gel","7112.18"\n'
    '"expenses:utilities:batumi","$gel","576.93"\n'
    '"expenses:utilities:internet","$gel","358.00"\n'
    '"expenses:shortage","$gel","-120.00"\n'
    '"expenses","$gel","628.18"\n'
    '"expenses:father","$rub","143450.0000"\n'
)


def _frame(rows: list[tuple[str, str, float]]) -> "pd.DataFrame":
    return pd.DataFrame(rows, columns=["account", "commodity", "amount"])


class TempDirMixin:
    def tempdir(self) -> Path:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return Path(d.name)


class HledgerTests(unittest.TestCase):
    @patch("subprocess.run")
    def test_passes_file_and_returns_stdout(self, run):
        run.return_value = Mock(returncode=0, stdout="out", stderr="")
        self.assertEqual(hledger("/j.ldg", ["balance"]), "out")
        self.assertEqual(run.call_args[0][0], ["hledger", "--file", "/j.ldg", "balance"])

    @patch("subprocess.run")
    def test_nonzero_exit_aborts_with_stderr(self, run):
        run.return_value = Mock(returncode=1, stdout="", stderr="bad period")
        with self.assertRaises(SystemExit) as cm:
            hledger("/j.ldg", ["balance"])
        self.assertIn("bad period", str(cm.exception))


class FetchTests(unittest.TestCase):
    @patch(f"{__name__}.hledger")
    def test_parses_csv_and_strips_thousand_separators(self, h):
        h.return_value = BAL_CSV
        df = fetch("/j.ldg", "this year", 2, [])
        self.assertEqual(list(df.columns), ["account", "commodity", "amount"])
        self.assertAlmostEqual(
            df.loc[df.account == "expenses:groceries", "amount"].iloc[0], 5093.28)

    @patch(f"{__name__}.hledger")
    def test_builds_read_only_query(self, h):
        h.return_value = BAL_CSV
        fetch("/j.ldg", "last year", 3, ["tag:x"])
        args = h.call_args[0][1]
        self.assertEqual(args[0], "balance")
        self.assertIn("--depth", args)
        self.assertEqual(args[args.index("--depth") + 1], "3")
        self.assertEqual(args[args.index("--period") + 1], "last year")
        self.assertEqual(args[-1], "tag:x")

    @patch(f"{__name__}.hledger")
    def test_period_omitted_when_blank(self, h):
        h.return_value = BAL_CSV
        fetch("/j.ldg", "", 2, [])
        self.assertNotIn("--period", h.call_args[0][1])

    @patch(f"{__name__}.hledger")
    def test_empty_output_gives_empty_frame(self, h):
        h.return_value = ""
        self.assertTrue(fetch("/j.ldg", "2010", 2, []).empty)


class PostingCountsTests(unittest.TestCase):
    @patch(f"{__name__}.hledger")
    def test_counts_commodities_ignoring_digits_and_signs(self, h):
        h.return_value = (
            '"date","description","account","amount","total"\n'
            '"2026-01-01","a","expenses:x","$gel 12.50","x"\n'
            '"2026-01-02","b","expenses:y","$gel -3","x"\n'
            '"2026-01-03","c","expenses:z","$rub 1,000.00","x"\n'
        )
        counts = posting_counts("/j.ldg", "this year", [])
        self.assertEqual(counts["$gel"], 2)
        self.assertEqual(counts["$rub"], 1)


class PickCurrencyTests(unittest.TestCase):
    def setUp(self):
        self.df = _frame([("expenses:a", "$rub", 20000.0),
                          ("expenses:b", "$gel", 4000.0)])

    def test_explicit_currency_wins(self):
        self.assertEqual(
            pick_currency(self.df, "$gel", pd.Series({"$rub": 9})), "$gel")

    def test_unknown_currency_aborts(self):
        with self.assertRaises(SystemExit):
            pick_currency(self.df, "$usd", pd.Series(dtype=int))

    def test_default_follows_activity_not_magnitude(self):
        # $rub has the bigger number, but amounts across currencies are
        # not comparable — the busier commodity wins
        self.assertEqual(
            pick_currency(self.df, None, pd.Series({"$gel": 10, "$rub": 3})), "$gel")

    def test_falls_back_to_total_without_counts(self):
        self.assertEqual(
            pick_currency(self.df, None, pd.Series(dtype=int)), "$rub")

    def test_no_positive_amounts_aborts(self):
        with self.assertRaises(SystemExit):
            pick_currency(_frame([("expenses:a", "$gel", -5.0)]), None,
                          pd.Series(dtype=int))


class ShapeTests(unittest.TestCase):
    def test_strips_prefix_and_names_the_bare_account(self):
        df = _frame([("expenses:rent", "$gel", 100.0),
                     ("expenses", "$gel", 20.0)])
        series, _, _, total = shape(df, "$gel", 7, [], 5)
        self.assertEqual(list(series.index), ["rent", "(unclassified)"])
        self.assertEqual(total, 120.0)

    def test_drops_other_commodities(self):
        df = _frame([("expenses:rent", "$gel", 100.0),
                     ("expenses:rent", "$rub", 9999.0)])
        series, _, _, _ = shape(df, "$gel", 7, [], 5)
        self.assertEqual(series.to_dict(), {"rent": 100.0})

    def test_excludes_are_case_insensitive_regexes(self):
        df = _frame([("expenses:Transfers", "$gel", 100.0),
                     ("expenses:rent", "$gel", 50.0)])
        series, _, _, _ = shape(df, "$gel", 7, ["transfer"], 5)
        self.assertEqual(list(series.index), ["rent"])

    def test_negatives_are_reported_not_charted(self):
        df = _frame([("expenses:rent", "$gel", 100.0),
                     ("expenses:shortage", "$gel", -30.0)])
        series, _, negatives, total = shape(df, "$gel", 7, [], 5)
        self.assertEqual(list(series.index), ["rent"])
        self.assertEqual(negatives.to_dict(), {"shortage": -30.0})
        self.assertEqual(total, 100.0)

    def test_all_negative_aborts(self):
        with self.assertRaises(SystemExit):
            shape(_frame([("expenses:a", "$gel", -5.0)]), "$gel", 7, [], 5)

    def test_tail_folds_into_other_bucket(self):
        df = _frame([(f"expenses:a{i}", "$gel", float(10 - i)) for i in range(10)])
        series, _, _, total = shape(df, "$gel", 4, [], 5)
        self.assertEqual(list(series.index)[:3], ["a0", "a1", "a2"])
        self.assertEqual(series.index[-1], "Other (7)")
        self.assertEqual(series.iloc[-1], sum(range(1, 8)))
        self.assertEqual(total, sum(range(1, 11)))

    def test_depth_two_keeps_the_other_bucket_unsplit(self):
        # regression: the fold-in bucket must not fake an outer ring
        df = _frame([(f"expenses:a{i}", "$gel", float(10 - i)) for i in range(10)])
        _, children, _, _ = shape(df, "$gel", 4, [], 5)
        self.assertEqual(children[-1], [("", float(sum(range(1, 8))))])
        self.assertTrue(all(len(ks) == 1 and not ks[0][0] for ks in children))

    def test_sub_accounts_become_children(self):
        df = _frame([("expenses:utilities:batumi", "$gel", 60.0),
                     ("expenses:utilities:internet", "$gel", 40.0),
                     ("expenses:rent", "$gel", 200.0)])
        series, children, _, _ = shape(df, "$gel", 7, [], 5)
        self.assertEqual(list(series.index), ["rent", "utilities"])
        self.assertEqual(children[0], [("", 200.0)])
        self.assertEqual(children[1], [("batumi", 60.0), ("internet", 40.0)])

    def test_bare_parent_posting_is_a_child_alongside_sub_accounts(self):
        df = _frame([("expenses:gifts:mother", "$gel", 60.0),
                     ("expenses:gifts", "$gel", 10.0)])
        _, children, _, _ = shape(df, "$gel", 7, [], 5)
        self.assertEqual(children[0], [("mother", 60.0), ("", 10.0)])

    def test_children_beyond_sub_top_fold(self):
        df = _frame([(f"expenses:p:c{i}", "$gel", float(10 - i)) for i in range(6)])
        _, children, _, _ = shape(df, "$gel", 7, [], 3)
        self.assertEqual(children[0][:2], [("c0", 10.0), ("c1", 9.0)])
        self.assertEqual(children[0][2], ("+4 more", 8.0 + 7.0 + 6.0 + 5.0))

    def test_other_bucket_splits_once_sub_accounts_exist(self):
        rows = [("expenses:big:x", "$gel", 100.0)]
        rows += [(f"expenses:s{i}", "$gel", float(5 - i)) for i in range(4)]
        series, children, _, _ = shape(_frame(rows), "$gel", 2, [], 5)
        self.assertEqual(series.index[-1], "Other (4)")
        self.assertEqual(children[-1],
                         [("s0", 5.0), ("s1", 4.0), ("s2", 3.0), ("s3", 2.0)])


class TintTests(unittest.TestCase):
    def test_zero_keeps_the_hue(self):
        self.assertEqual(tint("#2a78d6", "#fcfcfb", 0.0), "#2a78d6")

    def test_full_reaches_the_surface(self):
        self.assertEqual(tint("#2a78d6", "#fcfcfb", 1.0), "#fcfcfb")

    def test_steps_toward_a_dark_surface_get_darker(self):
        step = tint("#3987e5", "#1a1a19", 0.5)
        self.assertLess(int(step[1:3], 16), 0x39)


class MoneyTests(unittest.TestCase):
    def test_small_amounts_drop_trailing_zeros(self):
        self.assertEqual(money(12.50), "12.5")
        self.assertEqual(money(12.00), "12")

    def test_large_amounts_are_rounded_and_grouped(self):
        self.assertEqual(money(1324731.54), "1,324,732")


RATES_2025_12_01 = {"GEL": 1.0, "USD": 2.7029, "EUR": 3.1248, "RUB": 0.034719}


def _nbg_payload(**rates) -> bytes:
    """NBG's shape: GEL per `quantity` units, quantity 100 for cheap units."""
    return json.dumps([{"date": "2025-12-01T00:00:00.000Z", "currencies": [
        {"code": code, "rate": rate, "quantity": qty}
        for code, (rate, qty) in rates.items()]}]).encode()


def _urlopen_returning(payload: bytes):
    resp = Mock()
    resp.read.return_value = payload
    resp.__enter__ = Mock(return_value=resp)
    resp.__exit__ = Mock(return_value=False)
    return Mock(return_value=resp)


class CanonTests(unittest.TestCase):
    def test_accepts_journal_and_iso_spellings(self):
        self.assertEqual(canon("$rub"), "RUB")
        self.assertEqual(canon("gel"), "GEL")
        self.assertEqual(canon(" $USD "), "USD")


class RatesCachePathTests(unittest.TestCase):
    def test_honours_xdg_cache_home(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "/c"}):
            self.assertEqual(rates_cache_path(),
                             Path("/c/expenses-pie/nbg-rates.json"))

    def test_expands_variables(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "$HOME/c"}):
            self.assertEqual(rates_cache_path().parent.parent,
                             Path(os.environ["HOME"]) / "c")

    def test_falls_back_to_dot_cache(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(rates_cache_path(),
                             Path.home() / ".cache/expenses-pie/nbg-rates.json")


class RatesCacheIOTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.cache = self.tempdir()
        self.env = patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.cache)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_round_trip_creates_the_directory(self):
        write_rates_cache({"2025-12-01": RATES_2025_12_01})
        self.assertEqual(read_rates_cache()["2025-12-01"], RATES_2025_12_01)

    def test_missing_cache_reads_as_empty(self):
        self.assertEqual(read_rates_cache(), {})

    def test_corrupt_cache_reads_as_empty(self):
        path = rates_cache_path()
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        self.assertEqual(read_rates_cache(), {})

    def test_unwritable_cache_warns_but_does_not_raise(self):
        with patch.object(Path, "mkdir", side_effect=OSError("read-only")), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            write_rates_cache({"2025-12-01": RATES_2025_12_01})
        self.assertIn("could not write", err.getvalue())


class DownloadRatesTests(unittest.TestCase):
    def test_divides_by_quantity_and_pins_gel(self):
        payload = _nbg_payload(USD=(2.7029, 1), EUR=(3.1248, 1), RUB=(3.4719, 100))
        with patch("urllib.request.urlopen", _urlopen_returning(payload)):
            day = download_rates("2025-12-01")
        self.assertEqual(day["GEL"], 1.0)
        self.assertAlmostEqual(day["RUB"], 0.034719)
        self.assertAlmostEqual(day["USD"], 2.7029)

    def test_requests_the_asked_for_date(self):
        payload = _nbg_payload(USD=(2.7, 1), EUR=(3.1, 1), RUB=(3.4, 100))
        opener = _urlopen_returning(payload)
        with patch("urllib.request.urlopen", opener):
            download_rates("2024-05-05")
        self.assertIn("date=2024-05-05", opener.call_args[0][0])

    def test_empty_payload_raises(self):
        with patch("urllib.request.urlopen", _urlopen_returning(b"[]")):
            with self.assertRaises(ValueError):
                download_rates("2025-12-01")

    def test_incomplete_payload_raises(self):
        payload = _nbg_payload(USD=(2.7029, 1))          # no EUR, no RUB
        with patch("urllib.request.urlopen", _urlopen_returning(payload)):
            with self.assertRaisesRegex(ValueError, "EUR"):
                download_rates("2025-12-01")


class RateTableTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.cache = self.tempdir()
        self.env = patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.cache)})
        self.env.start()
        self.addCleanup(self.env.stop)

    @patch(f"{__name__}.download_rates")
    def test_a_warm_cache_never_hits_the_network(self, dl):
        write_rates_cache({"2025-12-01": RATES_2025_12_01})
        table = rate_table({"2025-12-01"})
        dl.assert_not_called()
        self.assertEqual(table["2025-12-01"], RATES_2025_12_01)

    @patch(f"{__name__}.download_rates", return_value=RATES_2025_12_01)
    def test_downloads_only_the_missing_dates_and_caches_them(self, dl):
        write_rates_cache({"2025-12-01": RATES_2025_12_01})
        with patch("sys.stderr", new_callable=io.StringIO):
            table = rate_table({"2025-12-01", "2025-12-02"})
        self.assertEqual(dl.call_args_list, [(("2025-12-02",),)])
        self.assertEqual(set(table), {"2025-12-01", "2025-12-02"})
        self.assertIn("2025-12-02", read_rates_cache())

    @patch(f"{__name__}.download_rates", return_value=RATES_2025_12_01)
    def test_todays_provisional_rate_is_not_persisted(self, _dl):
        today = dt.date.today().isoformat()
        with patch("sys.stderr", new_callable=io.StringIO):
            table = rate_table({today})
        self.assertIn(today, table)                      # usable this run
        self.assertNotIn(today, read_rates_cache())      # but not remembered

    @patch(f"{__name__}.download_rates", side_effect=urllib.error.URLError("down"))
    def test_cold_cache_plus_dead_network_is_fatal(self, _dl):
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as cm:
                rate_table({"2025-12-01"})
        self.assertIn("cannot convert", str(cm.exception))
        self.assertIn(str(rates_cache_path()), str(cm.exception))

    @patch(f"{__name__}.download_rates")
    def test_one_bad_date_fails_the_whole_run(self, dl):
        dl.side_effect = lambda d: (RATES_2025_12_01 if d == "2025-12-01"
                                    else _raise(ValueError("no rates")))
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                rate_table({"2025-12-01", "2025-12-02"})


def _raise(exc):
    raise exc


REGISTER_CSV = (
    '"txnidx","date","code","description","account","amount","total"\n'
    '"1","2025-12-01","","coffee","expenses:cafe","$rub 100.0000","x"\n'
    '"2","2025-12-01","","rent","expenses:rent","$gel 700.00","x"\n'
    '"3","2025-12-01","","book","expenses:fun","$usd 10.00","x"\n'
    '"4","2025-12-01","","mushrooms","expenses:fun","🍄 3.00","x"\n'
    '"5","2025-12-01","","nil","expenses:fun","0","x"\n'
)


class ConvertedTests(unittest.TestCase):
    def _convert(self, target="GEL", csv_text=REGISTER_CSV):
        with patch(f"{__name__}.hledger", return_value=csv_text), \
             patch(f"{__name__}.rate_table",
                   return_value={"2025-12-01": RATES_2025_12_01}):
            return converted("/j.ldg", "last year", 2, [], target)

    def test_each_posting_is_valued_at_its_own_dates_rate(self):
        df, _, n = self._convert()
        amounts = dict(zip(df.account, df.amount))
        # 100 RUB at 3.4719 GEL per 100 — the worked example
        self.assertAlmostEqual(amounts["expenses:cafe"], 3.4719, places=4)
        self.assertAlmostEqual(amounts["expenses:rent"], 700.0)
        self.assertEqual(n, 3)

    def test_cross_rate_goes_through_gel(self):
        df, _, _ = self._convert(target="USD")
        amounts = dict(zip(df.account, df.amount))
        self.assertAlmostEqual(amounts["expenses:rent"], 700 / 2.7029, places=6)
        self.assertAlmostEqual(amounts["expenses:fun"], 10.0, places=6)

    def test_everything_lands_in_one_commodity(self):
        df, _, _ = self._convert()
        self.assertEqual(set(df.commodity), {"GEL"})

    def test_postings_of_one_account_are_summed(self):
        df, _, _ = self._convert()
        self.assertEqual(list(df.account).count("expenses:fun"), 1)

    def test_unconvertible_commodities_are_reported(self):
        _, skipped, _ = self._convert()
        self.assertEqual(skipped, {"🍄"})

    def test_a_bare_zero_is_not_a_currency(self):
        _, skipped, _ = self._convert()
        self.assertNotIn("(no commodity)", skipped)

    def test_nothing_convertible_aborts(self):
        rows = ('"date","account","amount"\n'
                '"2025-12-01","expenses:fun","🍄 3.00"\n')
        with self.assertRaises(SystemExit) as cm:
            self._convert(csv_text=rows)
        self.assertIn("🍄", str(cm.exception))

    def test_uses_register_so_every_posting_keeps_its_date(self):
        with patch(f"{__name__}.hledger", return_value=REGISTER_CSV) as h, \
             patch(f"{__name__}.rate_table",
                   return_value={"2025-12-01": RATES_2025_12_01}):
            converted("/j.ldg", "last year", 3, ["tag:x"], "GEL")
        args = h.call_args[0][1]
        self.assertEqual(args[0], "register")
        self.assertEqual(args[args.index("--depth") + 1], "3")
        self.assertEqual(args[-1], "tag:x")


class TempPngTests(unittest.TestCase):
    def test_png_suffix_and_readable_name(self):
        path = temp_png("last-year-rub")
        self.addCleanup(path.unlink, missing_ok=True)
        self.assertEqual(path.suffix, ".png")
        self.assertTrue(path.name.startswith("expenses-last-year-rub-"))

    def test_each_call_is_unique_and_already_exists(self):
        a, b = temp_png("x"), temp_png("x")
        self.addCleanup(a.unlink, missing_ok=True)
        self.addCleanup(b.unlink, missing_ok=True)
        self.assertNotEqual(a, b)
        self.assertTrue(a.is_file())


class RenderTests(TempDirMixin, unittest.TestCase):
    def _render(self, series, children, **kw):
        out = self.tempdir() / "sub" / "chart.png"      # parents are created
        render(series, children, float(series.sum()), "$gel", "last year",
               THEMES[kw.get("theme", "light")], out, "Expenses by category")
        return out

    def test_flat_chart_is_written(self):
        series = pd.Series({"rent": 100.0, "food": 50.0})
        out = self._render(series, [[("", 100.0)], [("", 50.0)]])
        self.assertTrue(out.is_file())
        self.assertGreater(out.stat().st_size, 1000)

    def test_nested_chart_is_written_in_dark_mode(self):
        series = pd.Series({"rent": 100.0, "utilities": 50.0})
        out = self._render(series, [[("", 100.0)], [("a", 30.0), ("b", 20.0)]],
                           theme="dark")
        self.assertTrue(out.is_file())

    def test_eight_slices_never_reuse_a_hue(self):
        series = pd.Series({f"c{i}": float(8 - i) for i in range(8)})
        self.assertEqual(len(set(THEMES["light"]["series"][:8])), 8)
        self.assertTrue(self._render(series, [[("", v)] for v in series]).is_file())


class MainTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = self.tempdir()
        self.journal = self.tmp / "j.ldg"
        self.journal.write_text("")
        self.out = self.tmp / "chart.png"

    def _run(self, *argv) -> str:
        with patch("sys.argv", ["expenses-pie.py", "-f", str(self.journal), *argv]), \
             patch("subprocess.run") as run, \
             patch("sys.stderr", new_callable=io.StringIO), \
             patch("sys.stdout", new_callable=io.StringIO) as stdout:
            main()
            self.viewer_calls = [c[0][0] for c in run.call_args_list]
        return stdout.getvalue()

    @patch(f"{__name__}.hledger")
    def test_renders_and_prints_the_table(self, h):
        h.return_value = BAL_CSV
        text = self._run("-p", "this year", "-c", "$gel", "-o", str(self.out))
        self.assertTrue(self.out.is_file())
        self.assertIn("rent", text)
        self.assertIn("TOTAL", text)
        self.assertIn("not charted (other commodities): $rub", text)
        self.assertIn("excluded (net negative", text)

    @patch(f"{__name__}.hledger")
    def test_depth_three_prints_indented_sub_accounts(self, h):
        h.return_value = BAL_CSV
        text = self._run("-d", "3", "-c", "$gel", "-o", str(self.out))
        self.assertIn("    batumi", text)

    @patch(f"{__name__}.rate_table",
           return_value={"2025-12-01": RATES_2025_12_01})
    @patch(f"{__name__}.hledger", return_value=REGISTER_CSV)
    def test_convert_charts_every_currency_as_one(self, _h, _rates):
        text = self._run("-C", "gel", "-o", str(self.out))
        self.assertTrue(self.out.is_file())
        self.assertIn("· GEL", text)
        self.assertIn("not convertible, left out: 🍄", text)
        self.assertIn("rates: nbg.gov.ge", text)

    @patch(f"{__name__}.rate_table",
           return_value={"2025-12-01": RATES_2025_12_01})
    @patch(f"{__name__}.hledger", return_value=REGISTER_CSV)
    def test_convert_total_matches_the_cross_rates(self, _h, _rates):
        text = self._run("-C", "usd", "-o", str(self.out))
        expected = (100 * 0.034719 + 700 + 10 * 2.7029) / 2.7029
        self.assertIn(f"{expected:,.2f}", text)

    def test_unsupported_target_currency_aborts(self):
        with patch("sys.argv", ["expenses-pie.py", "-f", str(self.journal),
                                "-C", "btc"]):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertIn("supported: GEL, USD, EUR, RUB", str(cm.exception))

    @patch(f"{__name__}.hledger")
    def test_list_currencies_short_circuits(self, h):
        h.return_value = BAL_CSV
        text = self._run("--list-currencies", "-o", str(self.out))
        self.assertIn("$gel", text)
        self.assertIn("$rub", text)
        self.assertFalse(self.out.exists())

    @patch(f"{__name__}.hledger", return_value="")
    def test_empty_period_aborts(self, _h):
        with self.assertRaises(SystemExit) as cm:
            self._run("-p", "2010", "-o", str(self.out))
        self.assertIn("No expenses found", str(cm.exception))

    @patch(f"{__name__}.hledger")
    def test_default_output_is_a_temp_png(self, h):
        h.return_value = BAL_CSV
        text = self._run("-p", "last year", "-c", "$gel")
        written = Path(text.rsplit("→ ", 1)[1].strip())
        self.addCleanup(written.unlink, missing_ok=True)
        self.assertEqual(written.suffix, ".png")
        self.assertEqual(written.parent, Path(tempfile.gettempdir()))
        self.assertGreater(written.stat().st_size, 1000)

    @patch(f"{__name__}.hledger")
    def test_the_chart_is_opened_by_default(self, h):
        h.return_value = BAL_CSV
        self._run("-c", "$gel", "-o", str(self.out))
        self.assertEqual(self.viewer_calls, [["xdg-open", str(self.out)]])

    @patch(f"{__name__}.hledger")
    def test_no_open_suppresses_the_viewer(self, h):
        h.return_value = BAL_CSV
        self._run("-c", "$gel", "-o", str(self.out), "--no-open")
        self.assertEqual(self.viewer_calls, [])
        self.assertTrue(self.out.is_file())

    def test_missing_journal_aborts(self):
        with patch("sys.argv", ["expenses-pie.py", "-f", str(self.tmp / "nope.ldg")]):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertIn("journal not found", str(cm.exception))

    @patch("shutil.which", return_value=None)
    def test_missing_hledger_aborts(self, _which):
        with patch("sys.argv", ["expenses-pie.py", "-f", str(self.journal)]):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertIn("hledger not found", str(cm.exception))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        sys.argv.pop(1)
        unittest.main()
    else:
        main()
