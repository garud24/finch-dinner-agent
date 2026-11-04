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