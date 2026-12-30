# anti-bot-versioning

Tracks CAPTCHA/anti-bot client releases (reCAPTCHA, Cloudflare Turnstile, the reCAPTCHA Android SDK) hourly and surveys which top sites use which provider daily. Every change is a commit; this page is generated from the data by `scripts/report.py`.

## Current versions

| product | version | released | first seen here |
|---|---|---|---|
| reCAPTCHA (web) | `HzvUlBBhftrPtgXS-eyBM8Au` | 2026-12-10 | 2026-12-18 |
| reCAPTCHA Enterprise | `HzvUlBBhftrPtgXS-eyBM8Au` | 2026-12-10 | 2026-12-18 |
| reCAPTCHA Android SDK | `18.9.4` | 2026-11-03 | 2026-12-18 |
| Cloudflare Turnstile | `17ee31ac63b7` | 2026-12-16 | 2026-12-18 |

Latest Turnstile changelog entry: [Turnstile - Turnstile in China](https://developers.cloudflare.com/changelog/post/2026-12-02-turnstile-in-china/) (2026-12-02)

## Release cadence

- **reCAPTCHA**: 366 versions since 2019-09; in the last 12 months a new one every **7 days** (median).
- **Turnstile**: 127 versions since 2022-12; in the last 12 months a new one every **10 days** (median).

| year | reCAPTCHA | Turnstile |
|---|---|---|
| 2019 | 10 | 0 |
| 2020 | 49 | 0 |
| 2021 | 51 | 0 |
| 2022 | 44 | 2 |
| 2023 | 54 | 25 |
| 2024 | 41 | 33 |
| 2025 | 58 | 33 |
| 2026 | 59 | 34 |

Latest reCAPTCHA releases:

| release | date | seen via |
|---|---|---|
| `tbQJ9eKDPgXn3mt5uira3Ok9` | 2026-12-14 | wayback |
| `HzvUlBBhftrPtgXS-eyBM8Au` | 2026-12-10 | api, enterprise, recaptcha-net, recaptcha-net-enterprise, site-survey, wayback |
| `iIMlVqyIGPIhVKfa-y7tyNNN` | 2026-12-02 | wayback |
| `DqDoLJqJmjhqr0vRwNZ2MCHA` | 2026-11-19 | wayback |
| `4i3aN5wAweL7i3ADI7BSX4B-` | 2026-11-13 | wayback |

## Latest diffs

What changed between versions: UI text, CSS, class names and URLs for reCAPTCHA (its code is re-obfuscated on every build), the de-minified code for Turnstile.

| provider | versions | released |
|---|---|---|
| [turnstile](diffs/turnstile/7d939281aea1..17ee31ac63b7.md) | `7d939281aea1` → `17ee31ac63b7` | 2026-12-16 |
| [recaptcha](diffs/recaptcha/iIMlVqyIGPIhVKfa-y7tyNNN..HzvUlBBhftrPtgXS-eyBM8Au.md) | `iIMlVqyIGPIhVKfa-y7tyNNN` → `HzvUlBBhftrPtgXS-eyBM8Au` | 2026-12-10 |

## Who uses what

Survey of 104 sites on 2026-12-30 (the top Tranco sites with a CAPTCHA/bot provider, plus a few hand-picked ones): **95** show a provider, **21** use more than one.

| provider | sites | share |
|---|---|---|
| recaptcha | 52 | 50% |
| turnstile | 26 | 25% |
| cloudflare-botmgmt | 20 | 19% |
| cloudflare-challenge | 12 | 12% |
| aws-waf-captcha | 5 | 5% |
| hcaptcha | 4 | 4% |

reCAPTCHA integration:

| type | sites |
|---|---|
| enterprise-score | 18 |
| key-only | 11 |
| v3 | 9 |
| v2-unknown | 6 |
| v2-invisible | 5 |
| v2-checkbox | 3 |
| v2-configured | 3 |
| v3-configured | 2 |
| enterprise-configured | 2 |
| enterprise-invisible | 1 |
| enterprise-unknown | 1 |

`*-configured` / `key-only`: the key is in the page config but reCAPTCHA loads only on a later action (e.g. YouTube's `RECAPTCHA_V3_SITEKEY`).

Seen from a GitHub Actions runner (datacenter IP): Cloudflare challenges and Turnstile appear more often than for a home connection. Comparisons over time are like for like.

### Change since 2026-12-23

| provider | 2026-12-23 | 2026-12-30 | change |
|---|---|---|---|
| recaptcha | 50 | 52 | +2 |
| turnstile | 28 | 26 | -2 |
| cloudflare-botmgmt | 17 | 20 | +3 |
| cloudflare-challenge | 15 | 12 | -3 |
| aws-waf-captcha | 5 | 5 | +0 |
| hcaptcha | 4 | 4 | +0 |

## More

- [SITES.md](SITES.md): every surveyed site with its providers, types, language and release
- [CHANGELOG.md](CHANGELOG.md): versions as they were detected
- [releases.json](releases.json): every version ever seen, with dates (history from the Wayback Machine)
- [How it works](https://github.com/ph10vis/anti-bot-versioning/blob/main/docs/how-it-works.md): what is fetched, how, and where it is stored; the code is on the [`main` branch](https://github.com/ph10vis/anti-bot-versioning/blob/main)
