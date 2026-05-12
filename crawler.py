import hashlib
import json
import re
import time
import sys
import getpass
from collections import deque
from urllib.parse import urljoin, urlparse, urlencode, parse_qs, urlunparse

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

# ─────────────────────────── CONFIG ────────────────────────────
MAX_PAGES        = 50
MAX_DEPTH        = 3
INTERACTION_WAIT = 1200
PAGE_TIMEOUT     = 15_000
HEADLESS         = False

SKIP_BUTTON_TEXTS = {
    "phone", "call", "tel", "mobile", "whatsapp",
    "email", "mail", "e-mail",
    "location", "address", "map", "directions", "find us",
    "get directions",
    "facebook", "twitter", "instagram", "linkedin", "youtube",
    "share", "tweet", "follow",
    "menu", "close", "open", "toggle", "back", "home",
    "skip", "skip to content", "accessibility",
    "accept", "decline", "cookie", "privacy", "terms",
    "agree", "reject", "manage",
    "download", "print", "export", "pdf",
    "language", "translate",
}

SKIP_BUTTON_CONTAINS = [
    "call us", "contact us", "our location", "find us",
    "get in touch", "view on map", "open in maps",
    "mailto:", "tel:", "whatsapp",
    "+", "©", "logout", "log out", "sign out"
]

INTERACTIVE_SELECTORS = [
    "button",
    "[role='button']",
    "[role='tab']",
    "a[href='#']",
    "a[onclick]",
    "li[role='tab']",
    "div[role='tab']",
    ".tab-btn",
    ".accordion-btn",
    "[data-open-modal]",
    "[data-toggle]",
    "[data-bs-toggle]",
    "[aria-expanded]",
    "summary",                # HTML <details><summary> accordions
    ".collapsible",
    ".expandable",
    "[data-target]",
]

# Multi-step / wizard detection
NEXT_STEP_TEXTS = {
    "next", "next step", "continue", "proceed", "go", "step 2",
    "step 3", "step 4", "more", "advance", "forward", ">", "›",
}

# CAPTCHA indicators — flag but don't skip the form
CAPTCHA_INDICATORS = [
    "g-recaptcha", "h-captcha", "cf-turnstile",
    "[data-sitekey]", "iframe[src*='recaptcha']",
    "iframe[src*='hcaptcha']", "iframe[src*='turnstile']",
]

LOGIN_EMAIL_SELECTORS = [
    "input[id*='login' i][id*='email' i]",
    "input[autocomplete='username']",
    "input[type='email']",
    "input[name='email']",
    "input[name='username']",
    "input[name='user']",
    "input[name='login']",
    "input[id='email']",
    "input[id='username']",
    "input[placeholder*='email' i]",
    "input[placeholder*='username' i]",
    "input[placeholder*='user' i]",
    "input[autocomplete='email']",
]

LOGIN_PASSWORD_SELECTORS = [
    "input[id*='login' i][id*='password' i]",
    "input[type='password']",
    "input[name='password']",
    "input[name='pass']",
    "input[name='pwd']",
    "input[id='password']",
    "input[autocomplete='current-password']",
]

LOGIN_SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Login')",
    "button:has-text('Log in')",
    "button:has-text('Sign in')",
    "button:has-text('Submit')",
    "[role='button']:has-text('Login')",
    "[role='button']:has-text('Sign in')",
    "[role='button']:has-text('Log in')",
    "button:has-text('Continue')",
    "button:has-text('Next')",
]

# ─────────────────────── COLOUR / FORMAT ───────────────────────

RESET   = "\033[0m"
BOLD    = "\033[1m"
DIM     = "\033[2m"

RED     = "\033[31m"
GREEN   = "\033[32m"
YELLOW  = "\033[33m"
BLUE    = "\033[34m"
MAGENTA = "\033[35m"
CYAN    = "\033[36m"
WHITE   = "\033[37m"

BG_BLUE  = "\033[44m"
BG_GREEN = "\033[42m"
BG_RED   = "\033[41m"


def banner():
    print(f"""
{BOLD}{CYAN}
╔══════════════════════════════════════════════════════════╗
║       FORM CRAWLER  —  Ultimate Browser Agent v4.0       ║
║         Enhanced Login · Deep Crawl · Full Selects       ║
╚══════════════════════════════════════════════════════════╝
{RESET}""")


def section(title: str):
    pad = 58 - len(title)
    l, r = pad // 2, pad - pad // 2
    print(f"\n{BOLD}{BG_BLUE}{WHITE}  {'─'*l} {title} {'─'*r}  {RESET}")


def info(msg: str):
    print(f"  {CYAN}ℹ{RESET}  {msg}")


def ok(msg: str):
    print(f"  {GREEN}✔{RESET}  {msg}")


def warn(msg: str):
    print(f"  {YELLOW}⚠{RESET}  {msg}")


def err(msg: str):
    print(f"  {RED}✖{RESET}  {msg}")


def skip(msg: str):
    print(f"  {DIM}⊘  {msg}{RESET}")


