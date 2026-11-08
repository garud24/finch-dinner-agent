# Finch Sales Dinner Planning Assistant

**Run:** start `python3 finch_mock_server.py`, then `./start.sh` (imports both sources, runs all 42 checks, starts the chat).
**Checks only:** `./run_checks.sh`. No LLM key or internet needed. Ollama with `qwen3:4b` is optional; without it the chat uses scripted wording.
**Code:** uploaded as a single file, `finch_source_bundle.md`, because the Code box accepts one file. Its header shows how to recreate all 12 files.

---

## Section A: Written analysis

**How it works.** Two importers load both sources into SQLite. The CRM importer follows every cursor, retries busy, slow or malformed pages, and saves all-or-nothing, so a failed pull never leaves partial data. It merges duplicates (including one person under two IDs), and a repeat can never erase a restriction. The venue scraper extracts capacity, price, noise and status from each page's text, keeps the evidence, and merges the duplicate Harbor & Pine listing. A closure notice anywhere on the page wins, which catches Lumen Rooftop. When a hard-rule field is unclear (Saltwater's capacity, Juniper's conditional seats, unstated status), the venue is not recommended and the planner is told what to confirm.

**Code vs model.** `rules.py` decides every guest and venue, and `render_plan()` validates each proposed plan before displaying it. The local model only phrases those facts. Restricted contacts are never sent to it, replies naming them or running too long are replaced, and counts, per-person and per-venue answers come from code.

**When data falls short.** The agent says 9 contacts are ready, Hannah Moore is eligible but has no email, and even with her it's 2 short of 12. It offers options and never adds anyone outside the criteria.

**Trade-offs.** Contact data stays on the machine (SQLite, local model), and emails are never sent to the model. Treating "unknown" as "not verified" is strict and may hide a good venue.

**Cut.** Changing the request mid-chat, choosing between several verified venues, sending invites, and fuzzy name matching.

---

## Section B1: Builder handoff (for Maya and her AI agent)

**Run:** start the mock server, then `./start.sh`. After every change, run `./run_checks.sh`. All checks must pass.

**Safe to change:** Edit tone, wording, and step messages in `prompts.py`. Keep names, counts, prices, and eligibility decisions in code. Run the checks after each change.

**Ask an engineer first:** `rules.py` (who can be invited, which venues are allowed), `ingest_crm.py`, `ingest_venues.py`, `store.py`, and `render_plan()` and `safe()` in `agent.py`. Never edit or delete a test to make it pass.

**A failing check means a customer could see something wrong.** The test name says what: `test_blocks_do_not_contact` failing means a do-not-contact person could be invited. Undo your last change or ask an engineer. Don't ship.

---

## Section B2: Reasoning question

Suppose a venue listing says, "Our private room seats 12, or 16 when we open the patio." Finch needs 14 seats for 12 guests and two hosts. An AI coding assistant might use 16 as the guaranteed capacity. The planner would see the venue on the shortlist even though the extra four seats depend on the patio being opened.

I would test the importer against that exact sentence and check that it stores 12 as guaranteed and 16 as conditional. If it stores 16 as guaranteed, the test fails. I would then use an otherwise qualifying venue with those capacities and verify that it appears under `needs_confirmation` and stays off the `verified` shortlist. Finally, I would pass its ID to `validate_plan()` in an otherwise valid plan and confirm that the plan is rejected before the planner sees it.

---

## Section C: AI usage log

1. **CRM importer.** I asked an AI agent for the importer. It treated any value other than `False` as a restriction and any stage not spelled exactly `open_opportunity` as needing review. I kept the fail-safe idea but normalized known formats first, because otherwise a casing quirk would silently drop valid guests.

2. **Incomplete-pull bug.** A code review flagged that a page missing `next_cursor` could end the CRM pull early and save a partial guest pool. A later review showed my failure test never touched SQLite, so I now require the key and added a test that the previous guest pool survives an incomplete pull. The same review caught that my capacity test compared against `seats_needed()` itself, so I added a hardcoded 13 vs 14 seat test.

3. **Leaked model reasoning.** The AI assumed `think: false` turned off Qwen3's reasoning and that any leak would be wrapped in `<think>` tags. In a real run, the planner saw a full paragraph of the model's internal reasoning because the opening tag was missing. I added a cleanup that drops everything before `</think>`, a length guardrail as a second wall, and tests reproducing the exact leak.

4. **Misleading answer.** Asked "why only 9 guests?", the model said it was because only 9 had emails. Plausible but wrong: 5 others were excluded by rules or account stage. I moved count questions from the model into code and added a test asserting the full breakdown.

5. **Venue policy.** One AI suggested treating an unstated venue status as open and estimating the all-in price with tax and tip. I rejected both: a hard rule can't rest on a missing field, and the page doesn't support a final-bill estimate.