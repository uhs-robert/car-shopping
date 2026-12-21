"""The visit decision: what the page says for each thing that can happen at the desk."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from carshop import analysis, export
from carshop.web import server
from carshop.workspace import Workspace

WORDS = export.load_tactics_data()["visit_lines"]
QUOTE = {
    "id": "q1",
    "otd": "31890",
    "otd_kind": "itemized",
    "sale_price": "29920",
    "tax": "2075",
    "fees": "Doc fee:85; Title and registration:310",
    "incentives": "Rebate:500",
    "add_ons": "",
}
TOTAL_ONLY = {"id": "q2", "otd": "31890", "otd_kind": "itemized"}
TARGET, WALK_AWAY, BEAT = 31500.0, 32900.0, 32000.0


def same(offer=QUOTE, **changed):
    """The quote's lines, all confirmed, with amounts replaced by label."""
    return [
        {**line, "amount": changed.get(line["label"], line["amount"])} for line in analysis.quote_lines(offer)
    ]


def extra(label, amount, category="fee"):
    return {"category": category, "label": label, "amount": amount, "extra": True}


def judge(paperwork, offer=QUOTE, **kw):
    kw = {"target": TARGET, "walk_away": WALK_AWAY, "beat": BEAT, **kw}
    return analysis.visit_verdict(offer, paperwork, words=WORDS, **kw)


class VerdictTests(unittest.TestCase):
    def assert_code(self, result, code, word):
        self.assertEqual((result["code"], result["word"]), (code, word), result["why"])

    def test_nothing_checked_yet(self):
        unchecked = [{**line, "amount": None} for line in same()]
        for paperwork in (unchecked, []):
            result = judge(paperwork, target=40000, pushed=True)
            self.assert_code(result, "unchecked", "CHECK EVERY LINE")
            self.assertEqual(result["unchecked"], 5)

    def test_one_line_left_is_never_ok_to_sign(self):
        result = judge(same()[:-1], target=40000, pushed=True)
        self.assert_code(result, "unchecked", "KEEP CHECKING")
        self.assertEqual(result["why"], "1 line left to check.")

    def test_all_lines_same_and_the_price_is_right(self):
        result = judge(same(), target=32000)
        self.assert_code(result, "sign", "OK TO SIGN")
        self.assertEqual(result["total"], 31890)

    def test_added_fee(self):
        result = judge([extra("Dealer prep", 599), *same()], target=40000)
        self.assert_code(result, "mismatch", "DON'T SIGN")
        self.assertEqual(result["why"], "They added $599.")
        self.assertEqual(result["line"], "Dealer prep wasn't in your quote. Please take it off.")
        self.assertEqual((result["total"], result["bad_rows"]), (32489, [0]))

    def test_an_extra_named_like_a_quoted_fee_is_still_extra(self):
        result = judge([extra("Doc fee", 85), *same()], target=40000)
        self.assertEqual(result["bad_rows"], [0])

    def test_raised_line(self):
        result = judge(same(**{"Doc fee": 185}), target=40000)
        self.assert_code(result, "mismatch", "DON'T SIGN")
        self.assertEqual(result["line"], WORDS["mismatch"])

    def test_refused_fee(self):
        result = judge([extra("Dealer prep", 599), *same()], refused=True)
        self.assert_code(result, "wont_fix", "LEAVE")

    def test_missing_rebate(self):
        result = judge(same(Rebate=0), target=40000)
        self.assert_code(result, "mismatch", "DON'T SIGN")
        self.assertEqual(result["why"], "A $500 discount is missing.")

    def test_lower_line_is_fine(self):
        self.assert_code(judge(same(**{"Doc fee": 0}), target=32000), "sign", "OK TO SIGN")

    def test_quoted_add_on_cannot_be_signed(self):
        offer = {**QUOTE, "add_ons": "Nitrogen tires:299", "otd": "32189"}
        result = judge(same(offer), offer=offer, target=40000, beat=None)
        self.assert_code(result, "mismatch", "DON'T SIGN")
        self.assertEqual(result["line"], WORDS["add_ons"])
        removed = judge(same(offer, **{"Nitrogen tires": 0}), offer=offer, target=40000, beat=None)
        self.assert_code(removed, "sign", "OK TO SIGN")

    def test_spoken_price_never_signs(self):
        result = judge(same(), spoken=31000, pushed=True, target=40000)
        self.assert_code(result, "spoken", "GET IT IN WRITING")
        self.assertEqual(result["line"], "Please put $31,000 on the buyer's order.")
        self.assertEqual(result["limits"]["quote"], 31890)
        self.assertEqual(result["limits"]["latest"], 31000)

    def test_spoken_price_that_does_not_beat_the_other_one(self):
        self.assert_code(judge(same(), spoken=32000), "spoken_no_beat", "LEAVE")

    def test_beats_the_price_but_misses_the_target(self):
        result = judge(same(), pushed=True)
        self.assert_code(result, "your_call", "YOUR CALL")
        self.assertEqual(result["why"], "It beats the other price. Look at my limits.")

    def test_push_once_before_judging_a_price_that_does_not_beat(self):
        for beat in (31640, 31890):
            result = judge(same(), beat=beat)
            self.assert_code(result, "push", "PUSH ONCE")
            self.assertIn(f"${beat:,}", result["line"])

    def test_will_not_beat_it_even_under_the_walk_away(self):
        for beat in (31640, 31890):
            self.assert_code(judge(same(), beat=beat, pushed=True, target=40000), "no_beat", "LEAVE")

    def test_over_the_walk_away(self):
        result = judge(same(), walk_away=31000, pushed=True)
        self.assert_code(result, "too_high", "LEAVE")

    def test_no_competing_price(self):
        first = judge(same(), beat=None)
        self.assert_code(first, "push", "PUSH ONCE")
        self.assertEqual(first["line"], WORDS["push_no_rival"])
        self.assert_code(judge(same(), beat=None, pushed=True), "your_call", "YOUR CALL")
        self.assert_code(judge(same(), beat=None, target=32000), "sign", "OK TO SIGN")

    def test_no_target_set_never_says_ok_to_sign(self):
        self.assert_code(judge(same(), target=None, beat=31640), "push", "PUSH ONCE")
        self.assert_code(judge(same(), target=None, pushed=True), "your_call", "YOUR CALL")
        self.assert_code(judge(same(), target=None, beat=None, pushed=True), "your_call", "YOUR CALL")

    def test_no_wording_names_or_hints_at_a_limit(self):
        for result in (
            judge(same(), pushed=True),
            judge(same(), walk_away=31000),
            judge(same(), target=None, pushed=True),
            judge(same(), target=32000),
        ):
            text = f"{result['word']} {result['why']} {result['line']}".lower()
            for hint in ("target", "walk", "31,500", "32,900"):
                self.assertNotIn(hint, text)