def page_header(index: int, total: int, depth: int, url: str):
    bar_len = 30
    filled  = int(bar_len * index / max(total, 1))
    bar     = f"{GREEN}{'█' * filled}{DIM}{'░' * (bar_len - filled)}{RESET}"
    pct     = int(100 * index / max(total, 1))
    print(f"\n{BOLD}[{index}/{total}]{RESET} {bar} {pct}%  depth={depth}")
    print(f"  {BLUE}→{RESET} {url}")


def print_form(url: str, trigger: str, fields: list, fp: str,
               custom_dropdowns: list = None, form_index: int = 1,
               has_captcha: bool = False, is_multistep: bool = False):

    TAG_COLOURS = {
        "input":    CYAN,
        "textarea": MAGENTA,
        "select":   YELLOW,
    }
    TYPE_COLOURS = {
        "text":     WHITE,
        "email":    CYAN,
        "password": RED,
        "tel":      GREEN,
        "checkbox": YELLOW,
        "radio":    YELLOW,
        "number":   MAGENTA,
        "date":     BLUE,
        "file":     MAGENTA,
        "hidden":   DIM,
        "search":   GREEN,
        "url":      CYAN,
        "":         DIM,
    }

    w = 72
    badges = []
    if has_captcha:
        badges.append(f"{BG_RED}{WHITE} CAPTCHA {RESET}")
    if is_multistep:
        badges.append(f"{BG_GREEN}{WHITE} MULTI-STEP {RESET}")
    badge_str = "  ".join(badges)

    print(f"\n{BOLD}{GREEN}╔{'═'*w}╗")
    print(f"║{'  🆕  NEW FORM DISCOVERED':^{w}}║")
    if badges:
        print(f"╠{'═'*w}╣{RESET}")
        padded = f"  {badge_str}"
        print(f"{GREEN}║{RESET}{padded:<{w}}{GREEN}║{RESET}")
    print(f"{GREEN}╠{'═'*w}╣{RESET}")
    print(f"{GREEN}║{RESET}  {BOLD}#{form_index:<4}{RESET} "
          f"{DIM}hash:{RESET} {fp[:12]}…"
          + " " * max(0, w - 24) + f"{GREEN}║{RESET}")
    short_url = url[:w-10]
    print(f"{GREEN}║{RESET}  {BOLD}URL    :{RESET} {short_url}"
          + " " * max(0, w - len(short_url) - 10) + f"{GREEN}║{RESET}")
    short_trig = trigger[:w-10]
    print(f"{GREEN}║{RESET}  {BOLD}Trigger:{RESET} {short_trig}"
          + " " * max(0, w - len(short_trig) - 10) + f"{GREEN}║{RESET}")
    print(f"{GREEN}╠{'═'*w}╣{RESET}")

    print(f"{GREEN}║{RESET}  "
          f"{BOLD}{'TAG':<10} {'TYPE':<12} {'NAME/ID':<22} {'DETECTED LABEL':<20}{RESET}"
          + " " * 2 + f"{GREEN}║{RESET}")
    print(f"{GREEN}║{RESET}  {'─'*68}  {GREEN}║{RESET}")

    for f in fields:
        tag   = f["tag"]
        ftype = f["type"]
        name  = f.get("name", "")[:20]
        label = f.get("label", "")[:20]
        frame = f.get("frame", "main")
        required = " *" if f.get("required") else "  "

        tc = TAG_COLOURS.get(tag, WHITE)
        vc = TYPE_COLOURS.get(ftype, WHITE)

        line = (f"  {tc}{tag:<10}{RESET} "
                f"{vc}{ftype:<12}{RESET} "
                f"{WHITE}{name:<22}{RESET} "
                f"{DIM}{label:<20}{RESET}"
                f"{YELLOW}{required}{RESET}")
        print(f"{GREEN}║{RESET}{line}{GREEN}║{RESET}")

        # ── SELECT OPTIONS: full list with tree lines ──
        if tag == "select" and f.get("options"):
            opts = f["options"]
            for i, opt in enumerate(opts):
                is_last  = (i == len(opts) - 1)
                tree     = "└─" if is_last else "├─"
                selected = f" {GREEN}◀ selected{RESET}" if opt["selected"] else ""
                disabled = f" {DIM}(disabled){RESET}" if opt.get("disabled") else ""
                group    = f" {MAGENTA}[{opt['group']}]{RESET}" if opt.get("group") else ""
                text_col = GREEN if opt["selected"] else (DIM if opt.get("disabled") else WHITE)
                opt_text  = opt["text"][:35]
                opt_value = opt["value"][:18]
                print(f"{GREEN}║{RESET}  "
                      f"{DIM}    {tree} {text_col}{opt_text:<35}{RESET} "
                      f"{DIM}val={CYAN}{opt_value:<18}{RESET}"
                      f"{selected}{disabled}{group}"
                      f"{GREEN}║{RESET}")

        # ── RADIO / CHECKBOX GROUP ──
        if ftype in ("radio", "checkbox") and f.get("group_options"):
            for i, opt in enumerate(f["group_options"]):
                is_last = (i == len(f["group_options"]) - 1)
                tree    = "└─" if is_last else "├─"
                checked = f" {GREEN}◀ checked{RESET}" if opt.get("checked") else ""
                print(f"{GREEN}║{RESET}  "
                      f"{DIM}    {tree} {WHITE}{opt['label']:<35}{RESET} "
                      f"{DIM}val={CYAN}{opt.get('value',''):<18}{RESET}"
                      f"{checked}{GREEN}║{RESET}")

        if frame != "main":
            print(f"{GREEN}║{RESET}  "
                  f"{DIM}    └─ source: {frame[:54]}{RESET}"
                  f"{GREEN}║{RESET}")

    if custom_dropdowns:
        print(f"{GREEN}╠{'═'*w}╣{RESET}")
        print(f"{GREEN}║{RESET}  {BOLD}Custom Dropdowns / ARIA Lists ({len(custom_dropdowns)}){RESET}"
              + " " * (w - 34) + f"{GREEN}║{RESET}")
        for d in custom_dropdowns:
            lbl = d.get("label", "unknown")[:55]
            print(f"{GREEN}║{RESET}  {YELLOW}▸ {lbl}{RESET}"
                  + " " * max(0, w - len(lbl) - 4) + f"{GREEN}║{RESET}")
            opts = d.get("options", [])
            for i, opt in enumerate(opts):
                is_last = (i == len(opts) - 1)
                tree    = "└─" if is_last else "├─"
                o = str(opt)[:54]
                print(f"{GREEN}║{RESET}  "
                      f"{DIM}    {tree} {o}{RESET}"
                      + " " * max(0, w - len(o) - 8) + f"{GREEN}║{RESET}")

    print(f"{GREEN}╚{'═'*w}╝{RESET}")


