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