"""The buyer's payment plan, and anything worked out from it, stays where only the buyer reads.

A salesperson can see drafts, message templates, the visit page and the cheatsheets. Each of those is
made twice here, with and without a plan, and must come out the same, which also catches a figure that
no list of forbidden words would name.
"""

import io
import json
import re
import unittest
from contextlib import redirect_stdout

from carshop import cli, drafts, export, schema
from carshop.web import server
from tests.test_rivals import ALPHA, BETA, GAMMA, TODAY, RivalTestCase

STATIC = server.STATIC_DIR


class LeakTests(RivalTestCase):
    def setUp(self):
        super().setUp()
        loan = {"apr": "7", "term_months": "60", "vin": "5XYEXAMPLE0000001", "date": "2027-03-05"}
        self.quote = self.offer(ALPHA, 30000, "dealer_financing", **loan)
        self.offer(BETA, 31000, "cash")
        self.offer(GAMMA, 29000, "dealer_financing", **{**loan, "vin": ""})

    def set_plan(self, down="12000", months="24"):
        self.ws.set_setting("payment_plan.down_payment", down)
        self.ws.set_setting("payment_plan.payoff_months", months)

    def printed(self, *command):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["--workspace", str(self.ws.path), *command]), 0)
        return out.getvalue()

    def fetched(self, path, body=None):
        method = "GET" if body is None else "POST"
        data = b"" if body is None else json.dumps(body).encode()
        response = server.dispatch(self.ws, method, path, data, "application/json")
        self.assertEqual(response.status, 200, f"{path}: {response.body!r}")
        return response.body.decode()

    def seen_by_others(self):
        seen = {"next": self.printed("next")}
        for dealer in (ALPHA, BETA, GAMMA):
            for number in schema.ROUNDS:
                key = f"{dealer} round {number}"
                seen[f"context {key}"] = self.printed("context", dealer, "--round", str(number))
                seen[f"context json {key}"] = self.printed(
                    "context", dealer, "--round", str(number), "--json"
                )
                seen[f"api draft {key}"] = self.fetched(f"/api/draft/{dealer}?round={number}")
            seen[f"brief {dealer}"] = self.printed("brief", dealer)
            seen[f"brief json {dealer}"] = self.printed("brief", dealer, "--json")
            seen[f"api brief {dealer}"] = self.fetched(f"/api/brief/{dealer}")
            seen[f"cheatsheet {dealer}"] = export.render_brief_text(
                export.visit_brief(self.ws, dealer, TODAY)
            )
        seen["verdict"] = self.fetched(
            f"/api/verdict/{ALPHA}", {"offer_id": self.quote["id"], "every_line": True, "pushed": True}
        )
        seen["tactics"] = self.fetched("/api/tactics")
        return seen

    def test_nothing_a_salesperson_can_see_changes_with_the_plan(self):
        before = self.seen_by_others()
        self.set_plan()
        self.assertIn("real total about $32,097", self.printed("status"))
        after = self.seen_by_others()
        for name, text in before.items():
            with self.subTest(name):
                self.assertEqual(after[name], text)
                for word in ("payment_plan", "down_payment", "payoff_months", "32,097", "32097"):
                    self.assertNotIn(word, text)

    def test_in_the_state_only_the_offers_page_parts_change_with_the_plan(self):
        before = self.state()
        self.set_plan("3500", "10")
        after = self.state()
        self.assertNotEqual(after["best_deals"], before["best_deals"])
        for key in before.keys() - {"config", "board", "best_deals"}:
            with self.subTest(key):
                self.assertEqual(after[key], before[key])

    def test_new_draft_files_do_not_change_with_the_plan(self):
        def written():
            made = drafts.new_draft(self.ws, ALPHA, 3, today=TODAY)
            path = drafts.drafts_dir(self.ws) / made["path"]
            text = path.read_text("utf-8") + self.printed("drafts", "args", made["path"])
            path.unlink()
            return text

        before = written()
        self.set_plan()
        self.assertEqual(written(), before)

    def test_the_exported_tables_hold_no_plan(self):
        self.set_plan()
        names = export.export_csv(self.ws, self.ws.path / "out")
        text = "".join((self.ws.path / "out" / name).read_text("utf-8") for name in names)
        for word in ("down_payment", "payoff_months", "12000", "32097"):
            self.assertNotIn(word, text)

    def test_the_visit_and_cheatsheet_pages_never_ask_for_the_state_or_the_settings(self):
        """Both hold the plan, so a page a salesperson looks at must not even receive them."""
        for script in ("visit.js", "brief.js"):
            source = (STATIC / script).read_text("utf-8")
            roots = set(re.findall(r"""api\(\s*"[A-Z]+",\s*[`"]/([a-z-]+)""", source))
            roots |= set(re.findall(r"""/api/([a-z-]+)""", source))
            with self.subTest(script):
                self.assertIn("brief", roots)
                self.assertFalse(roots & {"state", "config"})
        for page in ("visit.html", "brief.html"):
            scripts = re.findall(r'<script src="/([^"]+)"', (STATIC / page).read_text("utf-8"))
            self.assertEqual(scripts, [page.replace("html", "js")])


class OlderConfigTests(RivalTestCase):
    def test_a_config_without_a_plan_gives_terms_and_no_estimate(self):
        config = self.ws.config_path.read_text("utf-8")
        older = re.sub(r"\[payment_plan\]\n(?:\w+ = .*\n)*", "", config)
        self.assertNotIn("payment_plan", older)
        self.ws.config_path.write_text(older, encoding="utf-8")
        self.offer(ALPHA, 30000, "dealer_financing", apr="7", term_months="60")
        self.assertEqual(self.ws.read_config()["payment_plan"], {"down_payment": "", "payoff_months": ""})
        (row,) = self.state()["board"]["tables"][0]["rows"]
        self.assertEqual(
            row["lines"][0]["cells"]["with"][0]["loan_sentences"],
            ["7% for 60 months.", "Not confirmed: minimum financed, early payoff."],
        )


if __name__ == "__main__":
    unittest.main()