class TotalOnlyTests(unittest.TestCase):
    def copied(self, **changed):
        return [{**line, "extra": True} for line in same(**changed)]

    def judge(self, paperwork, **kw):
        return judge(paperwork, offer=TOTAL_ONLY, target=32000, **kw)

    def test_a_total_alone_asks_for_every_line(self):
        result = self.judge([], pushed=True)
        self.assertEqual((result["code"], result["word"]), ("every_line", "GET EVERY LINE"))
        self.assertFalse(result["itemized"])

    def test_reaching_the_total_counts_only_once_every_line_is_declared(self):
        self.assertEqual(self.judge(self.copied())["code"], "every_line")
        done = self.judge(self.copied(), every_line=True)
        self.assertEqual(done["code"], "sign")
        self.assertEqual(len(done["adopted"]), 5)

    def test_short_of_the_total_says_what_is_missing(self):
        result = self.judge(self.copied()[:1], every_line=True)
        self.assertEqual(result["code"], "every_line")
        self.assertIn("listed so far", result["why"])

    def test_over_the_total(self):
        result = self.judge([*self.copied(), extra("Dealer prep", 599)], every_line=True)
        self.assertEqual((result["code"], result["word"]), ("over_total", "DON'T SIGN"))
        self.assertEqual(result["why"], "Their lines add up to $599 more than the quote.")

    def test_adopted_lines_are_the_quote_from_then_on(self):
        own = self.judge(self.copied(), every_line=True)["adopted"]
        rows = [*same(**{"Doc fee": 185})]
        self.assertEqual(self.judge(rows, own_quote=own)["code"], "mismatch")
        self.assertEqual(self.judge(rows[:-1], own_quote=own)["unchecked"], 1)

    def test_own_lines_that_do_not_reach_the_total_are_ignored(self):
        own = same()[:2]
        self.assertEqual(self.judge(own, own_quote=own)["code"], "every_line")

    def test_an_add_on_among_the_copied_lines_cannot_be_signed(self):
        rows = self.copied(**{"Doc fee": 0})
        rows.append(extra("Window etching", 85, "add_on"))
        self.assertEqual(self.judge(rows, every_line=True)["code"], "mismatch")

    def test_a_partial_list_of_quoted_lines_counts_as_total_only(self):
        partial = {"id": "q3", "otd": "31890", "sale_price": "29920", "fees": "Doc fee:85"}
        rows = same(partial)
        self.assertEqual(judge(rows, offer=partial, target=40000)["code"], "every_line")

    def test_no_written_price(self):
        for rows in ([], [extra("Sale price", 100, "price")]):
            result = judge(rows, offer=None, every_line=True, target=40000)
            self.assertEqual((result["code"], result["word"]), ("no_quote", "GET IT IN WRITING"))


