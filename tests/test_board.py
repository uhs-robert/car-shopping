"""What the Offers page shows, when a written total outdates an itemized price, and dealers on hold."""

import io
import unittest
from contextlib import redirect_stdout

from carshop import analysis, cli, drafts, export
from carshop.schema import ValidationError
from tests.test_rivals import ALPHA, BETA, GAMMA, TODAY, RivalTestCase

VIN_A, VIN_B = "5XYEXAMPLE0000001", "5XYEXAMPLE0000002"


class BoardTestCase(RivalTestCase):
    def total(self, dealer, otd, method="cash", **fields):
        return self.offer(dealer, otd, method, **{"otd_kind": "", **fields})

    def rows(self, vehicle="ex"):
        tables = self.state()["board"]["tables"]
        return next((t["rows"] for t in tables if t["vehicle_id"] == vehicle), [])

    def cell(self, condition="without", line=0, row=0):
        return self.rows()[row]["lines"][line]["cells"][condition]

    def output(self, *command):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["--workspace", str(self.ws.path), *command])
        return out.getvalue()

    def prices(self, *args, **kw):
        return [q["otd"] for q in self.cell(*args, **kw)]


class RowTests(BoardTestCase):
    def test_one_row_per_dealer_with_both_conditions_side_by_side(self):
        self.offer(ALPHA, 31000, "cash")
        self.offer(ALPHA, 30000, "dealer_financing")
        (row,) = self.rows()
        (line,) = row["lines"]
        self.assertEqual(self.prices("without"), [31000])
        self.assertEqual(self.prices("with"), [30000])
        self.assertEqual(row["price"], 30000)
        self.assertEqual(line["to_target"], None)

    def test_two_cars_get_a_line_each_and_one_car_takes_the_quote_without_a_vin(self):
        self.offer(ALPHA, 31000, "dealer_financing", vin=VIN_A)
        self.offer(ALPHA, 31500, "cash")
        (line,) = self.rows()[0]["lines"]
        self.assertEqual(self.cell("with")[0]["vin_label"], "VIN ...000001")
        self.assertEqual(self.cell("without")[0]["vin_label"], "no VIN")
        self.offer(ALPHA, 29000, "dealer_financing", vin=VIN_B)
        lines = self.rows()[0]["lines"]
        self.assertEqual([line["price"] for line in lines], [29000, 31000, 31500])

    def test_a_price_with_no_stated_condition_is_never_put_in_without(self):
        self.offer(ALPHA, 31000, "")
        table = self.state()["board"]["tables"][0]
        self.assertTrue(table["has_unconfirmed"])
        self.assertEqual(self.prices("unconfirmed"), [31000])
        self.assertEqual(self.prices("without"), [])

    def test_rows_go_lowest_first_and_a_choice_of_apr_puts_the_lower_on_top(self):
        self.ws.update_row("vehicles", "ex", {"target_otd": "30000"})
        self.offer(ALPHA, 33000)
        same = {"date": "2027-03-01", "round": "2"}
        self.offer(BETA, 32000, "dealer_financing", apr="1.9", **same)
        self.offer(BETA, 31000, "dealer_financing", apr="5.9", **same)
        self.assertEqual([r["dealer_id"] for r in self.rows()], [BETA, ALPHA])
        self.assertEqual(
            [(q["otd"], q["apr"]) for q in self.cell("with")], [(31000, "5.90"), (32000, "1.90")]
        )
        self.assertEqual(self.rows()[0]["lines"][0]["to_target"]["amount"], 1000)

    def test_dealers_without_a_price_are_listed_once_and_replaced_quotes_go_to_history(self):
        old = self.offer(ALPHA, 31000, date="2027-03-01")
        self.offer(ALPHA, 30000, date="2027-03-02")
        advertised = self.ws.add_row(
            "offers", {"dealer_id": BETA, "advertised_price": "29000", "otd_kind": "advertised"}
        )
        board = self.state()["board"]
        self.assertEqual(board["history"], [old["id"]])
        self.assertEqual(
            board["unpriced"],
            [
                {"dealer_id": BETA, "offer_ids": [advertised["id"]]},
                {"dealer_id": GAMMA, "offer_ids": []},
            ],
        )

    def test_offers_with_no_vehicle_get_the_last_table(self):
        self.offer(ALPHA, 29000, vehicle="")
        self.offer(BETA, 31000)
        self.assertEqual([t["vehicle_id"] for t in self.state()["board"]["tables"]], ["ex", ""])

    def test_an_expired_price_is_marked_and_still_cited(self):
        self.offer(ALPHA, 29000, expiry="2027-03-09")
        self.offer(BETA, 31000, expiry=TODAY.isoformat())
        self.assertTrue(self.cell(row=0)[0]["expired"])
        self.assertFalse(self.cell(row=1)[0]["expired"])
        self.assertEqual(self.cited(BETA), [(29000.0, "without")])

    def test_a_spoken_price_in_another_column_does_not_rank_the_dealer(self):
        self.ws.update_row("vehicles", "ex", {"target_otd": "30500"})
        self.offer(ALPHA, 32000, date="2027-03-01")
        self.offer(BETA, 29500, date="2027-03-01")
        for kind in ("estimate", "advertised"):
            with self.subTest(kind):
                note = self.offer(ALPHA, 29000, "", otd_kind=kind, date="2027-03-05")
                self.assertEqual([r["dealer_id"] for r in self.rows()], [BETA, ALPHA])
                line = self.rows()[1]["lines"][0]
                self.assertEqual((line["price"], line["to_target"]["amount"]), (32000, 1500))
                self.ws.delete_row("offers", note["id"])

    def test_a_spoken_price_on_a_second_car_never_leads_the_row(self):
        self.offer(ALPHA, 32000, vin=VIN_A)
        self.offer(ALPHA, 29000, otd_kind="estimate", vin=VIN_B)
        self.offer(BETA, 31000)
        self.assertEqual([r["dealer_id"] for r in self.rows()], [BETA, ALPHA])
        row = self.rows()[1]
        self.assertEqual((row["price"], [line["price"] for line in row["lines"]]), (32000, [32000, 29000]))

    def test_an_offer_with_no_total_is_not_filed_as_replaced(self):
        self.offer(ALPHA, 31000)
        advertised = self.ws.add_row(
            "offers",
            {"dealer_id": ALPHA, "vehicle_id": "lx", "advertised_price": "28000", "otd_kind": "advertised"},
        )
        board = self.state()["board"]
        self.assertEqual(board["history"], [])
        self.assertIn({"dealer_id": ALPHA, "offer_ids": [advertised["id"]]}, board["unpriced"])

    def test_status_and_context_mark_an_expired_price(self):
        self.offer(ALPHA, 29000, expiry="2020-01-31")
        self.offer(BETA, 31000)
        self.assertIn("! Expired 2020-01-31", self.output("status"))
        self.assertIn("expired 2020-01-31", " ".join(self.context(BETA)["warnings"]))
        self.assertEqual(self.cited(BETA), [(29000.0, "without")])


