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