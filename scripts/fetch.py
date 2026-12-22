import datetime as dt
import email.utils
import hashlib
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import cssbeautifier
import diffreport
import jsbeautifier

CODE = Path(__file__).resolve().parent.parent
# Results are read and written here: the checkout of the `data` branch in CI, ./out locally by default.
ROOT = Path(os.environ.get("DATA_DIR") or CODE / "out")
CONFIG = json.loads((CODE / "config.json").read_text())
# urllib raises URLError/HTTPError/TimeoutError (all OSError), http.client errors on
# truncated reads, ValueError on malformed URLs/responses.
NET_ERRORS = (OSError, http.client.HTTPException, ValueError)

RELEASE_URL = "https://www.gstatic.com/recaptcha/releases/{version}/{asset}"
RELEASE_RE = re.compile(r"/recaptcha/releases/([A-Za-z0-9_-]+)/")
STRING_RE = re.compile(r"\"(?:[^\"\\\n]|\\.){2,}\"|'(?:[^'\\\n]|\\.){2,}'")
BUNDLED = ("api", "enterprise")  # targets whose release files are downloaded (on a new release only)
TAGGED = ("recaptcha", "turnstile")  # providers whose new versions get a git tag + GitHub Release


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs) -> None:  # surface 3xx as HTTPError
        return None


NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def get(url: str) -> bytes:
    # Some hosts (Cloudflare docs) reject urllib's default "Python-urllib" User-Agent.
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "captcha-watch/0.1"}),
                                timeout=60) as r:
        return r.read()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)


def http_date(value: str | None) -> str | None:
    return email.utils.parsedate_to_datetime(value).astimezone(dt.UTC).isoformat() if value else None


# --- pollers: one per provider. Return {"version", optional "raw" (saved to loaders/), "build_date", extras}.

def poll_recaptcha(target: str, url: str, errors: list[str]) -> dict | None:
    text = (raw := get(url)).decode("utf-8", errors="replace")
    if not (m := RELEASE_RE.search(text)):
        errors.append(f"{target}: release id not found in loader")
        return None
    version = m.group(1)
    integrity = re.search(r"integrity\s*=\s*'([^']+)'", text)
    result = {"version": version, "raw": raw, "integrity": integrity.group(1) if integrity else None}
    # Cross-check: the web worker stub (<api base>webworker.js?v=<release>) imports the same bundle.
    if base := re.search(r"__recaptcha_api'\]\s*=\s*'([^']+)'", text):
        try:
            wm = RELEASE_RE.search(get(f"{base.group(1)}webworker.js?hl=en&v={version}").decode("utf-8", "replace"))
            result["webworker_release"] = wm.group(1) if wm else None
            if result["webworker_release"] != version:
                errors.append(f"{target}: webworker release {result['webworker_release']} != {version}")
        except NET_ERRORS as e:
            errors.append(f"{target}: webworker: {e}")
    return result


def poll_turnstile(target: str, url: str, errors: list[str]) -> dict | None:
    """api.js answers 302 to /turnstile/v0/g/<build>/api.js: read the build from Location, no body."""
    try:
        NO_REDIRECT.open(url, timeout=60).close()
    except urllib.error.HTTPError as e:
        location = e.headers.get("Location") or ""
        if m := re.search(r"/g/([0-9a-f]+)/", location):
            return {"version": m.group(1), "location": location}
    errors.append(f"{target}: no build redirect")
    return None


def poll_maven(target: str, url: str, errors: list[str]) -> dict | None:
    root = ET.fromstring(raw := get(url))
    version, updated = root.findtext("versioning/release"), root.findtext("versioning/lastUpdated")
    if not version:
        errors.append(f"{target}: no <release> in maven metadata")
        return None
    build = dt.datetime.strptime(updated, "%Y%m%d%H%M%S").replace(tzinfo=dt.UTC).isoformat() if updated else None
    return {"version": version, "raw": raw, "build_date": build}


def poll_rss(target: str, url: str, errors: list[str]) -> dict | None:
    items = [{"title": i.findtext("title"), "link": i.findtext("link"), "date": http_date(i.findtext("pubDate"))}
             for i in ET.fromstring(get(url)).iter("item")]
    if not items:
        errors.append(f"{target}: empty feed")
        return None
    newest = items[0]
    return {"version": newest["link"], "title": newest["title"], "build_date": newest["date"],
            "raw": json.dumps(items, indent=2, ensure_ascii=False).encode() + b"\n"}