class AfterDiscountPriceTests(BoardTestCase):
    def test_a_price_recorded_after_discounts_has_its_lines(self):
        self.offer(ALPHA, 30000, sale_price="28000", tax="2000", incentives="Rebate:2000")
        self.assertFalse(self.cell()[0]["lines_missing"])


class DealerDiscountTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        lines = {"msrp": "30000", "tax": "2000", "incentives": "Dealer discount:1500"}
        self.offer(ALPHA, 30500, sale_price="30000", **lines)
        self.offer(ALPHA, 29000, "dealer_financing", sale_price="27000", **{**lines, "incentives": ""})

    def test_each_financing_condition_has_its_own_figure(self):
        without, with_theirs = (self.cell(c)[0]["dealer_discount"] for c in ("without", "with"))
        self.assertEqual((without["amount"], without["may_include_rebates"]), (1500, False))
        self.assertEqual((with_theirs["amount"], with_theirs["may_include_rebates"]), (3000, True))

    def test_status_words_the_figure_and_its_marks(self):
        out = self.output("status")
        self.assertIn("dealer discount $1,500 (5.0%), fair", out)
        self.assertIn("[dealer's MSRP, may include rebates]", out)
        self.assertNotIn("off MSRP", out)

    def test_status_says_when_the_dealer_took_nothing_off(self):
        self.offer(BETA, 32000, msrp="30000", sale_price="30000", tax="2000")
        self.assertIn("no dealer discount", self.output("status"))


