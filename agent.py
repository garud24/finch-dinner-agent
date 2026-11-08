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