def print_summary(stats: dict):
    w = 42
    section("CRAWL SUMMARY")
    rows = [
        ("Pages visited",      stats["pages"],              GREEN),
        ("Unique forms",       stats["forms"],              CYAN),
        ("Multi-step forms",   stats["multistep"],          MAGENTA),
        ("CAPTCHA forms",      stats["captcha"],            RED),
        ("Clicks fired",       stats["clicks"],             YELLOW),
        ("Buttons skipped",    stats["skipped"],            DIM),
        ("iFrames scanned",    stats["iframes"],            BLUE),
        ("Custom dropdowns",   stats["custom_dropdowns"],   MAGENTA),
        ("Login retries",      stats["login_retries"],      YELLOW),
        ("Elapsed",            f"{stats['elapsed']:.1f}s",  WHITE),
    ]
    for label, value, colour in rows:
        dots = "·" * max(1, w - len(str(label)) - len(str(value)) - 2)
        print(f"  {BOLD}{label}{RESET} {DIM}{dots}{RESET} {colour}{value}{RESET}")

    section("OPTIMISATION TIPS")
    avg = stats["elapsed"] / max(stats["pages"], 1)
    if stats["pages"] >= MAX_PAGES:
        warn(f"Hit MAX_PAGES={MAX_PAGES}. Raise it or reduce MAX_DEPTH.")
    if avg > 5:
        warn(f"Avg page time {avg:.1f}s is high.")
        info("Reduce INTERACTION_WAIT to 800ms")
        info("Block more resource types: media, websocket")
    else:
        ok(f"Good avg page time ({avg:.1f}s)")
    if stats["captcha"] > 0:
        warn(f"{stats['captcha']} forms have CAPTCHA — automated submission won't work for those.")
    if stats["multistep"] > 0:
        info(f"{stats['multistep']} multi-step forms detected — only the first step was captured.")
    print()


# ─────────────────── ENHANCED LOGIN ────────────────────────────

def detect_login_form(page) -> bool:
    """Detects login forms including OAuth/SSO redirects and JS-rendered forms."""
    try:
        url = page.url.lower()
        # URL-based signals
        login_paths = ["login", "signin", "sign-in", "auth", "account/login",
                       "users/sign_in", "session/new", "oauth"]
        if any(p in url for p in login_paths):
            return True

        # Password field is the strongest signal
        pw_sel = ", ".join(LOGIN_PASSWORD_SELECTORS)
        pw_visible = page.locator(pw_sel).locator("visible=true").count() > 0
        if pw_visible:
            return True

        # Email-only first-step (e.g. Google SSO style)
        email_sel = ", ".join(LOGIN_EMAIL_SELECTORS)
        if page.locator(email_sel).locator("visible=true").count() > 0:
            # Check page title / headings
            title = (page.title() or "").lower()
            h_text = page.locator("h1, h2, h3").first.inner_text().lower() if page.locator("h1, h2, h3").count() > 0 else ""
            if any(w in title + h_text for w in ["sign in", "log in", "login", "authenticate"]):
                return True

    except Exception:
        pass
    return False


