# anti-bot-versioning: code

Tracker for CAPTCHA / anti-bot client releases (reCAPTCHA, Cloudflare Turnstile, reCAPTCHA Android SDK)
and for which top sites use which provider.

**Results are on the [`data` branch](../../tree/data)** (the default branch): current versions,
release history since 2019, diffs between versions and the daily site survey.

This branch holds only the code:

| file | what it does |
|---|---|
| `scripts/fetch.py` | hourly: polls the loaders, records versions, downloads new releases, writes diff reports |
| `scripts/diffreport.py` | what changed between two versions (used by `fetch.py`) |
| `scripts/sites.py` | daily: surveys the sites in headless Chromium; `--refresh-toplist` rebuilds the top-100 list |
| `scripts/report.py` | writes the `data` branch's README from the results |
| `config.json` | loaders, languages, hand-picked sites, survey limits |

See [docs/how-it-works.md](docs/how-it-works.md) for the details and how to run it locally.
