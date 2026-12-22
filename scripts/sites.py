import argparse
import contextlib
import csv
import datetime as dt
import io
import itertools
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import tldextract
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

CODE = Path(__file__).resolve().parent.parent
# Results are read and written here: the checkout of the `data` branch in CI, ./out locally by default.
ROOT = Path(os.environ.get("DATA_DIR") or CODE / "out")
CONFIG = json.loads((CODE / "config.json").read_text())

LOADER_RE = re.compile(r"^https://(?:www\.)?(google\.com|recaptcha\.net)/recaptcha/(api|enterprise)\.js")
ANCHOR_RE = re.compile(r"/recaptcha/(api2|enterprise)/anchor\?")
BUNDLE_RE = re.compile(r"/recaptcha/releases/([A-Za-z0-9_-]+)/recaptcha__([a-z_]+)\.js")
SITEKEY_RE = re.compile(r"\b6L[0-9A-Za-z_-]{38}\b")
# A key assigned to a named field ("RECAPTCHA_V3_SITEKEY":"6L…", siteKey = '6L…') or a data-sitekey attribute.
NAMED_KEY_RE = re.compile(r"""["']?([\w.-]{1,80})["']?\s*[:=]\s*["'](6L[0-9A-Za-z_-]{38})["']""")
# Turnstile keys only from the widget iframe URL or a data-sitekey attribute: a bare "0x…"
# pattern over the whole page also matches crypto addresses.
TURNSTILE_KEY_RE = re.compile(
    r"challenges\.cloudflare\.com/cdn-cgi/challenge-platform/.*?/([0-3]x[0-9A-Za-z_-]{20,})/"
    r"|data-sitekey=[\"']([0-3]x[0-9A-Za-z_-]{20,})"
)
HTML_LANG_RE = re.compile(r"<html[^>]*\blang\s*=\s*[\"']?([A-Za-z-]+)", re.IGNORECASE)
OTHER_PROVIDERS = {  # matched against request URLs only
    "hcaptcha": re.compile(r"hcaptcha\.com/1/api\.js|js\.hcaptcha\.com"),
    "turnstile": re.compile(r"challenges\.cloudflare\.com/turnstile"),
    "friendlycaptcha": re.compile(r"friendlycaptcha"),
    "arkose": re.compile(r"arkoselabs\.com|funcaptcha"),
    "geetest": re.compile(r"geetest\.com"),
    "cloudflare-challenge": re.compile(r"/cdn-cgi/challenge-platform/h/[a-z]/(orchestrate|flow)/"),
    "cloudflare-botmgmt": re.compile(r"/cdn-cgi/challenge-platform/scripts/jsd/"),
    "aws-waf-captcha": re.compile(r"captcha-sdk\.awswaf\.com|\.token\.awswaf\.com"),
}
LOGIN_WORDS = r"log ?in|sign ?in|signin|login|sign ?up|signup|register|create account|iniciar sesi|connexion|anmelden|entrar|войти|ログイン|登录"
LOGIN_JS = """() => {
  const rx = /(""" + LOGIN_WORDS + """)/i;
  for (const a of document.querySelectorAll('a[href]')) {
    const t = (a.textContent || '') + ' ' + a.getAttribute('href');
    if (rx.test(t) && a.href.startsWith('http')) return a.href;
  }
  return null;
}"""
# Same lookup over raw HTML, for pages too busy to run LOGIN_JS.
LINK_RE = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"'#][^"']*)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)
LOGIN_RE = re.compile(LOGIN_WORDS, re.IGNORECASE)
DOMAINS = tldextract.TLDExtract(suffix_list_urls=())  # bundled public-suffix list, no network
TRANSIENT_NET_RE = re.compile(r"ERR_(ADDRESS_UNREACHABLE|CONNECTION_RESET|CONNECTION_CLOSED|NETWORK_CHANGED|TIMED_OUT)|Timeout")
LIST_FIELDS = ("providers", "recaptcha_types", "loader_domains", "hl", "bundle_langs", "releases",
               "page_lang", "sitekeys", "turnstile_sitekeys")


def site_of(url_or_host: str) -> str:
    """Registrable domain: www.bbc.co.uk -> bbc.co.uk, accounts.google.com -> google.com."""
    return DOMAINS(url_or_host).top_domain_under_public_suffix or url_or_host


# --- one page ---------------------------------------------------------------------------

