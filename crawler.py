import hashlib
import json
import re
import time
from collections import deque
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright

# ─────────────────────────── CONFIG ────────────────────────────
MAX_PAGES        = 50
MAX_DEPTH        = 3
INTERACTION_WAIT = 1200      # raised — gives iframes time to settle
PAGE_TIMEOUT     = 15_000
HEADLESS         = True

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
    "+", "©",
]

INTERACTIVE_SELECTORS = [
    "button",
    "[role='button']",
    "[role='tab']",
    "a[href='#']",
    "a[onclick]",
    "li[role='tab']",
    "div[role='tab']",
]

# ───────────────────────── HELPERS ─────────────────────────────

def same_domain(base_url: str, candidate: str) -> bool:
    return urlparse(candidate).netloc == urlparse(base_url).netloc


def normalise_url(url: str) -> str:
    p = urlparse(url)
    return p._replace(fragment="").geturl()


def should_skip_button(text: str) -> bool:
    t = text.lower().strip()
    if t in SKIP_BUTTON_TEXTS:
        return True
    for phrase in SKIP_BUTTON_CONTAINS:
        if phrase.lower() in t:
            return True
    if len(t) <= 1:
        return True
    if re.search(r'[\+\d][\d\s\-\(\)]{6,}', t):
        return True
    if re.search(r'\S+@\S+\.\S+', t):
        return True
    if re.search(r'\d{1,3}[,.\s]\d{3}', t):
        return True
    return False


def nearest_label(el) -> str:
    try:
        el_id = el.get_attribute("id")
        if el_id:
            label = el.page.locator(f"label[for='{el_id}']")
            if label.count():
                return label.first.inner_text().strip()
        return el.evaluate("""e => {
            let n = e.closest('label') || e.parentElement;
            while (n && n.tagName !== 'FORM') {
                const t = Array.from(n.childNodes)
                    .filter(c => c.nodeType === 3)
                    .map(c => c.textContent.trim())
                    .join(' ').trim();
                if (t) return t;
                n = n.parentElement;
            }
            return '';
        }""")
    except Exception:
        return ""


def nearest_label_in_frame(frame, el) -> str:
    """Same as nearest_label but works inside a specific frame context."""
    try:
        el_id = el.get_attribute("id")
        if el_id:
            label = frame.locator(f"label[for='{el_id}']")
            if label.count():
                return label.first.inner_text().strip()
        return el.evaluate("""e => {
            let n = e.closest('label') || e.parentElement;
            while (n && n.tagName !== 'FORM') {
                const t = Array.from(n.childNodes)
                    .filter(c => c.nodeType === 3)
                    .map(c => c.textContent.trim())
                    .join(' ').trim();
                if (t) return t;
                n = n.parentElement;
            }
            return '';
        }""")
    except Exception:
        return ""


def extract_fields_from_frame(frame, frame_label: str = "main") -> list:
    """Extract all visible fields from a single frame."""
    fields = []
    try:
        for el in frame.locator("input, textarea, select").all():
            try:
                if not el.is_visible():
                    continue

                input_type = (el.get_attribute("type") or "").lower()

                # Skip hidden inputs
                if input_type == "hidden":
                    continue

                fields.append({
                    "tag":         el.evaluate("e => e.tagName").lower(),
                    "type":        input_type,
                    "name":        el.get_attribute("name") or "",
                    "id":          el.get_attribute("id") or "",
                    "placeholder": el.get_attribute("placeholder") or "",
                    "label":       nearest_label_in_frame(frame, el),
                    "frame":       frame_label,
                })
            except Exception:
                pass
    except Exception:
        pass
    return fields


def wait_for_iframes(page, timeout_ms: int = 3000):
    """Wait for all iframes on the page to finish loading."""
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
    """
    Extract all visible form fields from:
    - main frame
    - all iframes (including nested)
    - shadow DOM inputs
    """
    fields = []

    # 1. Main frame
    fields.extend(extract_fields_from_frame(page.main_frame, "main"))

    # 2. All iframes — wait for them first
    wait_for_iframes(page)

    iframe_count = 0
    for frame in page.frames:
        if frame == page.main_frame:
            continue

        iframe_count += 1
        frame_src = frame.url or f"iframe_{iframe_count}"
        frame_label = f"iframe:{frame_src[:60]}"

        iframe_fields = extract_fields_from_frame(frame, frame_label)
        if iframe_fields:
            print(f"  [IFRAME] Found {len(iframe_fields)} fields in: {frame_src[:80]}")
        fields.extend(iframe_fields)

    # 3. Shadow DOM — query pierce
    try:
        shadow_handles = page.query_selector_all("input, textarea, select")
        for handle in shadow_handles:
            try:
                is_visible = handle.is_visible()
                if not is_visible:
                    continue
                input_type = (handle.get_attribute("type") or "").lower()
                if input_type == "hidden":
                    continue
                name = handle.get_attribute("name") or ""
                # Avoid duplicating fields already captured from main frame
                already_captured = any(
                    f["name"] == name and f["frame"] == "main"
                    for f in fields if name
                )
                if not already_captured:
                    fields.append({
                        "tag":         handle.evaluate("e => e.tagName").lower(),
                        "type":        input_type,
                        "name":        name,
                        "id":          handle.get_attribute("id") or "",
                        "placeholder": handle.get_attribute("placeholder") or "",
                        "label":       "",
                        "frame":       "shadow",
                    })
            except Exception:
                pass
    except Exception:
        pass

    return fields