def detect_two_step_login(page) -> bool:
    """Detects email-first / two-step login (e.g. Google, Microsoft)."""
    try:
        pw_sel = ", ".join(LOGIN_PASSWORD_SELECTORS)
        email_sel = ", ".join(LOGIN_EMAIL_SELECTORS)
        has_email = page.locator(email_sel).locator("visible=true").count() > 0
        has_pw    = page.locator(pw_sel).locator("visible=true").count() > 0
        return has_email and not has_pw
    except Exception:
        return False


def do_login(page, email: str, password: str, max_retries: int = 3) -> tuple:
    """
    Enhanced login with:
    - Two-step (email-first) support
    - Retry with re-entry on failure
    - Better error messaging
    Returns (success: bool, retries_used: int)
    """
    retries = 0
    current_email    = email
    current_password = password

    email_sel  = ", ".join(LOGIN_EMAIL_SELECTORS) + ", input[type='text']"
    pw_sel     = ", ".join(LOGIN_PASSWORD_SELECTORS)
    submit_sel = ", ".join(LOGIN_SUBMIT_SELECTORS)

    while retries < max_retries:
        attempt = retries + 1
        info(f"Login attempt {attempt}/{max_retries}…")

        # ── STEP 1: Fill email ──
        try:
            email_el = page.locator(email_sel).locator("visible=true").first
            email_el.wait_for(state="visible", timeout=6000)
            email_el.triple_click()          # clear existing
            email_el.fill(current_email)
            ok(f"Email filled: {current_email}")
        except Exception as ex:
            err(f"Could not fill email/username field: {ex}")
            retries += 1
            continue

        # ── Two-step: submit email first, then wait for password field ──
        if detect_two_step_login(page):
            info("Two-step login detected — submitting email first…")
            try:
                btn = page.locator(submit_sel).locator("visible=true").first
                btn.click(timeout=3000)
                page.wait_for_timeout(2000)
                # Wait for password field to appear
                page.locator(pw_sel).first.wait_for(state="visible", timeout=8000)
                ok("Password field appeared after email step")
            except Exception:
                try:
                    email_el.press("Enter")
                    page.wait_for_timeout(2000)
                    page.locator(pw_sel).first.wait_for(state="visible", timeout=8000)
                except Exception as ex2:
                    err(f"Two-step: password field did not appear: {ex2}")
                    retries += 1
                    continue

        # ── STEP 2: Fill password ──
        try:
            pw_el = page.locator(pw_sel).locator("visible=true").first
            pw_el.wait_for(state="visible", timeout=5000)
            pw_el.triple_click()
            pw_el.fill(current_password)
            ok("Password filled")
        except Exception as ex:
            err(f"Could not fill password field: {ex}")
            retries += 1
            continue

        # ── STEP 3: Submit ──
        submitted = False
        try:
            btn_el = page.locator(submit_sel).locator("visible=true").first
            btn_el.click(timeout=4000)
            submitted = True
            ok("Submit clicked")
        except Exception:
            try:
                pw_el.press("Enter")
                submitted = True
                ok("Submit via Enter key (fallback)")
            except Exception as ex:
                err(f"Could not submit login form: {ex}")

        if not submitted:
            retries += 1
            continue

        # ── Wait for navigation ──
        info("Waiting for post-login redirect…")
        try:
            page.wait_for_url(
                lambda u: not any(p in u.lower() for p in ["login", "signin", "sign-in", "auth/login"]),
                timeout=10000,
            )
        except Exception:
            pass  # Some SPAs don't change URL

        page.wait_for_timeout(1500)

        # ── Verify success ──
        current_url = page.url.lower()
        pw_still_visible = page.locator(pw_sel).locator("visible=true").count() > 0

        # Check for error messages on the page
        error_text = ""
        try:
            error_sel = (
                "[class*='error' i], [class*='alert' i], [class*='invalid' i], "
                "[role='alert'], .notification--error, #error-message"
            )
            err_els = page.locator(error_sel).locator("visible=true")
            if err_els.count() > 0:
                error_text = err_els.first.inner_text().strip()[:120]
        except Exception:
            pass

        if error_text:
            warn(f"Login error detected: \"{error_text}\"")
        elif pw_still_visible or any(p in current_url for p in ["login", "signin"]):
            warn("Still on login page — credentials may be wrong")
        else:
            ok(f"Login successful! Landing at: {page.url}")
            return True, retries

        retries += 1
        if retries < max_retries:
            warn(f"Retrying login ({retries}/{max_retries})…")
            print(f"\n  {BOLD}Re-enter credentials (attempt {retries+1}):{RESET}")
            current_email    = input(f"  {CYAN}Email / Username : {RESET}").strip() or current_email
            current_password = getpass.getpass(f"  {CYAN}Password         : {RESET}") or current_password

    err("All login attempts exhausted.")
    return False, retries