POLLERS = {  # provider -> (poller, extension of the raw copy in loaders/)
    "recaptcha": (poll_recaptcha, ".js"),
    "turnstile": (poll_turnstile, ""),
    "maven": (poll_maven, ".xml"),
    "rss": (poll_rss, ".json"),
}


# --- heavy downloads, only when a new version shows up -----------------------------------------

def ui_strings(data: bytes) -> set[str]:
    """String literals that look like human text (UI copy), not code."""
    out = set()
    for lit in STRING_RE.findall(data.decode("utf-8", errors="replace")):
        body = lit[1:-1]
        if re.search(r"[(){};=\[\]|&]", body.replace("&nbsp;", " ")):
            continue
        if re.search(r"[^\x00-\x7f]", body) or (" " in body.strip() and any(c.isalpha() for c in body)):
            out.add(lit)
    return out


def fetch_bundle(target: str, version: str, prev_version: str | None, errors: list[str], reports: list[str]) -> dict:
    """Download en bundle + css (raw and pretty) and the localized strings of every language.

    If the previous release's files are on disk, writes a diff report diffs/recaptcha/<prev>..<new>.md first.
    """
    meta = {"version": version, "assets": {}, "languages": {}}
    en_strings: set[str] = set()
    assets = ("recaptcha__en.js", "styles__ltr.css")
    old = {a: p.read_bytes() for a in assets if (p := ROOT / "bundles" / target / a).exists()}
    new: dict[str, bytes] = {}
    for asset in assets:
        try:
            data = get(RELEASE_URL.format(version=version, asset=asset))
        except NET_ERRORS as e:
            errors.append(f"{target}: {asset}: {e}")
            continue
        text = data.decode("utf-8", errors="replace")
        pretty = jsbeautifier.beautify(text) if asset.endswith(".js") else cssbeautifier.beautify(text)
        write(ROOT / "bundles" / target / asset, data)
        write(ROOT / "pretty" / target / asset, pretty)
        meta["assets"][asset] = {"sha256": sha256(data), "size": len(data)}
        new[asset] = data
        if asset == "recaptcha__en.js":
            en_strings = ui_strings(data)

    report = ROOT / "diffs" / "recaptcha" / f"{prev_version}..{version}.md"
    if prev_version and prev_version != version and "recaptcha__en.js" in old and new and not report.exists():
        write(report, diffreport.recaptcha_report(prev_version, version, old, new,
                                             ui_strings(old["recaptcha__en.js"]), en_strings))
        reports.append(str(report.relative_to(ROOT)))

    for lang in CONFIG["languages"]:
        try:
            data = get(RELEASE_URL.format(version=version, asset=f"recaptcha__{lang}.js"))
        except urllib.error.HTTPError as e:
            meta["languages"][lang] = {"status": e.code}
            continue
        except NET_ERRORS as e:
            errors.append(f"{target}: lang {lang}: {e}")
            continue
        localized = sorted(ui_strings(data) - en_strings)
        write(ROOT / "strings" / target / f"{lang}.txt", "\n".join(localized) + "\n")
        meta["languages"][lang] = {"status": 200, "sha256": sha256(data), "size": len(data),
                                   "localized_strings": len(localized)}
    return meta


def set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if not out:
        print(f"[output] {key}={value}")
        return
    with open(out, "a") as f:
        f.write(f"{key}<<__OUTPUT_END__\n{value}\n__OUTPUT_END__\n")


