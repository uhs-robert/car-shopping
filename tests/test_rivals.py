"""Which price is cited to which dealer, who owes the next reply, and what `next` asks for."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path

from carshop import analysis, cli, draft, drafts, export
from carshop.schema import ValidationError
from carshop.workspace import Workspace

TODAY = date(2027, 3, 10)
ALPHA, BETA, GAMMA = "alpha", "beta", "gamma"


class RivalTestCase(unittest.TestCase):
    current_round = 2

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init()
        self.ws.set_setting("rounds.current", self.current_round)
        self.ws.set_setting("rounds.due_2", "2027-03-20")
        self.ws.set_setting("buyer.first_name", "Sam")
        self.ws.set_setting("buyer.from_email", "sam@example.com")
        for vehicle_id, trim in (("ex", "EX"), ("lx", "LX")):
            self.ws.add_row(
                "vehicles",
                {"id": vehicle_id, "year": "2027", "make": "Kia", "model": "Sportage", "trim": trim},
            )
        for name in (ALPHA, BETA, GAMMA):
            self.ws.add_row("dealers", {"name": name.title(), "email": f"sales@{name}.example"})

    def offer(self, dealer, otd, method="cash", vehicle="ex", **fields):
        row = {
            "dealer_id": dealer,
            "vehicle_id": vehicle,
            "otd": str(otd),
            "otd_kind": "itemized",
            "payment_method": method,
        }
        return self.ws.add_row("offers", {**row, **fields})

    def message(self, dealer, direction, day="", round_number="2", **fields):
        row = {"dealer_id": dealer, "direction": direction, "date": day, "round": round_number}
        return self.ws.add_row("messages", {**row, **fields})

    def state(self):
        return analysis.build_state(self.ws, TODAY)

    def step(self, dealer, vehicle="ex"):
        return analysis.price_step(self.state()["offers"], dealer, vehicle)

    def cited(self, dealer, vehicle="ex"):
        return [(o["otd_number"], o["financing"]) for o in self.step(dealer, vehicle)["cite"]]

    def actions(self, dealer):
        return {a["kind"]: a for a in self.state()["actions"] if a["dealer_id"] == dealer}

    def context(self, dealer, **kw):
        return draft.draft_context(self.ws, dealer, today=TODAY, **kw)


class CitedPriceTests(RivalTestCase):
    def test_another_car_is_never_cited_in_any_round(self):
        self.offer(ALPHA, 29000, vehicle="lx")
        self.offer(BETA, 31000)
        for number in (1, 2, 3, 4):
            context = self.context(BETA, round_number=number)
            self.assertNotIn("29,000", context["draft"])
            self.assertNotIn(29000.0, [c["otd"] for c in context["cite"]])
        self.assertIsNone(export.visit_brief(self.ws, BETA, TODAY)["best_competing"])

    def test_blank_vehicles_do_not_match_each_other(self):
        offer = self.offer(ALPHA, 29000, vehicle="")
        self.offer(BETA, 31000, vehicle="")
        self.assertEqual(self.cited(BETA, ""), [])
        self.assertIn(offer["id"], self.actions(ALPHA)["set_vehicle"]["text"])
        self.assertNotIn("ask_itemized", self.actions(ALPHA))

    def test_only_a_lower_price_is_cited(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.offer(GAMMA, 45000)
        self.assertEqual(self.cited(ALPHA), [])
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])
        self.assertEqual(self.cited(GAMMA), [(30000.0, "without")])

    def test_an_equal_price_is_not_lower(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 30000)
        self.assertEqual((self.cited(ALPHA), self.cited(BETA)), ([], []))

    def test_a_price_that_does_not_say_if_it_needs_financing_is_not_cited(self):
        offer = self.offer(ALPHA, 29000, method="", buyers_order="yes", vin="5XYEXAMPLE0000001")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [])
        question = self.actions(ALPHA)["confirm_financing"]["text"]
        self.assertIn("$29,000.00", question)
        self.assertIn(offer["id"], question)
        self.ws.update_row("offers", offer["id"], {"payment_method": "outside_loan"})
        self.assertEqual(self.cited(BETA), [(29000.0, "without")])

    def test_an_estimate_is_neither_cited_nor_countered(self):
        self.offer(ALPHA, 29000, otd_kind="estimate")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [])
        self.assertEqual(set(self.actions(ALPHA)), {"ask_itemized"})


class VisitRoundTests(RivalTestCase):
    current_round = 4

    def test_the_follow_up_never_shows_a_higher_price_to_the_lowest_dealer(self):
        self.offer(BETA, 31000)
        for fields, cited in (
            ({"otd": 30000, "method": "dealer_financing"}, [30000.0]),
            ({"otd": 30000, "method": ""}, []),
            ({"otd": 31200, "add_ons": "Tint:800"}, []),
        ):
            with self.subTest(fields):
                offer = self.offer(ALPHA, **fields)
                context = self.context(ALPHA)
                self.assertNotIn("31,000", context["draft"])
                self.assertEqual([c["otd"] for c in context["cite"]], cited)
                self.assertEqual(bool(context["warnings"]), not cited)
                self.ws.delete_row("offers", offer["id"])

    def test_the_follow_up_cites_a_lower_price_with_its_condition(self):
        self.offer(BETA, 31000)
        self.offer(ALPHA, 32000)
        self.assertIn(
            "$31,000.00 (without financing through the dealer who quoted it)", self.context(ALPHA)["draft"]
        )

    def assert_names_no_price(self, context):
        self.assertIn("complete written quote with no add-ons", context["draft"])
        self.assertNotIn(draft.NO_CITABLE, context["draft"])
        self.assertNotIn("$", context["draft"])
        self.assertIn(
            "There is no price to cite to this dealer; do not cite any number.", context["warnings"]
        )

    def test_with_no_clear_written_price_the_follow_up_asks_for_one(self):
        with_add_ons = {"otd": 30000, "add_ons": "Tint:1000"}
        for label, offers in (
            ("nothing written", []),
            ("add-on quote only", [with_add_ons]),
            ("add-on quote and a lower total", [with_add_ons, {"otd": 29500, "otd_kind": ""}]),
        ):
            with self.subTest(label):
                ids = [self.offer(ALPHA, **fields)["id"] for fields in offers]
                self.assert_names_no_price(self.context(ALPHA))
                for offer_id in ids:
                    self.ws.delete_row("offers", offer_id)

    def test_a_clean_quote_is_not_named_over_a_lower_quote_with_add_ons(self):
        for clean, with_add_ons in (
            ("cash", "cash"),
            ("cash", "dealer_financing"),
            ("dealer_financing", "cash"),
        ):
            with self.subTest(clean=clean, with_add_ons=with_add_ons):
                ids = [
                    self.offer(ALPHA, 30000, clean, vin="5XYEXAMPLE0000001")["id"],
                    self.offer(ALPHA, 29500, with_add_ons, vin="5XYEXAMPLE0000002", add_ons="Tint:1000")[
                        "id"
                    ],
                ]
                self.assertIsNone(self.step(ALPHA)["hold"])
                self.assert_names_no_price(self.context(ALPHA))
                for offer_id in ids:
                    self.ws.delete_row("offers", offer_id)

    def test_a_clean_quote_that_replaces_the_one_with_add_ons_is_named(self):
        vin = "5XYEXAMPLE0000001"
        self.offer(ALPHA, 29500, add_ons="Tint:1000", vin=vin, date="2027-03-01")
        self.offer(ALPHA, 30000, vin=vin, date="2027-03-05")
        self.assertIn("$30,000.00", self.context(ALPHA)["draft"])

    def test_an_older_workspace_gets_the_packaged_no_price_follow_up(self):
        self.ws.template_path("round-4").write_text("Their own follow-up {{best_otd}}", encoding="utf-8")
        self.ws.template_path("round-4-no-price").unlink(missing_ok=True)
        self.assert_names_no_price(self.context(ALPHA))
        self.offer(ALPHA, 30000)
        self.assertIn("Their own follow-up $30,000.00", self.context(ALPHA)["draft"])

    def test_a_new_workspace_gets_its_own_copy_of_the_no_price_follow_up(self):
        self.assertTrue(self.ws.template_path("round-4-no-price").is_file())


class FinancingTests(RivalTestCase):
    def test_both_prices_are_cited_with_their_condition(self):
        self.offer(ALPHA, 30000)
        self.offer(GAMMA, 29000, "dealer_financing")
        self.offer(BETA, 32000)
        self.assertEqual(self.cited(BETA), [(30000.0, "without"), (29000.0, "with")])
        text = self.context(BETA)["draft"]
        without, financed = text.index("$30,000.00"), text.index("$29,000.00")
        self.assertIn("doesn't depend on financing", text[without:financed])
        self.assertIn("price depends on financing", text[financed:])
        action = self.actions(BETA)["counter"]["text"]
        self.assertIn("$30,000.00 without a financing condition", action)
        self.assertIn("$29,000.00 only with financing through the dealer who quoted it", action)

    def test_a_financed_price_above_the_plain_one_is_not_cited(self):
        self.offer(ALPHA, 30000)
        self.offer(GAMMA, 30500, "dealer_financing")
        self.offer(BETA, 32000)
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])

    def test_a_financed_price_alone_does_not_undercut_a_plain_one(self):
        self.offer(ALPHA, 29000, "dealer_financing")
        self.offer(BETA, 31000)
        self.assertEqual(self.step(BETA)["kind"], "confirm_quote")

    def test_financed_prices_compare_with_each_other(self):
        self.offer(ALPHA, 29000, "dealer_financing")
        self.offer(BETA, 31000, "dealer_financing")
        self.assertEqual(self.cited(BETA), [(29000.0, "with")])
        context = self.context(BETA)
        self.assertIn("price depends on financing", context["draft"])
        self.assertIn("with financing through the dealer who quoted it", context["values"]["best_otd"])

    def test_a_plain_price_undercuts_a_financed_one(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000, "dealer_financing")
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])
        self.assertEqual(self.cited(ALPHA), [])

    def test_a_dealers_own_financed_price_is_not_beaten_by_a_higher_one(self):
        self.offer(ALPHA, 30000)
        self.offer(GAMMA, 29500, "dealer_financing")
        self.offer(BETA, 32000)
        self.offer(BETA, 29000, "dealer_financing")
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])

    def test_an_unconfirmed_dealer_is_countered_only_with_a_plain_price(self):
        self.offer(BETA, 32000, "")
        self.offer(GAMMA, 29000, "dealer_financing")
        self.assertEqual(self.step(BETA)["kind"], "confirm_financing")
        self.offer(ALPHA, 30000)
        self.assertIn("ask whether their $32,000.00", self.actions(BETA)["counter"]["text"])

    def test_the_visit_uses_the_price_without_financing(self):
        self.offer(ALPHA, 30000)
        self.offer(GAMMA, 29000, "dealer_financing")
        self.offer(BETA, 32000)
        self.assertEqual(export.visit_brief(self.ws, BETA, TODAY)["best_competing"]["otd"], 30000.0)


class SupersededTests(RivalTestCase):
    def test_a_raised_price_replaces_the_lower_one(self):
        old = self.offer(ALPHA, 29000, round="1", date="2027-03-01")
        self.offer(ALPHA, 30500, round="2", date="2027-03-05")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [(30500.0, "without")])
        state = self.state()
        self.assertEqual([o["id"] for o in state["offers"] if o["superseded"]], [old["id"]])
        self.assertNotEqual(state["best"]["overall"], old["id"])

    def test_a_quote_entered_late_does_not_replace_a_newer_one(self):
        self.offer(ALPHA, 30500, round="2", date="2027-03-05")
        self.offer(ALPHA, 29000, round="1", date="2027-03-01")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [(30500.0, "without")])

    def test_blank_dates_and_same_day_quotes_follow_round_then_row(self):
        self.offer(ALPHA, 29000, round="1")
        self.offer(ALPHA, 30000, round="2")
        self.offer(BETA, 40000)
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])
        self.offer(ALPHA, 30200, round="2", date="2027-03-05")
        self.offer(ALPHA, 30400, round="2", date="2027-03-05")
        self.assertEqual(self.cited(BETA), [(30400.0, "without")])

    def test_two_cars_and_two_payment_conditions_all_stand(self):
        self.offer(ALPHA, 30000, vin="5XYEXAMPLE0000001", date="2027-03-01")
        self.offer(ALPHA, 30700, vin="5XYEXAMPLE0000002", date="2027-03-02")
        self.offer(ALPHA, 29500, "dealer_financing", date="2027-03-03")
        self.assertFalse(any(o["superseded"] for o in self.state()["offers"]))

    def test_an_unclear_new_quote_withholds_the_old_one(self):
        self.offer(ALPHA, 29000, date="2027-03-01")
        self.offer(ALPHA, 30500, "", date="2027-03-05")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [])

    def test_a_new_quote_without_a_vehicle_withholds_the_old_one(self):
        self.offer(BETA, 33000)
        for old_vin, new_vin, cited in (
            ("5XYEXAMPLE0000001", "5XYEXAMPLE0000001", []),
            ("", "", []),
            ("5XYEXAMPLE0000001", "5XYEXAMPLE0000002", [(31000.0, "without")]),
        ):
            with self.subTest(old_vin=old_vin, new_vin=new_vin):
                old = self.offer(ALPHA, 31000, date="2027-03-05", vin=old_vin)
                new = self.offer(ALPHA, 32500, date="2027-03-09", vin=new_vin, vehicle="")
                self.assertEqual(self.cited(BETA), cited)
                self.assertIn("set_vehicle", self.actions(ALPHA))
                for offer in (old, new):
                    self.ws.delete_row("offers", offer["id"])

    def test_a_spoken_price_replaces_nothing(self):
        self.offer(ALPHA, 29000, date="2027-03-01")
        self.offer(ALPHA, 30500, date="2027-03-05", otd_kind="estimate")
        self.offer(BETA, 31000)
        self.assertEqual(self.cited(BETA), [(29000.0, "without")])


class AprAlternativeTests(RivalTestCase):
    def rate(self, otd, apr, **fields):
        row = {"method": "dealer_financing", "date": "2027-03-05", "round": "2", **fields}
        return self.offer(ALPHA, otd, apr=apr, **row)

    def superseded(self):
        return [o["id"] for o in self.state()["offers"] if o["superseded"]]

    def visit_quote(self):
        return export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"]

    def delete(self, *offers):
        for offer in offers:
            self.ws.delete_row("offers", offer["id"])

    def test_two_rates_sent_together_both_stand_in_either_order(self):
        self.offer(BETA, 31000, "dealer_financing")
        for totals in ((29000, 30000), (30000, 29000)):
            with self.subTest(totals=totals):
                rows = [self.rate(totals[0], "4.9"), self.rate(totals[1], "1.9")]
                low = rows[totals.index(29000)]
                self.assertEqual(self.superseded(), [])
                self.assertEqual(self.state()["best"]["overall"], low["id"])
                self.assertEqual(self.cited(BETA), [(29000.0, "with")])
                self.assertEqual(self.visit_quote(), low["id"])
                self.delete(*rows)

    def test_a_later_date_or_round_replaces_both_rates(self):
        for later in ({"date": "2027-03-06"}, {"round": "3"}):
            with self.subTest(later=later):
                rows = [self.rate(29000, "4.9"), self.rate(30000, "1.9")]
                rows.append(self.rate(30500, "2.9", **later))
                self.assertEqual(self.superseded(), [o["id"] for o in rows[:2]])
                self.delete(*rows)

    def test_the_same_rate_or_a_blank_one_still_replaces(self):
        for old_rate, new_rate in (("4.9", "4.90"), ("4.9", ""), ("", "1.9")):
            with self.subTest(old_rate=old_rate, new_rate=new_rate):
                old, new = self.rate(29000, old_rate), self.rate(30000, new_rate)
                self.assertEqual(self.superseded(), [old["id"]])
                self.delete(old, new)

    def test_undated_quotes_replace(self):
        for round_number in ("2", ""):
            with self.subTest(round=round_number):
                old = self.rate(29000, "4.9", date="", round=round_number)
                new = self.rate(30000, "1.9", date="", round=round_number)
                self.assertEqual(self.superseded(), [old["id"]])
                self.delete(old, new)

    def test_a_blank_round_on_both_counts_as_the_same_round(self):
        self.rate(29000, "4.9", round="")
        self.rate(30000, "1.9", round="")
        self.assertEqual(self.superseded(), [])

    def test_a_newer_quote_missing_its_vehicle_or_financing_replaces(self):
        for unclear in ({"vehicle": ""}, {"method": ""}):
            with self.subTest(unclear=unclear):
                old = self.rate(29000, "4.9")
                new = self.rate(30000, "1.9", **unclear)
                self.assertEqual(self.superseded(), [old["id"]])
                self.delete(old, new)

    def test_the_visit_takes_the_cheaper_rate_when_one_side_has_no_vin(self):
        for first_vin, last_vin in (("", "5XYEXAMPLE0000001"), ("5XYEXAMPLE0000001", "")):
            with self.subTest(first_vin=first_vin, last_vin=last_vin):
                low = self.rate(29000, "4.9", vin=first_vin)
                high = self.rate(30000, "1.9", vin=last_vin)
                self.assertEqual(self.visit_quote(), low["id"])
                self.delete(low, high)

    def test_the_visit_never_crosses_cars(self):
        self.rate(29000, "4.9", vin="5XYEXAMPLE0000001")
        high = self.rate(30000, "1.9", vin="5XYEXAMPLE0000002")
        self.assertEqual(self.visit_quote(), high["id"])

    def test_the_visit_never_returns_to_a_revised_quote_that_is_not_itemized(self):
        self.rate(28000, "4.9", otd_kind="")
        self.rate(29000, "4.9", otd_kind="")
        last = self.rate(30000, "1.9", otd_kind="")
        self.assertEqual(self.visit_quote(), last["id"])

    def test_the_visit_is_checked_against_the_cheaper_standing_rate(self):
        self.rate(28000, "4.9")
        low = self.rate(29000, "4.9")
        self.rate(30000, "1.9")
        self.assertEqual(export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"], low["id"])


class VisitQuoteTests(RivalTestCase):
    def assert_visit_uses(self, quote):
        self.assertEqual(export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"], quote["id"])
        replaced = {o["id"] for o in self.state()["offers"] if o["superseded"]}
        self.assertNotIn(quote["id"], replaced)

    def test_the_later_round_wins_on_one_day_whatever_the_row_order(self):
        current = self.offer(ALPHA, 30500, date="2027-03-05", round="2")
        self.offer(ALPHA, 29000, date="2027-03-05", round="1")
        self.assert_visit_uses(current)

    def test_a_later_row_without_a_date_is_the_current_quote(self):
        self.offer(ALPHA, 29000, date="2027-03-05", round="2")
        self.assert_visit_uses(self.offer(ALPHA, 30500, round="2"))

    def test_without_an_itemized_quote_nothing_said_out_loud_stands_in(self):
        self.offer(ALPHA, 29000, otd_kind="estimate")
        self.assertEqual(export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"], "")


class LowestDealerTests(RivalTestCase):
    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000, vin="5XYEXAMPLE0000001", date="2027-03-01")
        self.offer(BETA, 31000, date="2027-03-01")
        self.offer(GAMMA, 28000, "dealer_financing", date="2027-03-01")

    def test_no_price_and_no_hint_reaches_the_lowest_dealer(self):
        context = self.context(ALPHA)
        created = drafts.new_draft(self.ws, ALPHA, today=TODAY)
        action = self.actions(ALPHA)["confirm_quote"]["text"]
        self.assertEqual((context["cite"], context["best_competing"]), ([], None))
        self.assertIn("$30,000.00", created["body"])
        self.assertIn("5XYEXAMPLE0000001", created["body"])
        self.assertIn("2027-03-20", created["body"])
        for text in (context["draft"], created["body"], action):
            for hint in ("31,000", "28,000", "lowest", "beat", "Beta", "other dealer", "{{", "leading"):
                self.assertNotIn(hint, text)

    def test_the_visit_keeps_a_higher_price_out_of_sight(self):
        brief = export.visit_brief(self.ws, ALPHA, TODAY)
        self.assertFalse(brief["best_competing"]["on_screen"])
        limits = brief["cheatsheet"].pop("limits")
        self.assertEqual(limits["beat"], "$31,000")
        self.assertNotIn("31,000", str(brief["cheatsheet"]))
        words = export.load_tactics_data()["visit_lines"]
        request = {"offer_id": brief["quote_id"], "pushed": True}
        result = analysis.visit_decision(self.ws, ALPHA, request, words)
        self.assertEqual((result["beat_on_screen"], result["limits"]["beat"]), (None, 31000.0))
        self.assertEqual(result["push_line"], words["push_no_rival"])
        result = analysis.visit_decision(self.ws, ALPHA, {**request, "spoken": 31500}, words)
        self.assertEqual((result["code"], result["beat_on_screen"]), ("spoken_no_beat", None))

    def test_the_visit_hides_a_price_above_theirs_once_add_ons_come_off(self):
        self.ws.update_row("offers", "o1", {"otd": "31200", "sale_price": "30400", "add_ons": "Tint:800"})
        words = export.load_tactics_data()["visit_lines"]
        tint = {"category": "add_on", "label": "Tint", "amount": 800}
        price = {"category": "price", "label": "Sale price", "amount": 30400}
        for beat, shown in (("31000", False), ("30100", True)):
            self.ws.update_row("offers", "o2", {"otd": beat})
            brief = export.visit_brief(self.ws, ALPHA, TODAY)
            self.assertEqual(brief["best_competing"]["on_screen"], shown)
            self.assertEqual(brief["cheatsheet"]["beat"] != "See my limits", shown)
            for paperwork in ([], [price], [price, tint], [price, {**tint, "amount": 0}]):
                with self.subTest(beat=beat, paperwork=paperwork):
                    request = {"offer_id": "o1", "paperwork": paperwork}
                    result = analysis.visit_decision(self.ws, ALPHA, request, words)
                    self.assertEqual(result["beat_on_screen"] is not None, shown)

    def test_the_visit_pushes_the_lowest_dealer_once_with_the_buyers_own_number(self):
        self.ws.update_row("offers", "o1", {"sale_price": "30000"})
        self.ws.update_row("vehicles", "ex", {"target_otd": "29000"})
        words = export.load_tactics_data()["visit_lines"]
        line = {"category": "price", "label": "Sale price", "amount": 30000}
        request = {"offer_id": "o1", "paperwork": [line]}
        result = analysis.visit_decision(self.ws, ALPHA, request, words)
        self.assertEqual((result["code"], result["push_line"]), ("push", words["push_no_rival"]))
        for hint in ("other", "lower", "31,000", "29,000", "target"):
            self.assertNotIn(hint, result["why"])
        result = analysis.visit_decision(self.ws, ALPHA, {**request, "pushed": True}, words)
        self.assertEqual(result["code"], "your_call")

    def test_a_new_total_hides_the_higher_price_until_its_lines_are_copied(self):
        self.ws.update_row("offers", "o1", {"otd": "31200", "sale_price": "30500", "add_ons": "Tint:700"})
        words = export.load_tactics_data()["visit_lines"]
        result = analysis.visit_decision(self.ws, ALPHA, {"offer_id": "o1", "new_total": 31100}, words)
        self.assertIsNone(result["beat_on_screen"])

    def test_someone_going_lower_makes_the_confirmed_dealer_due_a_counter(self):
        self.message(ALPHA, "in", "2027-03-02", "1")
        self.message(ALPHA, "out", "2027-03-03")
        self.message(BETA, "out", "2027-03-03")
        self.offer(BETA, 29500, date="2027-03-04", round="2")
        self.assertIn("$29,500.00", self.actions(ALPHA)["counter"]["text"])
        self.message(ALPHA, "out", "2027-03-05")
        self.assertEqual(self.actions(ALPHA), {})

    def test_going_lower_later_the_same_day_is_seen_by_the_order_of_the_log(self):
        self.message(ALPHA, "out", "2027-03-04")
        self.message(BETA, "in", "2027-03-04")
        self.offer(BETA, 29500, date="2027-03-04", round="2")
        self.assertIn("counter", self.actions(ALPHA))
        self.message(ALPHA, "out", "2027-03-04")
        self.assertNotIn("counter", self.actions(ALPHA))

    def test_a_dealer_who_is_lowest_without_add_ons_is_not_told_to_beat_a_higher_price(self):
        self.ws.delete_row("offers", "o3")
        self.offer(GAMMA, 30600, add_ons="Paint protection:900")
        self.assertEqual(self.step(GAMMA)["kind"], "ask_itemized")
        with self.assertRaises(ValidationError):
            drafts.new_draft(self.ws, GAMMA, today=TODAY)
        self.offer(GAMMA, 33000, add_ons="Paint protection:900")
        self.assertEqual(self.cited(GAMMA), [(30000.0, "without")])


class ConfirmedLaterTests(RivalTestCase):
    def test_a_confirmation_is_not_taken_for_a_counter_once_the_rival_price_is_cleared_up(self):
        unclear = self.offer(ALPHA, 29000, "", date="2027-03-01")
        self.offer(BETA, 31000, date="2027-03-01")
        self.message(BETA, "out", "2027-03-02", summary="Asked them to confirm the total")
        self.ws.update_row("offers", unclear["id"], {"payment_method": "cash"})
        self.assertIn("$29,000.00", self.actions(BETA)["counter"]["text"])
        self.message(BETA, "out", "2027-03-04", summary="Counter at the lower price")
        self.assertNotIn("counter", self.actions(BETA))


class UndatedOfferTests(RivalTestCase):
    def test_a_request_for_a_price_is_not_a_counter_to_prices_without_a_date(self):
        self.message(BETA, "out", "2027-03-02", summary="Asked for an itemized total")
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.assertIn("counter", self.actions(BETA))
        self.message(ALPHA, "in", "2027-03-04")
        self.message(BETA, "in", "2027-03-04")
        self.assertIn("counter", self.actions(BETA))
        self.message(BETA, "out", "2027-03-05", summary="Sent our number")
        self.assertNotIn("counter", self.actions(BETA))

    def test_an_undated_price_keeps_a_possibly_missed_counter_listed_in_round_three(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.message(BETA, "out", "2027-03-05", "3")
        self.ws.set_setting("rounds.current", 3)
        self.assertIn("counter", self.actions(BETA))


class PurposeTests(RivalTestCase):
    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000, date="2027-03-01")
        self.offer(BETA, 31000, date="2027-03-01")

    def next_output(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["--workspace", str(self.ws.path), "next"])
        return out.getvalue()

    def test_only_a_message_recorded_as_a_counter_is_the_counter(self):
        for purpose in ("other", "price_request", "confirm"):
            self.message(BETA, "out", "2027-03-05", purpose=purpose, summary="Counter at $30,000")
            self.assertIn("counter", self.actions(BETA), purpose)
        self.message(BETA, "in", "2027-03-05", purpose="counter")
        self.assertIn("counter", self.actions(BETA))
        self.message(BETA, "out", "2027-03-05", "3", purpose="counter", summary="Asked to confirm the VIN")
        self.assertNotIn("counter", self.actions(BETA))
        self.assertEqual(self.state()["guessed_counters"], [])

    def test_only_a_message_recorded_as_confirm_is_the_confirmation(self):
        self.message(ALPHA, "out", "2027-03-05", purpose="other")
        self.message(ALPHA, "in", "2027-03-06")
        self.assertIn("confirm_quote", self.actions(ALPHA))
        self.message(ALPHA, "out", "2027-03-06", purpose="confirm")
        self.message(ALPHA, "in", "2027-03-07")
        self.assertNotIn("confirm_quote", self.actions(ALPHA))

    def test_a_message_without_a_purpose_is_guessed_and_next_says_so(self):
        sent = self.message(BETA, "out", "2027-03-05", summary="Wrote back")
        self.assertNotIn("counter", self.actions(BETA))
        self.assertIn(f"Beta counts as countered by a guess from message {sent['id']}", self.next_output())
        self.ws.update_row("messages", sent["id"], {"purpose": "counter"})
        self.assertNotIn("guess", self.next_output())

    def test_a_recorded_counter_must_still_name_the_car_when_two_were_quoted(self):
        self.offer(BETA, 29000, vehicle="lx", date="2027-03-01")
        self.message(BETA, "out", "2027-03-05", purpose="counter", summary="Cited $30,000")
        self.assertIn("counter", self.actions(BETA))
        self.message(BETA, "out", "2027-03-05", purpose="counter", summary="Sportage EX, $30,000")
        self.assertNotIn("counter", self.actions(BETA))

    def test_a_message_file_without_the_column_loads_and_gains_it_on_save(self):
        path = self.ws.table_path("messages")
        path.write_text(
            "id,dealer_id,date,direction,channel,round,subject,summary,mail_id\r\n"
            "m1,beta,2027-03-05,out,email,2,Re: price,Cited our number,77\r\n",
            encoding="utf-8",
        )
        self.assertEqual(self.ws.read_table("messages")[0]["purpose"], "")
        self.assertNotIn("counter", self.actions(BETA))
        self.message(BETA, "in", "2027-03-06")
        first = self.ws.read_table("messages")[0]
        self.assertEqual((first["purpose"], first["subject"], first["mail_id"]), ("", "Re: price", "77"))
        self.assertIn("purpose", path.read_text(encoding="utf-8").splitlines()[0])

    def test_the_cli_sets_a_purpose_and_refuses_an_unknown_one(self):
        add = ["--workspace", str(self.ws.path), "add", "messages", "dealer_id=beta", "direction=out"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([*add, "purpose=counter"]), 0)
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main([*add, "purpose=thanks"]), 2)
        self.assertIn("purpose must be one of", err.getvalue())


class TwoCarTests(RivalTestCase):
    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000, date="2027-03-01")
        self.offer(ALPHA, 28000, vehicle="lx", date="2027-03-01")
        self.offer(BETA, 29000, date="2027-03-01")
        self.offer(GAMMA, 27000, vehicle="lx", date="2027-03-01")

    def counters(self):
        return [a["text"] for a in self.state()["actions"] if a["dealer_id"] == ALPHA]

    def test_each_car_is_countered_with_its_own_price(self):
        ex, lx = self.counters()
        self.assertIn("2027 Kia Sportage EX of $29,000.00", ex)
        self.assertIn("2027 Kia Sportage LX of $27,000.00", lx)
        self.assertIn("$27,000.00 on a 2027 Kia Sportage LX", self.context(ALPHA, vehicle_id="lx")["draft"])
        self.assertTrue(any("also quoted lx" in w for w in self.context(ALPHA)["warnings"]))

    def test_a_counter_on_one_car_leaves_the_other_listed_and_drafted_next(self):
        self.message(ALPHA, "out", "2027-03-05", subject="Re: 2027 Kia Sportage EX out-the-door price")
        (left,) = self.counters()
        self.assertIn("Sportage LX", left)
        self.assertIn("Sportage LX", self.context(ALPHA)["draft"])

    def test_a_counter_naming_a_longer_trim_or_another_year_leaves_this_car_listed(self):
        for vehicle_id, year, trim in (("exl", "2027", "EX-L"), ("old", "2026", "EX")):
            self.ws.add_row(
                "vehicles",
                {"id": vehicle_id, "year": year, "make": "Kia", "model": "Sportage", "trim": trim},
            )
        self.ws.delete_row("offers", "o2")
        for vehicle_id in ("exl", "old"):
            self.offer(ALPHA, 30000, vehicle=vehicle_id, date="2027-03-01")
            self.offer(BETA, 29000, vehicle=vehicle_id, date="2027-03-01")
        for named, left in (("2027 Kia Sportage EX-L", 2), ("2026 Kia Sportage EX", 1)):
            self.message(ALPHA, "out", "2027-03-05", subject=f"Re: {named} out-the-door price")
            counters = self.counters()
            self.assertEqual(len(counters), left)
            self.assertIn("2027 Kia Sportage EX of", counters[0])

    def test_a_dealer_with_one_quote_is_not_countered_by_a_message_about_another_car(self):
        self.message(BETA, "in", "2027-03-01", "1")
        self.offer(GAMMA, 28500, date="2027-03-01")
        self.message(BETA, "out", "2027-03-05", summary="Counter on the 2027 Kia Sportage LX")
        self.assertIn("counter", self.actions(BETA))
        self.message(BETA, "out", "2027-03-06", summary="Counter at the lower price")
        self.assertNotIn("counter", self.actions(BETA))

    def test_the_second_draft_says_the_first_must_be_sent(self):
        first = drafts.new_draft(self.ws, ALPHA, today=TODAY)["path"]
        with self.assertRaises(ValidationError) as caught:
            drafts.new_draft(self.ws, ALPHA, today=TODAY, vehicle_id="lx")
        self.assertIn(f"drafts set {first} status=sent", caught.exception.errors[0])

    def test_unknown_vehicle_is_refused(self):
        with self.assertRaises(ValidationError):
            self.context(ALPHA, vehicle_id="nope")


class MissedCounterTests(RivalTestCase):
    current_round = 3

    def test_a_missed_counter_stays_listed_until_it_is_sent(self):
        self.offer(ALPHA, 30000, date="2027-03-01")
        self.offer(BETA, 45000, date="2027-03-01")
        self.assertEqual(set(self.actions(BETA)), {"counter", "final_bid"})
        self.message(BETA, "out", "2027-03-05", "3")
        for current in (3, 4):
            self.ws.set_setting("rounds.current", current)
            missed = self.actions(BETA)["counter"]
            self.assertEqual(missed["round"], 2)
            self.assertIn("Missed in round 2", missed["text"])
        self.message(BETA, "out", "2027-03-06", "2")
        self.assertNotIn("counter", self.actions(BETA))

    def test_a_final_bid_that_undercuts_a_dealer_is_not_a_missed_counter(self):
        self.offer(ALPHA, 30000, date="2027-03-01")
        self.offer(BETA, 31000, date="2027-03-01")
        self.message(ALPHA, "out", "2027-03-05", "3")
        self.offer(BETA, 29000, date="2027-03-07", round="3")
        self.assertNotIn("counter", self.actions(ALPHA))


class WhoOwesTests(RivalTestCase):
    def owes(self, dealer=ALPHA):
        return self.state()["waiting"].get(dealer)

    def test_the_latest_message_decides(self):
        self.assertIsNone(self.owes())
        self.message(ALPHA, "in", "2027-03-05")
        self.message(ALPHA, "out", "2027-03-02")
        self.assertEqual(self.owes(), {"owes": "buyer", "since": "2027-03-05"})

    def test_same_day_messages_follow_the_log(self):
        self.message(ALPHA, "in", "2027-03-05")
        self.message(ALPHA, "out", "2027-03-05")
        self.assertEqual(self.owes(), {"owes": "dealer", "since": "2027-03-05"})

    def test_an_undated_message_counts_from_its_place_in_the_log(self):
        self.message(ALPHA, "in", "2027-03-05")
        self.message(ALPHA, "out")
        self.assertEqual(self.owes(), {"owes": "dealer", "since": ""})
        self.message(ALPHA, "in", "2027-03-06")
        self.assertEqual(self.owes()["owes"], "buyer")

    def test_a_dealer_who_owes_is_left_alone_until_a_date_is_within_three_days(self):
        self.message(ALPHA, "out", "2027-03-01")
        self.assertEqual(self.actions(ALPHA), {})
        self.ws.set_setting("rounds.due_2", "2027-03-14")
        self.assertEqual(self.actions(ALPHA), {})
        self.ws.set_setting("rounds.due_2", "2027-03-13")
        self.assertIn("ask_itemized", self.actions(ALPHA))
        self.ws.set_setting("rounds.due_2", "")
        self.ws.set_setting("buyer.deadline", "2027-03-12")
        self.assertIn("ask_itemized", self.actions(ALPHA))

    def test_a_new_round_may_be_opened_while_an_older_answer_is_owed(self):
        self.offer(ALPHA, 30000, date="2027-03-01")
        self.message(ALPHA, "out", "2027-03-02", "1")
        self.message(BETA, "out", "2027-03-02", "1")
        self.assertEqual(set(self.actions(ALPHA)), {"confirm_quote"})
        self.assertEqual(set(self.actions(BETA)), {"ask_itemized"})
        self.message(BETA, "out", "2027-03-05", "2")
        self.assertEqual(self.actions(BETA), {})

    def test_follow_up_names_the_date_and_waits_a_day_after_a_message(self):
        self.ws.set_setting("rounds.current", 3)
        self.ws.set_setting("rounds.due_3", "2027-03-12")
        self.message(ALPHA, "out", "2027-03-08", "3")
        self.message(BETA, "out", TODAY.isoformat(), "3")
        self.assertIn("2027-03-12", self.actions(ALPHA)["follow_up"]["text"])
        self.assertEqual(self.actions(BETA), {})

    def test_a_dealer_who_owes_an_answer_still_gets_a_first_counter(self):
        self.offer(ALPHA, 31000, date="2027-03-01")
        self.offer(BETA, 30000, date="2027-03-05")
        self.message(ALPHA, "out", "2027-03-02")
        self.assertEqual(set(self.actions(ALPHA)), {"counter"})

    def test_status_and_next_say_who_owes(self):
        self.message(ALPHA, "out", "2027-03-02")
        self.message(BETA, "in")
        for command in ("status", "next"):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.main(["--workspace", str(self.ws.path), command])
            self.assertIn("They owe the next reply\n  Alpha since 2027-03-02", out.getvalue())
            self.assertIn("You owe the next reply\n  Beta since an undated message", out.getvalue())


class TemplateTests(RivalTestCase):
    def test_older_workspace_templates_still_fill_and_label_a_financed_price(self):
        self.ws.template_path(2).write_text("{{best_otd}} on a comparable vehicle", encoding="utf-8")
        self.ws.template_path("round-2-confirm").unlink()
        self.offer(ALPHA, 29000, "dealer_financing")
        self.offer(BETA, 31000, "dealer_financing")
        self.assertEqual(
            self.context(BETA)["draft"],
            "$29,000.00 (with financing through the dealer who quoted it) on a comparable vehicle",
        )
        self.assertIn("could you confirm", self.context(ALPHA)["draft"])

    def test_round_three_promises_neither_the_sale_nor_an_end_to_negotiating(self):
        self.ws.set_setting("rounds.due_3", "2027-03-25")
        context = self.context(ALPHA, round_number=3)
        self.assertIn("decide which dealer to visit", context["draft"])
        self.assertNotIn("lowest", context["draft"])
        self.assertNotIn("negotiat", context["draft"])
        self.assertEqual(context["warnings"], [])

    def test_a_missing_or_past_due_date_is_flagged(self):
        context = self.context(ALPHA, round_number=3)
        self.assertIn("{{deadline}}", context["draft"])
        self.assertIn("is not set", context["warnings"][0])
        self.ws.set_setting("rounds.due_3", "2027-03-01")
        self.assertIn("has passed", self.context(ALPHA, round_number=3)["warnings"][0])

    def test_the_web_form_text_is_short_and_plain(self):
        text = self.context(ALPHA, round_number=1)["web_form"].strip()
        self.assertRegex(text, r"^[A-Za-z0-9 ,.]+$")
        self.assertLessEqual(text.count("."), 3)
        self.assertLess(len(text), 300)


class VisitFinancingTests(RivalTestCase):
    """What a visit says about financing, and which of a dealer's two prices it goes by."""

    FULL_LINES = {"tax": "2000", "fees": "Doc fee:500"}

    def quote(self, otd, method="cash", dealer=ALPHA, full_lines=False, **fields):
        lines = {"sale_price": str(otd - 2500), **self.FULL_LINES} if full_lines else {}
        return self.offer(dealer, otd, method, **{"date": "2027-03-01", **lines, **fields})

    def brief(self):
        return export.visit_brief(self.ws, ALPHA, TODAY)

    def decide(self, offer, **request):
        words = export.load_tactics_data()["visit_lines"]
        return analysis.visit_decision(self.ws, ALPHA, {"offer_id": offer["id"], **request}, words)

    def delete_offers(self):
        for offer in self.ws.read_table("offers"):
            self.ws.delete_row("offers", offer["id"])

    def test_a_rival_above_their_price_without_financing_is_never_shown(self):
        for full_lines in (True, False):
            for own_kind in ("itemized", ""):
                for method in ("cash", ""):
                    with self.subTest(full_lines=full_lines, own_kind=own_kind, method=method):
                        # Another VIN, so an unstated condition replaces neither quote.
                        self.quote(
                            30500, method, full_lines=full_lines, otd_kind=own_kind, vin="5XYEXAMPLE0000001"
                        )
                        financed = self.quote(
                            31850,
                            "dealer_financing",
                            full_lines=full_lines,
                            vin="5XYEXAMPLE0000002",
                            date="2027-03-02",
                        )
                        self.quote(30900, dealer=BETA)
                        brief = self.brief()
                        self.assertEqual(brief["quote_id"], financed["id"])
                        self.assertFalse(brief["best_competing"]["on_screen"])
                        limits = brief["cheatsheet"].pop("limits")
                        self.assertEqual(limits["beat"], "$30,900")
                        self.assertEqual(brief["cheatsheet"]["beat"], "See my limits")
                        self.assertNotIn("30,900", str(brief["cheatsheet"]))
                        self.assertNotIn("No financing needed", str(brief["cheatsheet"]))
                        result = self.decide(financed)
                        self.assertIsNone(result["beat_on_screen"])
                        self.assertNotIn("30,900", result["push_line"])
                        self.assertEqual(result["limits"]["beat"], 30900)
                        self.delete_offers()

    def test_a_hidden_rival_still_gets_one_push_before_leaving_within_target(self):
        self.ws.update_row("vehicles", "ex", {"target_otd": "31000"})
        self.quote(29200, vin="5XYEXAMPLE0000001")
        financed = self.quote(
            30200, "dealer_financing", full_lines=True, vin="5XYEXAMPLE0000002", date="2027-03-02"
        )
        self.quote(29722, dealer=BETA)
        brief = self.brief()
        self.assertEqual(brief["quote_id"], financed["id"])
        lines = next(o for o in brief["offers"] if o["id"] == financed["id"])["lines"]
        result = self.decide(financed, paperwork=lines)
        self.assertEqual((result["code"], result["word"]), ("push", "PUSH ONCE"))
        self.assertIsNone(result["beat_on_screen"])
        self.assertEqual(result["push_line"], export.load_tactics_data()["visit_lines"]["push_no_rival"])
        shown = str({k: v for k, v in result.items() if k != "limits"})
        for hint in ("29,722", "29722", "478", "other written price"):
            self.assertNotIn(hint, shown)

    def pushed_verdict(self, offer):
        lines = next(o for o in self.brief()["offers"] if o["id"] == offer["id"])["lines"]
        return self.decide(offer, paperwork=lines, pushed=True)

    def test_a_rival_their_own_price_beats_is_my_call_after_the_push(self):
        self.quote(30500, full_lines=True)
        financed = self.quote(31850, "dealer_financing", full_lines=True)
        self.quote(30900, dealer=BETA)
        for target in ("", "31000", "32000"):
            with self.subTest(target=target):
                self.ws.update_row("vehicles", "ex", {"target_otd": target})
                result = self.pushed_verdict(financed)
                self.assertEqual((result["code"], result["why"]), ("your_call", "Look at my limits."))
                self.assertIsNone(result["beat_on_screen"])
                self.assertNotIn("30,900", str({k: v for k, v in result.items() if k != "limits"}))

    def test_a_rival_they_may_be_shown_still_means_leave_after_the_push(self):
        self.quote(31500, full_lines=True)
        financed = self.quote(31850, "dealer_financing", full_lines=True)
        self.quote(30900, dealer=BETA)
        result = self.pushed_verdict(financed)
        self.assertEqual((result["code"], result["beat_on_screen"]), ("no_beat", 30900))

    def test_a_hidden_rival_never_softens_the_walk_away_price_or_the_paperwork(self):
        self.quote(30500, full_lines=True)
        financed = self.quote(31850, "dealer_financing", full_lines=True)
        self.quote(30900, dealer=BETA)
        lines = next(o for o in self.brief()["offers"] if o["id"] == financed["id"])["lines"]
        added = [*lines, {"category": "fee", "label": "Dealer prep", "amount": 100, "extra": True}]
        self.assertEqual(self.decide(financed, paperwork=added, pushed=True)["code"], "mismatch")
        self.ws.update_row("vehicles", "ex", {"walk_away_otd": "31800"})
        self.assertEqual(self.pushed_verdict(financed)["code"], "too_high")

    def test_discounts_counted_twice_come_before_the_push_and_my_call(self):
        self.quote(30500, full_lines=True)
        after_discounts = {"sale_price": "29350", **self.FULL_LINES, "incentives": "Rebate:1000"}
        financed = self.quote(31850, "dealer_financing", **after_discounts)
        self.quote(30600, dealer=BETA)
        self.assertEqual(self.pushed_verdict(financed)["code"], "your_call")
        lines = next(o for o in self.brief()["offers"] if o["id"] == financed["id"])["lines"]
        typed = [{**line, "amount": 29350} if line["category"] == "price" else line for line in lines]
        for pushed in (False, True):
            with self.subTest(pushed=pushed):
                result = self.decide(financed, paperwork=typed, pushed=pushed)
                self.assertEqual((result["code"], result["word"]), ("counted_twice", "DON'T SIGN"))

    def test_a_rival_below_their_price_without_financing_is_shown_with_its_condition(self):
        self.quote(31500)
        financed = self.quote(31850, "dealer_financing")
        self.quote(30900, "outside_loan", dealer=BETA)
        brief = self.brief()
        self.assertEqual(
            (brief["cheatsheet"]["beat"], brief["cheatsheet"]["beat_financing"]),
            ("$30,900", "No financing needed"),
        )
        self.assertIn("no financing needed", self.decide(financed)["push_line"])

    def test_the_visit_opens_on_the_lower_of_two_conditions_in_any_log_order(self):
        cases = (
            ({"otd": 30500}, {"otd": 31850, "method": "dealer_financing"}),
            ({"otd": 29500, "method": "dealer_financing"}, {"otd": 30500}),
            ({"otd": 30500}, {"otd": 30500, "method": "dealer_financing"}),
            ({"otd": 30500}, {"otd": 31000, "method": "dealer_financing", "otd_kind": ""}),
            ({"otd": 29500, "method": "dealer_financing", "otd_kind": ""}, {"otd": 30500}),
            ({"otd": 30500, "otd_kind": ""}, {"otd": 31000, "method": "dealer_financing", "otd_kind": ""}),
            (
                {"otd": 30600, "sale_price": "30000", "add_ons": "Tint:600"},
                {"otd": 30500, "method": "dealer_financing"},
            ),
        )
        for opens_on, other in cases:
            for reverse in (False, True):
                for days in (("01", "01"), ("01", "02"), ("02", "01")):
                    with self.subTest(opens_on=opens_on, other=other, reverse=reverse, days=days):
                        rows = [
                            {**opens_on, "date": f"2027-03-{days[0]}"},
                            {**other, "date": f"2027-03-{days[1]}"},
                        ]
                        added = [self.quote(**row) for row in (reversed(rows) if reverse else rows)]
                        self.assertEqual(self.brief()["quote_id"], added[-1 if reverse else 0]["id"])
                        self.delete_offers()

    def test_a_lower_total_counts_for_the_condition_it_belongs_to(self):
        cash = self.quote(31000)
        self.quote(30800, "dealer_financing", date="2027-03-02")
        self.quote(30500, otd_kind="", date="2027-03-03")
        self.assertEqual(self.brief()["quote_id"], cash["id"])

    def test_the_cheaper_apr_is_compared_with_the_price_without_financing(self):
        both = {"method": "dealer_financing", "round": "2"}
        low = self.quote(30000, apr="4.9", **both)
        self.quote(30900, apr="1.9", **both)
        cash = self.quote(30500, date="2027-03-02")
        self.assertEqual(self.brief()["quote_id"], low["id"])
        self.ws.update_row("offers", cash["id"], {"otd": "29900"})
        self.assertEqual(self.brief()["quote_id"], cash["id"])

    def test_two_conditions_on_two_known_cars_open_on_the_latest(self):
        self.quote(30000, vin="5XYEXAMPLE0000001")
        latest = self.quote(31000, "dealer_financing", vin="5XYEXAMPLE0000002")
        self.assertEqual(self.brief()["quote_id"], latest["id"])

    def test_a_replaced_quote_never_opens_the_visit(self):
        self.quote(29000)
        self.quote(31000, date="2027-03-02")
        financed = self.quote(30500, "dealer_financing", date="2027-03-03")
        self.assertEqual(self.brief()["quote_id"], financed["id"])

    def test_every_price_of_theirs_carries_its_own_condition(self):
        cases = (
            ("cash", "Without their financing", "It doesn't need their financing"),
            ("outside_loan", "Without their financing", "It doesn't need their financing"),
            ("dealer_financing", "With their financing", "It still needs their financing, as quoted"),
            ("", "Financing not said", "I asked whether it needs their financing"),
        )
        for full_lines in (True, False):
            for method, words, check in cases:
                with self.subTest(full_lines=full_lines, method=method):
                    self.quote(31000, method, full_lines=full_lines)
                    brief = self.brief()
                    sheet = brief["cheatsheet"]
                    self.assertEqual(brief["offers"][0]["financing_words"], words)
                    self.assertEqual(sheet["quote_financing"], words)
                    self.assertIn(check, sheet["sign_if"])
                    printed = export.render_brief_text(brief)
                    self.assertIn(f"Their quote: $31,000 ({words[0].lower()}{words[1:]})", printed)
                    self.assertIn(f"[ ] {check}", printed)
                    self.delete_offers()

    def test_a_lower_total_is_not_labeled_with_the_condition_of_the_quote(self):
        self.quote(31000)
        self.quote(30500, "", otd_kind="", date="2027-03-02")
        brief = self.brief()
        sheet = brief["cheatsheet"]
        self.assertEqual(brief["offers"][0]["lower_total"]["financing_words"], "Financing not said")
        self.assertEqual(sheet["quote_financing"], "Without their financing")
        self.assertEqual(sheet["lower_total_financing"], "Financing not said")
        self.assertIn("I asked whether it needs their financing", sheet["sign_if"])
        self.assertIn("Lower total they wrote: $30,500 (financing not said)", export.render_brief_text(brief))

    def test_a_dealer_with_no_quote_gets_no_condition(self):
        sheet = self.brief()["cheatsheet"]
        self.assertEqual((sheet["quote"], sheet["quote_financing"]), ("None yet", ""))

    def test_a_lower_financed_rival_is_only_under_the_limits(self):
        own = self.quote(31000, full_lines=True)
        self.quote(29000, "dealer_financing", dealer=BETA)
        brief = self.brief()
        self.assertIn("Lowest with financing $29,000", export.render_brief_text(brief))
        self.assertEqual(brief["cheatsheet"].pop("limits")["financed_beat"], "$29,000")
        self.assertNotIn("29,000", str(brief["cheatsheet"]))
        lines = [{**line, "extra": False} for line in brief["offers"][0]["lines"]]
        with_rival = self.decide(own, paperwork=lines)
        self.assertEqual(with_rival["limits"].pop("financed_beat"), 29000)
        self.assertNotIn("29000", str(with_rival))
        self.ws.delete_row("offers", "o2")
        without_rival = self.decide(own, paperwork=lines)
        self.assertIsNone(without_rival["limits"].pop("financed_beat"))
        self.assertEqual(with_rival, without_rival)

    def test_a_financed_rival_that_is_not_lower_is_left_out(self):
        own = self.quote(31000)
        self.quote(30800, "dealer_financing", dealer=BETA)
        self.quote(30500, otd_kind="", date="2027-03-02")
        self.assertIsNone(self.decide(own)["limits"]["financed_beat"])
        self.assertEqual(self.brief()["cheatsheet"]["limits"]["financed_beat"], "")


if __name__ == "__main__":
    unittest.main()
