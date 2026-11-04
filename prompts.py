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