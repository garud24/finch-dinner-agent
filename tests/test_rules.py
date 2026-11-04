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