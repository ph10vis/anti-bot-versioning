import difflib
import re

import cssbeautifier

MAX_LINES = 400  # per diff block; the full change is always in git
JS_KEYWORDS = {"break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete", "do", "else", "export", "extends", "finally", "for", "function", "if", "import", "in", "instanceof", "let", "new", "return", "super", "switch", "this", "throw", "try", "typeof", "var", "void", "while", "with", "yield", "async", "await", "of", "null", "true", "false", "undefined", "NaN"}
# A string literal (kept), or a short standalone name (<= 3 chars: minifier output, replaced). Property names after
# a dot and longer names are kept, so `widgetMap.delete(...)` stays readable.
NAME_RE = re.compile(r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)"""
                     r"""|(?<![.\w$])([A-Za-z_$][\w$]{0,2})(?![\w$])""")


def normalize_js(pretty: str) -> list[str]:
    """Replace minified names with '·' so a rebuild with renamed variables diffs as unchanged."""
    return [NAME_RE.sub(lambda m: m.group(1) or (m.group(2) if m.group(2) in JS_KEYWORDS else "·"), line)
            for line in pretty.splitlines()]


def diff_block(old: list[str], new: list[str], old_name: str, new_name: str) -> list[str]:
    lines = list(difflib.unified_diff(old, new, old_name, new_name, lineterm="", n=2))
    if not lines:
        return ["Unchanged."]
    more = len(lines) - MAX_LINES
    return ["```diff", *lines[:MAX_LINES], "```"] + ([f"... {more} more lines (see the git diff)."] if more > 0 else [])


def set_changes(title: str, old: set[str], new: set[str], old_text: str = "", new_text: str = "") -> list[str]:
    """Added/removed items. With the full texts given, an item only counts if it is absent from the other text:
    the obfuscator splits and joins string literals differently per build, so the literal sets alone overstate."""
    added = sorted(x for x in new - old if not old_text or x not in old_text)
    removed = sorted(x for x in old - new if not new_text or x not in new_text)
    if not added and not removed:
        return [f"## {title}", "", "Unchanged."]
    shown = [f"+ {s}" for s in added[:MAX_LINES]] + [f"- {s}" for s in removed[:MAX_LINES]]
    return [f"## {title} (+{len(added)} −{len(removed)})", "", "```diff", *shown, "```"]


def recaptcha_report(old_id: str, new_id: str, old: dict[str, bytes], new: dict[str, bytes],
                     old_ui: set[str], new_ui: set[str]) -> str:
    """reCAPTCHA is re-obfuscated on every build (shuffled function tables, random constants), so a code diff is
    ~90% noise even with names normalized. Report the parts that are stable between builds instead."""
    # The bundle names its own release in URLs; replace it so every release does not "change" those.
    js_old, js_new = (d.get("recaptcha__en.js", b"").decode("utf-8", "replace").replace(rid, "<release>")
                      for d, rid in ((old, old_id), (new, new_id)))
    found = lambda rx, text: set(re.findall(rx, text))
    sizes = [f"| {a} | {len(old.get(a, b'')):,} | {len(new.get(a, b'')):,} |" for a in ("recaptcha__en.js", "styles__ltr.css")]
    css = [cssbeautifier.beautify(d.get("styles__ltr.css", b"").decode("utf-8", "replace")).splitlines()
           for d in (old, new)]
    lines = [f"# reCAPTCHA `{old_id}` → `{new_id}`", "",
             ("The bundle is re-obfuscated on every build, so this compares what stays meaningful across builds: "
             "UI text, CSS, CSS class names and URLs. The full beautified code is in "
             "`pretty/api/recaptcha__en.js` (git history)."), "",
             "| file | old bytes | new bytes |", "|---|---|---|", *sizes, "",
             *set_changes("UI text (en)", {s[1:-1] for s in old_ui}, {s[1:-1] for s in new_ui}, js_old, js_new), "",
             *set_changes("CSS classes (rc-*)", found(r"\brc-[a-z0-9-]+", js_old), found(r"\brc-[a-z0-9-]+", js_new)), "",
             *set_changes("URLs and paths", found(r"https?://[^\s\"'<>\\)]+|/recaptcha/[\w./-]+", js_old),
                          found(r"https?://[^\s\"'<>\\)]+|/recaptcha/[\w./-]+", js_new)), "",
             "## CSS", "", *diff_block(css[0], css[1], f"{old_id}/styles__ltr.css", f"{new_id}/styles__ltr.css")]
    return "\n".join(lines) + "\n"


def turnstile_report(old_id: str, new_id: str, old_pretty: str, new_pretty: str) -> str:
    """Turnstile is plainly minified: with short names normalized, a new build diffs to its real changes."""
    old, new = normalize_js(old_pretty), normalize_js(new_pretty)
    changed = sum(1 for line in difflib.unified_diff(old, new, lineterm="", n=0)
                  if line[:1] in "+-" and line[:3] not in ("+++", "---"))
    lines = [f"# Turnstile `{old_id}` → `{new_id}`", "",
             (f"`api.js`: {len(old):,} → {len(new):,} lines (beautified), {changed:,} changed after replacing "
             "minified names with `·`. The full code is in `pretty/turnstile/api.js` (git history)."), "",
             *diff_block(old, new, f"{old_id}/api.js", f"{new_id}/api.js")]
    return "\n".join(lines) + "\n"