def is_still_logged_in(page) -> bool:
    try:
        url = page.url.lower()
        if any(p in url for p in ["login", "signin", "sign-in"]):
            return False
        pw_sel = ", ".join(LOGIN_PASSWORD_SELECTORS)
        if page.locator(pw_sel).locator("visible=true").count() > 0:
            return False
    except Exception:
        pass
    return True


# ─────────────────── ENHANCED HELPERS ──────────────────────────

def same_domain(base_url: str, candidate: str) -> bool:
    b = urlparse(base_url)
    c = urlparse(candidate)
    # Match exact domain OR subdomains of the same root
    b_root = ".".join(b.netloc.split(".")[-2:])
    c_root = ".".join(c.netloc.split(".")[-2:])
    return b_root == c_root


def normalise_url(url: str) -> str:
    p = urlparse(url)
    # Remove fragment; keep query params (they may load different forms)
    return p._replace(fragment="").geturl()


def should_skip_button(text: str) -> bool:
    t = text.lower().strip()
    if t in SKIP_BUTTON_TEXTS: return True
    for phrase in SKIP_BUTTON_CONTAINS:
        if phrase.lower() in t: return True
    if len(t) <= 1: return True
    if re.search(r'[\+\d][\d\s\-\(\)]{6,}', t): return True
    if re.search(r'\S+@\S+\.\S+', t): return True
    if re.search(r'\d{1,3}[,.\s]\d{3}', t): return True
    return False


def extract_select_options(el) -> list:
    """Full select option extraction: text, value, selected, disabled, optgroup."""
    try:
        return el.evaluate("""e => {
            const opts = [];
            let currentGroup = null;
            for (const child of e.children) {
                if (child.tagName === 'OPTGROUP') {
                    currentGroup = child.label || null;
                    for (const opt of child.children) {
                        opts.push({
                            text:     opt.text.trim(),
                            value:    opt.value,
                            selected: opt.selected,
                            disabled: opt.disabled,
                            group:    currentGroup,
                        });
                    }
                } else if (child.tagName === 'OPTION') {
                    opts.push({
                        text:     child.text.trim(),
                        value:    child.value,
                        selected: child.selected,
                        disabled: child.disabled,
                        group:    null,
                    });
                }
            }
            return opts;
        }""")
    except Exception:
        return []


def extract_radio_checkbox_group(page, el) -> list:
    """Collect all options for a radio/checkbox group by name."""
    try:
        name = el.get_attribute("name")
        if not name:
            return []
        return page.evaluate(f"""() => {{
            const inputs = document.querySelectorAll('input[name="{name}"]');
            return Array.from(inputs).map(i => {{
                const id = i.id;
                let label = '';
                if (id) {{
                    const lbl = document.querySelector(`label[for="${{id}}"]`);
                    if (lbl) label = lbl.innerText.trim();
                }}
                if (!label) {{
                    const parent = i.closest('label');
                    if (parent) label = parent.innerText.trim();
                }}
                return {{
                    value:   i.value,
                    label:   label || i.value,
                    checked: i.checked,
                }};
            }});
        }}""")
    except Exception:
        return []


def detect_captcha(page) -> bool:
    """Returns True if a CAPTCHA widget is present on the page."""
    try:
        for sel in CAPTCHA_INDICATORS:
            if page.locator(sel).count() > 0:
                return True
        # Text-based heuristic
        body = page.evaluate("() => document.body.innerText.toLowerCase()")
        if "recaptcha" in body or "i'm not a robot" in body or "hcaptcha" in body:
            return True
    except Exception:
        pass
    return False


def detect_multistep_form(page) -> bool:
    """Heuristic: page has a progress indicator or 'Next Step' button."""
    try:
        # Progress bars / step indicators
        progress_sels = [
            "[class*='step' i]", "[class*='wizard' i]", "[class*='progress' i]",
            ".stepper", "[aria-label*='step' i]", "[role='progressbar']",
        ]
        for sel in progress_sels:
            if page.locator(sel).count() > 1:
                return True

        # Next-step buttons
        for el in page.locator("button, [role='button'], a").all():
            try:
                t = (el.inner_text() or "").strip().lower()
                if t in NEXT_STEP_TEXTS:
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def extract_custom_dropdowns(page) -> list:
    """Extracts custom-styled dropdowns (Select2, Choices.js, ARIA listboxes, etc.)."""
    results = []
    try:
        custom = page.evaluate("""() => {
            const triggers = document.querySelectorAll(
                '[role=listbox], [role=combobox], .dropdown-menu:not(.navbar *), ' +
                '.select2-container, .choices, [data-toggle=dropdown], ' +
                '.nice-select, .selectric, [class*="custom-select" i]'
            );
            return Array.from(triggers).map(el => {
                const label =
                    el.getAttribute('aria-label') ||
                    el.getAttribute('placeholder') ||
                    el.getAttribute('aria-labelledby') ||
                    el.id || el.className.split(' ')[0] || '';
                const options = Array.from(
                    el.querySelectorAll(
                        '[role=option], li[class*="option" i], .option, ' +
                        '.select2-results__option, .choices__item, ' +
                        '.nice-select li, li[data-value]'
                    )
                ).map(o => o.innerText.trim()).filter(t => t.length > 0 && t.length < 120);
                const dropdown_type =
                    el.getAttribute('role') ||
                    (el.className.match(/(select2|choices|nice-select|selectric)/) || ['custom'])[0];
                return { label, options, type: dropdown_type };
            }).filter(item => item.options.length > 0);
        }""")
        seen = set()
        for item in custom:
            key = item["label"] + str(item["options"])
            if key not in seen:
                seen.add(key)
                results.append(item)
    except Exception:
        pass
    return results


