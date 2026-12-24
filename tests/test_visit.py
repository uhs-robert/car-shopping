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

    def test_lines_sharing_a_label_pair_by_amount_before_order(self):
        offer = {**QUOTE, "fees": "Doc fee:100; Doc fee:200", "otd": "31795"}
        result = judge(list(reversed(same(offer))), offer=offer, target=40000)
        self.assert_code(result, "sign", "OK TO SIGN")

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
        self.assertEqual(result["why"], "Look at my limits.")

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

    def test_over_the_total_is_unsettled_and_can_be_refused(self):
        rows = [*self.copied(), extra("Dealer prep", 599)]
        self.assertTrue(self.judge(rows, every_line=True)["unsettled"])
        self.assertEqual(self.judge(rows, every_line=True, refused=True)["code"], "wont_fix")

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


class LowerTotalTests(unittest.TestCase):
    """The dealer itemized $31,890 and then wrote $31,500: the lines check the fees, the total the price."""

    def judge(self, paperwork, **kw):
        kw = {"target": 40000, "beat": None, "pushed": True, "own_total": 31500.0, **kw}
        return judge(paperwork, **kw)

    def test_lines_that_match_do_not_allow_a_price_above_the_total(self):
        result = self.judge(same())
        self.assertEqual((result["code"], result["word"]), ("over_own_total", "DON'T SIGN"))
        self.assertIn("$31,500", result["line"])
        self.assertTrue(result["unsettled"])
        self.assertEqual(self.judge(same()[:-1])["code"], "unchecked")
        self.assertEqual(self.judge(same(), refused=True)["code"], "wont_fix")

    def test_the_total_or_less_can_be_signed(self):
        for price in (29530, 29000):
            self.assertEqual(self.judge(same(**{"Sale price": price}))["code"], "sign")
        self.assertEqual(self.judge(same(**{"Sale price": 29531}))["code"], "over_own_total")

    def test_an_added_fee_is_still_named_first(self):
        result = self.judge([extra("Dealer prep", 599), *same(**{"Sale price": 28000})])
        self.assertEqual((result["code"], result["why"]), ("mismatch", "They added $599."))

    def test_a_new_or_spoken_price_above_the_total_is_not_taken(self):
        result = self.judge(same(), new_total=31890, every_line=True)
        self.assertEqual((result["code"], result["adopted"]), ("over_own_total", None))
        result = self.judge(same(), spoken=31600)
        self.assertEqual(result["code"], "over_own_total")
        self.assertNotIn("31,600", result["line"])
        self.assertEqual(self.judge(same(), spoken=31400)["code"], "spoken")

    def test_a_quote_with_no_lines_is_checked_against_the_total(self):
        lower = [{**line, "extra": True} for line in same(**{"Sale price": 29530})]
        result = self.judge(lower, offer=TOTAL_ONLY, every_line=True)
        self.assertEqual((result["code"], result["total"]), ("sign", 31500))
        result = self.judge(same(), offer=TOTAL_ONLY, every_line=True)
        self.assertEqual(result["code"], "over_total")

    def test_a_rival_price_above_the_total_stays_off_the_screen(self):
        for paperwork in ([], same()):
            result = self.judge(paperwork, beat=31700, beat_limit=31500, pushed=False)
            self.assertIsNone(result["beat_on_screen"])
            self.assertEqual(result["push_line"], WORDS["push_no_rival"])

    def test_the_server_finds_the_total_and_saves_no_price_above_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp) / "ws")
            ws.init(sample=True)
            ws.update_row("offers", "o9", {"expiry": "2026-01-31"})
            sheet = [{"category": "price", "label": "Sale price", "amount": 31990, "extra": True}]
            for offer_id, new_total in (("o8", None), ("o9", 31990), ("o8", 31701)):
                with self.subTest(offer_id=offer_id, new_total=new_total):
                    sheet[0]["amount"] = new_total or 31990
                    request = {"offer_id": offer_id, "paperwork": sheet, "every_line": True}
                    request |= {"pushed": True, "new_total": new_total}
                    result = analysis.visit_decision(ws, "fairview-hyundai", request, WORDS)
                    self.assertIn(result["code"], ("over_total", "over_own_total"))
                    self.assertNotIn("new_offer", result)
                    self.assertEqual(result["limits"]["own_total"], 31700)
                    self.assertEqual(result["limits"]["own_total_expired"], "2026-01-31")
            request = {"offer_id": "o6", "paperwork": sheet, "every_line": True, "new_total": 31701}
            self.assertIsNone(
                analysis.visit_decision(ws, "fairview-hyundai", request, WORDS)["limits"]["own_total"]
            )