class NewPriceTests(unittest.TestCase):
    def test_checked_lines_are_carried_and_the_sale_price_takes_the_difference(self):
        fields = analysis.lines_for_new_price(QUOTE, same(**{"Doc fee": 0}), 31490)
        self.assertEqual(fields["sale_price"], "29605.00")
        offer = {**fields, "otd": "31490"}
        self.assertTrue(analysis.is_itemized(offer))
        self.assertNotIn("Doc fee", fields["fees"])

    def test_worse_lines_and_extras_are_not_carried(self):
        rows = [extra("Dealer prep", 599), *same(**{"Doc fee": 185, "Rebate": 0})]
        fields = analysis.lines_for_new_price(QUOTE, rows, 31500)
        self.assertIn("Doc fee:85.00", fields["fees"])
        self.assertNotIn("Dealer prep", fields["fees"])
        self.assertEqual(fields["incentives"], "Rebate:500.00")

    def test_total_only_without_copied_lines_stays_total_only(self):
        self.assertEqual(analysis.lines_for_new_price(TOTAL_ONLY, [], 31000), {})

    def test_spoken_prices_are_never_the_written_quote(self):
        spoken = {
            "id": "o9",
            "otd": "30000",
            "otd_kind": "estimate",
            "date": "2027-01-02",
            "notes": f"14:00 {analysis.SPOKEN_NOTE}",
        }
        estimate = {**spoken, "id": "o8", "notes": "", "date": "2027-01-01"}
        self.assertEqual(analysis.default_quote([estimate, spoken])["id"], "o8")
        self.assertEqual(analysis.default_quote([{**QUOTE, "date": "2026-12-01"}, spoken])["id"], "q1")
        self.assertFalse(analysis.is_written_quote(spoken))


class VisitEndpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init(sample=True)

    def call(self, path, body):
        response = server.dispatch(self.ws, "POST", path, json.dumps(body).encode(), "application/json")
        return response.status, json.loads(response.body)

    def test_verdict_uses_the_workspace_prices(self):
        offer = next(o for o in self.ws.read_table("offers") if o["id"] == "o1")
        status, result = self.call(
            "/api/verdict/riverbend-kia", {"offer_id": "o1", "paperwork": same(offer), "new_price": "31000"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["code"], "push")
        self.assertEqual(result["limits"]["target"], 31500)
        self.assertIsNone(result["limits"]["beat"])
        self.assertEqual(result["new_offer"]["fees"], "Doc fee:85.00; Title and registration:310.00")

    def test_a_spoken_price_cannot_be_checked_against(self):
        fields = {"dealer_id": "riverbend-kia", "otd": "30000", "otd_kind": "estimate"}
        row = self.ws.add_row("offers", {**fields, "notes": f"14:00 {analysis.SPOKEN_NOTE}"})
        self.assertEqual(self.call("/api/verdict/riverbend-kia", {"offer_id": row["id"]})[0], 404)

    def test_dealer_without_a_quote(self):
        status, result = self.call("/api/verdict/northgate-hyundai", {"offer_id": ""})
        self.assertEqual((status, result["code"]), (200, "no_quote"))

    def test_bad_requests(self):
        self.assertEqual(self.call("/api/verdict/nobody", {})[0], 404)
        self.assertEqual(self.call("/api/verdict/riverbend-kia", {"offer_id": "o3"})[0], 404)
        for body in (
            {"spoken": "nan"},
            {"spoken": -1},
            {"paperwork": "x"},
            {"paperwork": [1]},
            {"paperwork": [{"category": "fee", "label": "x", "amount": [1]}]},
        ):
            with self.subTest(body):
                self.assertEqual(self.call("/api/verdict/riverbend-kia", body)[0], 400)


class CheatsheetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init(sample=True)

    def brief(self):
        return export.visit_brief(self.ws, "riverbend-kia", date(2026, 12, 18))

    def test_itemized_quote_with_a_rival(self):
        self.ws.update_row(
            "offers",
            "o2",
            {"sale_price": "29920", "tax": "2075", "fees": "Doc fee:395", "incentives": "Rebate:500"},
        )
        self.ws.update_row("offers", "o3", {"add_ons": ""})
        self.ws.update_row("offers", "o3", {"otd": "31640"})
        sheet = self.brief()["cheatsheet"]
        self.assertEqual(sheet["beat"], "$31,640")
        self.assertEqual(sheet["lines"][-1], {"label": "Rebate", "amount": "-$500"})
        self.assertEqual(sheet["limits"]["note"], "Beats $31,640 but over my target: my call.")
        self.assertIn("It beats $31,640, on paper", sheet["sign_if"])
        self.assertNotIn("Lakeside", json.dumps(sheet))

    def test_limits_are_only_under_limits(self):
        sheet = self.brief()["cheatsheet"]
        limits = sheet.pop("limits")
        self.assertEqual(limits["target"], "$31,500")
        self.assertNotIn("31,500", json.dumps(sheet))
        self.assertNotIn("33,500", json.dumps(sheet))

    def test_terminal_brief_prints_the_cheatsheet(self):
        text = export.render_brief_text(self.brief())
        for part in ("Price to beat: None yet", "If they say...", "SIGN only if", "Target $31,500"):
            self.assertIn(part, text)


class TacticsDataTests(unittest.TestCase):
    def test_replies_cover_every_card_and_eight_come_first(self):
        data = export.load_tactics_data()
        cards = {card["name"] for card in data["tactics"]}
        replies = data["visit_replies"]
        self.assertEqual(cards, {name for r in replies for name in r["tactics"]})
        first = [r for r in replies if r["first"]]
        self.assertEqual(len(first), 8)
        self.assertTrue(all(len(r["say"].split()) <= 10 for r in first))


if __name__ == "__main__":
    unittest.main()