def extract_label_for_field(page, el) -> str:
    """Multi-strategy label extraction."""
    try:
        return el.evaluate("""e => {
            // 1. aria-label / aria-labelledby
            if (e.getAttribute('aria-label')) return e.getAttribute('aria-label');
            const labelledBy = e.getAttribute('aria-labelledby');
            if (labelledBy) {
                const ref = document.getElementById(labelledBy);
                if (ref) return ref.innerText.trim();
            }
            // 2. <label for="id">
            if (e.id) {
                let root = e.getRootNode();
                let lbl = root.querySelector(`label[for="${e.id}"]`);
                if (lbl) return lbl.innerText.trim();
            }
            // 3. Wrapping <label>
            let parent = e.closest('label');
            if (parent) {
                return Array.from(parent.childNodes)
                    .filter(n => n.nodeType === 3)
                    .map(n => n.textContent.trim())
                    .join(' ').trim();
            }
            // 4. Preceding sibling text / label-like element
            let prev = e.previousElementSibling;
            while (prev) {
                if (['LABEL', 'SPAN', 'P', 'DIV', 'TD', 'TH'].includes(prev.tagName)) {
                    const t = prev.innerText.trim();
                    if (t.length > 0 && t.length < 80) return t;
                }
                prev = prev.previousElementSibling;
            }
            // 5. Parent container heading
            const container = e.closest('.form-group, .field, .input-group, .form-field, fieldset');
            if (container) {
                const heading = container.querySelector('label, legend, .label, .field-label');
                if (heading) return heading.innerText.trim();
            }
            return "";
        }""")
    except Exception:
        return ""


def extract_fields_from_frame(page_or_frame, frame_label: str = "main",
                               page_ref=None) -> list:
    fields = []
    seen_names = {}   # name -> count, for deduplicating radio/checkbox groups

    try:
        elements = page_or_frame.locator("input, textarea, select").all()
    except Exception:
        return fields

    for el in elements:
        try:
            if not el.is_visible():
                continue
            tag        = el.evaluate("e => e.tagName").lower()
            input_type = (el.get_attribute("type") or "").lower()
            if input_type == "hidden":
                continue

            best_label  = extract_label_for_field(page_or_frame, el)
            name_attr   = el.get_attribute("name") or ""
            id_attr     = el.get_attribute("id") or ""
            placeholder = el.get_attribute("placeholder") or ""
            required    = el.get_attribute("required") is not None or el.evaluate(
                "e => e.required") or False
            autocomplete = el.get_attribute("autocomplete") or ""
            final_name  = name_attr or id_attr or placeholder or "unnamed"

            field = {
                "tag":          tag,
                "type":         input_type,
                "name":         final_name,
                "id":           id_attr,
                "placeholder":  placeholder,
                "label":        best_label[:40].replace('\n', ' ').strip(),
                "frame":        frame_label,
                "required":     required,
                "autocomplete": autocomplete,
                "options":      [],
                "group_options": [],
            }

            if tag == "select":
                field["options"] = extract_select_options(el)

            elif input_type in ("radio", "checkbox"):
                # Deduplicate: only add the group once per name
                group_key = f"{frame_label}::{name_attr}"
                if name_attr and group_key in seen_names:
                    continue
                if name_attr:
                    seen_names[group_key] = True
                # Collect all options in this group
                if page_ref:
                    field["group_options"] = extract_radio_checkbox_group(page_ref, el)
                elif hasattr(page_or_frame, "evaluate"):
                    field["group_options"] = extract_radio_checkbox_group(page_or_frame, el)

            fields.append(field)
        except Exception:
            pass

    return fields


def wait_for_iframes(page, timeout_ms: int = 3000):
    try:
        page.wait_for_timeout(300)
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                frame.wait_for_load_state("load", timeout=timeout_ms)
            except Exception:
                pass
    except Exception:
        pass


def extract_fields(page) -> list:
    fields = []
    fields.extend(extract_fields_from_frame(page.main_frame, "main", page_ref=page))

    wait_for_iframes(page)
    iframe_count = 0
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        iframe_count += 1
        frame_src   = frame.url or f"iframe_{iframe_count}"
        frame_label = f"iframe:{frame_src[:60]}"
        iframe_fields = extract_fields_from_frame(frame, frame_label, page_ref=page)
        if iframe_fields:
            info(f"iFrame: {len(iframe_fields)} fields in {frame_src[:60]}")
        fields.extend(iframe_fields)

    return fields