class NewerTotalTests(BoardTestCase):
    def setUp(self):
        super().setUp()
        self.itemized = self.offer(ALPHA, 30000, date="2027-03-01")
        self.offer(BETA, 31000, date="2027-03-01")

    def outdated(self):
        return next(o for o in self.state()["offers"] if o["id"] == self.itemized["id"])["superseded"]

    def test_a_lower_total_goes_on_top_and_the_itemized_price_stays_cited(self):
        self.total(ALPHA, 29000, date="2027-03-05")
        self.assertEqual(self.prices(), [29000, 30000])
        self.assertTrue(self.cell()[0]["not_itemized"])
        self.assertFalse(self.cell()[1]["outdated"])
        self.assertEqual(self.cited(BETA), [(30000.0, "without")])

    def test_a_higher_total_takes_the_itemized_price_out_of_every_use(self):
        higher = self.total(ALPHA, 30500, date="2027-03-05")
        self.assertEqual(self.prices(), [30500, 30000])
        self.assertTrue(self.cell()[1]["outdated"])
        self.assertEqual(self.rows()[0]["price"], 30500)
        self.assertEqual(self.cited(BETA), [])
        self.assertIn("no longer cited", self.actions(ALPHA)["ask_itemized"]["text"])
        self.assertIsNone(export.visit_brief(self.ws, BETA, TODAY)["best_competing"])
        self.assertEqual(export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"], higher["id"])
        self.ws.set_setting("rounds.current", 4)
        self.assertNotIn("30,000", self.context(BETA)["draft"])

    def test_a_spoken_or_advertised_price_is_only_a_note(self):
        for kind in ("estimate", "advertised"):
            with self.subTest(kind):
                note = self.offer(ALPHA, 30500, otd_kind=kind, date="2027-03-05")
                self.assertEqual(self.prices(), [30000, 30500])
                self.assertEqual(self.cited(BETA), [(30000.0, "without")])
                self.ws.delete_row("offers", note["id"])

    def test_a_spoken_or_advertised_price_never_replaces_a_written_total(self):
        self.total(ALPHA, 29000, date="2027-03-05")
        for kind, method in (("estimate", "cash"), ("advertised", "cash"), ("estimate", "")):
            with self.subTest(kind=kind, method=method):
                note = self.offer(ALPHA, 28000, method, otd_kind=kind, date="2027-03-06")
                condition = "without" if method else "unconfirmed"
                self.assertIn(28000, self.prices(condition))
                self.assertEqual(self.prices()[0], 29000)
                self.assertEqual(self.rows()[0]["price"], 29000)
                self.assertEqual(self.state()["board"]["history"], [])
                self.ws.delete_row("offers", note["id"])
        self.offer(ALPHA, 28500, otd_kind="estimate", date="2027-03-06")
        self.total(ALPHA, 29200, date="2027-03-07")
        self.assertEqual(self.prices(), [29200, 30000])
        self.assertEqual(len(self.state()["board"]["history"]), 2)

    def test_only_the_latest_written_total_decides(self):
        self.total(ALPHA, 30500, date="2027-03-05")
        self.offer(ALPHA, 29500, otd_kind="estimate", date="2027-03-06")
        self.assertTrue(self.outdated())
        self.assertEqual(self.prices(), [30500, 29500, 30000])
        self.total(ALPHA, 29800, date="2027-03-07")
        self.assertFalse(self.outdated())
        self.assertEqual(self.prices(), [29800, 30000])
        self.assertEqual(len(self.state()["board"]["history"]), 2)

    def test_a_lower_total_on_unstated_terms_or_another_car_does_not_revive_the_quote(self):
        self.total(ALPHA, 30500, date="2027-03-05")
        unstated = self.total(ALPHA, 29000, "", date="2027-03-06")
        self.assertTrue(self.outdated())
        self.assertEqual(self.cited(BETA), [])
        self.ws.delete_row("offers", unstated["id"])
        self.total(ALPHA, 29000, date="2027-03-06", vin=VIN_B)
        self.assertTrue(self.outdated())

    def test_a_quote_with_no_vin_raised_on_one_car_stays_withheld(self):
        self.total(ALPHA, 30500, date="2027-03-05", vin=VIN_A)
        for otd, vin in ((29000, VIN_B), (29100, VIN_A), (29200, "")):
            with self.subTest(vin=vin):
                self.total(ALPHA, otd, date="2027-03-06", vin=vin)
                self.assertTrue(self.outdated())

    def test_a_car_with_a_raised_total_keeps_its_next_action(self):
        self.offer(ALPHA, 30000, vehicle="lx", date="2027-03-01")
        self.total(ALPHA, 30500, date="2027-03-05")
        self.assertIn("Sportage EX", self.actions(ALPHA)["ask_itemized"]["text"])

    def test_a_raised_cash_total_is_asked_for_beside_a_standing_financed_quote(self):
        self.offer(ALPHA, 29900, "dealer_financing", date="2027-03-01")
        self.total(ALPHA, 30500, date="2027-03-05")
        self.assertIn("Sportage EX", self.actions(ALPHA)["ask_itemized"]["text"])

    def quote_at_the_visit(self):
        return export.visit_brief(self.ws, ALPHA, TODAY)["quote_id"]

    def test_the_visit_uses_the_total_that_still_stands(self):
        self.total(ALPHA, 30500, date="2027-03-05")
        for method, vin in (("cash", ""), ("", "")):
            with self.subTest(method=method, vin=vin):
                lower = self.total(ALPHA, 29000, method, date="2027-03-06", vin=vin)
                self.ws.update_row("offers", self.itemized["id"], {"vin": VIN_A})
                self.assertEqual(self.quote_at_the_visit(), lower["id"])
                self.ws.delete_row("offers", lower["id"])

    def test_a_replaced_total_is_history_not_a_price(self):
        higher = self.total(ALPHA, 30500, date="2027-03-05")
        self.total(ALPHA, 29000, "", date="2027-03-06")
        self.assertEqual(self.prices(), [30000])
        self.assertTrue(self.cell()[0]["outdated"])
        self.assertEqual(self.prices("unconfirmed"), [29000])
        self.assertIn(higher["id"], self.state()["board"]["history"])

    def test_a_total_replaced_by_a_quote_on_the_other_condition_is_dropped(self):
        financed = self.offer(GAMMA, 30000, "dealer_financing", date="2027-03-01")
        higher = self.total(GAMMA, 30500, "", date="2027-03-05")
        self.offer(GAMMA, 31000, "cash", date="2027-03-06")
        row = next(r for r in self.rows() if r["dealer_id"] == GAMMA)
        self.assertEqual(row["price"], 31000)
        self.assertIn(higher["id"], self.state()["board"]["history"])
        self.assertTrue(next(o for o in self.state()["offers"] if o["id"] == financed["id"])["superseded"])
        self.assertNotIn("no longer cited", str(self.actions(GAMMA)))

    def test_a_quote_for_another_car_does_not_cover_an_outdated_one(self):
        self.offer(GAMMA, 30000, vin=VIN_A, date="2027-03-01")
        self.offer(GAMMA, 30100, vin=VIN_B, date="2027-03-01")
        self.total(GAMMA, 30500, vin=VIN_A, date="2027-03-05")
        self.assertIn("no longer cited", self.actions(GAMMA)["ask_itemized"]["text"])

    def test_an_earlier_total_or_one_on_other_terms_changes_nothing(self):
        self.total(ALPHA, 30500, date="2027-02-01")
        self.total(ALPHA, 30600, "dealer_financing", date="2027-03-05")
        self.total(ALPHA, 30700, vehicle="lx", date="2027-03-05")
        self.assertFalse(self.outdated())


class OwnTotalTests(BoardTestCase):
    """A dealer's own standing written total limits what they are asked to beat, confirm or honor."""

    def setUp(self):
        super().setUp()
        self.itemized = self.offer(ALPHA, 31000, vin=VIN_A, date="2027-03-01")
        self.rival = self.offer(BETA, 30000, date="2027-03-01")

    def own(self, dealer=ALPHA):
        step = self.step(dealer)
        return step["kind"], [o["otd_number"] for o in step["cite"]], (step["own"] or {}).get("otd_number")

    def shown_at_the_visit(self):
        brief = export.visit_brief(self.ws, ALPHA, TODAY)
        lower = next(o for o in brief["offers"] if o["id"] == brief["quote_id"])["lower_total"]
        return brief["quote_id"], lower and lower["otd"]

    def test_a_total_at_or_below_the_best_rival_is_itemized_instead_of_countered(self):
        for otd in (29000, 30000):
            with self.subTest(otd):
                total = self.total(ALPHA, otd, vin=VIN_A, date="2027-03-05")
                self.assertEqual(self.own(), ("ask_itemized", [], otd))
                self.assertEqual(set(self.actions(ALPHA)), {"ask_itemized"})
                text = self.actions(ALPHA)["ask_itemized"]["text"]
                self.assertIn(f"${otd:,}.00", text)
                self.assertNotIn("31,000", text)
                self.ws.delete_row("offers", total["id"])

    def test_a_total_above_the_rival_is_countered_and_never_cited_to_others(self):
        self.total(ALPHA, 30500, vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.own(), ("counter", [30000], None))
        self.offer(GAMMA, 33000)
        self.ws.update_row("offers", self.rival["id"], {"otd": "32000"})
        self.assertEqual(self.cited(GAMMA), [(31000.0, "without")])

    def test_the_draft_asks_for_the_breakdown_and_names_no_other_price(self):
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        context = self.context(ALPHA)
        created = drafts.new_draft(self.ws, ALPHA, today=TODAY)
        for text in (context["draft"], created["body"]):
            self.assertIn("$29,000.00", text)
            self.assertIn(VIN_A, text)
            for hint in ("31,000", "30,000", "beat", "lowest", "{{"):
                self.assertNotIn(hint, text)
        self.assertEqual(context["cite"], [])

    def test_round_four_holds_the_dealer_to_the_total(self):
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        for method in ("cash", ""):
            with self.subTest(method=method):
                self.ws.update_row("offers", "o3", {"payment_method": method})
                context = self.context(ALPHA, round_number=4)
                self.assertEqual([c["otd"] for c in context["cite"]], [29000.0])
                self.assertIn("$29,000.00", context["draft"])
                self.assertNotIn("31,000", context["draft"])
                self.assertNotIn("itemized", context["values"]["cited_offers"])
                self.assertNotIn("( financing", context["draft"])

    def test_prices_with_and_without_their_financing_stay_apart(self):
        financed = self.total(ALPHA, 29000, "dealer_financing", date="2027-03-05")
        self.assertEqual(self.own()[:2], ("counter", [30000]))
        self.assertEqual(self.shown_at_the_visit(), (financed["id"], None))
        self.assertIsNone(self.limit_of(self.itemized))
        self.offer(GAMMA, 29500, "dealer_financing", date="2027-03-01")
        self.assertEqual(self.own()[:2], ("counter", [30000]))

    def test_a_total_with_no_stated_condition_limits_both(self):
        self.offer(ALPHA, 30900, "dealer_financing", vin=VIN_A, date="2027-03-01")
        self.offer(GAMMA, 29500, "dealer_financing", date="2027-03-01")
        self.assertEqual(self.own()[1], [30000, 29500])
        self.total(ALPHA, 29200, "", vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], 29200))
        self.assertIn("financing", self.actions(ALPHA)["ask_itemized"]["text"])

    def test_a_total_replaces_the_question_about_a_higher_unclear_quote(self):
        self.ws.update_row("offers", self.itemized["id"], {"payment_method": ""})
        self.total(ALPHA, 29000, "", vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], 29000))
        self.assertNotIn("31,000", str(self.actions(ALPHA)))
        self.assertFalse([w for w in self.context(ALPHA)["warnings"] if "31,000" in w])

    def test_only_a_standing_written_total_counts(self):
        for kind in ("estimate", "advertised"):
            offer = self.offer(ALPHA, 29000, otd_kind=kind, date="2027-03-05")
            self.assertEqual(self.own()[:2], ("counter", [30000]), kind)
            self.ws.delete_row("offers", offer["id"])
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        self.total(ALPHA, 30800, vin=VIN_A, date="2027-03-06")
        self.assertEqual(self.own()[:2], ("counter", [30000]))
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], 30800))
        self.offer(ALPHA, 30900, vin=VIN_A, date="2027-03-07")
        self.assertEqual(self.shown_at_the_visit()[1], None)

    def test_the_lower_of_two_apr_versions_counts(self):
        self.ws.update_row("offers", self.itemized["id"], {"payment_method": "dealer_financing"})
        self.ws.update_row("offers", self.rival["id"], {"payment_method": "dealer_financing"})
        for apr, otd in (("4.9", 29000), ("1.9", 30500)):
            self.total(ALPHA, otd, "dealer_financing", apr=apr, date="2027-03-05", round="2")
        self.assertEqual(self.own(), ("ask_itemized", [], 29000))
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], 29000))

    def test_the_lowest_total_of_two_cars_of_one_model_counts(self):
        self.offer(ALPHA, 31500, vin=VIN_B, date="2027-03-01")
        self.total(ALPHA, 29000, vin=VIN_B, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], 29000))
        self.assertIn(VIN_B, self.context(ALPHA)["draft"])

    def test_a_total_with_no_vehicle_counts_unless_its_vin_is_another_model(self):
        self.total(ALPHA, 29000, vehicle="", date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], 29000))
        self.assertIn("o3", self.actions(ALPHA)["ask_itemized"]["text"])
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], 29000))
        self.offer(ALPHA, 29900, vehicle="lx", vin=VIN_B, date="2027-03-01")
        self.ws.update_row("offers", "o3", {"vin": VIN_B})
        self.assertEqual(self.own()[:2], ("counter", [30000]))

    def test_a_quote_with_no_vehicle_is_limited_by_a_total_on_any_car_it_may_be(self):
        self.total(ALPHA, 29000, vehicle="lx", date="2027-03-05")
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], None))
        self.ws.update_row("offers", self.itemized["id"], {"vehicle_id": ""})
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], 29000))
        self.assertFalse(export.visit_brief(self.ws, ALPHA, TODAY)["best_competing"]["on_screen"])
        words = export.load_tactics_data()["visit_lines"]
        result = analysis.visit_decision(self.ws, ALPHA, {"offer_id": self.itemized["id"]}, words)
        self.assertIsNone(result["beat_on_screen"])

    def test_a_total_on_another_vin_never_limits_the_visit(self):
        total = self.total(ALPHA, 29000, vin=VIN_B, date="2027-03-05")
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], None))
        self.assertEqual(self.own(), ("ask_itemized", [], 29000), "counters still go by the lowest")
        self.ws.update_row("offers", total["id"], {"vin": ""})
        self.assertEqual(self.shown_at_the_visit(), (self.itemized["id"], 29000))

    def limit_of(self, offer):
        offers = export.visit_brief(self.ws, ALPHA, TODAY)["offers"]
        lower = next(o for o in offers if o["id"] == offer["id"])["lower_total"]
        return lower and lower["otd"]

    def test_one_apr_version_does_not_limit_the_other_at_the_visit(self):
        quoted = {"apr": "1.9", "payment_method": "dealer_financing"}
        self.ws.update_row("offers", self.itemized["id"], quoted)
        sent = {"method": "dealer_financing", "vin": VIN_A, "date": "2027-03-05", "round": "2"}
        self.total(ALPHA, 29000, apr="4.9", **sent)
        dearer = self.total(ALPHA, 30500, apr="1.9", **sent)
        self.assertEqual(self.limit_of(dearer), None)
        self.assertEqual(self.limit_of(self.itemized), 30500)
        self.ws.update_row("offers", self.itemized["id"], {"apr": ""})
        self.assertEqual(self.limit_of(self.itemized), 29000)
        self.ws.delete_row("offers", dearer["id"])
        self.ws.update_row("offers", self.itemized["id"], {"apr": "1.9"})
        self.assertEqual(self.limit_of(self.itemized), 29000, "a later total for one rate still limits")

    def requests(self, dealer=ALPHA):
        return [
            a["text"]
            for a in self.state()["actions"]
            if a["dealer_id"] == dealer and a["kind"] == "ask_itemized"
        ]

    def test_a_raised_total_beside_a_counter_forbids_no_citing(self):
        self.offer(ALPHA, 31500, vin=VIN_B, date="2027-03-01")
        self.total(ALPHA, 32000, vin=VIN_A, date="2027-03-05")
        self.assertIn("$30,000.00", self.actions(ALPHA)["counter"]["text"])
        (request,) = self.requests()
        self.assertIn("no longer cited", request)
        for wrong in ("Cite no other price", "32,000"):
            self.assertNotIn(wrong, request)

    def test_next_names_the_total_the_draft_names(self):
        self.total(ALPHA, 32000, vin=VIN_A, date="2027-03-05")
        self.total(ALPHA, 30500, vin=VIN_B, date="2027-03-05")
        (request,) = self.requests()
        self.assertIn("$30,500.00", request)
        self.assertNotIn("32,000", request)
        self.assertIn("$30,500.00", self.context(ALPHA)["draft"])

    def test_totals_on_both_conditions_get_a_request_each(self):
        self.total(ALPHA, 34000, vin=VIN_A, date="2027-03-05")
        self.total(ALPHA, 30500, "dealer_financing", vin=VIN_A, date="2027-03-05")
        requests = self.requests()
        self.assertEqual(len(requests), 2)
        cash = next(r for r in requests if "$34,000.00" in r)
        financed = next(r for r in requests if "$30,500.00" in r)
        self.assertIn("no longer cited", cash)
        self.assertIn("without their financing", cash)
        self.assertIn("with their financing", financed)
        context = self.context(ALPHA)
        self.assertIn("$30,500.00", context["draft"])
        self.assertTrue(any("$34,000.00" in w for w in context["warnings"]))

    def test_a_total_not_below_the_quote_without_its_add_ons_is_not_asked_for(self):
        self.ws.update_row("offers", self.itemized["id"], {"otd": "32000", "add_ons": "Tint:2000"})
        self.ws.update_row("offers", self.rival["id"], {"otd": "33000"})
        total = self.total(ALPHA, 31500, vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], None))
        (request,) = self.requests()
        self.assertIn("without add-ons", request)
        self.assertNotIn("31,500", request)
        self.assertNotIn("31,500", self.context(ALPHA, round_number=4)["draft"])
        with self.assertRaises(ValidationError):
            drafts.new_draft(self.ws, ALPHA, today=TODAY)
        self.ws.update_row("offers", self.itemized["id"], {"payment_method": ""})
        self.assertEqual(self.own(), ("ask_itemized", [], None), "nor is the higher quote confirmed")
        self.ws.update_row("offers", total["id"], {"otd": "29500"})
        self.assertEqual(self.own(), ("ask_itemized", [], 29500))

    def test_a_quote_above_their_total_is_not_confirmed_when_add_ons_hide_the_total(self):
        self.ws.update_row("offers", self.rival["id"], {"otd": "33000"})
        self.offer(ALPHA, 32000, vin=VIN_B, add_ons="Tint:2000", date="2027-03-01")
        self.total(ALPHA, 30500, vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], None))
        self.assertEqual(self.context(ALPHA, round_number=4)["cite"], [])

    def test_a_total_is_asked_for_beside_a_lower_quote_on_the_other_condition(self):
        self.ws.update_row("offers", self.rival["id"], {"otd": "33000"})
        for quoted, written in (("dealer_financing", "cash"), ("cash", "dealer_financing")):
            with self.subTest(written=written):
                self.ws.update_row("offers", self.itemized["id"], {"payment_method": written})
                lower = self.offer(ALPHA, 29000, quoted, vin=VIN_A, date="2027-03-01")
                total = self.total(ALPHA, 30500, written, vin=VIN_A, date="2027-03-05")
                self.assertEqual(self.own(), ("ask_itemized", [], 30500))
                (request,) = self.requests()
                self.assertIn("$30,500.00", request)
                self.assertIn("$30,500.00", self.context(ALPHA)["draft"])
                held_to = self.context(ALPHA, round_number=4)["cite"]
                self.assertEqual([c["otd"] for c in held_to], [29000.0])
                for offer in (lower, total):
                    self.ws.delete_row("offers", offer["id"])

    def test_round_four_names_no_price_above_a_lower_one_they_wrote(self):
        self.ws.update_row("offers", self.rival["id"], {"otd": "35000"})
        self.ws.update_row("offers", self.itemized["id"], {"otd": "30000", "add_ons": "Tint:1000"})
        self.total(ALPHA, 29500, vin=VIN_A, date="2027-03-05")
        for kind in ("", "itemized"):
            with self.subTest(kind=kind):
                dearer = self.offer(
                    ALPHA, 32500, "dealer_financing", vin=VIN_A, otd_kind=kind, date="2027-03-05"
                )
                context = self.context(ALPHA, round_number=4)
                self.assertEqual(context["cite"], [])
                self.assertNotIn("32,500", context["draft"])
                self.ws.delete_row("offers", dearer["id"])

    def test_round_four_names_no_total_above_a_quote_with_add_ons(self):
        self.ws.update_row("offers", self.rival["id"], {"otd": "35000"})
        self.ws.update_row("offers", self.itemized["id"], {"otd": "30000", "add_ons": "Tint:1000"})
        self.total(ALPHA, 32500, "dealer_financing", vin=VIN_A, date="2027-03-05")
        self.assertEqual(self.context(ALPHA, round_number=4)["cite"], [])

    def test_a_raised_price_on_no_named_vehicle_names_no_total_above_a_lower_one(self):
        self.offer(GAMMA, 29500, vehicle="", vin=VIN_A, date="2027-03-01")
        self.total(GAMMA, 30000, vehicle="", vin=VIN_A, date="2027-03-05")
        self.assertIn("$30,000.00", str(self.requests(GAMMA)))
        self.total(GAMMA, 29600, vin=VIN_B, date="2027-03-05")
        self.assertNotIn("30,000", str(self.requests(GAMMA)))
        self.assertIn("$29,600.00", str(self.requests(GAMMA)))

    def test_a_dearer_total_with_no_stated_condition_is_never_named(self):
        self.ws.update_row("offers", self.rival["id"], {"otd": "35000"})
        self.ws.update_row("offers", self.itemized["id"], {"otd": "30000", "add_ons": "Tint:2000"})
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        self.total(ALPHA, 32000, "", vin=VIN_B, date="2027-03-05")
        self.assertEqual(self.own(), ("ask_itemized", [], None))
        (request,) = self.requests()
        self.assertIn("without add-ons", request)
        self.assertNotIn("32,000", request)
        for number in (2, 4):
            self.assertNotIn("32,000", self.context(ALPHA, round_number=number)["draft"])

    def test_a_total_on_the_vin_of_another_model_is_asked_for_on_that_model(self):
        self.offer(GAMMA, 30000, date="2027-03-01")
        self.offer(GAMMA, 28000, vehicle="lx", vin=VIN_B, otd_kind="estimate", date="2027-03-01")
        self.total(GAMMA, 30500, vehicle="", vin=VIN_B, date="2027-03-05")
        (request,) = self.requests(GAMMA)
        self.assertIn("Sportage LX", request)
        self.assertIn("$30,500.00", request)

    def test_a_dealer_with_only_totals_gets_a_request_per_car(self):
        self.total(GAMMA, 29500, date="2027-03-05")
        self.total(GAMMA, 27000, vehicle="lx", date="2027-03-05")
        lx, ex = self.requests(GAMMA)
        self.assertTrue("$29,500.00" in ex and "Sportage EX" in ex, ex)
        self.assertTrue("$27,000.00" in lx and "Sportage LX" in lx, lx)
        self.assertIn("$27,000.00", self.context(GAMMA)["draft"])

    def test_an_expired_total_still_counts_and_is_called_expired(self):
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05", expiry="2027-03-08")
        self.assertEqual(self.own(), ("ask_itemized", [], 29000))
        self.assertIn("expired 2027-03-08", self.actions(ALPHA)["ask_itemized"]["text"])
        for number in (2, 4):
            warnings = self.context(ALPHA, round_number=number)["warnings"]
            self.assertTrue(any("expired 2027-03-08" in w for w in warnings), number)
        sheet = export.visit_brief(self.ws, ALPHA, TODAY)["cheatsheet"]
        self.assertIn("2027-03-08", sheet["limits"]["expired_note"])

    def test_a_dealer_with_only_a_total_is_asked_to_itemize_it(self):
        self.total(GAMMA, 29500, date="2027-03-05", expiry="2027-03-08")
        text = self.actions(GAMMA)["ask_itemized"]["text"]
        self.assertIn("$29,500.00", text)
        self.assertIn("expired 2027-03-08", text)
        self.assertIn("$29,500.00", drafts.new_draft(self.ws, GAMMA, today=TODAY)["body"])

    def test_a_held_dealer_with_a_lower_total_gets_no_message(self):
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        self.ws.update_row("dealers", ALPHA, {"hold_until": "2027-03-20"})
        self.assertEqual(self.actions(ALPHA), {})

    def test_the_sheet_names_both_and_hides_a_rival_price_above_the_total(self):
        self.ws.update_row("offers", self.itemized["id"], {"sale_price": "31000"})
        self.total(ALPHA, 29000, vin=VIN_A, date="2027-03-05")
        brief = export.visit_brief(self.ws, ALPHA, TODAY)
        self.assertFalse(brief["best_competing"]["on_screen"])
        text = export.render_brief_text(brief)
        above_the_fold = text.split("fold back")[0]
        for part in (
            "Their quote: $31,000",
            "Lower total they wrote: $29,000",
            "The total is $29,000 or less",
        ):
            self.assertIn(part, above_the_fold)
        self.assertNotIn("30,000", above_the_fold)