def is_provider_request(url: str) -> bool:
    return bool(LOADER_RE.search(url) or ANCHOR_RE.search(url) or any(rx.search(url) for rx in OTHER_PROVIDERS.values()))


def capture(browser, ua: str, url: str) -> dict:
    """Load a page in headless Chromium and record everything analyze() needs.

    Waits adaptively instead of for fixed times: done shortly after the first CAPTCHA/bot request
    (so its widget iframe can load), or once the network has been quiet for `quiet_ms` with nothing
    seen, capped at `max_wait_ms`. Fixed waits miss late scripts when the machine is busy.
    """
    max_wait, quiet = CONFIG.get("max_wait_ms", 15000) / 1000, CONFIG.get("quiet_ms", 3000) / 1000
    ctx = browser.new_context(user_agent=ua, locale="en-US")
    page = ctx.new_page()
    requests: list[str] = []
    net = {"inflight": 0, "last": time.monotonic(), "hit": None}

    def on_request(r) -> None:
        requests.append(r.url)
        net["inflight"] += 1
        net["last"] = time.monotonic()
        if net["hit"] is None and is_provider_request(r.url):
            net["hit"] = net["last"]

    def on_done(_r) -> None:
        net["inflight"] -= 1
        net["last"] = time.monotonic()

    page.on("request", on_request)
    page.on("requestfinished", on_done)
    page.on("requestfailed", on_done)
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        deadline = time.monotonic() + max_wait
        while (now := time.monotonic()) < deadline:
            idle_for = now - net["last"] if net["inflight"] <= 0 else 0
            if net["hit"] is not None and (now - net["hit"] >= 4 or idle_for >= 1):
                break  # provider seen and its follow-up requests (anchor iframe) settled
            if net["hit"] is None and idle_for >= quiet:
                break  # page quiet and nothing seen
            page.wait_for_timeout(250)  # events are dispatched while waiting
        # evaluate() and content() run on the page's main thread and have no timeout. A busy page (e.g. a
        # Cloudflare challenge doing proof-of-work, gitlab.com from a datacenter IP) blocks them for minutes,
        # so check that the page answers first; if not, take the HTML from the network instead of the DOM.
        try:
            page.wait_for_function("() => true", timeout=3000)
            login, html = page.evaluate(LOGIN_JS), page.content()
        except PlaywrightError:
            login, html = None, ""
            with contextlib.suppress(PlaywrightError):
                html = resp.text() if resp else ""
            for href, text in LINK_RE.findall(html):
                if LOGIN_RE.search(f"{text} {href}") and (link := urllib.parse.urljoin(page.url, href)).startswith("http"):
                    login = link
                    break
        return {"url": url, "final_url": page.url, "http_status": resp.status if resp else 0,
                "login_link": login, "html": html, "requests": requests}
    finally:
        ctx.close()


def configured_type(field: str) -> str:
    """Type of a key that sits in page config but whose widget never loaded, read from the field name."""
    f = field.lower()
    if "enterprise" in f:
        return "enterprise-configured"
    if re.search(r"v3|recaptcha3|score", f):
        return "v3-configured"
    if re.search(r"v2|recaptcha2|checkbox|invisible", f) or f == "data-sitekey":
        return "v2-configured"
    return "key-only"


def recaptcha_type(enterprise: bool, kind: str) -> str:
    if enterprise:
        return f"enterprise-{kind}"
    return "v3" if kind == "score" else f"v2-{kind}"