def fingerprint(fields: list, custom_dropdowns: list = None) -> str:
    field_keys = sorted([
        {
            "tag":     f["tag"],
            "type":    f["type"],
            "name":    f["name"],
            "frame":   f.get("frame", "main"),
            "options": [o["value"] for o in f.get("options", [])],
        }
        for f in fields
    ], key=lambda x: (x["frame"], x["name"]))

    custom_keys = []
    if custom_dropdowns:
        custom_keys = sorted([
            {"label": d["label"], "options": d["options"]}
            for d in custom_dropdowns
        ], key=lambda x: x["label"])

    key = json.dumps({"fields": field_keys, "custom": custom_keys}, sort_keys=True)
    return hashlib.md5(key.encode()).hexdigest()


def get_visible_interactives(page) -> tuple:
    elements = []
    skipped  = 0
    combined_sel = ", ".join(INTERACTIVE_SELECTORS)
    try:
        for el in page.locator(combined_sel).all():
            try:
                if not el.is_visible():
                    continue
                text = (el.inner_text() or "").strip()[:80]
                if not text:
                    # Try aria-label for icon-only buttons
                    text = (el.get_attribute("aria-label") or "").strip()[:80]
                if not text:
                    continue
                if should_skip_button(text):
                    skipped += 1
                    continue
                elements.append({"text": text, "el": el})
            except Exception:
                pass
    except Exception:
        pass

    seen   = set()
    unique = []
    for item in elements:
        if item["text"] not in seen:
            seen.add(item["text"])
            unique.append(item)

    return unique, skipped


def collect_links(page, base_url: str) -> list:
    """Collects same-domain links; also extracts from JS onclick hrefs and data-href attrs."""
    links = []
    seen  = set()

    def add(href):
        if not href:
            return
        full = normalise_url(urljoin(base_url, href))
        if full not in seen and same_domain(base_url, full):
            seen.add(full)
            links.append(full)

    try:
        for a_tag in page.locator("a[href]").all():
            try:
                add(a_tag.get_attribute("href"))
            except Exception:
                pass

        # data-href / data-url attributes (SPA patterns)
        for el in page.locator("[data-href], [data-url]").all():
            try:
                add(el.get_attribute("data-href") or el.get_attribute("data-url"))
            except Exception:
                pass

        # Extract URLs from inline onclick="location.href=..." patterns
        onclick_hrefs = page.evaluate("""() => {
            const els = document.querySelectorAll('[onclick]');
            const urls = [];
            for (const el of els) {
                const oc = el.getAttribute('onclick') || '';
                const m = oc.match(/(?:location\\.href|window\\.location)\\s*=\\s*['"]([^'"]+)['"]/);
                if (m) urls.push(m[1]);
            }
            return urls;
        }""")
        for href in onclick_hrefs:
            add(href)

    except Exception:
        pass

    return links


# ─────────────────────────── CRAWLER ───────────────────────────

