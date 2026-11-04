"""Scrape the Seattle venue directory into finch.db.
Run: python3 ingest_venues.py   (mock server must be running)
"""
import json, re, socket, sys, time
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from store import connect

BASE = "http://localhost:8787"
LIST_URL = f"{BASE}/venues?city=seattle"
MAX_ATTEMPTS, TIMEOUT_S = 5, 10


class IncompletePull(Exception):
    """A venue page could not be read. Nothing is saved."""


# ---------- fetching ----------

def http_get(url):
    with urlopen(url, timeout=TIMEOUT_S) as r:
        return r.read().decode("utf-8", errors="replace")

def get(url, fetch=http_get, sleep=time.sleep):
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            html = fetch(url)
            if html and "<" in html:
                return html
            last = "empty response"
        except HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise IncompletePull(f"{url}: HTTP {e.code}") from e
            last = f"HTTP {e.code}"
        except (URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            last = repr(e)
        sleep(0.3 * attempt)
    raise IncompletePull(f"{url}: gave up after {MAX_ATTEMPTS} attempts ({last})")


# ---------- HTML -> lines of text ----------

class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title, self.lines, self._tag = "", [], None
    def handle_starttag(self, tag, attrs):
        self._tag = tag
    def handle_endtag(self, tag):
        self._tag = None
    def handle_data(self, data):
        text = " ".join(data.split())
        if not text or self._tag in ("script", "style"):
            return
        if self._tag == "title":
            self.title = text
        else:
            self.lines.append(text)

BOILERPLATE = ("all seattle venues", "listings are submitted by venues")

def page_lines(html):
    p = PageText()
    p.feed(html)
    lines = [l for l in p.lines if not any(b in l.lower() for b in BOILERPLATE)]
    name = p.title.split("|")[0].strip() or (lines[0] if lines else "")
    return name, lines

def neighborhood(name, lines):
    for i, line in enumerate(lines[:-1]):
        if line == name:
            return lines[i + 1]
    return None

def snippet(text, m, pad=40):
    return text[max(0, m.start() - pad): m.end() + pad].replace("\n", " / ").strip()


# ---------- field parsers ----------
# Closure language anywhere on the page wins, even if every other field looks perfect.
CLOSED = re.compile(r"permanently closed|temporarily closed|closed permanently|"
                    r"no longer (?:open|operating)|(?:have|has) closed|closed until", re.I)
ANY_CLOSED = re.compile(r"\bclosed\b", re.I)
OPEN = re.compile(r"\bstatus\b\W*\bopen\b|\bnow open\b", re.I)

def parse_status(text):
    if m := CLOSED.search(text):
        return "closed", snippet(text, m)
    if m := ANY_CLOSED.search(text):          # mentions "closed" but unclear how
        return "unknown", "mentions closed, unclear: " + snippet(text, m)
    if m := OPEN.search(text):
        return "open", snippet(text, m)
    return "unknown", "no status stated"

WORDS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
         "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20}
NUM = r"(\d+|\b(?:" + "|".join(WORDS) + r")\b)"

def to_int(s):
    return int(s) if s.isdigit() else WORDS[s.lower()]

CAP_CONDITIONAL = re.compile(rf"seats\s+{NUM}\s*,?\s*or\s+{NUM}\s+(?:when|if)", re.I)
CAP_RANGE = re.compile(rf"(?:seats|room|guests)\D{{0,15}}?{NUM}\s*(?:–|-|to)\s*{NUM}", re.I)
CAP_SINGLE = re.compile(rf"seats\s+(?:up to\s+)?{NUM}\b|\b{NUM}\s+guests\b|private room\s+{NUM}\b", re.I)

def parse_capacity(text):
    """Returns (guaranteed seats, conditional seats, evidence, notes)."""
    if m := CAP_CONDITIONAL.search(text):
        lo, hi = to_int(m[1]), to_int(m[2])
        return lo, hi, snippet(text, m), [f"only {lo} guaranteed; {hi} depends on a condition"]
    if m := CAP_RANGE.search(text):
        lo, hi = to_int(m[1]), to_int(m[2])
        return hi, None, snippet(text, m), [f"capacity given as a range {lo}-{hi}"]
    if m := CAP_SINGLE.search(text):
        n = next(g for g in m.groups() if g)
        return to_int(n), None, snippet(text, m), []
    return None, None, "no capacity stated", ["private room capacity not stated"]

PRICE = re.compile(r"\$\s?(\d+)")

def parse_price(text):
    found = list(PRICE.finditer(text))
    if not found:
        return None, None, "no price stated", ["price not stated"]
    vals = [int(m[1]) for m in found]
    low, high, notes = min(vals), max(vals), []
    if len(set(vals)) > 1:
        notes.append(f"multiple prices listed (${low}-${high})")
    if re.search(r"\bfrom\s+\$", text, re.I):
        notes.append("price is a starting point ('from')")
    if re.search(r"\b(?:around|about|approx)", text, re.I):
        notes.append("price is approximate")
    if not re.search(r"pp\b|per (?:person|guest|head)|prix fixe", text, re.I):
        notes.append("per-person basis not stated")
    return low, high, "; ".join(snippet(text, m, 25) for m in found), notes

LOUD = re.compile(r"\b(?:loud|lively|buzzy|noisy|live music)\b", re.I)
QUIET = re.compile(r"\b(?:quiet|hushed|intimate|calm)\b", re.I)

def parse_noise(text):
    if m := LOUD.search(text):                # loud beats quiet if both appear
        notes = []
        if re.search(r"live music[^.\n]*thursday", text, re.I):
            notes.append("live music on Thursdays (the dinner night)")
        return "loud", snippet(text, m), notes
    if m := QUIET.search(text):
        return "quiet", snippet(text, m), []
    return "unknown", "no noise level stated", []

def parse_venue(url, html):
    name, lines = page_lines(html)
    text = "\n".join(lines)
    status, s_ev = parse_status(text)
    cap, cap_cond, c_ev, c_notes = parse_capacity(text)
    lo, hi, p_ev, p_notes = parse_price(text)
    noise, n_ev, n_notes = parse_noise(text)
    return {
        "venue_id": url.rsplit("/", 1)[-1], "name": name,
        "neighborhood": neighborhood(name, lines), "source_urls": [url],
        "status": status, "status_evidence": s_ev,
        "capacity": cap, "capacity_conditional": cap_cond, "capacity_evidence": c_ev,
        "price_low": lo, "price_high": hi, "price_evidence": p_ev,
        "noise": noise, "noise_evidence": n_ev,
        "notes": c_notes + p_notes + n_notes, "raw_text": text,
    }


# ---------- deduping ----------

ALIASES = {"slu": "south lake union"}

def norm(s):
    s = (s or "").lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()

def venue_key(v):
    hood = norm(v["neighborhood"])
    return norm(v["name"]), ALIASES.get(hood, hood)

def merge(a, b):
    a["source_urls"] += b["source_urls"]
    a["notes"].append(f"duplicate listing merged: {b['source_urls'][0]}")
    # Closed anywhere wins; otherwise prefer an explicit "open" over "unknown".
    if b["status"] == "closed" or (a["status"] == "unknown" and b["status"] == "open"):
        a["status"], a["status_evidence"] = b["status"], b["status_evidence"]
    if a["capacity"] != b["capacity"]:
        a["notes"].append(f"listings disagree on capacity ({a['capacity']} vs {b['capacity']})")
        caps = [c for c in (a["capacity"], b["capacity"]) if c is not None]
        a["capacity"] = min(caps) if caps else None          # safer number
    if (a["price_low"], a["price_high"]) != (b["price_low"], b["price_high"]):
        a["notes"].append("listings disagree on price")
        lows = [p for p in (a["price_low"], b["price_low"]) if p is not None]
        highs = [p for p in (a["price_high"], b["price_high"]) if p is not None]
        a["price_low"] = min(lows) if lows else None
        a["price_high"] = max(highs) if highs else None
    if b["noise"] == "loud" or a["noise"] == "unknown":
        a["noise"], a["noise_evidence"] = b["noise"], b["noise_evidence"]

def dedupe(venues):
    merged = {}
    for v in sorted(venues, key=lambda v: v["venue_id"]):
        key = venue_key(v)
        if key in merged:
            merge(merged[key], v)
        else:
            merged[key] = v
    return list(merged.values())


# ---------- pull + save ----------

def pull_venues(fetch=http_get, sleep=time.sleep):
    listing = get(LIST_URL, fetch, sleep)
    links = sorted(set(re.findall(r'href="(/venues/[^"?#]+)"', listing)))
    if not links:
        raise IncompletePull("venue list page has no venue links")
    pages = [parse_venue(BASE + l, get(BASE + l, fetch, sleep)) for l in links]
    return dedupe(pages), len(links)

def save(venues, pages, conn):
    with conn:
        conn.execute("DELETE FROM venues")
        for v in venues:
            conn.execute(
                "INSERT INTO venues VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (v["venue_id"], v["name"], v["neighborhood"], json.dumps(v["source_urls"]),
                 v["status"], v["status_evidence"], v["capacity"], v["capacity_conditional"],
                 v["capacity_evidence"], v["price_low"], v["price_high"], v["price_evidence"],
                 v["noise"], v["noise_evidence"], json.dumps(v["notes"]), v["raw_text"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO ingest_runs VALUES ('venues',?,?,?,?)",
            (pages, pages, len(venues), datetime.now(timezone.utc).isoformat()),
        )

def main():
    try:
        venues, pages = pull_venues()
    except IncompletePull as e:
        print(f"Venue pull INCOMPLETE: {e}\nPrevious data left unchanged.")
        sys.exit(1)
    save(venues, pages, connect())
    print(f"Read {pages} venue pages -> {len(venues)} venues")
    for v in venues:
        seats = v["capacity"] if v["capacity"] is not None else "?"
        if v["capacity_conditional"]:
            seats = f"{seats} ({v['capacity_conditional']} cond.)"
        print(f"  {v['venue_id']:<20} status={v['status']:<8} seats={str(seats):<14} "
              f"${v['price_low']}-{v['price_high']:<5} noise={v['noise']:<6} listings={len(v['source_urls'])}")

if __name__ == "__main__":
    main()