def analyze(page: dict) -> dict:
    """Classify CAPTCHA usage from a captured page (pure: no I/O)."""
    html, reqs = page["html"], page["requests"]
    loaders, anchors = [], []
    for u in reqs:
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(u).query).items()}
        if m := LOADER_RE.search(u):
            loaders.append({"domain": m.group(1), "kind": m.group(2),
                            "render": query.get("render"), "hl": query.get("hl")})
        elif m := ANCHOR_RE.search(u):
            anchors.append({"api": m.group(1), "sitekey": query.get("k"), "hl": query.get("hl"),
                            "release": query.get("v"), "size": query.get("size", "normal")})
    bundles = {m.groups() for u in reqs if (m := BUNDLE_RE.search(u))}

    score_keys = {lo["render"] for lo in loaders if lo["render"] not in (None, "explicit", "onload")}
    types = {
        recaptcha_type(a["api"] == "enterprise",
                       "score" if a["sitekey"] in score_keys else "invisible" if a["size"] == "invisible" else "checkbox")
        for a in anchors
    }
    if not anchors:  # loader seen but no widget rendered (yet)
        types |= {recaptcha_type(lo["kind"] == "enterprise", "score" if lo["render"] in score_keys else "unknown")
                  for lo in loaders}

    req_text = "\n".join(reqs)
    sitekeys = sorted({a["sitekey"] for a in anchors if a["sitekey"]} | set(SITEKEY_RE.findall(html + req_text)))
    if sitekeys and not types:  # key in the page, but reCAPTCHA never loaded (e.g. only on a later action)
        fields = {key: field for field, key in NAMED_KEY_RE.findall(html)}
        types |= {configured_type(fields.get(key, "")) for key in sitekeys}
        if len(types) > 1:
            types.discard("key-only")  # an unnamed extra key adds nothing next to a classified one
    lang = HTML_LANG_RE.search(html)
    return {
        "url": page["url"],
        "final_url": page["final_url"],
        "http_status": page["http_status"],
        "login_link": page["login_link"],
        "providers": sorted((["recaptcha"] if loaders or anchors or sitekeys else [])
                            + [p for p, rx in OTHER_PROVIDERS.items() if rx.search(req_text)]),
        "recaptcha_types": sorted(types),
        "loader_domains": sorted({lo["domain"] for lo in loaders}),
        "hl": sorted({x for x in [lo["hl"] for lo in loaders] + [a["hl"] for a in anchors] if x}),
        "bundle_langs": sorted({lang_ for _, lang_ in bundles}),
        "releases": sorted({rel for rel, _ in bundles} | {a["release"] for a in anchors if a["release"]}),
        "page_lang": [lang.group(1).lower()] if lang else [],
        "sitekeys": sitekeys,
        "turnstile_sitekeys": sorted({a or b for a, b in TURNSTILE_KEY_RE.findall(html + "\n" + req_text)}),
        "loaders": list({json.dumps(x, sort_keys=True): x for x in loaders}.values()),
        "anchors": list({json.dumps(x, sort_keys=True): x for x in anchors}.values()),
    }


# --- one site, many sites -----------------------------------------------------------------

def survey(browser, ua: str, site: dict, quick: bool = False) -> dict:
    """Check a site's page(s), then its login page once if the first page links one.

    quick: skip the login page when the first page already shows a provider (top-list search).
    """
    def check(url: str) -> dict:
        for attempt in (1, 2):
            try:
                return analyze(capture(browser, ua, url))
            except PlaywrightError as e:
                error = str(e).splitlines()[0][:200]
                # Transient network failures (seen under load) are retried once; a failed load must
                # not be recorded as "no CAPTCHA". DNS/certificate errors are final.
                if attempt == 2 or not TRANSIENT_NET_RE.search(error):
                    return {"url": url, "error": error}
                time.sleep(3)
        raise AssertionError  # unreachable: the loop always returns

    urls = list(site.get("urls") or [site["url"]])
    pages = [check(u) for u in urls]
    if (login := pages[0].get("login_link")) and not (quick and pages[0].get("providers")):
        login = login.split("#")[0]
        if login not in urls and site_of(login) == site_of(pages[0].get("final_url") or urls[0]):
            pages.append(check(login))
    result = {"name": site["name"], "source": site["source"], "rank": site.get("rank"), "pages": pages}
    result |= {k: sorted({v for p in pages for v in p.get(k, [])}) for k in LIST_FIELDS}
    return result