def crawl(start_url: str):
    global MAX_DEPTH, HEADLESS

    start_url   = normalise_url(start_url)
    seen_urls:  set = set()
    seen_forms: set = set()
    queue = deque([(start_url, 0)])
    stats = {
        "pages": 0, "forms": 0, "clicks": 0,
        "skipped": 0, "iframes": 0,
        "custom_dropdowns": 0, "elapsed": 0,
        "multistep": 0, "captcha": 0,
        "login_retries": 0,
    }
    t0 = time.time()

    login_email    = None
    login_password = None
    needs_login    = False
    base_url       = start_url

    with sync_playwright() as p:

        browser = p.chromium.launch(headless=HEADLESS)
        context = browser.new_context(
            ignore_https_errors=True,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )

        def block_unnecessary(route, request):
            if request.resource_type in ("image", "font", "media"):
                route.abort()
            else:
                route.continue_()

        context.route("**/*", block_unnecessary)
        page = context.new_page()
        page.set_default_timeout(PAGE_TIMEOUT)

        # ── Stealth: hide webdriver flag ──
        page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        """)

        section("CHECKING FOR LOGIN")
        info(f"Loading: {start_url}")
        try:
            page.goto(start_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
        except Exception as e:
            err(f"Could not load start URL: {e}")
            browser.close()
            return

        needs_login = detect_login_form(page)

        if needs_login:
            warn("Login form detected!")
            if detect_two_step_login(page):
                info("Two-step login flow detected (email → password on next screen)")

            print(f"\n  {BOLD}Please enter your credentials:{RESET}")
            login_email    = input(f"  {CYAN}Email / Username : {RESET}").strip()
            login_password = getpass.getpass(f"  {CYAN}Password         : {RESET}")

            section("LOGGING IN")
            success, retries_used = do_login(page, login_email, login_password)
            stats["login_retries"] = retries_used

            if not success:
                err("Login failed — set HEADLESS=False to debug in browser")
                browser.close()
                return

            post_login_url = normalise_url(page.url)
            ok(f"Authenticated. Starting crawl from: {post_login_url}")

            queue.clear()
            queue.append((post_login_url, 0))
            seen_urls.add(start_url)
            base_url = post_login_url

        else:
            ok("No login required — starting crawl directly")
            base_url = start_url

        section("CRAWLING")

        while queue and stats["pages"] < MAX_PAGES:
            url, depth = queue.popleft()
            if url in seen_urls:
                continue
            seen_urls.add(url)

            page_header(stats["pages"] + 1, MAX_PAGES, depth, url)

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
            except Exception as e:
                err(f"Load error: {e}")
                continue

            stats["pages"] += 1

            # ── Session check ──
            if needs_login and not is_still_logged_in(page):
                warn("Session expired — re-logging in…")
                try:
                    page.goto(start_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                    _, retry_count = do_login(page, login_email, login_password)
                    stats["login_retries"] += retry_count
                    page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                except Exception:
                    err("Re-login failed. Stopping.")
                    break

            # ── Scroll to trigger lazy content ──
            try:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(500)
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(300)
            except Exception:
                err("Execution context lost during scroll. Skipping page.")
                continue

            # ── iFrame count ──
            iframe_count = len([f for f in page.frames if f != page.main_frame])
            if iframe_count:
                stats["iframes"] += iframe_count

            # ── Extract forms from page load state ──
            fields           = extract_fields(page)
            custom_dropdowns = extract_custom_dropdowns(page)
            stats["custom_dropdowns"] += len(custom_dropdowns)

            has_captcha   = detect_captcha(page)
            is_multistep  = detect_multistep_form(page)
            if has_captcha:  stats["captcha"]   += 1
            if is_multistep: stats["multistep"] += 1

            if fields or custom_dropdowns:
                fp = fingerprint(fields, custom_dropdowns)
                if fp not in seen_forms:
                    seen_forms.add(fp)
                    stats["forms"] += 1
                    print_form(url, "page load", fields, fp, custom_dropdowns,
                               stats["forms"], has_captcha, is_multistep)

            # ── Queue new links ──
            if depth < MAX_DEPTH:
                for link in collect_links(page, base_url):
                    if link not in seen_urls:
                        queue.append((link, depth + 1))

            # ── Interact with buttons / tabs ──
            interactives, skipped = get_visible_interactives(page)
            stats["skipped"] += skipped

            for item in interactives:
                try:
                    before_fields = extract_fields(page)
                    before_custom = extract_custom_dropdowns(page)
                    before_fp     = fingerprint(before_fields, before_custom)

                    item["el"].scroll_into_view_if_needed()
                    item["el"].click(timeout=2000, force=True)
                    stats["clicks"] += 1

                    wait_ms = INTERACTION_WAIT * 2 if iframe_count > 0 else INTERACTION_WAIT
                    page.wait_for_timeout(wait_ms)

                    if iframe_count > 0:
                        wait_for_iframes(page)

                    after_fields = extract_fields(page)
                    after_custom = extract_custom_dropdowns(page)
                    stats["custom_dropdowns"] += len(after_custom)

                    if not after_fields and not after_custom:
                        continue

                    after_fp = fingerprint(after_fields, after_custom)
                    if after_fp != before_fp and after_fp not in seen_forms:
                        seen_forms.add(after_fp)
                        stats["forms"] += 1

                        h_cap  = detect_captcha(page)
                        h_step = detect_multistep_form(page)
                        if h_cap:  stats["captcha"]   += 1
                        if h_step: stats["multistep"] += 1

                        print_form(
                            url,
                            f"click: '{item['text']}'",
                            after_fields,
                            after_fp,
                            after_custom,
                            stats["forms"],
                            h_cap,
                            h_step,
                        )

                except Exception:
                    pass

        browser.close()

    stats["elapsed"] = time.time() - t0
    print_summary(stats)


# ─────────────────────────── ENTRY ─────────────────────────────

if __name__ == "__main__":
    banner()

    url = input(f"  {CYAN}Enter URL to crawl (e.g., targetsite.com):{RESET} ").strip()
    while not url:
        print(f"  {RED}✖  URL cannot be empty.{RESET}")
        url = input(f"  {CYAN}Enter URL to crawl:{RESET} ").strip()

    if not url.startswith("http"):
        url = "https://" + url

    depth_input = input(f"  {CYAN}Max depth (Enter for default {MAX_DEPTH}):{RESET} ").strip()
    if depth_input.isdigit():
        MAX_DEPTH = int(depth_input)

    pages_input = input(f"  {CYAN}Max pages (Enter for default {MAX_PAGES}):{RESET} ").strip()
    if pages_input.isdigit():
        MAX_PAGES = int(pages_input)

    headless_input = input(f"  {CYAN}Run headless? (y/N):{RESET} ").strip().lower()
    if headless_input == 'y':
        HEADLESS = True

    print("\n  " + "─" * 58)
    crawl(url)