def main() -> int:
    now = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()
    state_path, releases_path = ROOT / "state.json", ROOT / "releases.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    # Every version ever seen, per provider. last_seen is a date so hourly polls commit at most daily.
    releases = json.loads(releases_path.read_text()) if releases_path.exists() else {}
    prev_targets, prev_bundles = state.get("targets", {}), state.get("bundles", {})
    targets, bundles, changes, errors, reports = {}, {}, [], [], []
    new_this_run: set[tuple[str, str]] = set()

    for target, cfg in CONFIG["loaders"].items():
        provider, prev = cfg["provider"], prev_targets.get(target, {})
        poller, ext = POLLERS[provider]
        try:
            result = poller(target, cfg["url"], errors)
        except (*NET_ERRORS, ET.ParseError) as e:
            errors.append(f"{target}: {e}")
            result = None
        if result is None:  # keep the last known state; a failed poll is not a version change
            if prev:
                targets[target] = prev
            continue

        if raw := result.pop("raw", None):
            write(ROOT / "loaders" / f"{target}{ext}", raw)
            result["sha256"] = sha256(raw)
        version, build_date = result["version"], result.pop("build_date", None)
        seen = releases.setdefault(provider, {}).setdefault(version, {})
        # New = never seen by a live poll (Wayback-backfilled entries have no first_seen).
        if "first_seen" not in seen:
            new_this_run.add((provider, version))
        seen.setdefault("first_seen", now)
        seen["last_seen"] = now[:10]
        seen["seen_via"] = sorted({*seen.get("seen_via", []), target})
        if not seen.get("build_date"):
            if provider == "recaptcha":  # the bundle's Last-Modified is the closest thing to a build time
                try:
                    req = urllib.request.Request(RELEASE_URL.format(version=version, asset="recaptcha__en.js"),
                                                 method="HEAD")
                    with urllib.request.urlopen(req, timeout=60) as r:
                        build_date = http_date(r.headers.get("Last-Modified"))
                except NET_ERRORS as e:
                    errors.append(f"{target}: build date: {e}")
            if build_date:
                seen["build_date"] = build_date

        targets[target] = {"provider": provider, "url": cfg["url"], **result}
        # A flip back to an older known version (staged rollout) updates the state but is not a release.
        if prev.get("version") != version and (provider, version) in new_this_run:
            changes.append({"target": target, "provider": provider, "from": prev.get("version"), "to": version,
                            "note": result.get("title")})
            if provider == "turnstile":
                try:
                    pretty = jsbeautifier.beautify(get(f"https://challenges.cloudflare.com{result['location']}")
                                                   .decode("utf-8", errors="replace"))
                    pretty_path = ROOT / "pretty" / target / "api.js"
                    if prev.get("version") and pretty_path.exists():
                        report = ROOT / "diffs" / "turnstile" / f"{prev['version']}..{version}.md"
                        write(report, diffreport.turnstile_report(prev["version"], version, pretty_path.read_text(), pretty))
                        reports.append(str(report.relative_to(ROOT)))
                    write(pretty_path, pretty)
                except NET_ERRORS as e:
                    errors.append(f"{target}: pretty copy: {e}")

    for target in BUNDLED:
        version = targets.get(target, {}).get("version")
        if not version:
            continue
        prev = prev_bundles.get(target, {})
        if prev.get("version") == version and (ROOT / "bundles" / target).exists():
            bundles[target] = prev
        else:
            bundles[target] = fetch_bundle(target, version, prev.get("version"), errors, reports)

    write(state_path, json.dumps({"targets": targets, "bundles": bundles}, indent=2, sort_keys=True) + "\n")
    write(releases_path, json.dumps(releases, indent=2, sort_keys=True) + "\n")

    def describe(c: dict, arrow: str) -> str:
        return f"{c['target']}: {c['from'] or '(none)'} {arrow} {c['to']}" + (f" ({c['note']})" if c["note"] else "")

    if changes:
        cl = ROOT / "CHANGELOG.md"
        head, _, rest = (cl.read_text() if cl.exists() else "# Release changelog\n").partition("\n")
        lines = "\n".join(f"- {describe(c, '→')}" for c in changes)
        write(cl, f"{head}\n\n## {now[:10]}\n\n{lines}\n{rest}")

    for e in errors:
        print(f"error: {e}", file=sys.stderr)

    tagged = sorted({c["to"] for c in changes if c["provider"] in TAGGED})
    summary = "\n".join(f"- {describe(c, '->')}" for c in changes)
    set_output("changed", "true" if changes else "false")
    set_output("tag", tagged[0] if len(tagged) == 1 else (f"multi-{now[:10]}" if tagged else ""))
    set_output("summary", summary)
    set_output("reports", "\n".join(reports))  # diff reports of this run, for the GitHub Release notes
    print(summary or "no new version")
    return 1 if not targets else 0


if __name__ == "__main__":
    sys.exit(main())