class HoldTests(BoardTestCase):
    def hold(self, until):
        self.ws.update_row("dealers", ALPHA, {"hold_until": until})

    def test_a_held_dealer_is_off_the_list_and_gets_no_message_through_the_date(self):
        self.offer(ALPHA, 31000, date="2027-03-01")
        self.offer(BETA, 30000, date="2027-03-01")
        self.message(ALPHA, "in", "2027-03-05")
        for until, held in (("2027-03-09", False), (TODAY.isoformat(), True), ("2027-03-11", True)):
            with self.subTest(until):
                self.hold(until)
                self.assertEqual(ALPHA not in self.state()["waiting"], held)
                self.assertEqual("counter" not in self.actions(ALPHA), held)
                row = next(r for r in self.rows() if r["dealer_id"] == ALPHA)
                self.assertEqual(row["hold_until"], until if held else "")

    def test_a_hold_keeps_what_they_owe_and_the_vehicle_question(self):
        offer = self.offer(ALPHA, 31000, vehicle="")
        self.message(ALPHA, "out", "2027-03-05")
        self.hold("2027-03-20")
        self.assertEqual(self.state()["waiting"][ALPHA]["owes"], "dealer")
        self.assertIn(offer["id"], self.actions(ALPHA)["set_vehicle"]["text"])

    def test_next_and_status_name_each_held_dealer(self):
        self.offer(ALPHA, 31000)
        self.hold("2099-01-31")
        for command in ("next", "status"):
            self.assertIn("Alpha: on hold until 2099-01-31; no message suggested", self.output(command))
        self.assertEqual(self.state()["holds"], [{"dealer_id": ALPHA, "until": "2099-01-31"}])