def fingerprint(fields: list) -> str:
    key = json.dumps(
        sorted([
            {
                "tag":   f["tag"],
                "type":  f["type"],
                "name":  f["name"],
                "frame": f.get("frame", "main"),
            }
            for f in fields
        ], key=lambda x: (x["frame"], x["name"])),
        sort_keys=True
    )
    return hashlib.md5(key.encode()).hexdigest()


def get_visible_interactives(page) -> list:
    elements = []
    skipped = 0
    for sel in INTERACTIVE_SELECTORS:
        try:
            for el in page.locator(sel).all():
                try:
                    if not el.is_visible() or not el.is_enabled():
                        continue
                    text = (el.inner_text() or "").strip()[:80]
                    if not text:
                        continue
                    if should_skip_button(text):
                        print(f"  [SKIP] '{text}'")
                        skipped += 1
                        continue
                    elements.append({"text": text, "el": el})
                except Exception:
                    pass
        except Exception:
            pass

    seen = set()
    unique = []
    for item in elements:
        if item["text"] not in seen:
            seen.add(item["text"])
            unique.append(item)

    return unique, skipped


def collect_links(page, base_url: str) -> list:
    links = []
    try:
        hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        for href in hrefs:
            full = normalise_url(urljoin(base_url, href))
            if same_domain(base_url, full) and full not in links:
                links.append(full)
    except Exception:
        pass
    return links


def print_form(url: str, trigger: str, fields: list, fp: str):
    print("\n" + "═" * 60)
    print(f"  NEW FORM FOUND")
    print(f"  URL     : {url}")
    print(f"  Trigger : {trigger}")
    print(f"  Hash    : {fp}")
    print(f"  Fields  ({len(fields)}):")
    for f in fields:
        label = f"  [{f['label']}]" if f.get("label") else ""
        frame = f"  (frame: {f['frame']})" if f.get("frame", "main") != "main" else ""
        print(f"    {f['tag']:<10} type={f['type']:<12} name={f['name']:<20}{label}{frame}")
    print("═" * 60)


def print_optimisation_tips(stats: dict):
    print("\n" + "─" * 60)
    print("  CRAWL COMPLETE — OPTIMISATION SUGGESTIONS")
    print("─" * 60)
    print(f"  Pages visited   : {stats['pages']}")
    print(f"  Unique forms    : {stats['forms']}")
    print(f"  Total clicks    : {stats['clicks']}")
    print(f"  Skipped buttons : {stats['skipped']}")
    print(f"  iFrames found   : {stats['iframes']}")
    print(f"  Elapsed         : {stats['elapsed']:.1f}s")
    print()

    avg = stats["elapsed"] / max(stats["pages"], 1)

    if stats["pages"] >= MAX_PAGES:
        print("  [LIMIT]  Hit MAX_PAGES cap. Raise it or reduce MAX_DEPTH.")

    if avg > 5:
        print(f"  [SPEED]  Avg page time {avg:.1f}s is high. Try:")
        print("           - Reduce INTERACTION_WAIT to 800ms")
        print("           - Block more resource types (media, websocket)")
    else:
        print(f"  [SPEED]  Good avg page time ({avg:.1f}s).")

    if stats["iframes"] > 0:
        print(f"  [INFO]   {stats['iframes']} iframes were scanned for forms.")
        print("           If iframe forms still missing, the iframe src may be")
        print("           cross-origin — those are blocked by browser security.")

    if stats["clicks"] > 50:
        print("  [SPEED]  Many clicks fired. Tighten INTERACTIVE_SELECTORS")
        print("           or add more entries to SKIP_BUTTON_TEXTS.")

    if stats["skipped"] > stats["clicks"]:
        print("  [INFO]   More buttons skipped than clicked — skip list working well.")

    if stats["forms"] == 0:
        print("  [DEBUG]  No forms found. Try:")
        print("           - HEADLESS = False to watch browser")
        print("           - Check if login is required")
        print("           - Increase INTERACTION_WAIT to 2000ms")

    if stats["forms"] > 0:
        ratio = stats["clicks"] / max(stats["forms"], 1)
        if ratio > 20:
            print(f"  [SPEED]  {ratio:.0f} clicks per form. Focus on form-heavy URLs:")
            print("           e.g. only crawl paths containing '/contact', '/apply'")

    print()
    print("  [TUNING] Config knobs:")
    print("           MAX_PAGES        — total pages cap")
    print("           MAX_DEPTH        — BFS depth limit")
    print("           INTERACTION_WAIT — ms after each click (raise for slow iframes)")
    print("           HEADLESS         — False to watch live")
    print("─" * 60)