def run_survey(sites: Iterable[dict], timeout_s: float, quick: bool = False, stop: threading.Event | None = None,
               on_result: Callable[[dict], None] | None = None) -> dict[str, dict]:
    """Survey sites in parallel; each worker thread owns one Playwright browser for the whole run.

    A producer thread feeds a bounded queue from `sites` (which may be a slow, lazy generator), so
    workers never wait for a batch to finish. Setting `stop` ends the run after in-flight sites.
    After `timeout_s` the run ends anyway: a page that never settles (e.g. an endless challenge
    reload) cannot be interrupted from Python, so its site is recorded as timed out and the worker
    threads are abandoned (daemon threads; main() exits hard afterwards).
    """
    workers = min(CONFIG.get("workers", 12), os.cpu_count() or 4)  # more browsers than cores = missed widgets
    work: queue.Queue[dict | None] = queue.Queue(maxsize=workers * 2)
    stop = stop or threading.Event()
    results: dict[str, dict] = {}
    in_progress: dict[str, dict] = {}
    lock = threading.Lock()

    def producer() -> None:
        for s in sites:
            if stop.is_set():
                break
            work.put(s)
        for _ in range(workers):
            work.put(None)

    def worker() -> None:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            # Real browser version, without the "HeadlessChrome" token some sites block.
            ua = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
            while (site := work.get()) is not None:
                if stop.is_set():
                    continue  # drain the queue so the producer is never blocked
                with lock:
                    in_progress[site["name"]] = site
                try:
                    r = survey(browser, ua, site, quick)
                except Exception as e:  # noqa: BLE001 - one broken site must not stop this worker
                    print(f"error: {site['name']}: {e!r}", file=sys.stderr)
                    continue
                finally:
                    with lock:
                        in_progress.pop(site["name"], None)
                with lock:
                    results[r["name"]] = r
                    errs = "; ".join(p["error"] for p in r["pages"] if "error" in p)
                    print(f"[{len(results)}] {r['name']}: {r['providers']} {r['recaptcha_types']}"
                          + (f" ERROR {errs}" if errs else ""), flush=True)
                    if on_result:
                        on_result(r)
            browser.close()

    threads = [threading.Thread(target=producer, daemon=True),
               *(threading.Thread(target=worker, daemon=True) for _ in range(workers))]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout_s
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    if any(t.is_alive() for t in threads):
        stop.set()
        with lock:
            hung = list(in_progress.values())
            print(f"error: survey timed out after {timeout_s:.0f}s; unfinished: {[s['name'] for s in hung]}",
                  file=sys.stderr, flush=True)
            for site in hung:  # record them, so write_outputs keeps a file and the CSV shows the gap
                results[site["name"]] = {"name": site["name"], "source": site["source"], "rank": site.get("rank"),
                                         "pages": [{"url": site.get("url"), "error": "timed out"}],
                                         **{k: [] for k in LIST_FIELDS}}
    return results


# --- top list -----------------------------------------------------------------------------

def refresh_toplist(n: int) -> dict[str, dict]:
    """Walk the Tranco ranking and keep the top n sites where a CAPTCHA/bot provider is detected.

    Writes toplist.json and returns the survey results of the kept sites.
    """
    with urllib.request.urlopen("https://tranco-list.eu/api/lists/date/latest", timeout=60) as r:
        meta = json.loads(r.read())
    with urllib.request.urlopen("https://tranco-list.eu/top-1m.csv.zip", timeout=120) as r:
        archive = zipfile.ZipFile(io.BytesIO(r.read()))
    rows = csv.reader(io.TextIOWrapper(archive.open(archive.namelist()[0])))
    ranked = itertools.islice(rows, CONFIG.get("toplist_max_ranks", 3000))
    scanned = 0

    def candidates() -> Iterator[dict]:
        """Tranco domains in rank order, straight to the browser. No HTTP pre-filter: a plain request
        fails on exactly the bot-protected sites this survey looks for; infra domains fail fast anyway."""
        nonlocal scanned
        for rank, domain in ranked:
            scanned += 1
            yield {"name": site_of(domain), "url": f"https://{domain}/", "rank": int(rank), "source": "toplist"}

    found: list[dict] = []
    found_sites: set[str] = set()
    enough = threading.Event()

    def on_result(r: dict) -> None:
        # Redirects merge domains (youtu.be -> youtube.com): one entry per site actually reached.
        site = site_of(r["pages"][0].get("final_url") or r["pages"][0]["url"])
        if r["providers"] and site not in found_sites:
            found_sites.add(site)
            r["name"] = site
            found.append(r)
            print(f"toplist: {len(found)}/{n} with a provider ({scanned} ranks scanned)", flush=True)
            if len(found) >= n:
                enough.set()

    run_survey(candidates(), CONFIG.get("refresh_timeout_s", 5400), quick=True, stop=enough, on_result=on_result)
    archive.close()

    # Sites finish out of order: keep the n best-ranked of everything found.
    kept = {r["name"]: r for r in sorted(found, key=lambda r: r["rank"])[:n]}
    sites = [{"name": r["name"], "url": r["pages"][0]["url"], "rank": r["rank"]} for r in kept.values()]
    out = {"tranco_list_id": meta["list_id"], "tranco_created": meta["created_on"], "ranks_scanned": scanned,
           "sites": sites}
    (ROOT / "toplist.json").write_text(json.dumps(out, indent=2) + "\n")
    return kept


