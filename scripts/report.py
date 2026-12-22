import csv
import datetime as dt
import itertools
import json
import os
import statistics
import sys
from collections import Counter
from pathlib import Path

CODE = Path(__file__).resolve().parent.parent
# Results are read and written here: the checkout of the `data` branch in CI, ./out locally by default.
ROOT = Path(os.environ.get("DATA_DIR") or CODE / "out")
TREND_MIN_DAYS = 7  # compare the latest survey with one at least this many days older
# README lives on the `data` branch; the docs and code on `main`.
CODE_URL = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', 'ph10vis/anti-bot-versioning')}/blob/main"


def table(header: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(header) + " |", "|" + "---|" * len(header),
            *("| " + " | ".join(str(c) for c in row) + " |" for row in rows)]


def release_date(entry: dict) -> str:
    """Best known date of a release: build date, else first archive capture, else first live sighting."""
    return (entry.get("build_date") or entry.get("archived_first") or entry.get("first_seen") or "")[:10]


def versions_section(state: dict, releases: dict) -> list[str]:
    t = state["targets"]
    rows = []
    for label, target in (("reCAPTCHA (web)", "api"), ("reCAPTCHA Enterprise", "enterprise"),
                          ("reCAPTCHA Android SDK", "recaptcha-android"), ("Cloudflare Turnstile", "turnstile")):
        if target not in t:
            continue
        version = t[target]["version"]
        entry = releases.get(t[target]["provider"], {}).get(version, {})
        rows.append([label, f"`{version}`", release_date(entry) or "-", (entry.get("first_seen") or "")[:10] or "-"])
    out = ["## Current versions", "", *table(["product", "version", "released", "first seen here"], rows)]
    if news := t.get("turnstile-changelog"):
        entry = releases.get("rss", {}).get(news["version"], {})
        out += ["", f"Latest Turnstile changelog entry: [{news['title']}]({news['version']}) ({release_date(entry)})"]
    return out


def cadence_section(releases: dict) -> list[str]:
    out = ["## Release cadence", ""]
    years: dict[str, Counter] = {}
    for provider, label in (("recaptcha", "reCAPTCHA"), ("turnstile", "Turnstile")):
        dates = sorted(d for e in releases.get(provider, {}).values() if (d := release_date(e)))
        years[label] = Counter(d[:4] for d in dates)
        recent = [dt.date.fromisoformat(d) for d in dates if d >= (dt.date.fromisoformat(dates[-1]) - dt.timedelta(days=365)).isoformat()]
        gaps = [(b - a).days for a, b in itertools.pairwise(recent) if (b - a).days > 0]
        if gaps:
            out.append(f"- **{label}**: {len(dates)} versions since {dates[0][:7]}; in the last 12 months a new "
                       f"one every **{statistics.median(gaps):.0f} days** (median).")
    all_years = sorted({y for c in years.values() for y in c})
    out += ["", *table(["year", *years], [[y, *(c.get(y, 0) for c in years.values())] for y in all_years])]
    latest = sorted(((release_date(e), rid) for rid, e in releases.get("recaptcha", {}).items()), reverse=True)[:5]
    out += ["", "Latest reCAPTCHA releases:", "",
            *table(["release", "date", "seen via"],
                   [[f"`{rid}`", d, ", ".join(releases["recaptcha"][rid].get("seen_via", []))] for d, rid in latest])]
    return out


def diffs_section(releases: dict) -> list[str]:
    reports = []
    for path in (ROOT / "diffs").glob("*/*.md"):
        old, _, new = path.stem.partition("..")
        reports.append((release_date(releases.get(path.parent.name, {}).get(new, {})), path, old, new))
    if not reports:
        return []
    rows = [[f"[{p.parent.name}]({p.relative_to(ROOT)})", f"`{old}` → `{new}`", d or "-"]
            for d, p, old, new in sorted(reports, reverse=True)[:6]]
    return ["## Latest diffs", "",
            ("What changed between versions: UI text, CSS, class names and URLs for reCAPTCHA (its code is "
            "re-obfuscated on every build), the de-minified code for Turnstile."), "",
            *table(["provider", "versions", "released"], rows)]


def survey_section(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    latest = max(r["date"] for r in rows)
    today = [r for r in rows if r["date"] == latest]
    n = len(today)
    split = lambda r, k: [v for v in r[k].split("|") if v]
    providers = Counter(p for r in today for p in split(r, "providers"))
    types = Counter(t for r in today for t in split(r, "recaptcha_types"))
    none = sum(1 for r in today if not split(r, "providers"))
    multi = sum(1 for r in today if len(split(r, "providers")) > 1)
    pct = lambda c: f"{100 * c / n:.0f}%"
    out = ["## Who uses what", "",
           (f"Survey of {n} sites on {latest} (the top Tranco sites with a CAPTCHA/bot provider, plus a few "
           f"hand-picked ones): **{n - none}** show a provider, **{multi}** use more than one."), "",
           *table(["provider", "sites", "share"], [[p, c, pct(c)] for p, c in providers.most_common()]), "",
           "reCAPTCHA integration:", "",
           *table(["type", "sites"], [[t, c] for t, c in types.most_common()]), "",
           ("`*-configured` / `key-only`: the key is in the page config but reCAPTCHA loads only on a later "
           "action (e.g. YouTube's `RECAPTCHA_V3_SITEKEY`)."), "",
           ("Seen from a GitHub Actions runner (datacenter IP): Cloudflare challenges and Turnstile appear more "
           "often than for a home connection. Comparisons over time are like for like.")]

    older = [d for d in {r["date"] for r in rows}
             if dt.date.fromisoformat(latest) - dt.date.fromisoformat(d) >= dt.timedelta(days=TREND_MIN_DAYS)]
    if older:
        base = max(older)
        before = Counter(p for r in rows if r["date"] == base for p in split(r, "providers"))
        out += ["", f"### Change since {base}", "",
                *table(["provider", base, latest, "change"],
                       [[p, before.get(p, 0), providers.get(p, 0), f"{providers.get(p, 0) - before.get(p, 0):+d}"]
                        for p in sorted(set(before) | set(providers), key=lambda p: -providers.get(p, 0))])]
    return out


def main() -> int:
    state = json.loads((ROOT / "state.json").read_text())
    releases = json.loads((ROOT / "releases.json").read_text())
    obs = ROOT / "data" / "observations.csv"
    rows = list(csv.DictReader(obs.open())) if obs.exists() else []
    lines = ["# anti-bot-versioning", "",
             ("Tracks CAPTCHA/anti-bot client releases (reCAPTCHA, Cloudflare Turnstile, the reCAPTCHA Android SDK) "
             "hourly and surveys which top sites use which provider daily. Every change is a commit; this page is "
             "generated from the data by `scripts/report.py`."), "",
             *versions_section(state, releases), "", *cadence_section(releases), "", *diffs_section(releases), "", *survey_section(rows), "",
             "## More", "",
             "- [SITES.md](SITES.md): every surveyed site with its providers, types, language and release",
             "- [CHANGELOG.md](CHANGELOG.md): versions as they were detected",
             "- [releases.json](releases.json): every version ever seen, with dates (history from the Wayback Machine)",
             (f"- [How it works]({CODE_URL}/docs/how-it-works.md): what is fetched, how, and where it is stored; "
             f"the code is on the [`main` branch]({CODE_URL})")]
    (ROOT / "README.md").write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
