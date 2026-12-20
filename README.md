# captcha-watch

Git-scraping tracker for CAPTCHA providers. A GitHub Action records client
releases hourly (reCAPTCHA, Turnstile, Android SDK) and surveys daily how a list of services uses
them. Every change is a commit, so git history is the archive.
## Releases (`scripts/fetch.py`, hourly)
Each entry in `config.json > loaders` has a `provider`:

| provider | targets | version from |
|---|---|---|
| `recaptcha` | `api`, `enterprise`, `recaptcha-net`, `recaptcha-net-enterprise` | release ID in the loader; web-worker stub cross-checked |
| `turnstile` | `turnstile` | `api.js` 302 `Location: /turnstile/v0/g/<build>/api.js` (no body download) |
| `maven` | `recaptcha-android` | `<release>` in the Android SDK's maven-metadata.xml |
| `rss` | `turnstile-changelog` | newest entry of Cloudflare's Turnstile changelog feed |

- `releases.json`: every version ever seen, per provider: `first_seen`, `last_seen` (date),
  `build_date` (reCAPTCHA: the bundle's `Last-Modified`; Maven: `lastUpdated`; RSS: `pubDate`),
  `seen_via` (which loaders, `site-survey`, `wayback`). Two IDs live at once = staged rollout.
- A version never seen before → commit, `CHANGELOG.md` entry; reCAPTCHA/Turnstile also get a git
  tag + GitHub Release. Flipping back to a known ID updates `state.json` but is not a release.
- Heavy parts run only on a new version: `bundles/`, `pretty/` (readable diffs), `strings/<lang>.txt`.
- Older IDs (`seen_via: wayback`, `archived_first` / `archived_last`) were seeded once from the
  Wayback Machine's capture index.

## Site survey (`scripts/sites.py`, daily)
Sites = `config.json > sites` (hand-picked) + `toplist.json`: the top 100 Tranco sites on which a
CAPTCHA/bot provider was detected (rebuilt monthly, when missing, or on a manual run). Pages load in
headless Chromium (plus the login page they link); detection reads the network requests: reCAPTCHA
type (`v2-checkbox`, `v2-invisible`, `v3`, `enterprise-*`; `*-configured` / `key-only` when the key is
in the page config but reCAPTCHA loads only on a later action, e.g. YouTube's `RECAPTCHA_V3_SITEKEY`), sitekeys, `hl`, the release actually
loaded, and other providers (Turnstile, hCaptcha, Arkose, Cloudflare challenge, AWS WAF, …).
Outputs: `sites/<name>.json`, `data/observations.csv` (row per site per day), `SITES.md`.
CAPTCHAs shown only on submit or to suspicious traffic are not seen: counts are a lower bound.

## Usage
    uv sync && uv run playwright install chromium
    uv run scripts/fetch.py
    uv run scripts/sites.py [--refresh-toplist [N]]