class NewSheetTests(unittest.TestCase):
    """A new price on paper, judged through the server the way the phone drives it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init(sample=True)
        fields = {k: v for k, v in QUOTE.items() if k != "id"}
        self.ws.update_row("offers", "o1", fields)
        self.ws.update_row("vehicles", "sportage", {"target_otd": "32000"})

    def judge(self, paperwork, new_total):
        body = {
            "offer_id": "o1",
            "paperwork": [{**line, "extra": True} for line in paperwork],
            "new_total": new_total,
            "every_line": True,
            "pushed": True,
        }
        response = server.dispatch(
            self.ws, "POST", "/api/verdict/riverbend-kia", json.dumps(body).encode(), "application/json"
        )
        self.assertEqual(response.status, 200, response.body)
        return json.loads(response.body)

    def assert_signs_and_saves(self, paperwork, new_total):
        result = self.judge(paperwork, new_total)
        self.assertEqual(result["code"], "sign", result["why"])
        self.assertEqual(result["total"], new_total)
        self.assertEqual(result["limits"]["quote"], 31890, "the old quote stands until the save")
        saved = {**result["new_offer"], "otd": f"{new_total}"}
        self.assertTrue(analysis.is_itemized(saved), saved)
        self.ws.add_row("offers", {**saved, "dealer_id": "riverbend-kia", "otd_kind": "itemized"})
        return saved

    def test_tax_falls_with_the_price(self):
        sheet = same(**{"Sale price": 29420, "Tax": 2045})
        saved = self.assert_signs_and_saves(sheet, 31360)
        self.assertEqual((saved["sale_price"], saved["tax"]), ("29420.00", "2045.00"))

    def test_a_discount_on_its_own_line(self):
        discount = {"category": "incentive", "label": "Manager discount", "amount": 500}
        saved = self.assert_signs_and_saves([*same(), discount], 31390)
        self.assertEqual(saved["sale_price"], "29920.00")
        self.assertIn("Manager discount:500.00", saved["incentives"])

    def test_a_quote_with_two_price_rows(self):
        rows = same(**{"Sale price": 28000})
        rows.append({"category": "price", "label": "Sale price", "amount": 1000})
        saved = self.assert_signs_and_saves(rows, 30970)
        self.assertEqual(saved["sale_price"], "29000.00")

    def test_lines_that_do_not_reach_the_total_save_and_sign_nothing(self):
        for new_total, code in ((31360, "over_total"), (33000, "every_line")):
            result = self.judge(same(), new_total)
            self.assertEqual(result["code"], code, result["why"])
            self.assertNotIn("new_offer", result)
        self.assertTrue(self.judge(same(), 31360)["unsettled"])

    def test_carried_discounts_alone_are_not_shown_as_a_running_total(self):
        rebate = {"category": "incentive", "label": "Rebate", "amount": 500}
        self.assertEqual(self.judge([rebate], 31360)["why"], "Copy every line of their new price: $31,360.")

    def test_a_quote_copied_off_a_new_sheet_is_not_called_a_match(self):
        sheet = {**QUOTE, "notes": f"14:00 {analysis.NEW_SHEET_NOTE}"}
        result = judge(same(), offer=sheet, target=40000, pushed=True, beat=None)
        self.assertEqual(result["code"], "sign")
        self.assertNotIn("matches", f"{result['why']} {result['line']}")
        self.assertNotIn("extras", result["line"])

    def test_an_unticked_rebate_is_not_blamed_on_the_dealer(self):
        rebate = {"category": "incentive", "label": "Rebate", "amount": None}
        rows = [*same(**{"Sale price": 29420, "Tax": 2045}), rebate]
        result = self.judge(rows, 30860)
        self.assertEqual((result["code"], result["why"]), ("every_line", "1 line left to check."))
        self.assertNotIn("new_offer", result)

    def test_a_line_not_ticked_again_blocks_the_save(self):
        rows = same(Tax=None)
        result = self.judge(rows, 31890 - 2075)
        self.assertEqual((result["code"], result["why"]), ("every_line", "1 line left to check."))
        self.assertNotIn("new_offer", result)


NET_QUOTE = {
    "id": "q4",
    "otd": "30000",
    "otd_kind": "itemized",
    "sale_price": "28000",
    "tax": "2000",
    "incentives": "Dealer discount:1500; Rebate:500",
}
PRICE_ROW = "Price before discounts"


class AfterDiscountPriceTests(unittest.TestCase):
    """A quote recorded with its $28,000 price already less $2,000 of discounts."""

    def judge(self, paperwork, **kw):
        kw = {"target": 40000, "beat": None, "pushed": True, **kw}
        return judge(paperwork, offer=NET_QUOTE, **kw)

    def rows(self, **changed):
        return same(NET_QUOTE, **changed)

    def test_matching_paperwork_can_be_signed(self):
        result = self.judge(self.rows())
        self.assertEqual((result["code"], result["total"], result["bad_rows"]), ("sign", 30000, []))

    def test_the_price_after_discounts_with_a_discount_ticked_is_never_signed(self):
        cases = {
            "both ticked": self.rows(**{PRICE_ROW: 28000}),
            "one ticked, one missing": self.rows(**{PRICE_ROW: 28000, "Rebate": 0}),
            "one ticked, one unchecked": self.rows(**{PRICE_ROW: 28000, "Rebate": None}),
        }
        for name, rows in cases.items():
            for limits in ({}, {"target": None}, {"walk_away": 25000}):
                with self.subTest(name, **limits):
                    result = self.judge(rows, **limits)
                    self.assertEqual((result["code"], result["word"]), ("counted_twice", "DON'T SIGN"))
                    self.assertIn("counted twice", result["why"])
                    # The page shows its own all-clear over any verdict that is not unsettled.
                    self.assertTrue(result["unsettled"])
        self.assertEqual(self.judge(cases["both ticked"], refused=True)["code"], "wont_fix")

    def test_a_price_nearer_the_after_discount_figure_is_counted_twice(self):
        for price in (28300, 27900, 28999):
            with self.subTest(price):
                result = self.judge(self.rows(**{PRICE_ROW: price}))
                self.assertEqual((result["code"], result["word"]), ("counted_twice", "DON'T SIGN"))
                self.assertIn(f"counted twice: ${price:,} is close to", result["why"])

    def test_a_small_cut_on_the_price_row_still_signs(self):
        result = self.judge(self.rows(**{PRICE_ROW: 29500}))
        self.assertEqual((result["code"], result["total"]), ("sign", 29500))

    def test_a_large_cut_entered_as_a_new_price_still_signs(self):
        sheet = [{**row, "extra": True} for row in self.rows(**{PRICE_ROW: 28300})]
        result = self.judge(sheet, new_total=28300, every_line=True)
        self.assertEqual((result["code"], result["total"]), ("sign", 28300))

    def test_refusing_to_fix_it_stays_unsettled(self):
        result = self.judge(self.rows(**{PRICE_ROW: 28000}), refused=True)
        # Without this the page shows its own all-clear over the refusal.
        self.assertEqual((result["code"], result["unsettled"]), ("wont_fix", True))

    def test_a_price_line_pairs_whatever_it_is_labelled(self):
        paper = [
            {**row, "label": "Sale price"} if row["category"] == "price" else row for row in self.rows()
        ]
        result = self.judge(paper)
        self.assertEqual((result["code"], result["total"]), ("sign", 30000))
        self.assertTrue(analysis.check_line_items(NET_QUOTE, paper)["matches_quote"])

    def test_the_price_after_discounts_with_no_discount_counted_is_not_called_counted_twice(self):
        result = self.judge(self.rows(**{PRICE_ROW: 28000, "Dealer discount": 0, "Rebate": 0}))
        self.assertEqual((result["code"], result["why"]), ("mismatch", "A $2,000 discount is missing."))

    def test_changes_on_their_paper_are_still_named(self):
        self.assertEqual(self.judge(self.rows(Rebate=0))["why"], "A $500 discount is missing.")
        self.assertEqual(self.judge(self.rows(**{PRICE_ROW: 30500}))["why"], "They added $500.")

    def test_a_quote_recorded_before_discounts_is_not_warned_about(self):
        offer = {**NET_QUOTE, "sale_price": "30000"}
        rows = same(offer, **{"Sale price": 28000})
        result = judge(rows, offer=offer, target=40000, beat=None, pushed=True)
        self.assertEqual((result["code"], result["total"]), ("sign", 28000))

    def test_a_copied_sheet_with_the_price_before_discounts_stays_itemized(self):
        lines = [{k: row[k] for k in ("category", "label", "amount")} for row in self.rows()]
        saved = {**analysis.offer_fields(lines), "otd": "30000"}
        self.assertEqual(analysis.price_reading(saved), "before")
        self.assertTrue(analysis.is_itemized(saved))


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
        status, result = self.call("/api/verdict/riverbend-kia", {"offer_id": "o1", "paperwork": same(offer)})
        self.assertEqual(status, 200)
        self.assertEqual(result["code"], "push")
        self.assertEqual(result["limits"]["target"], 31500)
        self.assertIsNone(result["limits"]["beat"])

    def test_an_estimate_is_never_the_written_quote(self):
        self.assertEqual(self.call("/api/verdict/summit-motors", {"offer_id": "o5"})[0], 404)
        brief = export.visit_brief(self.ws, "summit-motors")
        self.assertEqual((brief["quote_id"], brief["cheatsheet"]["quote"]), ("", "None yet"))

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
        self.ws.update_row("offers", "o3", {"otd": "31640", "vehicle_id": "sportage"})
        sheet = self.brief()["cheatsheet"]
        self.assertEqual(sheet["beat"], "$31,640")
        self.assertEqual(sheet["lines"][-1], {"label": "Rebate", "amount": "-$500"})
        self.assertEqual(sheet["limits"]["note"], "Beats $31,640 but over my target: my call.")
        self.assertIn("It beats $31,640, on paper", sheet["sign_if"])
        self.assertNotIn("Lakeside", json.dumps(sheet))

    def test_a_price_recorded_after_discounts_gets_a_sheet_that_adds_up(self):
        fields = {"sale_price": "29420", "tax": "2075", "fees": "Doc fee:395", "incentives": "Rebate:500"}
        self.ws.update_row("offers", "o2", {**fields, "otd": "31890"})
        sheet = self.brief()["cheatsheet"]
        self.assertEqual(sheet["lines"][0], {"label": "Price before discounts", "amount": "$29,920"})
        self.assertEqual((sheet["lines"][-1]["amount"], sheet["total"]), ("-$500", "$31,890"))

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

    def test_dodging_and_quote_cards_answer_by_email_and_by_phone(self):
        cards = {card["name"]: card["replies"] for card in export.load_tactics_data()["tactics"]}
        for name in ("Dodging the price", '"Show me the quote"'):
            for channel in ("Email", "Phone"):
                with self.subTest(card=name, channel=channel):
                    self.assertTrue(any(reply.startswith(channel) for reply in cards[name]))

    def test_no_reply_promises_privacy_or_hides_which_car_was_quoted(self):
        text = json.dumps(export.load_tactics_data()).lower()
        for phrase in ("quote private", "quotes private", "comparable", "name covered"):
            self.assertNotIn(phrase, text)

    def test_the_push_without_a_lower_rival_claims_no_other_price(self):
        line = WORDS["push_no_rival"]
        self.assertIn("sign today", line)
        self.assertIn("price on paper stands", line)
        for claim in ("I have", "beat", "other"):
            self.assertNotIn(claim, line)


if __name__ == "__main__":
    unittest.main()
