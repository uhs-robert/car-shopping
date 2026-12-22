"""Draft files: front matter parsing, validation, in-place updates, creation and the API routes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from carshop import drafts
from carshop.schema import ValidationError
from carshop.web import server
from carshop.workspace import Workspace

EMAIL = """---
to: [a@example.com, "Pat <pat@example.com>"]
cc: []
from: sam@example.com
subject: "Hello: a quoted subject"
reply_to: 6
markdown: false
round: 1
dealer: Lakeside Hyundai
contact: Jo Ruiz
reply_to_date: 2026-12-18
status: draft
---

Body line one.

--- not a closer
Last line.
"""


class ParsingTests(unittest.TestCase):
    def test_reads_the_supported_subset(self):
        lines, body = drafts._split_text(EMAIL)
        front = drafts.parse_front_matter(lines)
        self.assertEqual(front["to"], ["a@example.com", "Pat <pat@example.com>"])
        self.assertEqual(front["cc"], [])
        self.assertEqual(front["subject"], "Hello: a quoted subject")
        self.assertIs(front["markdown"], False)
        self.assertEqual((front["reply_to"], front["round"]), (6, 1))
        self.assertEqual(front["reply_to_date"], "2026-12-18")
        self.assertIn("--- not a closer", body)

    def test_empty_value_and_quote_round_trip(self):
        self.assertEqual(drafts.parse_front_matter(["reply_to:"]), {"reply_to": ""})
        for text in ('say "hi": ok', "plain words", "true", "12"):
            line = f"k: {drafts.format_value(text)}"
            self.assertEqual(drafts.parse_front_matter([line])["k"], text)

    def test_missing_header_is_an_error(self):
        with self.assertRaises(ValidationError):
            drafts._split_text("no front matter\n")
        with self.assertRaises(ValidationError):
            drafts._split_text("---\nkey: 1\n")


class ValidationTests(unittest.TestCase):
    def good(self, **changes):
        front = {
            "to": ["a@example.com"], "cc": [], "from": "sam@example.com", "subject": "Hi", "reply_to": "",
            "markdown": False, "round": 1, "status": "draft",
        }  # fmt: skip
        return {**front, **changes}

    def test_accepts_a_good_draft(self):
        self.assertEqual(drafts.validate_front_matter(self.good()), [])

    def test_rejects_bad_fields(self):
        cases = {
            "to": self.good(to=["not an address"]),
            "cc": self.good(cc=["x@y"]),
            "status": self.good(status="done"),
            "subject": self.good(subject="  "),
            "long subject": self.good(subject="x" * 998),
            "reply_to": self.good(reply_to="abc"),
            "round": self.good(round=5),
            "no recipient": self.good(to=[], reply_to=""),
        }
        for name, front in cases.items():
            with self.subTest(name):
                self.assertTrue(drafts.validate_front_matter(front))

    def test_reply_to_alone_is_a_recipient(self):
        self.assertEqual(drafts.validate_front_matter(self.good(to=[], reply_to=5)), [])

    def test_phone_script_needs_only_tracking_keys(self):
        front = {"round": 2, "kind": "phone_script", "status": "draft"}
        self.assertEqual(drafts.validate_front_matter(front), [])


class WorkspaceTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init(sample=True)
        self.root = drafts.drafts_dir(self.ws)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class StoreTests(WorkspaceTestCase):
    def test_sample_drafts_are_valid_and_listed(self):
        rows = drafts.list_drafts(self.ws)
        self.assertGreaterEqual(len(rows), 1)
        self.assertTrue(all(r["errors"] == [] for r in rows))

    def test_filters_and_dealer_matching_by_id_then_name(self):
        self.write("round-1/01-x.md", EMAIL)  # matched by dealer name only
        by_name = drafts.list_drafts(self.ws, dealer_id="lakeside-hyundai", round_number=1)
        self.assertEqual([r["path"] for r in by_name], ["round-1/01-x.md"])
        self.assertEqual(
            drafts.list_drafts(self.ws, status="sent", dealer_id="lakeside-hyundai", round_number=1), []
        )

    def test_status_update_keeps_the_body_and_other_lines(self):
        path = self.write("round-1/01-x.md", EMAIL)
        updated = drafts.update_draft(
            self.ws, "round-1/01-x.md", {"status": "saved", "dealer_id": "lakeside-hyundai"}
        )
        self.assertEqual(updated["status"], "saved")
        before_lines = EMAIL.split("\n")
        after_lines = path.read_text(encoding="utf-8").split("\n")
        self.assertEqual(
            after_lines[after_lines.index("---", 1) :], before_lines[before_lines.index("---", 1) :]
        )
        self.assertEqual(
            sorted(set(after_lines) - set(before_lines)), ["dealer_id: lakeside-hyundai", "status: saved"]
        )
        self.assertEqual(set(before_lines) - set(after_lines), {"status: draft"})
        self.assertIn("dealer_id: lakeside-hyundai", after_lines)

    def test_status_update_rewrites_a_repeated_status_line_everywhere(self):
        self.write("round-1/08-x.md", EMAIL.replace("status: draft\n", "status: draft\nstatus: draft\n"))
        drafts.update_draft(self.ws, "round-1/08-x.md", {"status": "approved"})
        text = (self.root / "round-1/08-x.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("status: approved"), 2)
        self.assertNotIn("status: draft", text)

    def test_update_rejects_email_keys_and_bad_status(self):
        self.write("round-1/01-x.md", EMAIL)
        with self.assertRaises(ValidationError):
            drafts.update_draft(self.ws, "round-1/01-x.md", {"subject": "changed"})
        with self.assertRaises(ValidationError):
            drafts.update_draft(self.ws, "round-1/01-x.md", {"status": "bogus"})
        self.assertIn("status: draft", (self.root / "round-1/01-x.md").read_text(encoding="utf-8"))

    def test_path_outside_the_drafts_folder_is_not_found(self):
        with self.assertRaises(KeyError):
            drafts.read_draft(self.ws, "../config.toml")


WEB_FORM = """---
kind: web_form
round: 1
dealer: Lakeside Hyundai
vehicle: 2027 Hyundai Tucson SEL
vin: 1FAKEVIN0000SAMPLE
form_url: https://lakeside.example/quote
status: draft
---

