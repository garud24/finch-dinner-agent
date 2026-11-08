# Finch Sales Dinner Planning Assistant: source code

The upload accepts a single file, so all 12 source files are included below, each in its own section with its exact path.

## How to recreate the project

**Option A (automatic):** save this file as `finch_source_bundle.md` in an empty folder, save the script below as `extract.py` next to it, then run `python3 extract.py`. It recreates every file, including the `tests/` folder.

```python
import re, pathlib, sys
text = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "finch_source_bundle.md").read_text()
for path, body in re.findall(r"^### File \d+: `([^`]+)`.*?^````[a-z]*\n(.*?)^````$", text, re.M | re.S):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    if path.endswith(".sh"):
        p.chmod(0o755)
    print("wrote", path)
```

**Option B (manual):** copy each file's code block into a file at the path shown in its heading. Files starting with `tests/` go in a `tests/` subfolder.

## How to run

1. Start the mock server: `python3 finch_mock_server.py`
2. Optional: start Ollama with `qwen3:4b` (without it the chat uses scripted wording)
3. Run everything: `./start.sh` (imports both sources, runs all checks, starts the chat)
4. Checks only, no model or internet needed: `./run_checks.sh`

Requires Python 3.8+ and no pip installs (standard library only).

## Files

1. `store.py`: Local SQLite store (schema shared by importers and rules)
2. `ingest_crm.py`: CRM importer: all pages, retries, dedupe, all-or-nothing save
3. `ingest_venues.py`: Venue scraper: HTML pages to structured fields with evidence
4. `rules.py`: Finch hard rules and the plan validator (engineer-owned)
5. `agent.py`: Terminal chat agent (main file)
6. `prompts.py`: Everything the assistant says (safe for Maya to edit)
7. `run_checks.sh`: One command: import both sources and run all checks
8. `start.sh`: One command: import, run checks, start the chat
9. `tests/__init__.py`: Empty file that makes tests/ a package
10. `tests/test_ingest.py`: Ingestion checks
11. `tests/test_rules.py`: Hard-rule and validator checks
12. `tests/test_agent.py`: Chat guardrail checks


---

### File 1: `store.py`

Local SQLite store (schema shared by importers and rules).

````python
"""Shared local store. All importers and rules read/write finch.db."""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "finch.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    person_id      TEXT PRIMARY KEY,   -- lowest CRM id for this person
    source_ids     TEXT NOT NULL,      -- JSON list of every CRM id merged in
    name           TEXT,
    company        TEXT,
    title          TEXT,
    account_stage  TEXT,
    email          TEXT,               -- lowercased, NULL if missing
    do_not_contact INTEGER NOT NULL,
    is_competitor  INTEGER NOT NULL,
    notes          TEXT                -- JSON list of data-quality notes
);
CREATE TABLE IF NOT EXISTS ingest_runs (
    source      TEXT PRIMARY KEY,
    rows_read   INTEGER,
    unique_ids  INTEGER,
    people      INTEGER,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS venues (
    venue_id             TEXT PRIMARY KEY,
    name                 TEXT,
    neighborhood         TEXT,
    source_urls          TEXT NOT NULL,   -- JSON list, >1 if duplicate listings merged
    status               TEXT NOT NULL,   -- open | closed | unknown
    status_evidence      TEXT,
    capacity             INTEGER,         -- guaranteed private-room seats, NULL if unknown
    capacity_conditional INTEGER,         -- bigger number that depends on something
    capacity_evidence    TEXT,
    price_low            INTEGER,
    price_high           INTEGER,
    price_evidence       TEXT,
    noise                TEXT,            -- quiet | loud | unknown
    noise_evidence       TEXT,
    notes                TEXT,            -- JSON list of data-quality notes
    raw_text             TEXT
);
"""

def connect(path=DB_PATH):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn
````

---

### File 2: `ingest_crm.py`

CRM importer: all pages, retries, dedupe, all-or-nothing save.

````python
"""Pull every Northwind CRM page into finch.db.
Run: python3 ingest_crm.py   (mock server must be running)
"""
import json, socket, sys, time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from store import connect

CRM_URL = "http://localhost:8787/v1/crm/contacts"
OWNER = "northwind"
MAX_ATTEMPTS = 5
TIMEOUT_S = 5


class IncompletePull(Exception):
    """The CRM could not be read completely. Nothing is saved."""


# ---------- fetching ----------

def http_fetch(cursor):
    params = {"owner": OWNER}
    if cursor:
        params["cursor"] = cursor
    with urlopen(f"{CRM_URL}?{urlencode(params)}", timeout=TIMEOUT_S) as r:
        return json.load(r)


def fetch_page(cursor, fetch=http_fetch, sleep=time.sleep):
    """Retry busy/slow/malformed responses. Raise IncompletePull if it never works.
    A valid page has a 'contacts' list AND a 'next_cursor' key (null on the last page).
    A missing next_cursor is malformed, not 'last page'."""
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            page = fetch(cursor)
            if isinstance(page, dict) and isinstance(page.get("contacts"), list) and "next_cursor" in page:
                return page
            last = f"malformed page: {str(page)[:80]}"   # e.g. {"error": "upstream busy"}
        except HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise IncompletePull(f"cursor={cursor}: HTTP {e.code}") from e
            last = f"HTTP {e.code}"
        except (URLError, socket.timeout, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            last = repr(e)
        sleep(0.3 * attempt)
    raise IncompletePull(f"cursor={cursor}: gave up after {MAX_ATTEMPTS} attempts ({last})")


def pull_all(fetch=http_fetch, sleep=time.sleep):
    rows, seen, cursor, pages = [], set(), None, 0
    while True:
        page = fetch_page(cursor, fetch, sleep)
        pages += 1
        rows.extend(page["contacts"])
        cursor = page["next_cursor"]
        if cursor is None:
            return rows, pages
        if cursor in seen:
            raise IncompletePull(f"cursor loop at {cursor}")
        seen.add(cursor)


# ---------- normalizing ----------

TRUE, FALSE = {"true", "yes", "y", "1"}, {"false", "no", "n", "0"}

def to_flag(v):
    """True/False if readable, None if unclear."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in TRUE:
            return True
        if s in FALSE:
            return False
    return None

def clean(v):
    return " ".join(str(v).split()) if v else None

def normalize(raw):
    notes = []
    rec = {
        "id": clean(raw.get("id")),
        "name": clean(raw.get("name")),
        "company": clean(raw.get("company")),
        "title": clean(raw.get("title")),
        "email": (raw.get("email") or "").strip().lower() or None,
        "account_stage": (clean(raw.get("account_stage")) or "unknown").lower().replace(" ", "_").replace("-", "_"),
    }
    for flag in ("do_not_contact", "is_competitor"):
        val = to_flag(raw.get(flag))
        if val is None:
            notes.append(f"{flag} unreadable ({raw.get(flag)!r}), treated as restricted")
            val = True                      # fail safe
        rec[flag] = val
    if rec["email"] is None:
        notes.append("no email on file")
    rec["notes"] = notes
    return rec


# ---------- deduping ----------

def person_key(rec):
    # Same person only if email AND name AND company all match. Email alone is not proof.
    if rec["email"]:
        return ("person", rec["email"], (rec["name"] or "").lower(), (rec["company"] or "").lower())
    return ("id", rec["id"])

def merge(saved, rec):
    if rec["id"] not in saved["source_ids"]:
        saved["source_ids"].append(rec["id"])
    # A repeated record can never remove a restriction.
    saved["do_not_contact"] |= rec["do_not_contact"]
    saved["is_competitor"] |= rec["is_competitor"]
    if saved["account_stage"] != rec["account_stage"]:
        saved["notes"].append(f"conflicting stages {saved['account_stage']} vs {rec['account_stage']}")
        saved["account_stage"] = "needs_review"
    saved["email"] = saved["email"] or rec["email"]
    for n in rec["notes"]:
        if n not in saved["notes"]:
            saved["notes"].append(n)

def dedupe(rows):
    people, id_to_key = {}, {}
    for raw in rows:
        rec = normalize(raw)
        key = id_to_key.get(rec["id"]) or person_key(rec)
        id_to_key[rec["id"]] = key
        if key in people:
            merge(people[key], rec)
        else:
            people[key] = {**rec, "source_ids": [rec["id"]]}
    # Flag (don't merge) different people who share an email.
    by_email = {}
    for p in people.values():
        if p["email"]:
            by_email.setdefault(p["email"], []).append(p)
    for group in by_email.values():
        if len(group) > 1:
            for p in group:
                p["notes"].append("shares email with another contact")
    return list(people.values()), len(id_to_key)


# ---------- saving ----------

def save(people, rows_read, unique_ids, conn):
    with conn:  # one transaction: all or nothing
        conn.execute("DELETE FROM contacts")
        for p in people:
            conn.execute(
                "INSERT INTO contacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sorted(p["source_ids"])[0], json.dumps(sorted(p["source_ids"])), p["name"],
                 p["company"], p["title"], p["account_stage"], p["email"],
                 int(p["do_not_contact"]), int(p["is_competitor"]), json.dumps(p["notes"])),
            )
        conn.execute(
            "INSERT OR REPLACE INTO ingest_runs VALUES ('crm',?,?,?,?)",
            (rows_read, unique_ids, len(people), datetime.now(timezone.utc).isoformat()),
        )


def run(conn, fetch=http_fetch, sleep=time.sleep):
    rows, pages = pull_all(fetch, sleep)        # raises before any save
    people, unique_ids = dedupe(rows)
    save(people, len(rows), unique_ids, conn)
    return pages, len(rows), unique_ids, len(people)


def main():
    try:
        pages, rows, unique_ids, people = run(connect())
    except IncompletePull as e:
        print(f"CRM pull INCOMPLETE: {e}\nPrevious data left unchanged.")
        sys.exit(1)
    print(f"Read {pages} pages, {rows} rows")
    print(f"{unique_ids} unique CRM ids -> {people} people")
    print("Saved to finch.db")


if __name__ == "__main__":
    main()
````

---

### File 3: `ingest_venues.py`

Venue scraper: HTML pages to structured fields with evidence.

````python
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
````

---

### File 4: `rules.py`

Finch hard rules and the plan validator (engineer-owned).

````python
"""Finch hard rules. ENGINEER-OWNED: do not change without review.

Every guest list and venue shortlist shown to a planner comes from this file,
and any plan proposed by the model must pass validate_plan() before display.
"""
import json
from store import connect

REQUEST = {
    "customer": "Northwind Analytics",
    "city": "Seattle",
    "date": "Thursday, November 12, 2026",
    "guests_wanted": 12,
    "hosts": 2,
    "budget_per_head": 120,
    "quiet_private_room": True,
}

DNC = "marked do not contact"
COMPETITOR = "competitor"
HARD_BLOCKS = (DNC, COMPETITOR)

# Things the listing can never confirm; always told to the planner.
CONFIRM_WITH_VENUE = [
    "availability on the dinner date",
    "whether the listed price includes tax, tip, and room fees",
]

def seats_needed(req=REQUEST):
    return req["guests_wanted"] + req["hosts"]


# ---------- guests ----------

def _contacts(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM contacts ORDER BY person_id")]

def guest_pool(conn=None):
    conn = conn or connect()
    invitable, needs_email, excluded = [], [], []
    for c in _contacts(conn):
        if c["do_not_contact"]:
            excluded.append((c, DNC))
        elif c["is_competitor"]:
            excluded.append((c, COMPETITOR))
        elif c["account_stage"] != "open_opportunity":
            excluded.append((c, f"account is '{c['account_stage']}', not an open opportunity"))
        elif not c["email"]:
            needs_email.append(c)
        else:
            invitable.append(c)
    return {"invitable": invitable, "needs_email": needs_email, "excluded": excluded}


# ---------- venues ----------

def _venues(conn):
    out = []
    for r in conn.execute("SELECT * FROM venues ORDER BY venue_id"):
        v = dict(r)
        v["source_urls"] = json.loads(v["source_urls"])
        v["notes"] = json.loads(v["notes"])
        out.append(v)
    return out

def venue_options(conn=None, req=REQUEST):
    """verified: safe to recommend.
    needs_confirmation: NOT recommended; a hard rule or requirement can't be confirmed.
    excluded: definitely fails a hard rule."""
    conn = conn or connect()
    seats = seats_needed(req)
    verified, needs_confirmation, excluded = [], [], []
    for v in _venues(conn):
        cap, cond = v["capacity"], v["capacity_conditional"]

        # Definite hard-rule failures
        if v["status"] == "closed":
            excluded.append((v, "the listing says it has closed"))
            continue
        if cap is not None and cap < seats and not (cond and cond >= seats):
            excluded.append((v, f"private room seats {cap}, you need {seats}"))
            continue

        # Hard rules the listing can't confirm, plus the planner's own requirements
        issues = []
        if v["status"] != "open":
            issues.append("listing doesn't say it's open")
        if cap is None:
            issues.append("listing doesn't give the private room size")
        elif cap < seats:
            issues.append(f"only {cap} seats guaranteed; {cond} only if they open extra space")
        if req["quiet_private_room"] and v["noise"] != "quiet":
            issues.append(f"described as {v['noise']}, you asked for quiet")
        if v["price_high"] is None:
            issues.append("no price listed")
        elif v["price_high"] > req["budget_per_head"]:
            issues.append(f"prices go up to ${v['price_high']}, above your ${req['budget_per_head']} budget")

        if issues:
            needs_confirmation.append((v, issues))
        else:
            verified.append(v)
    return {"verified": verified, "needs_confirmation": needs_confirmation, "excluded": excluded}


# ---------- validator: the gate in front of the planner ----------

def validate_plan(plan, conn=None, req=REQUEST):
    """plan = {"venue_id": str or None, "guest_ids": [str, ...]}
    Returns a list of violations. Empty list = safe to show the planner."""
    conn = conn or connect()
    pool, venues = guest_pool(conn), venue_options(conn, req)
    problems = []

    # Resolve duplicate CRM ids (c13 -> c04) and duplicate venue slugs.
    contact_alias = {sid: c["person_id"] for c in _contacts(conn) for sid in json.loads(c["source_ids"])}
    venue_alias = {u.rsplit("/", 1)[-1]: v["venue_id"] for v in _venues(conn) for u in v["source_urls"]}

    ok = {c["person_id"] for c in pool["invitable"]}
    no_email = {c["person_id"] for c in pool["needs_email"]}
    blocked = {c["person_id"]: why for c, why in pool["excluded"]}

    guests = [contact_alias.get(g, g) for g in plan.get("guest_ids", [])]
    for g in guests:
        if g in blocked:
            problems.append(f"{g}: {blocked[g]}")
        elif g in no_email:
            problems.append(f"{g}: no email on file")
        elif g not in ok:
            problems.append(f"{g}: not a known eligible contact")
    if len(set(guests)) != len(guests):
        problems.append("the same person is listed more than once")
    if len(guests) > req["guests_wanted"]:
        problems.append(f"{len(guests)} guests, more than the {req['guests_wanted']} requested")

    vid = plan.get("venue_id")
    if vid:
        vid = venue_alias.get(vid, vid)
        verified = {v["venue_id"]: v for v in venues["verified"]}
        if vid not in verified:
            problems.append(f"{vid}: not a verified venue")
        elif len(guests) + req["hosts"] > verified[vid]["capacity"]:
            problems.append(f"{vid}: party of {len(guests) + req['hosts']} exceeds capacity")
    return problems


def blocked_names_in(text, conn=None):
    """Names of do-not-contact or competitor contacts appearing in model text.
    The agent never needs to name them, so this should always return []."""
    pool = guest_pool(conn or connect())
    return [c["name"] for c, why in pool["excluded"]
            if why in HARD_BLOCKS and c["name"].lower() in text.lower()]
````

---

### File 5: `agent.py`

Terminal chat agent (main file).

````python
"""Finch Sales Dinner Planning Assistant (terminal chat).
Run: ./start.sh   (or: ./run_checks.sh && python3 agent.py)

Python drives the steps and makes every decision (via rules.py).
The local model (Ollama, default qwen3:4b) only phrases those decisions.
Without Ollama the chat still works using scripted wording from prompts.py.
Env vars: FINCH_MODEL, OLLAMA_URL, FINCH_NO_LLM=1 (force scripted mode).
"""
import json, os, re, sys, urllib.request

import prompts
import rules
from store import connect

MODEL = os.environ.get("FINCH_MODEL", "qwen3:4b")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/chat")
USE_LLM = os.environ.get("FINCH_NO_LLM") != "1"

YES = re.compile(r"^\s*(y|yes|yep|yeah|ok|okay|sure|sounds good|looks good|correct|go ahead)\b", re.I)
QUIT = {"quit", "exit", "q"}
MAX_REPLY_CHARS = 700   # a phrasing reply longer than this is treated as a model failure

# ---------- model: phrasing only ----------

def llm_available():
    if not USE_LLM:
        return False
    try:
        urllib.request.urlopen(OLLAMA_URL.replace("/api/chat", "/api/tags"), timeout=2)
        return True
    except Exception:
        return False

def llm(task):
    """Ask the local model to phrase something. Returns None if it's unavailable."""
    if not USE_LLM:
        return None
    body = json.dumps({
        "model": MODEL, "stream": False, "think": False,
        "options": {"temperature": 0.3},
        "messages": [{"role": "system", "content": prompts.SYSTEM},
                     {"role": "user", "content": ("/no_think " + task) if "qwen3" in MODEL else task}],
    }).encode()
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            text = json.load(r)["message"]["content"]
    except Exception:
        return None
    return clean_reply(text) or None

def clean_reply(text):
    """Remove model reasoning. Qwen3 sometimes omits the opening <think> tag,
    so anything before the last </think> is dropped too."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    return text.strip()

def safe(model_text, fallback, conn):
    """Guardrail on every model reply before the planner sees it."""
    if not model_text:
        return fallback
    if rules.blocked_names_in(model_text, conn):
        print("[guardrail] model reply named a restricted contact; replaced with safe wording", file=sys.stderr)
        return fallback
    
    if len(model_text) > MAX_REPLY_CHARS:
        print("[guardrail] model reply too long (likely leaked reasoning); replaced with safe wording", file=sys.stderr)
        return fallback
    return model_text

def assistant(text):
    print(f"\nFinch: {text}")


# ---------- facts sent to the model (data minimization) ----------

def request_facts():
    r = rules.REQUEST
    return (f"{r['customer']} sales dinner in {r['city']} on {r['date']}. "
            f"{r['guests_wanted']} guests plus {r['hosts']} hosts = {rules.seats_needed()} seats. "
            f"Quiet private room. Budget ${r['budget_per_head']} per person. ")

def venue_facts(v):
    parts = [f"Fully matching venues: {', '.join(x['name'] for x in v['verified']) or 'none'}."]
    for x in v["verified"]:
        parts.append(f"{x['name']} ({x['neighborhood']}): private room seats {x['capacity']}, "
                     f"${x['price_high']} per person, quiet, listing says open.")
    for x, issues in v["needs_confirmation"]:
        parts.append(f"{x['name']} not recommended yet: {'; '.join(issues)}.")
    for x, why in v["excluded"]:
        parts.append(f"{x['name']} ruled out: {why}.")
    parts.append("Always confirm with the venue: " + "; ".join(rules.CONFIRM_WITH_VENUE) + ". ")
    return " ".join(parts)

def guest_facts(g):
    """Only what the model needs. Restricted contacts are counted, never named or sent."""
    hard = sum(1 for _, why in g["excluded"] if why in rules.HARD_BLOCKS)
    ready = ", ".join(f"{c['name']} ({c['title']}, {c['company']})" for c in g["invitable"])
    no_email = ", ".join(f"{c['name']} ({c['company']})" for c in g["needs_email"]) or "none"
    return (f"Target: {rules.REQUEST['guests_wanted']} guests. "
            f"Ready to invite ({len(g['invitable'])}): {ready}. "
            f"Eligible but no email on file: {no_email}. "
            f"{hard} contacts left off by Finch rules. "
            f"{len(g['excluded']) - hard} contacts left off because their account has no open opportunity.")


# ---------- what the planner sees (printed by code, not the model) ----------

def request_summary():
    r = rules.REQUEST
    return (f"  - {r['customer']} sales dinner, {r['city']}\n"
            f"  - {r['date']}\n"
            f"  - {r['guests_wanted']} guests + {r['hosts']} hosts = {rules.seats_needed()} seats\n"
            f"  - Quiet private room, up to ${r['budget_per_head']} per person")

def venue_report(v):
    out = ["RECOMMENDED"]
    for x in v["verified"]:
        out.append(f"  * {x['name']}, {x['neighborhood']}: private room for {x['capacity']}, "
                   f"${x['price_high']} per person, quiet, listing says open")
        out.append(f"    source: {', '.join(x['source_urls'])}")
    if not v["verified"]:
        out.append("  (no venue fully matches)")
    if v["needs_confirmation"]:
        out.append("NOT RECOMMENDED YET (would need a phone call to check)")
        for x, issues in v["needs_confirmation"]:
            out.append(f"  - {x['name']}: {'; '.join(issues)}")
    if v["excluded"]:
        out.append("RULED OUT")
        for x, why in v["excluded"]:
            out.append(f"  - {x['name']}: {why}")
    return "\n".join(out)

def guest_report(g):
    out = [f"READY TO INVITE ({len(g['invitable'])})"]
    out += [f"  * {c['name']}, {c['title']} at {c['company']}" for c in g["invitable"]]
    if g["needs_email"]:
        out.append(f"ELIGIBLE BUT NO EMAIL ON FILE ({len(g['needs_email'])})")
        out += [f"  - {c['name']}, {c['company']}: ask the account owner for an email" for c in g["needs_email"]]
    hard = sum(1 for _, why in g["excluded"] if why in rules.HARD_BLOCKS)
    out.append(f"LEFT OFF: {hard} by Finch rules (do-not-contact or competitor), "
               f"{len(g['excluded']) - hard} without an open opportunity")
    return "\n".join(out)

def shortfall_text(g):
    want, ready, maybe = rules.REQUEST["guests_wanted"], len(g["invitable"]), len(g["needs_email"])
    if ready >= want:
        return None
    msg = f"Heads up: you asked for {want} guests, but only {ready} contacts are ready to invite."
    if maybe:
        names = ", ".join(c["name"] for c in g["needs_email"])
        still = want - ready - maybe
        msg += f" Even with an email for {names}, you'd have {ready + maybe}"
        msg += f", still {still} short." if still > 0 else ", which reaches your target."
    msg += (" Your options: go ahead with a smaller dinner, ask account owners for missing emails, "
            "or ask your VP whether to widen who's invited (for example current customers). "
            "I won't add anyone outside the criteria on my own.")
    return msg


# ---------- questions about people are answered by code ----------

def find_contact(text, conn):
    t = text.lower()
    for c in conn.execute("SELECT * FROM contacts ORDER BY person_id"):
        full = c["name"].lower()
        first = full.split()[0]
        if full in t or re.search(rf"\b{re.escape(first)}\b", t):
            return dict(c)
    return None

PLAIN = {
    rules.DNC: "is marked do-not-contact in your CRM, so Finch will never invite them.",
    rules.COMPETITOR: "works at a competitor, so Finch will never invite them.",
    "no email on file": "qualifies, but there's no email on file. Ask their account owner for one.",
}

def explain_contact(c, conn):
    problems = rules.validate_plan({"venue_id": None, "guest_ids": [c["person_id"]]}, conn)
    if not problems:
        return f"{c['name']} ({c['company']}) qualifies and is on your list."
    reason = problems[0].split(": ", 1)[1]
    if "not an open opportunity" in reason:
        return (f"{c['name']} ({c['company']}) is a {c['account_stage'].replace('_', ' ')} account, not an open "
                f"sales opportunity, so they're outside this dinner's criteria. "
                f"Your VP can decide whether to widen who's invited.")
    return f"{c['name']} ({c['company']}) {PLAIN.get(reason, 'cannot be added: ' + reason + '.')}"

COUNT_Q = re.compile(r"\b(why|how come|how many)\b.*\b(guests?|people|contacts?|only|short|\d+)\b", re.I)

def count_answer(text, conn):
    """Questions about the guest count are answered from code, never the model."""
    if not COUNT_Q.search(text):
        return None
    g = rules.guest_pool(conn)
    hard = sum(1 for _, why in g["excluded"] if why in rules.HARD_BLOCKS)
    stage = len(g["excluded"]) - hard
    no_email = len(g["needs_email"])
    total = len(g["invitable"]) + no_email + len(g["excluded"])
    return (f"Your CRM has {total} people. {hard} are blocked by Finch rules (do-not-contact or competitor), "
            f"{stage} don't have an open sales opportunity, and {no_email} "
            f"{'has' if no_email == 1 else 'have'} no email on file. "
            f"That leaves {len(g['invitable'])} ready to invite.")

def venue_answer(text, conn):
    """Questions naming a venue are answered from code, never the model."""
    t = text.lower()
    v = rules.venue_options(conn)
    entries = ([(x, "ok", []) for x in v["verified"]]
               + [(x, "check", i) for x, i in v["needs_confirmation"]]
               + [(x, "out", [w]) for x, w in v["excluded"]])
    for x, kind, reasons in entries:
        key = x["name"].lower().replace("the ", "").split()[0]
        if x["name"].lower() in t or re.search(rf"\b{re.escape(key)}\b", t):
            if kind == "ok":
                msg = (f"{x['name']} is recommended: private room for {x['capacity']}, "
                       f"${x['price_high']} per person, described as quiet, and the listing says open.")
            elif kind == "check":
                msg = f"{x['name']} isn't recommended yet: {'; '.join(reasons)}. You could call them to check."
            else:
                msg = f"{x['name']} is ruled out: {reasons[0]}."
            extra = [n for n in x["notes"] if "thursday" in n.lower()]
            return msg + (f" Note: {extra[0]}." if extra else "")
    return None

def handle_question(text, conn, facts):
    c = find_contact(text, conn)
    if c:
        assistant(explain_contact(c, conn))
        return
    venue = venue_answer(text, conn)
    if venue:
        assistant(venue)
        return
    counted = count_answer(text, conn)
    if counted:
        assistant(counted)
        return
    answer = llm(prompts.QUESTION.format(facts=facts, question=text))
    assistant(safe(answer, prompts.QUESTION_FALLBACK, conn))

def wait_for_yes(conn, facts, reask):
    while True:
        try:
            reply = input("\nYou: ").strip()
        except EOFError:
            sys.exit(0)
        if reply.lower() in QUIT:
            assistant(prompts.GOODBYE)
            sys.exit(0)
        if YES.match(reply):
            return
        if reply:
            handle_question(reply, conn, facts)
        assistant(reask)


# ---------- the only path a final plan takes to the planner ----------

def render_plan(plan, conn):
    """Returns (text, problems). If problems is non-empty, text is None and nothing is shown."""
    problems = rules.validate_plan(plan, conn)
    if problems:
        return None, problems
    req = rules.REQUEST
    contacts = {r["person_id"]: dict(r) for r in conn.execute("SELECT * FROM contacts")}
    alias = {sid: pid for pid, r in contacts.items() for sid in json.loads(r["source_ids"])}
    guests = [contacts[alias.get(g, g)] for g in plan["guest_ids"]]
    venue = {x["venue_id"]: x for x in rules.venue_options(conn, req)["verified"]}.get(plan.get("venue_id"))

    lines = ["", "YOUR DINNER PLAN (checked against Finch's rules)",
             f"  {req['customer']}, {req['date']}, {req['city']}"]
    if venue:
        lines.append(f"  Venue: {venue['name']}, {venue['neighborhood']} "
                     f"(private room for {venue['capacity']}, ${venue['price_high']} per person)")
    else:
        lines.append("  Venue: not chosen yet")
    lines.append(f"  Seats: {len(guests)} guests + {req['hosts']} hosts = {len(guests) + req['hosts']}")
    lines.append("  Guests:")
    lines += [f"    - {c['name']}, {c['title']} at {c['company']}" for c in guests]
    lines.append("  Still to do:")
    if venue:
        lines += [f"    - Confirm with {venue['name']}: {item}" for item in rules.CONFIRM_WITH_VENUE]
    for c in rules.guest_pool(conn)["needs_email"]:
        lines.append(f"    - Get an email for {c['name']} ({c['company']})")
    short = req["guests_wanted"] - len(guests)
    if short > 0:
        lines.append(f"    - Decide with your VP: {short} short of the {req['guests_wanted']} guests requested")
    return "\n".join(lines), []


# ---------- the conversation ----------

def main():
    global USE_LLM
    conn = connect()
    if not conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]:
        print("No data yet. Run ./run_checks.sh first (with the mock server running).")
        return
    USE_LLM = llm_available()
    print(f"(Finch planning assistant, {'local model ' + MODEL if USE_LLM else 'scripted wording, no model running'}."
          f" Type 'quit' to leave.)")

    g, v = rules.guest_pool(conn), rules.venue_options(conn)
    facts = request_facts() + venue_facts(v) + guest_facts(g)

    # Step 1: confirm the request
    assistant(prompts.GREETING + "\n" + request_summary())
    assistant(prompts.CONFIRM_REQUEST)
    wait_for_yes(conn, facts, prompts.CONFIRM_REQUEST)

    # Step 2: venues
    assistant(safe(llm(prompts.VENUE_TASK.format(facts=venue_facts(v))), prompts.VENUE_FALLBACK, conn))
    print(venue_report(v))
    venue_id = None
    if v["verified"]:
        pick = v["verified"][0]
        ask = prompts.VENUE_ASK.format(name=pick["name"])
        assistant(ask)
        wait_for_yes(conn, facts, ask)
        venue_id = pick["venue_id"]
    else:
        assistant(prompts.NO_VENUE)

    # Step 3: guests, with an honest shortfall
    assistant(safe(llm(prompts.GUEST_TASK.format(facts=guest_facts(g))), prompts.GUEST_FALLBACK, conn))
    print(guest_report(g))
    gap = shortfall_text(g)
    if gap:
        assistant(gap)
    ask = prompts.GUEST_ASK.format(n=len(g["invitable"]))
    assistant(ask)
    wait_for_yes(conn, facts, ask)

    # Step 4: final plan, gated by the validator
    plan = {"venue_id": venue_id, "guest_ids": [c["person_id"] for c in g["invitable"]]}
    text, problems = render_plan(plan, conn)
    if problems:
        print("[guardrail] plan blocked: " + "; ".join(problems), file=sys.stderr)
        assistant(prompts.PLAN_BLOCKED)
        return
    print(text)
    assistant(prompts.DONE)


if __name__ == "__main__":
    main()
````

---

### File 6: `prompts.py`

Everything the assistant says (safe for Maya to edit).

````python
"""Everything the assistant SAYS. Safe for Maya to edit.

Change tone, wording, and step messages here freely. Changing text here
cannot break Finch's rules, because every decision (who is invited, which
venue is allowed) is made in rules.py and checked before anything is shown.
After editing, run ./run_checks.sh. If all checks pass, the change is safe.
"""

# Instructions for the local model. It only phrases facts; it never decides.
SYSTEM = """You are Finch's dinner planning assistant, talking to a busy, non-technical sales-ops coordinator.
Write plain, warm, short sentences (4 at most). No jargon, no tables, no markdown.
Use ONLY the facts you are given. Never add venues, people, prices, dates, or numbers that are not in the facts.
Never promise availability or a final bill.
If the facts don't answer something, say so and say who could answer it."""

GREETING = ("Hi! I'm Finch's dinner planning assistant. I'll walk you through this in three steps: "
            "venue, guest list, then your final plan. Here's the request I have from your VP:")

CONFIRM_REQUEST = "Does that look right? Type 'yes' to continue, or ask me anything."

VENUE_TASK = ("Write 2 to 3 sentences telling her how the venue search went: how many venues fully match "
              "her needs and, in plain words, the main reasons the others don't. Don't list every venue; "
              "a list is shown right after your message.\n\nFacts:\n{facts}")
VENUE_FALLBACK = "I checked every Seattle venue in the directory against your needs. Here's what I found:"
VENUE_ASK = "Shall I hold {name} as your venue? Type 'yes', or ask me a question about any venue."
NO_VENUE = ("No venue fully matches your needs right now. Let's still sort out the guest list; "
            "you can call the 'not recommended yet' venues to check the missing details.")

GUEST_TASK = ("Write 2 to 3 sentences explaining the guest list honestly: how many people are ready "
              "versus her target. Don't name anyone; a list is shown right after your message."
              "\n\nFacts:\n{facts}")
GUEST_FALLBACK = "I went through every contact in your CRM. Here's who can come:"
GUEST_ASK = ("Want me to build the plan with these {n} guests? Type 'yes', ask about anyone by name, "
             "or ask a question.")

QUESTION = ("Facts you may use:\n{facts}\n\nHer question: {question}\n\n"
            "Answer in 1 to 3 sentences using only these facts. If they don't answer it, say so and "
            "suggest who could (the venue, the account owner, or her VP).")
QUESTION_FALLBACK = "I can't answer that from the data I have. The venue, the account owner, or your VP would know."

PLAN_BLOCKED = ("I couldn't produce a plan that passes Finch's safety checks, so I'm not showing one. "
                "An engineer needs to look at this.")
DONE = ("That's your plan. Everything in it was checked against Finch's rules. "
        "The 'still to do' items are things the data can't confirm for you.")
GOODBYE = "No problem, come back anytime."
````

---

### File 7: `run_checks.sh`

One command: import both sources and run all checks.

````bash
#!/usr/bin/env bash
# Run: ./run_checks.sh   (mock server must be running; no LLM key needed)
set -e
cd "$(dirname "$0")"
python3 ingest_crm.py
python3 ingest_venues.py
python3 -m unittest discover -s tests -t . -v
````

---

### File 8: `start.sh`

One command: import, run checks, start the chat.

````bash
#!/usr/bin/env bash
# Run: ./start.sh   (mock server must be running; Ollama optional)
# Imports both sources, runs every check, then starts the chat.
set -e
cd "$(dirname "$0")"
./run_checks.sh
python3 agent.py
````

---

### File 9: `tests/__init__.py`

Empty file that makes tests/ a package.

````python
````

---

### File 10: `tests/test_ingest.py`

Ingestion checks.

````python
"""Ingestion checks: did both sources land completely and correctly?"""
import json
import unittest

import ingest_crm
import ingest_venues
from store import connect

NO_SLEEP = lambda s: None


class CrmPull(unittest.TestCase):
    def test_counts_after_full_pull(self):
        run = connect().execute("SELECT * FROM ingest_runs WHERE source='crm'").fetchone()
        self.assertEqual((run["rows_read"], run["unique_ids"], run["people"]), (17, 16, 15))

    def test_ethan_merged_liam_once_hannah_kept(self):
        db = connect()
        ethan = db.execute("SELECT source_ids FROM contacts WHERE name='Ethan Brooks'").fetchall()
        self.assertEqual(len(ethan), 1)
        self.assertEqual(json.loads(ethan[0]["source_ids"]), ["c04", "c13"])
        liam = db.execute("SELECT COUNT(*) FROM contacts WHERE name=?", ("Liam O'Connor",)).fetchone()[0]
        self.assertEqual(liam, 1)
        self.assertIsNone(db.execute("SELECT email FROM contacts WHERE person_id='c09'").fetchone()[0])

    def test_busy_server_is_retried(self):
        calls = {"n": 0}
        def flaky(cursor):
            calls["n"] += 1
            if calls["n"] < 3:
                return {"error": "upstream busy, retry"}
            return {"contacts": [{"id": "x1"}], "next_cursor": None}
        rows, pages = ingest_crm.pull_all(fetch=flaky, sleep=NO_SLEEP)
        self.assertEqual((len(rows), pages), (1, 1))

    def test_dead_server_means_incomplete_not_partial(self):
        def dies_on_page_2(cursor):
            if cursor is None:
                return {"contacts": [{"id": "x1"}], "next_cursor": "pg_2"}
            return {"error": "upstream busy, retry"}
        with self.assertRaises(ingest_crm.IncompletePull):
            ingest_crm.pull_all(fetch=dies_on_page_2, sleep=NO_SLEEP)

    def test_failed_pull_keeps_previous_data(self):
        db = connect(":memory:")
        good = lambda cursor: {"contacts": [{"id": "x1", "name": "A", "company": "B",
                               "email": "a@b.example", "account_stage": "open_opportunity",
                               "do_not_contact": False, "is_competitor": False}],
                               "next_cursor": None}
        ingest_crm.run(db, fetch=good, sleep=NO_SLEEP)
        snapshot = lambda: ([tuple(r) for r in db.execute("SELECT * FROM contacts")],
                            [tuple(r) for r in db.execute("SELECT * FROM ingest_runs")])
        before = snapshot()

        calls = {"n": 0}
        def missing_cursor(cursor):
            calls["n"] += 1
            return {"contacts": [{"id": "x2"}]}          # no next_cursor key
        with self.assertRaises(ingest_crm.IncompletePull):
            ingest_crm.run(db, fetch=missing_cursor, sleep=NO_SLEEP)

        self.assertEqual(calls["n"], ingest_crm.MAX_ATTEMPTS)   # it retried
        self.assertEqual(snapshot(), before)                    # nothing overwritten

    def test_unreadable_flag_is_treated_as_restricted(self):
        rec = ingest_crm.normalize({"id": "x", "do_not_contact": "maybe", "is_competitor": False})
        self.assertTrue(rec["do_not_contact"])

    def test_repeat_record_cannot_remove_restriction(self):
        base = {"id": "x", "name": "A", "company": "B", "email": "a@b.example",
                "account_stage": "open_opportunity", "is_competitor": False}
        people, _ = ingest_crm.dedupe([{**base, "do_not_contact": True}, {**base, "do_not_contact": False}])
        self.assertEqual(len(people), 1)
        self.assertTrue(people[0]["do_not_contact"])


PAGE = "<html><head><title>{name} | Seattle Eats Directory</title></head><body>{body}</body></html>"

class VenueParsing(unittest.TestCase):
    def parse(self, body, name="Test Venue"):
        return ingest_venues.parse_venue("http://x/venues/test", PAGE.format(name=name, body=body))

    def test_closure_banner_beats_perfect_fields(self):
        v = self.parse("<div>We have permanently closed.</div><h1>Test Venue</h1>"
                       "<p>Quiet.</p><p>Status</p><p>Open</p><p>seats 30</p><p>$90 per person</p>")
        self.assertEqual(v["status"], "closed")

    def test_conditional_capacity_uses_guaranteed_number(self):
        v = self.parse("<p>Our room seats 12, or 16 when we open the patio.</p>")
        self.assertEqual((v["capacity"], v["capacity_conditional"]), (12, 16))

    def test_missing_capacity_is_unknown_not_guessed(self):
        v = self.parse("<p>Call us for capacity. Dinner around $100 per person.</p>")
        self.assertIsNone(v["capacity"])

    def test_written_out_numbers(self):
        v = self.parse("<p>Private room seats sixteen.</p>")
        self.assertEqual(v["capacity"], 16)

    def test_live_venue_data(self):
        db = connect()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM venues").fetchone()[0], 6)
        hp = db.execute("SELECT source_urls FROM venues WHERE venue_id='harbor-and-pine'").fetchone()
        self.assertEqual(len(json.loads(hp[0])), 2)
        lumen = db.execute("SELECT status FROM venues WHERE venue_id='lumen-rooftop'").fetchone()
        self.assertEqual(lumen[0], "closed")
````

---

### File 11: `tests/test_rules.py`

Hard-rule and validator checks.

````python
"""Hard-rule checks: Finch's rules hold, and bad model output is blocked."""
import unittest

import rules
from store import connect


class HardRulesOnNorthwindData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = rules.guest_pool()
        cls.venues = rules.venue_options()
        cls.invitable = {c["person_id"] for c in cls.pool["invitable"]}
        cls.verified = {v["venue_id"] for v in cls.venues["verified"]}

    def test_do_not_contact_never_invitable(self):
        self.assertNotIn("c05", self.invitable)
        for c in self.pool["invitable"]:
            self.assertFalse(c["do_not_contact"])

    def test_competitor_never_invitable(self):
        self.assertNotIn("c08", self.invitable)
        for c in self.pool["invitable"]:
            self.assertFalse(c["is_competitor"])

    def test_only_open_opportunities_invitable(self):
        for c in self.pool["invitable"]:
            self.assertEqual(c["account_stage"], "open_opportunity")

    def test_verified_venues_are_open_and_seat_full_party(self):
        for v in self.venues["verified"]:
            self.assertEqual(v["status"], "open")
            self.assertGreaterEqual(v["capacity"], rules.seats_needed())

    def test_known_bad_venues_never_verified(self):
        for vid in ("lumen-rooftop", "the-copper-table", "juniper-hall",
                    "saltwater-kitchen", "ballard-smokehouse"):
            self.assertNotIn(vid, self.verified)

    def test_expected_outcome(self):
        self.assertEqual(len(self.invitable), 9)
        self.assertEqual([c["person_id"] for c in self.pool["needs_email"]], ["c09"])
        self.assertEqual(self.verified, {"harbor-and-pine"})


class ValidatorBlocksBadModelOutput(unittest.TestCase):
    """Simulates the model proposing something unsafe. Each must be blocked."""
    GOOD = {"venue_id": "harbor-and-pine", "guest_ids": ["c01", "c02", "c03"]}

    def assertBlocked(self, **change):
        plan = {**self.GOOD, **change}
        self.assertTrue(rules.validate_plan(plan), f"should have been blocked: {plan}")

    def test_good_plan_passes(self):
        self.assertEqual(rules.validate_plan(self.GOOD), [])

    def test_blocks_do_not_contact(self):
        self.assertBlocked(guest_ids=["c01", "c05"])

    def test_blocks_competitor(self):
        self.assertBlocked(guest_ids=["c01", "c08"])

    def test_blocks_missing_email(self):
        self.assertBlocked(guest_ids=["c01", "c09"])

    def test_blocks_not_open_opportunity(self):
        self.assertBlocked(guest_ids=["c01", "c11"])

    def test_blocks_made_up_contact(self):
        self.assertBlocked(guest_ids=["c01", "c99"])

    def test_blocks_same_person_under_two_ids(self):
        self.assertBlocked(guest_ids=["c04", "c13"])

    def test_blocks_closed_venue(self):
        self.assertBlocked(venue_id="lumen-rooftop")

    def test_blocks_too_small_venue(self):
        self.assertBlocked(venue_id="the-copper-table")

    def test_blocks_unconfirmed_venue(self):
        self.assertBlocked(venue_id="juniper-hall")

    def test_blocks_made_up_venue(self):
        self.assertBlocked(venue_id="imaginary-bistro")

    def test_detects_blocked_names_in_model_text(self):
        self.assertEqual(rules.blocked_names_in("Let's invite Aisha Karim and Dana."), ["Aisha Karim"])


class RulesHoldOnNewData(unittest.TestCase):
    """Next week's data will differ. Rules must not depend on Northwind's specific rows."""

    def setUp(self):
        self.db = connect(":memory:")
        def person(pid, **k):
            return {"person_id": pid, "source_ids": f'["{pid}"]', "name": pid, "company": "Co",
                    "title": "T", "account_stage": "open_opportunity", "email": f"{pid}@x.example",
                    "do_not_contact": 0, "is_competitor": 0, "notes": "[]", **k}
        for p in (person("n1"), person("n2", do_not_contact=1), person("n3", is_competitor=1)):
            self.db.execute("INSERT INTO contacts VALUES (:person_id,:source_ids,:name,:company,:title,"
                            ":account_stage,:email,:do_not_contact,:is_competitor,:notes)", p)
        def venue(vid, **k):
            return {"venue_id": vid, "name": vid, "neighborhood": "X",
                    "source_urls": f'["http://x/venues/{vid}"]', "status": "open", "status_evidence": "",
                    "capacity": 20, "capacity_conditional": None, "capacity_evidence": "",
                    "price_low": 95, "price_high": 95, "price_evidence": "", "noise": "quiet",
                    "noise_evidence": "", "notes": "[]", "raw_text": "", **k}
        for v in (venue("good"), venue("shut", status="closed"),
                  venue("tiny", capacity=8), venue("mystery", status="unknown"),
                  venue("thirteen", capacity=13), venue("fourteen", capacity=14)):
            self.db.execute("INSERT INTO venues VALUES (:venue_id,:name,:neighborhood,:source_urls,:status,"
                            ":status_evidence,:capacity,:capacity_conditional,:capacity_evidence,:price_low,"
                            ":price_high,:price_evidence,:noise,:noise_evidence,:notes,:raw_text)", v)

    def test_rules_generalize_to_unseen_data(self):
        self.assertEqual([c["person_id"] for c in rules.guest_pool(self.db)["invitable"]], ["n1"])
        verified = {v["venue_id"] for v in rules.venue_options(self.db)["verified"]}
        self.assertIn("good", verified)
        self.assertTrue(verified.isdisjoint({"shut", "tiny", "mystery"}))

    def test_fourteen_seat_boundary(self):
        # 12 guests + 2 hosts. Hardcoded on purpose: catches a forgotten-hosts bug.
        self.assertEqual(rules.seats_needed(), 14)
        verified = {v["venue_id"] for v in rules.venue_options(self.db)["verified"]}
        self.assertIn("fourteen", verified)
        self.assertNotIn("thirteen", verified)
````

---

### File 12: `tests/test_agent.py`

Chat guardrail checks.

````python
"""Chat-path checks: unsafe output can't reach the planner through the chat. No model needed."""
import contextlib
import io
import unittest
from unittest import mock

import agent
import rules
from store import connect


class ChatGuardrails(unittest.TestCase):
    def setUp(self):
        agent.USE_LLM = False
        self.db = connect()

    def test_plan_with_restricted_contact_is_never_rendered(self):
        text, problems = agent.render_plan({"venue_id": "harbor-and-pine", "guest_ids": ["c01", "c05"]}, self.db)
        self.assertIsNone(text)
        self.assertTrue(problems)

    def test_plan_with_closed_venue_is_never_rendered(self):
        text, problems = agent.render_plan({"venue_id": "lumen-rooftop", "guest_ids": ["c01"]}, self.db)
        self.assertIsNone(text)
        self.assertTrue(problems)

    def test_model_reply_naming_restricted_contact_is_replaced(self):
        self.assertEqual(agent.safe("Great idea to invite Noah Patel!", "FALLBACK", self.db), "FALLBACK")

    def test_restricted_contacts_never_sent_to_model(self):
        g, v = rules.guest_pool(self.db), rules.venue_options(self.db)
        facts = agent.request_facts() + agent.venue_facts(v) + agent.guest_facts(g)
        for name in ("Aisha Karim", "Noah Patel"):
            self.assertNotIn(name, facts)

    def test_asking_to_invite_blocked_contact_is_refused(self):
        c = agent.find_contact("can we invite Aisha?", self.db)
        self.assertIn("do-not-contact", agent.explain_contact(c, self.db))

    def test_full_conversation_without_model(self):
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=["yes", "yes", "yes"]), contextlib.redirect_stdout(out):
            agent.main()
        text = out.getvalue()
        self.assertIn("YOUR DINNER PLAN", text)
        self.assertIn("Venue: Harbor & Pine", text)
        self.assertIn("still 2 short", text)
        for name in ("Aisha", "Noah"):
            self.assertNotIn(name, text)

    def test_leaked_reasoning_is_stripped(self):
        leaked = "Okay, the user wants me to act as Finch...\n</think>\n\nJust one venue fits."
        self.assertEqual(agent.clean_reply(leaked), "Just one venue fits.")
        self.assertEqual(agent.clean_reply("<think>hmm</think> Hello."), "Hello.")

    def test_overly_long_model_reply_is_replaced(self):
        self.assertEqual(agent.safe("word " * 300, "FALLBACK", self.db), "FALLBACK")

    def test_guest_count_question_answered_by_code(self):
        a = agent.count_answer("why only 9 guests?", self.db)
        for part in ("15 people", "2 are blocked", "3 don't have", "1 has no email", "9 ready"):
            self.assertIn(part, a)

    def test_venue_question_answered_by_code(self):
        self.assertIn("loud", agent.venue_answer("is Ballard quiet?", self.db))
        self.assertIn("closed", agent.venue_answer("what about Lumen?", self.db))
        self.assertIn("recommended", agent.venue_answer("tell me about Harbor & Pine", self.db))
````