class LoanTests(BoardTestCase):
    SENTENCE = "Interest about $2,097 if paid off after 24 months, real total about $32,097."

    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000, "dealer_financing", apr="7", term_months="60")
        self.offer(ALPHA, 31000, "cash")

    def test_only_the_price_with_their_financing_shows_a_loan(self):
        self.ws.set_setting("payment_plan.down_payment", "12000")
        self.ws.set_setting("payment_plan.payoff_months", "24")
        self.assertEqual(self.cell("with")[0]["loan_sentences"][1], self.SENTENCE)
        self.assertEqual(self.cell("without")[0]["loan_sentences"], [])
        status = self.output("status")
        self.assertEqual(status.count("7% for 60 months."), 1)
        self.assertIn(self.SENTENCE, status)

    def test_without_the_settings_the_terms_still_show(self):
        terms = ["7% for 60 months.", "Not confirmed: minimum financed, early payoff."]
        self.assertEqual(self.cell("with")[0]["loan_sentences"], terms)
        self.assertIn(" ".join(terms), self.output("status"))


class OlderWorkspaceTests(BoardTestCase):
    def test_files_without_the_new_columns_load_and_gain_them_on_save(self):
        self.offer(ALPHA, 31000)
        columns = (
            ("offers", "expiry"),
            ("offers", "min_financed"),
            ("offers", "payoff_after_months"),
            ("dealers", "hold_until"),
        )
        for table, column in columns:
            path = self.ws.table_path(table)
            header, *rows = path.read_text(encoding="utf-8").splitlines()
            at = header.split(",").index(column)
            cut = [",".join(c for i, c in enumerate(line.split(",")) if i != at) for line in (header, *rows)]
            path.write_text("\n".join(cut) + "\n", encoding="utf-8")
        self.assertEqual(self.state()["offers"][0]["expiry"], "")
        self.assertFalse(self.state()["dealers"][0]["on_hold"])
        self.ws.update_row("dealers", ALPHA, {"hold_until": "2027-03-20"})
        self.ws.update_row("offers", self.ws.read_table("offers")[0]["id"], {"expiry": "2027-04-01"})
        self.assertEqual(analysis.build_state(self.ws, TODAY)["offers"][0]["expiry"], "2027-04-01")


if __name__ == "__main__":
    unittest.main()