# ─────────────────────────── CRAWLER ───────────────────────────

def crawl(start_url: str):
    start_url = normalise_url(start_url)
    seen_urls:  set = set()
    seen_forms: set = set()
    queue = deque([(start_url, 0)])
    stats = {
        "pages": 0, "forms": 0, "clicks": 0,
        "skipped": 0, "iframes": 0, "elapsed": 0
    }
    t0 = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        context = browser.new_context()

        def block_unnecessary(route, request):
            if request.resource_type in ("image", "font", "media"):
                route.abort()
            else:
                route.continue_()

        context.route("**/*", block_unnecessary)
        page = context.new_page()
        page.set_default_timeout(PAGE_TIMEOUT)

        while queue and stats["pages"] < MAX_PAGES:
            url, depth = queue.popleft()
            if url in seen_urls:
                continue
            seen_urls.add(url)

            print(f"\n[{stats['pages']+1}/{MAX_PAGES}] Visiting (depth={depth}): {url}")

            # ── Load page ──
            try:
                page.goto(url, wait_until="networkidle", timeout=PAGE_TIMEOUT)
            except Exception as e:
                print(f"  SKIP (load error): {e}")
                continue

            stats["pages"] += 1

            # ── Scroll to trigger lazy content ──
            try:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(400)
                page.evaluate("window.scrollTo(0, 0)")
            except Exception:
                pass

            # ── Count iframes ──
            iframe_count = len([f for f in page.frames if f != page.main_frame])
            if iframe_count:
                print(f"  [INFO] {iframe_count} iframe(s) detected on this page")
                stats["iframes"] += iframe_count

            # ── Check static form on page load ──
            fields = extract_fields(page)
            if fields:
                fp = fingerprint(fields)
                if fp not in seen_forms:
                    seen_forms.add(fp)
                    stats["forms"] += 1
                    print_form(url, "page load", fields, fp)

            # ── Collect same-domain links for BFS ──
            if depth < MAX_DEPTH:
                for link in collect_links(page, start_url):
                    if link not in seen_urls:
                        queue.append((link, depth + 1))

            # ── Click interactions ──
            interactives, skipped = get_visible_interactives(page)
            stats["skipped"] += skipped

            for item in interactives:
                try:
                    before_fields = extract_fields(page)
                    before_fp = fingerprint(before_fields)

                    item["el"].click(timeout=3000)
                    stats["clicks"] += 1

                    # Wait longer if iframes are present so they can reload
                    wait_ms = INTERACTION_WAIT * 2 if iframe_count > 0 else INTERACTION_WAIT
                    page.wait_for_timeout(wait_ms)

                    # Re-wait for iframes to settle after click
                    if iframe_count > 0:
                        wait_for_iframes(page)

                    after_fields = extract_fields(page)
                    if not after_fields:
                        continue

                    after_fp = fingerprint(after_fields)
                    if after_fp != before_fp and after_fp not in seen_forms:
                        seen_forms.add(after_fp)
                        stats["forms"] += 1
                        print_form(url, f"click: '{item['text']}'", after_fields, after_fp)

                except Exception as e:
                    print(f"  [ERR] click '{item['text']}': {e}")

        browser.close()

    stats["elapsed"] = time.time() - t0
    print_optimisation_tips(stats)


# ─────────────────────────── ENTRY ─────────────────────────────

if __name__ == "__main__":
    import sys
    url = sys.argv[1] if len(sys.argv) > 1 else input("Enter URL to crawl: ").strip()
    if not url.startswith("http"):
        url = "https://" + url
    crawl(url)
