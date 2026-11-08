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