Message to paste into the form.
"""


class ChannelFolderTests(WorkspaceTestCase):
    def test_lists_every_channel_folder_and_files_directly_in_the_round_folder(self):
        self.write("round-1/website/03-x.md", WEB_FORM)
        self.write("round-1/phone/04-x.md", "---\nkind: phone_script\nround: 1\nstatus: draft\n---\nCall.\n")
        self.write("round-1/05-old-layout.md", EMAIL)
        paths = [r["path"] for r in drafts.list_drafts(self.ws, 1)]
        for expected in ("round-1/website/03-x.md", "round-1/phone/04-x.md", "round-1/05-old-layout.md"):
            self.assertIn(expected, paths)
        self.assertIn("round-1/emails/01-harbor-kia.md", paths)

    def test_new_draft_is_written_to_the_emails_folder(self):
        created = drafts.new_draft(self.ws, "summit-motors", 1)
        self.assertTrue(created["path"].startswith("round-1/emails/"))
        self.assertTrue((self.root / created["path"]).is_file())

    def test_status_update_and_show_work_in_a_subfolder_and_the_old_layout(self):
        self.write("round-1/website/03-x.md", WEB_FORM)
        self.write("round-1/05-old-layout.md", EMAIL)
        for relative in ("round-1/website/03-x.md", "round-1/05-old-layout.md"):
            self.assertEqual(
                drafts.update_draft(self.ws, relative, {"status": "approved"})["status"], "approved"
            )

    def test_web_form_draft_carries_its_link_and_never_produces_mail_arguments(self):
        self.write("round-1/website/03-x.md", WEB_FORM)
        (row,) = [r for r in drafts.list_drafts(self.ws) if r["path"].endswith("website/03-x.md")]
        self.assertEqual(row["kind"], "web_form")
        self.assertEqual(row["form_url"], "https://lakeside.example/quote")
        self.assertEqual(
            (row["vin"], row["dealer_id"], row["errors"]), ("1FAKEVIN0000SAMPLE", "lakeside-hyundai", [])
        )
        with self.assertRaises(ValidationError):
            drafts.draft_args(self.ws, "round-1/website/03-x.md")

    def test_list_value_for_kind_does_not_crash_the_listing(self):
        self.write("round-1/10-x.md", "---\nkind: [phone_script]\nround: 1\nstatus: draft\n---\nHi\n")
        (row,) = [r for r in drafts.list_drafts(self.ws) if r["path"] == "round-1/10-x.md"]
        self.assertEqual(row["kind"], "email")

    def test_web_form_url_must_be_http_or_https(self):
        for bad in ("javascript:alert(1)", "ftp://x.example/f", "", "lakeside.example/quote"):
            with self.subTest(bad):
                front = {"kind": "web_form", "round": 1, "status": "draft", "form_url": bad}
                self.assertTrue(drafts.validate_front_matter(front))
        self.assertEqual(
            drafts.validate_front_matter(
                {"kind": "web_form", "round": 1, "status": "draft", "form_url": "http://a.example/x"}
            ),
            [],
        )

    def test_api_reads_and_updates_a_draft_in_a_channel_subfolder(self):
        self.write("round-1/website/03-x.md", WEB_FORM)
        response = server.dispatch(self.ws, "GET", "/api/drafts/round-1/website/03-x.md", b"", "")
        self.assertEqual(json.loads(response.body)["kind"], "web_form")
        response = server.dispatch(
            self.ws, "PATCH", "/api/drafts/round-1/website/03-x.md", b'{"status": "sent"}', "application/json"
        )
        self.assertEqual(json.loads(response.body)["status"], "sent")


class NewDraftTests(WorkspaceTestCase):
    def test_new_draft_uses_template_config_and_dealer(self):
        created = drafts.new_draft(self.ws, "summit-motors", 1, reply_to=9)
        front = created["front"]
        self.assertEqual(front["status"], "draft")
        self.assertEqual(front["from"], "sam@example.com")
        self.assertEqual(front["to"], [])
        self.assertEqual((front["dealer_id"], front["round"], front["reply_to"]), ("summit-motors", 1, 9))
        self.assertEqual(created["errors"], [])
        self.assertTrue(front["subject"])
        self.assertNotIn("Subject:", created["body"])
        self.assertNotIn("{{", created["body"])
        self.assertEqual(created["errors"], [])

    def test_new_draft_without_reply_addresses_the_dealer_and_greets_by_first_name(self):
        created = drafts.new_draft(self.ws, "riverbend-kia", 1)
        self.assertEqual(created["front"]["to"], ["sales@riverbend.example"])
        self.assertEqual(created["front"]["contact"], "Pat Lee")
        self.assertIn("Hi Pat,", created["body"])
        self.assertNotIn("Pat Lee", created["body"])

    def test_round_two_draft_for_a_dealer_without_a_price_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp) / "ws")
            ws.init(sample=False)
            ws.set_setting("rounds.current", 2)
            ws.add_row("dealers", {"name": "Alpha", "email": "a@alpha.example"})
            with self.assertRaises(ValidationError) as ctx:
                drafts.new_draft(ws, "alpha")
            self.assertIn("no itemized price", ctx.exception.errors[0])
            self.assertEqual(drafts.list_drafts(ws), [])

    def lone_citable_workspace(self, tmp, current):
        ws = Workspace(Path(tmp) / "ws")
        ws.init(sample=False)
        ws.set_setting("rounds.current", current)
        ws.set_setting("buyer.from_email", "sam@example.com")
        ws.add_row("dealers", {"name": "Alpha", "email": "a@alpha.example"})
        ws.add_row("offers", {"dealer_id": "alpha", "otd": "30000", "otd_kind": "itemized", "payment_method": "cash"})  # fmt: skip
        return ws

    def test_round_three_sealed_bid_draft_works_for_the_only_dealer_with_a_citable_offer(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.lone_citable_workspace(tmp, 3)
            ws.set_setting("rounds.due_3", "2099-01-01")
            created = drafts.new_draft(ws, "alpha")
            self.assertEqual(created["front"]["round"], 3)
            self.assertEqual(created["warnings"], [])

    def test_extra_round_after_a_walkout_sends_a_second_counter_to_a_dealer_already_countered(self):
        with self.assertRaises(ValidationError):
            drafts.new_draft(self.ws, "lakeside-hyundai", 2)
        first = drafts.list_drafts(self.ws, 2, "lakeside-hyundai")[0]["path"]
        drafts.update_draft(self.ws, first, {"status": "sent"})
        again = drafts.new_draft(self.ws, "lakeside-hyundai", 2)
        self.assertNotEqual(again["path"], first)
        self.assertEqual(again["front"]["round"], 2)

    def test_round_four_draft_cites_the_best_written_number(self):
        created = drafts.new_draft(self.ws, "riverbend-kia", 4)
        self.assertEqual(created["front"]["round"], 4)
        self.assertIn("$31,890.00", created["body"])
        self.assertTrue((self.root / "round-4").is_dir())

    def test_second_draft_for_same_dealer_and_round_is_refused(self):
        drafts.new_draft(self.ws, "summit-motors", 1)
        with self.assertRaises(ValidationError):
            drafts.new_draft(self.ws, "summit-motors", 1)

    def test_unknown_dealer(self):
        with self.assertRaises(KeyError):
            drafts.new_draft(self.ws, "nobody", 1)

    def test_new_draft_never_overwrites_an_existing_file_of_that_name(self):
        dealer = next(d for d in self.ws.read_table("dealers") if d["id"] == "summit-motors")
        slug = drafts._slug(dealer["name"])
        phone = self.write(
            f"round-1/emails/02-{slug}.md",
            "---\nkind: phone_script\nround: 1\nstatus: draft\n---\n\nCall script.\n",
        )
        created = drafts.new_draft(self.ws, "summit-motors", 1)
        self.assertEqual(phone.read_text(encoding="utf-8").count("Call script."), 1)
        self.assertNotEqual(created["path"], f"round-1/emails/02-{slug}.md")

    def test_args_without_reply_to_key_map_to_none(self):
        text = EMAIL.replace("reply_to: 6\n", "")
        self.write("round-1/09-x.md", text)
        self.assertIsNone(drafts.draft_args(self.ws, "round-1/09-x.md")["reply_to"])

    def test_args_exclude_front_matter_from_the_body(self):
        drafts.new_draft(self.ws, "summit-motors", 1, reply_to=3)
        relative = drafts.list_drafts(self.ws, dealer_id="summit-motors")[0]["path"]
        args = drafts.draft_args(self.ws, relative)
        self.assertEqual(set(args), {"to", "cc", "from", "subject", "reply_to", "markdown", "body_path"})
        self.assertEqual(args["reply_to"], 3)
        body = Path(args["body_path"]).read_text(encoding="utf-8")
        self.assertFalse(body.startswith("---"))
        self.assertIn("Hi", body)


class ApiTests(WorkspaceTestCase):
    def call(self, method, path, body=None):
        data = b"" if body is None else json.dumps(body).encode()
        response = server.dispatch(self.ws, method, path, data, "application/json")
        return response, json.loads(response.body)

    def test_list_create_read_update(self):
        response, rows = self.call("GET", "/api/drafts?round=1&status=draft")
        self.assertEqual(response.status, 200)
        response, created = self.call("POST", "/api/drafts", {"dealer_id": "summit-motors", "round": 1})
        self.assertEqual(response.status, 201)
        path = created["path"]
        response, shown = self.call("GET", f"/api/drafts/{path}")
        self.assertEqual(shown["status"], "draft")
        response, updated = self.call("PATCH", f"/api/drafts/{path}", {"status": "approved"})
        self.assertEqual(updated["status"], "approved")
        _, rows = self.call("GET", "/api/drafts?status=approved&body=1")
        self.assertIn(path, [r["path"] for r in rows])
        self.assertTrue(all("body" in r for r in rows))

    def test_reply_draft_posted_through_the_api_has_no_to(self):
        response, created = self.call(
            "POST", "/api/drafts", {"dealer_id": "riverbend-kia", "round": 1, "reply_to": 42}
        )
        self.assertEqual(response.status, 201)
        self.assertEqual((created["front"]["to"], created["front"]["reply_to"]), ([], 42))

    def test_errors(self):
        self.assertEqual(self.call("GET", "/api/drafts/round-1/missing.md")[0].status, 404)
        self.assertEqual(self.call("POST", "/api/drafts", {"dealer_id": "nobody"})[0].status, 404)
        self.assertEqual(
            self.call("POST", "/api/drafts", {"dealer_id": "summit-motors", "round": 9})[0].status, 400
        )
        self.assertEqual(self.call("GET", "/api/drafts?status=bogus")[0].status, 400)
        _, rows = self.call("GET", "/api/drafts")
        path = rows[0]["path"]
        self.assertEqual(self.call("PATCH", f"/api/drafts/{path}", {"status": "bogus"})[0].status, 400)
        self.assertEqual(self.call("PATCH", f"/api/drafts/{path}", {"subject": "x"})[0].status, 400)

    def test_bad_line_item_category_is_a_400(self):
        offer_id = self.ws.read_table("offers")[0]["id"]
        response, body = self.call(
            "POST",
            f"/api/line-items/{offer_id}",
            {"paperwork": [{"category": "bogus", "label": "x", "amount": 1}]},
        )
        self.assertEqual(response.status, 400)
        self.assertIn("category", body["errors"][0])


if __name__ == "__main__":
    unittest.main()