# --- outputs -----------------------------------------------------------------------------

def write_outputs(results: dict[str, dict]) -> None:
    today = dt.date.today().isoformat()

    sites_dir = ROOT / "sites"
    sites_dir.mkdir(exist_ok=True)
    for stale in set(sites_dir.glob("*.json")) - {sites_dir / f"{name}.json" for name in results}:
        stale.unlink()
    for name, r in results.items():
        (sites_dir / f"{name}.json").write_text(json.dumps(r, indent=2) + "\n")

    # One row per site per day; re-running the same day replaces that day's rows.
    csv_path = ROOT / "data" / "observations.csv"
    csv_path.parent.mkdir(exist_ok=True)
    rows = []
    if csv_path.exists():
        with open(csv_path) as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != today]
    rows += [{"date": today, "site": name, "source": r["source"], "rank": r["rank"] or "",
              **{k: "|".join(r[k]) for k in LIST_FIELDS}} for name, r in results.items()]
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "site", "source", "rank", *LIST_FIELDS])
        w.writeheader()
        w.writerows(rows)

    # Releases sites actually loaded: shows staged rollouts the hourly loader poll may miss.
    releases_path = ROOT / "releases.json"
    releases = json.loads(releases_path.read_text()) if releases_path.exists() else {}
    for rel in {rel for r in results.values() for rel in r["releases"]}:
        seen = releases.setdefault("recaptcha", {}).setdefault(rel, {})
        seen.setdefault("site_first_seen", today)
        seen["site_last_seen"] = today
        seen["seen_via"] = sorted({*seen.get("seen_via", []), "site-survey"})
    releases_path.write_text(json.dumps(releases, indent=2, sort_keys=True) + "\n")

    with_provider = sum(1 for r in results.values() if r["providers"])
    lines = ["# Site survey", "",
             f"_{len(results)} sites, {with_provider} with a CAPTCHA/bot provider detected, last run {today}_", "",
             "| site | rank | providers | reCAPTCHA type | loader | language | release | sitekeys |",
             "|---|---|---|---|---|---|---|---|"]
    for n, r in sorted(results.items(), key=lambda kv: (kv[1]["rank"] is None, kv[1]["rank"] or 0, kv[0])):
        cells = [n, r["rank"] or "-", *(", ".join(v) or "-" for v in (
            r["providers"], r["recaptcha_types"], r["loader_domains"], r["hl"] or r["bundle_langs"], r["releases"]))]
        lines.append("| " + " | ".join(map(str, cells)) + f" | {len(r['sitekeys']) + len(r['turnstile_sitekeys'])} |")
    for title, key in (("Providers", "providers"), ("reCAPTCHA types", "recaptcha_types"),
                       ("Bundle languages", "bundle_langs"), ("Releases in use", "releases"),
                       ("Loader domains", "loader_domains")):
        counts = Counter(v for r in results.values() for v in (r[key] or ["(none)"]))
        lines += ["", f"## {title}", "", "| value | sites |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in counts.most_common()]
    (ROOT / "SITES.md").write_text("\n".join(lines) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="Survey CAPTCHA usage across sites.")
    ap.add_argument("--refresh-toplist", nargs="?", type=int, const=CONFIG.get("toplist_size", 100), metavar="N",
                    help="rebuild toplist.json: first N Tranco sites with a CAPTCHA/bot provider")
    args = ap.parse_args()

    results = refresh_toplist(args.refresh_toplist) if args.refresh_toplist else {}
    sites = [dict(s, source="config") for s in CONFIG.get("sites", [])]
    toplist = ROOT / "toplist.json"
    if toplist.exists():
        sites += [dict(s, source="toplist") for s in json.loads(toplist.read_text())["sites"]]
    todo: dict[str, dict] = {}
    for s in sites:  # config entries first, so they win over a toplist entry of the same name
        if s["name"] not in results:
            todo.setdefault(s["name"], s)
    results |= run_survey(list(todo.values()), CONFIG.get("survey_timeout_s", 1800))
    write_outputs(results)
    if threading.active_count() > 1:  # abandoned workers stuck on a hung page: don't wait for them
        sys.stdout.flush()
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
