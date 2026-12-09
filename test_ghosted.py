"""Tests for ghosted. Run with: python -m unittest -v

Everything here runs on the synthetic inbox in sample_inbox.json, so no
Gmail credentials are needed.
"""

import csv
import json
import os
import tempfile
import unittest
from datetime import date

import ghosted

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = date(2026, 12, 10)


def fixture_messages():
    return ghosted.load_inbox_json(os.path.join(HERE, "sample_inbox.json"))


def app_for(apps, company):
    for app in apps:
        if app.company.lower() == company.lower():
            return app
    raise AssertionError(f"no application for {company} in {[a.company for a in apps]}")


class CompanyExtractionTests(unittest.TestCase):
    def test_company_from_ats_sender_name(self):
        msg = ghosted.Message(
            sender="no-reply@greenhouse.io",
            sender_name="Voxel Labs via Greenhouse",
            subject="Thanks for applying to Voxel Labs",
        )
        self.assertEqual(ghosted.find_company(msg), ("Voxel Labs", "sender name"))

    def test_company_from_subject(self):
        msg = ghosted.Message(
            sender="no-reply@ashbyhq.com",
            sender_name="",
            subject="Your application to Lumen Health",
        )
        self.assertEqual(ghosted.find_company(msg), ("Lumen Health", "subject"))

    def test_company_from_domain_when_nothing_else(self):
        msg = ghosted.Message(
            sender="founders@signalfoundry.dev",
            sender_name="",
            subject="Interview: Founding Engineer",
            body="Send me two slots that work for you.",
        )
        self.assertEqual(ghosted.find_company(msg), ("Signalfoundry", "sender domain"))

    def test_boilerplate_is_not_a_company(self):
        msg = ghosted.Message(
            sender="no-reply@example.com",
            sender_name="We",
            subject="Application received",
            body="We have received your application.",
        )
        self.assertEqual(ghosted.find_company(msg)[0], "Example")

    def test_company_key_ignores_spacing_and_suffixes(self):
        self.assertEqual(
            ghosted.company_key("Northwind Voice"),
            ghosted.company_key("Northwindvoice"),
        )
        self.assertEqual(
            ghosted.company_key("Copperline Labs"),
            ghosted.company_key("Copperline Labs, Inc."),
        )


class RoleExtractionTests(unittest.TestCase):
    def test_role_from_application_subject(self):
        msg = ghosted.Message(subject="Your application for Voice AI Engineer")
        self.assertEqual(ghosted.find_role(msg), "Voice AI Engineer")

    def test_role_from_body(self):
        msg = ghosted.Message(
            subject="Thanks for applying",
            body="We have received your application for the Senior Backend Engineer role.",
        )
        self.assertEqual(ghosted.find_role(msg), "Senior Backend Engineer")

    def test_no_role(self):
        self.assertEqual(ghosted.find_role(ghosted.Message(subject="Update on your application")), "")


class StatusTests(unittest.TestCase):
    def test_each_status(self):
        cases = {
            "offer": "We are pleased to offer you the Backend Engineer position.",
            "rejected": "Unfortunately, we have decided to move forward with other candidates.",
            "interview": "We would like to schedule a call with the hiring manager.",
            "screening": "Next step is a short take-home exercise.",
            "applied": "Thanks for applying to Voxel Labs. We have received your application.",
        }
        for expected, body in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(ghosted.classify_text(body), expected)

    def test_rejection_beats_thanks_for_applying(self):
        body = "Thank you for applying. Unfortunately we will not be moving forward with your application."
        self.assertEqual(ghosted.classify_text(body), "rejected")

    def test_noise_is_not_classified(self):
        body = "5 new jobs for you in Bengaluru: Backend Engineer at Acme, Platform Engineer at Globex."
        self.assertIsNone(ghosted.classify_text(body))

    def test_outbound_mail_never_sets_status(self):
        msg = ghosted.Message(subject="Thanks for applying", labels=["SENT"])
        self.assertIsNone(ghosted.message_status(msg))


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.apps = ghosted.build_applications(fixture_messages(), 21, NOW)

    def test_one_row_per_company(self):
        self.assertEqual(len(self.apps), 12)

    def test_threads_merge_into_one_application(self):
        northwind = app_for(self.apps, "Northwind Voice")
        self.assertEqual(northwind.status, "interview")
        self.assertEqual(northwind.applied_on, date(2026, 10, 14))
        self.assertEqual(northwind.last_reply, date(2026, 10, 20))

    def test_later_status_wins(self):
        self.assertEqual(app_for(self.apps, "Pinewood Robotics").status, "offer")
        self.assertEqual(app_for(self.apps, "Cobalt Systems").status, "rejected")

    def test_ghosting(self):
        self.assertTrue(app_for(self.apps, "Voxel Labs").ghosted)
        self.assertTrue(app_for(self.apps, "Atlas Freight").ghosted)
        self.assertFalse(app_for(self.apps, "Kestrel Analytics").ghosted)
        self.assertFalse(app_for(self.apps, "Cobalt Systems").ghosted)

    def test_rejected_is_never_ghosted(self):
        for app in self.apps:
            if app.status in ("rejected", "offer"):
                self.assertFalse(app.ghosted, app.company)

    def test_threshold_is_inclusive_of_the_day(self):
        tight = ghosted.build_applications(fixture_messages(), 5, NOW)
        self.assertTrue(app_for(tight, "Lumen Health").ghosted is False)
        tight = ghosted.build_applications(fixture_messages(), 4, NOW)
        self.assertTrue(app_for(tight, "Lumen Health").ghosted)

    def test_silent_days(self):
        self.assertEqual(app_for(self.apps, "Copperline Labs").days_silent, 86)

    def test_ghosted_sort_first(self):
        self.assertTrue(self.apps[0].ghosted)
        self.assertFalse(self.apps[-1].ghosted)


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.apps = ghosted.build_applications(fixture_messages(), 21, NOW)

    def test_table_renders(self):
        table = ghosted.render_table(self.apps)
        self.assertIn("COMPANY", table)
        self.assertIn("Voxel Labs", table)
        self.assertIn("ghosted", table)

    def test_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tracker.csv")
            ghosted.write_csv(self.apps, path)
            with open(path, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 12)
        voxel = next(r for r in rows if r["company"] == "Voxel Labs")
        self.assertEqual(voxel["ghosted"], "yes")
        self.assertEqual(voxel["status"], "applied")

    def test_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "TRACKER.md")
            ghosted.write_markdown(self.apps, path, 21)
            text = open(path, encoding="utf-8").read()
        self.assertIn("| Company | Role |", text)
        self.assertIn("Voxel Labs", text)
        self.assertIn("silent for more than 21 days", text)

    def test_json_shape(self):
        payload = ghosted.apps_to_json(self.apps)
        json.dumps(payload)
        self.assertEqual(payload[0]["status"], "applied")
        self.assertIn("days_silent", payload[0])


class CliTests(unittest.TestCase):
    def test_demo_runs(self):
        self.assertEqual(ghosted.main(["demo", "--now", "2026-12-10"]), 0)

    def test_scan_needs_a_source(self):
        self.assertEqual(ghosted.main(["scan"]), 2)


if __name__ == "__main__":
    unittest.main()
