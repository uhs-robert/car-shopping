import csv
import io
import tempfile
import tomllib
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path

from carshop import analysis, cli, draft, export, schema
from carshop.schema import TABLES, ValidationError
from carshop.workspace import DEFAULT_TEMPLATES, SAMPLE_WORKSPACE, Workspace, dumps_toml

TODAY = date(2026, 12, 21)
PREFS = {"payment_methods": ["cash", "dealer_financing"], "exclude_add_ons": "yes"}


def make_ws(tmp: str, sample: bool = True) -> Workspace:
    ws = Workspace(Path(tmp) / "ws")
    ws.init(sample=sample)
    return ws


class ValidationTests(unittest.TestCase):
    def test_money_and_required_and_choice_errors_are_all_reported(self):
        with self.assertRaises(ValidationError) as ctx:
            schema.validate_row("offers", {"otd": "abc", "otd_kind": "bogus", "round": "7"})
        text = " ".join(ctx.exception.errors)
        self.assertIn("dealer_id is required", text)
        self.assertIn("not a number", text)
        self.assertIn("otd_kind must be one of", text)
        self.assertIn("round must be 1, 2, 3 or 4", text)

    def test_normalizes_money_dates_and_yes_no(self):
        row = schema.validate_row(
            "offers",
            {"id": "x", "dealer_id": "d", "otd": "$31,234.5", "date": "2026-01-02", "buyers_order": "Y"},
        )
        self.assertEqual((row["otd"], row["buyers_order"]), ("31234.50", "yes"))

    def test_fee_entries_need_amounts(self):
        with self.assertRaises(ValidationError):
            schema.validate_row("offers", {"id": "x", "dealer_id": "d", "fees": "Doc fee"})

    def test_unknown_reference_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            with self.assertRaises(ValidationError):
                ws.add_row("offers", {"dealer_id": "nope"})

    def test_config_values_typed(self):
        self.assertEqual(schema.validate_config_value("rounds", "current", "2"), 2)
        with self.assertRaises(ValidationError):
            schema.validate_config_value("rounds", "current", "5")
        with self.assertRaises(ValidationError):
            schema.validate_config_value("preferences", "payment_methods", "barter")
        self.assertEqual(
            schema.validate_config_value("preferences", "payment_methods", "cash, outside_loan"),
            ["cash", "outside_loan"],
        )


class LoanTermsTests(unittest.TestCase):
    PLAN = {"down_payment": "12000", "payoff_months": 24}

    def terms(self, plan=None, **offer):
        offer = {"otd": "31000", "apr": "7", "term_months": "60", **offer}
        return analysis.loan_terms(offer, self.PLAN if plan is None else plan)

    def estimate(self, plan=None, **offer):
        return self.terms(plan, **offer)["estimate"]

    def test_interest_and_real_total_under_the_plan(self):
        estimate = self.estimate()
        self.assertEqual(
            (estimate["borrowed"], estimate["payoff_month"], estimate["interest"], estimate["real_total"]),
            (19000, 24, 2214, 33214),
        )

    def test_the_minimum_raises_what_is_borrowed_but_never_above_the_total(self):
        self.assertEqual(self.estimate(min_financed="25000")["borrowed"], 25000)
        self.assertEqual(self.estimate(min_financed="5000")["borrowed"], 19000)
        over = self.estimate(min_financed="40000")
        self.assertEqual((over["borrowed"], over["min_above_total"]), (31000, True))

    def test_the_payoff_month_waits_for_the_dealer_and_stops_at_the_term(self):
        self.assertEqual(self.estimate(payoff_after_months="36")["payoff_month"], 36)
        self.assertEqual(self.estimate(payoff_after_months="6")["payoff_month"], 24)
        self.assertEqual(self.estimate(payoff_after_months="90")["payoff_month"], 60)
        self.assertEqual(self.estimate({**self.PLAN, "payoff_months": 90})["payoff_month"], 60)

    def test_recorded_zeroes_are_answers(self):
        free = self.estimate(apr="0")
        self.assertEqual((free["interest"], free["real_total"]), (0, 31000))
        self.assertEqual(self.estimate({"down_payment": "0", "payoff_months": 24})["borrowed"], 31000)
        self.assertEqual(self.estimate({**self.PLAN, "payoff_months": 0})["interest"], 0)
        self.assertEqual(self.terms(min_financed="0", payoff_after_months="0")["not_confirmed"], [])

    def test_a_down_payment_at_or_above_the_total_borrows_only_the_minimum(self):
        for down in ("31000", "35000"):
            with self.subTest(down):
                plan = {**self.PLAN, "down_payment": down}
                self.assertEqual((self.estimate(plan)["borrowed"], self.estimate(plan)["interest"]), (0, 0))
                self.assertEqual(self.estimate(plan, min_financed="15000")["interest"], 1748)

    def test_no_estimate_without_apr_length_total_and_both_settings(self):
        for offer in ({"apr": ""}, {"term_months": ""}, {"term_months": "0"}, {"otd": ""}):
            with self.subTest(offer):
                self.assertIsNone(self.estimate(**offer))
        for missing in ("down_payment", "payoff_months"):
            with self.subTest(missing):
                self.assertIsNone(self.estimate({**self.PLAN, missing: ""}))

    def test_words(self):
        def words(plan=None, **offer):
            return " ".join(analysis.loan_sentences(self.terms(plan, **offer)))

        self.assertEqual(
            words(),
            "7% for 60 months. Interest about $2,214 if paid off after 24 months, "
            "real total about $33,214. Not confirmed: minimum financed, early payoff.",
        )
        self.assertEqual(
            words({}, apr="", term_months="", min_financed="15000", payoff_after_months="1"),
            "APR and length not recorded, $15,000 minimum financed, early payoff after 1 month.",
        )
        self.assertEqual(
            words({}, apr="", min_financed="0", payoff_after_months="0"),
            "APR not recorded, 60 months, no minimum financed, early payoff any time.",
        )
        self.assertIn("7%, length not recorded.", words(term_months=""))
        self.assertIn("if paid off right away", words({**self.PLAN, "payoff_months": 0}))
        self.assertIn("$0 with nothing to borrow", words({**self.PLAN, "down_payment": "31000"}))
        self.assertIn("only the total is counted", words(min_financed="40000"))
        self.assertIn("Early payoff fee not included.", words(prepayment_penalty="yes"))
        self.assertNotIn("fee not included", words({}, prepayment_penalty="yes"))

    def test_negative_figures_are_refused(self):
        for name in ("min_financed", "payoff_after_months"):
            with self.subTest(name), self.assertRaises(ValidationError):
                schema.validate_row("offers", {"id": "x", "dealer_id": "d", name: "-1"}, {"d"}, set())
        for key in ("down_payment", "payoff_months"):
            with self.subTest(key):
                with self.assertRaises(ValidationError):
                    schema.validate_config_value("payment_plan", key, "-1")
                self.assertEqual(schema.validate_config_value("payment_plan", key, ""), "")
        self.assertEqual(schema.validate_config_value("payment_plan", "down_payment", "$12,000"), "12000")
        self.assertEqual(schema.validate_config_value("payment_plan", "payoff_months", "24"), 24)


class StorageTests(unittest.TestCase):
    def test_toml_round_trip_with_tricky_strings(self):
        data = {
            "buyer": {"first_name": 'Sam "S" \\ Lee', "n": 3, "on": True},
            "list": {"xs": ["a", "b"]},
            "vehicles": [{"id": "v1", "target_otd": 30000.5}],
        }
        self.assertEqual(tomllib.loads(dumps_toml(data)), data)

    def test_csv_round_trip_preserves_commas_quotes_and_column_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            ws.add_row("dealers", {"name": 'A, "B" Motors'})
            self.assertEqual(ws.read_table("dealers")[0]["name"], 'A, "B" Motors')
            header = ws.table_path("dealers").read_text().splitlines()[0]
            self.assertEqual(header.split(","), TABLES["dealers"].columns)

    def test_vehicles_live_in_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            ws.add_row("vehicles", {"id": "x", "make": "Kia", "model": "K5", "target_otd": "28000"})
            self.assertEqual(ws.read_config()["vehicles"][0]["target_otd"], 28000.0)
            self.assertEqual(ws.read_table("vehicles")[0]["model"], "K5")

    def test_dealer_with_offers_cannot_be_deleted_and_ids_are_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            with self.assertRaises(ValidationError):
                ws.delete_row("dealers", "riverbend-kia")
            with self.assertRaises(ValidationError):
                ws.add_row("dealers", {"id": "riverbend-kia", "name": "Dup"})

    def test_sample_workspace_is_valid(self):
        for table in TABLES:
            rows = Workspace(SAMPLE_WORKSPACE).read_table(table)
            for row in rows:
                schema.validate_row(table, row)

    def test_sample_workspace_round_2_template_matches_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            copied = ws.template_path(2).read_text(encoding="utf-8")
            default = (DEFAULT_TEMPLATES / "round-2.md").read_text(encoding="utf-8")
            self.assertEqual(copied, default)


class CitableTests(unittest.TestCase):
    base = {"otd": "30000", "otd_kind": "itemized", "payment_method": "cash"}

    def test_levels(self):
        signed = {**self.base, "buyers_order": "yes", "vin": "V1"}
        self.assertEqual(analysis.citable_level(signed, PREFS), "signed")
        self.assertEqual(analysis.citable_level(self.base, PREFS), "written")
        self.assertEqual(analysis.citable_level({**self.base, "otd_kind": "estimate"}, PREFS), "none")
        self.assertEqual(analysis.citable_level({"otd": "", "otd_kind": "itemized"}, PREFS), "none")
        self.assertEqual(analysis.citable_level({**self.base, "buyers_order": "yes"}, PREFS), "written")

    def test_a_price_that_may_depend_on_financing_is_not_citable_even_when_signed(self):
        unclear = {**self.base, "payment_method": "", "buyers_order": "yes", "vin": "V1"}
        for preferences in (PREFS, {**PREFS, "payment_methods": []}):
            self.assertEqual(analysis.citable_level(unclear, preferences), "none")

    def test_signed_order_still_needs_no_add_ons_and_an_accepted_method(self):
        signed = {**self.base, "buyers_order": "yes", "vin": "V1"}
        self.assertEqual(analysis.citable_level({**signed, "add_ons": "Tint:300"}, PREFS), "none")
        self.assertEqual(analysis.citable_level({**signed, "payment_method": "outside_loan"}, PREFS), "none")

    def test_add_ons_and_payment_method_block_written_level(self):
        self.assertEqual(analysis.citable_level({**self.base, "add_ons": "Tint:300"}, PREFS), "none")
        allowed = {**PREFS, "exclude_add_ons": "no"}
        self.assertEqual(analysis.citable_level({**self.base, "add_ons": "Tint:300"}, allowed), "written")
        self.assertEqual(
            analysis.citable_level({**self.base, "payment_method": "outside_loan"}, PREFS), "none"
        )


class AnalysisTests(unittest.TestCase):
    def test_discount_and_targets(self):
        vehicle = {"target_otd": "31000", "walk_away_otd": "33000"}
        result = analysis.analyze_offer(
            {"otd": "30000", "msrp": "33000", "otd_kind": "itemized"}, vehicle, PREFS
        )
        self.assertEqual(result["target_status"], "at_or_below_target")
        self.assertEqual(analysis.target_status(32000.0, vehicle), "between")
        self.assertEqual(analysis.target_status(34000.0, vehicle), "above_walk_away")
        self.assertEqual(analysis.target_status(34000.0, None), "no_target")

    def test_best_offer_is_lowest_otd_and_ignores_vehicle_rank(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            ws.update_row("vehicles", "sportage", {"rank": "9"})
            state = analysis.build_state(ws, TODAY)
            self.assertEqual(state["best"]["overall"], "o2")
            self.assertEqual(state["best"]["overall_citable"], "o2")
            self.assertEqual(state["best"]["by_vehicle"]["tucson"], "o6")

    def test_non_citable_offer_never_headlines_as_best(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            ws.add_row(
                "offers",
                {"id": "adv", "dealer_id": "harbor-kia", "vehicle_id": "sportage", "otd": "20000",
                 "otd_kind": "advertised"},
            )  # fmt: skip
            state = analysis.build_state(ws, TODAY)
            self.assertEqual(state["best"]["overall"], "o2")
            self.assertEqual(state["best"]["by_vehicle"]["sportage"], "o2")
            self.assertEqual(
                state["trade"]["net_cost_best_offer"], analysis.net_cost(31890.0, state["trade"]["best"])
            )

    def test_round_four_is_valid_and_asks_the_leader_for_a_buyers_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            ws.set_setting("rounds.current", 4)
            with self.assertRaises(ValidationError):
                ws.set_setting("rounds.current", 5)
            state = analysis.build_state(ws, TODAY)
            (action,) = [a for a in state["actions"] if a["kind"] == "buyers_order"]
            self.assertEqual(action["dealer_id"], "riverbend-kia")
            self.assertIn("buyer's order by email", action["text"])
            self.assertTrue(ws.read_template(4).startswith("Subject:"))

    def test_round_four_progress_and_actions_concern_only_the_visited_dealer(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            ws.set_setting("rounds.current", 4)
            before = analysis.build_state(ws, TODAY)["round"]
            self.assertEqual(before["awaiting_dealers"], ["riverbend-kia"])
            self.assertFalse(before["complete"])
            ws.add_row("messages", {"dealer_id": "riverbend-kia", "direction": "in", "round": "4"})
            state = analysis.build_state(ws, TODAY)
            self.assertTrue(state["round"]["complete"])
            self.assertEqual(state["round"]["awaiting_dealers"], [])
            self.assertNotIn("buyers_order", {a["kind"] for a in state["actions"]})

    def test_net_cost_uses_best_unexpired_trade(self):
        trades = [
            {"amount": "20000", "expiry": "2026-12-01"},
            {"amount": "14000", "expiry": ""},
            {"amount": "15000", "expiry": "2027-01-01"},
        ]
        best = analysis.best_trade(trades, TODAY)
        self.assertEqual(best["amount"], "15000")
        self.assertEqual(analysis.net_cost(32000.0, best), 17000.0)
        self.assertEqual(analysis.net_cost(32000.0, None), 32000.0)

    def test_actions_and_round_flags_in_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = analysis.build_state(make_ws(tmp), TODAY)
            kinds = {(a["dealer_id"], a["kind"]) for a in state["actions"]}
            self.assertIn(("lakeside-hyundai", "counter"), kinds)
            (fairview,) = [a for a in state["actions"] if a["dealer_id"] == "fairview-hyundai"]
            self.assertEqual(fairview["kind"], "ask_itemized")
            self.assertIn("$31,700.00", fairview["text"])
            self.assertNotIn("31,990", fairview["text"])
            self.assertIn(("harbor-kia", "ask_itemized"), kinds)
            self.assertIn(("northgate-hyundai", "task"), kinds)
            self.assertTrue(state["round"]["overdue"])
            self.assertFalse(state["round"]["complete"])

    def test_round_one_actions_first_contact_and_nothing_for_a_dealer_who_owes_an_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            ws.set_setting("rounds.current", 1)
            ws.add_row("dealers", {"name": "Alpha"})
            ws.add_row("dealers", {"name": "Beta", "contact_method": "form"})
            ws.add_row(
                "messages", {"dealer_id": "beta", "date": "2026-12-10", "direction": "out", "round": "1"}
            )
            kinds = {(a["dealer_id"], a["kind"]) for a in analysis.build_state(ws, TODAY)["actions"]}
            self.assertEqual(kinds, {("alpha", "first_contact")})

    def test_round_complete_when_every_active_dealer_replied(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            ws.set_setting("rounds.current", 1)
            ws.add_row("dealers", {"name": "Alpha"})
            ws.add_row("dealers", {"name": "Gone", "status": "declined"})
            ws.add_row("messages", {"dealer_id": "alpha", "direction": "in", "round": "1"})
            self.assertTrue(analysis.build_state(ws, TODAY)["round"]["complete"])


class LineItemTests(unittest.TestCase):
    offer = {
        "msrp": "33000",
        "sale_price": "30000",
        "tax": "2100",
        "fees": "Doc fee:85; Title:310",
        "incentives": "Conquest:500",
        "add_ons": "",
        "otd": "31995",
    }

    def paperwork(self, *extra):
        lines = [
            {"category": "price", "label": "Sale price", "amount": 30000},
            {"category": "tax", "label": "Tax", "amount": 2100},
            {"category": "fee", "label": "Doc fee", "amount": 85},
            {"category": "fee", "label": "title", "amount": 310},
            {"category": "incentive", "label": "Conquest", "amount": 500},
        ]
        return lines + list(extra)

    def test_repeated_fee_and_rebate_do_not_cancel_out_unflagged(self):
        repeated = self.paperwork(
            {"category": "fee", "label": "Doc fee", "amount": 85},
            {"category": "incentive", "label": "Conquest", "amount": 500},
        )
        result = analysis.check_line_items(self.offer, repeated)
        self.assertFalse(result["matches_quote"])
        self.assertEqual({f["kind"] for f in result["flags"]}, {"new_fee", "new_line"})

    def test_removed_incentive_flag_carries_its_category(self):
        result = analysis.check_line_items(self.offer, self.paperwork()[:-1])
        removed = [f for f in result["flags"] if f["kind"] == "removed"]
        self.assertEqual([(f["label"], f["category"]) for f in removed], [("Conquest", "incentive")])

    def test_matching_paperwork_has_no_flags(self):
        result = analysis.check_line_items(self.offer, self.paperwork())
        self.assertTrue(result["matches_quote"])
        self.assertEqual(result["paperwork_otd"], 31995.0)

    def test_added_fee_is_flagged_and_otd_recalculates(self):
        extra = {"category": "fee", "label": "Dealer prep", "amount": 499}
        result = analysis.check_line_items(self.offer, self.paperwork(extra))
        self.assertEqual([f["kind"] for f in result["flags"]], ["new_fee"])
        self.assertEqual(result["paperwork_otd"], 32494.0)
        self.assertEqual(result["otd_change"], 499.0)

    def test_price_change_add_on_and_removed_incentive(self):
        lines = [x for x in self.paperwork() if x["category"] != "incentive"]
        lines[0] = {"category": "price", "label": "Sale price", "amount": 30500}
        lines.append({"category": "add_on", "label": "Etch", "amount": 299})
        kinds = sorted(f["kind"] for f in analysis.check_line_items(self.offer, lines)["flags"])
        self.assertEqual(kinds, ["new_add_on", "price_change", "removed"])

    def test_bad_category_rejected(self):
        with self.assertRaises(ValueError):
            analysis.check_line_items(self.offer, [{"category": "x", "label": "a", "amount": 1}])

    def test_lookup_by_offer_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            result = analysis.check_line_items_for_offer(ws, "o1", [])
            self.assertTrue(result["flags"])
            with self.assertRaises(KeyError):
                analysis.check_line_items_for_offer(ws, "zzz", [])


class DealerDiscountTests(unittest.TestCase):
    base = {
        "msrp": "30000",
        "msrp_source": "sticker",
        "sale_price": "29000",
        "tax": "2000",
        "incentives": "Dealer discount:1000; Rebate:500",
        "otd": "29500",
        "otd_kind": "itemized",
    }

    def figure(self, **changes):
        found = analysis.dealer_discount({**self.base, **changes})
        return found and (found["amount"], found["pct"], found["rating"])

    def test_either_way_of_recording_the_price_gives_the_dealers_own_cut(self):
        self.assertEqual(self.figure(), (2000, 6.7, "fair"))
        # The same quote with its sale price written after both discount lines.
        self.assertEqual(self.figure(sale_price="27500"), (2000, 6.7, "fair"))

    def test_only_the_two_dealer_labels_count(self):
        for label, amount in (("DISCOUNT", 2000), ("Loyalty discount", 1000), ("Dealer cash", 1000)):
            with self.subTest(label):
                self.assertEqual(self.figure(incentives=f"{label}:1000; Rebate:500")[0], amount)

    def test_the_rating_follows_the_percent_as_shown(self):
        for sale, expected in (
            (28816, (3.9, "weak")),
            (28801, (4.0, "fair")),
            (27899, (7.0, "fair")),
            (27870, (7.1, "strong")),
        ):
            with self.subTest(sale):
                figure = self.figure(sale_price=str(sale), incentives="", otd=str(sale + 2000))
                self.assertEqual(figure[1:], expected)

    def test_marks(self):
        found = analysis.dealer_discount(self.base)
        self.assertEqual((found["may_include_rebates"], found["dealer_msrp"]), (False, False))
        # Part of the gap from MSRP has no line, and a rebate of nothing does not explain it.
        for sale, incentives, otd in (
            ("27000", "Dealer discount:1000", "29000"),
            ("28000", "Dealer discount:1000", "29000"),
            ("28000", "Rebate:0", "30000"),
            ("28000", "Dealer discount:0", "30000"),
        ):
            with self.subTest(sale=sale, incentives=incentives):
                quote = {**self.base, "sale_price": sale, "incentives": incentives, "otd": otd}
                self.assertTrue(analysis.dealer_discount(quote)["may_include_rebates"])
        # Here the dealer's own line accounts for the whole gap.
        listed = {**self.base, "incentives": "Dealer discount:1000", "otd": "31000"}
        self.assertFalse(analysis.dealer_discount(listed)["may_include_rebates"])
        bare = {**self.base, "msrp_source": "quoted", "incentives": "", "otd": "31000"}
        found = analysis.dealer_discount(bare)
        self.assertEqual((found["may_include_rebates"], found["dealer_msrp"]), (True, True))

    def test_no_figure(self):
        for name, changes in {
            "no msrp": {"msrp": ""},
            "no sale price": {"sale_price": ""},
            "no total": {"otd": ""},
            "lines do not add up": {"otd": "31700"},
            "an estimate": {"otd_kind": "estimate"},
            "an advertised price": {"otd_kind": "advertised"},
        }.items():
            with self.subTest(name):
                self.assertIsNone(self.figure(**changes))

    def test_nothing_taken_off_is_said_only_when_the_lines_settle_it(self):
        for sale, incentives, otd, said in (
            ("30000", "", "32000", True),
            ("31000", "", "33000", True),
            ("30000", "Rebate:1500", "30500", True),
            ("30000", "Dealer discount:0", "32000", True),
            ("30000", "Manager discount:1500", "30500", False),
            ("30000", "Dealer discounts:1500", "30500", False),
            ("31500", "Dealer discount:1000", "32500", False),
        ):
            with self.subTest(sale=sale, incentives=incentives):
                quote = {**self.base, "sale_price": sale, "incentives": incentives, "otd": otd}
                found = analysis.dealer_discount(quote)
                self.assertEqual(found and (found["amount"], found["rating"]), (None, None) if said else None)


class PriceReadingTests(unittest.TestCase):
    before = {
        "sale_price": "30000",
        "tax": "2000",
        "incentives": "Dealer discount:1500; Rebate:500",
        "otd": "30000",
    }
    after = {**before, "sale_price": "28000"}

    def price_line(self, offer):
        line = analysis.quote_lines(offer)[0]
        return line["label"], line["amount"]

    def test_a_price_recorded_before_discounts_is_left_alone(self):
        self.assertEqual(analysis.price_reading(self.before), "before")
        self.assertEqual(self.price_line(self.before), ("Sale price", 30000))

    def test_a_price_recorded_after_discounts_is_raised_by_them(self):
        self.assertEqual(analysis.price_reading(self.after), "after")
        self.assertEqual(self.price_line(self.after), ("Price before discounts", 30000))
        self.assertTrue(analysis.is_itemized(self.after))

    def test_no_reading_leaves_the_lines_as_recorded(self):
        for offer in ({**self.after, "otd": "31000"}, {**self.after, "otd": ""}):
            with self.subTest(offer["otd"]):
                self.assertIsNone(analysis.price_reading(offer))
                self.assertEqual(self.price_line(offer), ("Sale price", 28000))
        self.assertIsNone(analysis.price_reading({"otd": "30000", "tax": "2000"}))

    def test_before_wins_when_both_fit(self):
        self.assertEqual(analysis.price_reading({**self.before, "incentives": "", "otd": "32000"}), "before")
        tiny = {**self.before, "incentives": "Rebate:0.50", "otd": "32000"}
        self.assertEqual(analysis.price_reading(tiny), "before")


class DraftAndExportTests(unittest.TestCase):
    def test_round_two_context_cites_only_number_never_rival_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = draft.draft_context(make_ws(tmp), "lakeside-hyundai", today=TODAY)
            self.assertEqual(result["best_competing"]["otd"], 31990.0)
            self.assertIn("$31,990.00 on a 2027 Hyundai Tucson SEL", result["draft"])
            self.assertNotIn("Fairview", result["draft"])

    def test_no_citable_offer_warns_and_cites_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            ws.add_row("dealers", {"name": "Alpha"})
            result = draft.draft_context(ws, "alpha", 2, TODAY)
            self.assertIsNone(result["best_competing"])
            self.assertTrue(result["warnings"])

    def test_unknown_placeholder_stays_visible(self):
        self.assertEqual(draft.fill_template("a {{x}} {{y}}", {"x": "1"}), "a 1 {{y}}")

    def test_export_writes_every_table_to_folder_and_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            names = export.export_csv(ws, Path(tmp) / "out")
            self.assertEqual(sorted(names), sorted(f"{t}.csv" for t in TABLES))
            with (Path(tmp) / "out" / "offers.csv").open(newline="") as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 9)
            export.export_csv(ws, Path(tmp) / "all.zip")
            with zipfile.ZipFile(Path(tmp) / "all.zip") as archive:
                self.assertEqual(sorted(archive.namelist()), sorted(names))

    def test_brief_has_targets_competitor_and_incentives(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = export.visit_brief(make_ws(tmp), "harbor-kia", TODAY)
            self.assertEqual(brief["best_competing"]["otd"], 31890.0)
            self.assertEqual(len(brief["incentives"]), 6)
            text = export.render_brief_text(brief)
            self.assertIn("Leave above $33,500", text)
            self.assertNotIn("Riverbend", text)


class CliTests(unittest.TestCase):
    def run_cli(self, ws: Workspace, *args: str):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--workspace", str(ws.path), *args])
        return code, out.getvalue(), err.getvalue()

    def test_add_set_list_delete_and_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp, sample=False)
            self.assertEqual(self.run_cli(ws, "add", "dealers", "name=Alpha Auto")[0], 0)
            self.assertEqual(self.run_cli(ws, "set", "dealers", "alpha-auto", "status=replied")[0], 0)
            code, out, _ = self.run_cli(ws, "list", "dealers")
            self.assertIn("status=replied", out)
            code, _, err = self.run_cli(ws, "set", "dealers", "alpha-auto", "status=bogus")
            self.assertEqual(code, 2)
            self.assertIn("status must be one of", err)
            self.assertEqual(self.run_cli(ws, "delete", "dealers", "alpha-auto")[0], 0)

    def test_config_round_advance_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            self.assertEqual(self.run_cli(ws, "config", "set", "buyer.first_name", "Pat")[0], 0)
            self.assertEqual(self.run_cli(ws, "config", "get", "buyer.first_name")[1].strip(), '"Pat"')
            self.run_cli(ws, "round", "advance")
            self.assertEqual(ws.get_setting("rounds.current"), 3)
            self.assertEqual(self.run_cli(ws, "round", "advance")[0], 0)
            self.assertEqual(ws.get_setting("rounds.current"), 4)
            self.assertEqual(self.run_cli(ws, "round", "advance")[0], 2)
            code, out, _ = self.run_cli(ws, "export", "csv", "--out", str(Path(tmp) / "x"))
            self.assertEqual(code, 0)
            self.assertTrue((Path(tmp) / "x" / "tasks.csv").is_file())

    def test_status_next_context_brief_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            for args in (("status",), ("next",), ("context", "summit-motors"), ("brief", "harbor-kia")):
                code, out, err = self.run_cli(ws, *args)
                self.assertEqual(code, 0, err)
                self.assertTrue(out)
            self.assertEqual(self.run_cli(ws, "brief", "nobody")[0], 2)

    def test_missing_workspace_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_cli(Workspace(Path(tmp) / "none"), "status")
            self.assertEqual(code, 1)
            self.assertIn("carshop init", err)

    def test_init_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(tmp)
            self.assertEqual(self.run_cli(ws, "init")[0], 1)


if __name__ == "__main__":
    unittest.main()


class ValidationRegressionTests(unittest.TestCase):
    def test_non_numeric_round_is_a_validation_error_not_a_crash(self):
        with self.assertRaises(ValidationError) as caught:
            schema.validate_row("tasks", {"title": "x", "round": "abc"})
        self.assertTrue(any("round" in e for e in caught.exception.errors))

    def test_form_url_must_be_http_or_https(self):
        with self.assertRaises(ValidationError):
            schema.validate_row("dealers", {"id": "d", "name": "D", "form_url": "javascript:alert(1)"})
        row = schema.validate_row("dealers", {"id": "d", "name": "D", "form_url": "https://d.example/form"})
        self.assertEqual(row["form_url"], "https://d.example/form")


class MsrpTests(unittest.TestCase):
    prefs = {"payment_methods": [], "exclude_add_ons": "yes"}

    def offers(self, *msrps):
        return [
            {
                "id": f"o{i}",
                "vehicle_id": "v",
                "msrp": m,
                "msrp_source": "quoted",
                "otd": "30000",
                "otd_kind": "itemized",
            }
            for i, m in enumerate(msrps)
        ]

    def analyze(self, offers, vehicle):
        return [analysis.analyze_offer(o, vehicle, self.prefs, offers) for o in offers]

    def test_offer_differing_from_base_msrp_is_flagged(self):
        result = self.analyze(self.offers("33200", "33800"), {"base_msrp": "33200"})
        self.assertEqual([r["msrp_flag"] for r in result], ["", "differs_from_base"])

    def test_without_a_base_offers_that_disagree_flag_each_other(self):
        result = self.analyze(self.offers("33200", "33800", "33200"), {})
        self.assertEqual([r["msrp_flag"] for r in result], ["differs_from_other_offers"] * 3)
        self.assertEqual(self.analyze(self.offers("33200", "33200"), {})[0]["msrp_flag"], "")

    def test_flag_hint_does_not_ask_for_a_sticker_already_in_hand(self):
        offers = self.offers("33200", "33800")
        offers[1]["msrp_source"] = "sticker"
        result = self.analyze(offers, {"base_msrp": "33200"})
        self.assertNotIn("ask for the window sticker", result[1]["msrp_note"])
        self.assertIn("paint", result[1]["msrp_note"])
        quoted = self.analyze(self.offers("33200", "33800"), {"base_msrp": "33200"})[1]["msrp_note"]
        self.assertIn("ask for the window sticker", quoted)
        self.assertIn("paint", quoted)

    def test_flag_never_changes_the_ranking(self):
        offers = self.offers("33200", "99999")
        offers[1]["otd"] = "29000"
        analyzed = self.analyze(offers, {"base_msrp": "33200"})
        self.assertEqual(analysis.pick_best(analyzed)["id"], "o1")

    def test_msrp_source_defaults_to_unknown_and_is_validated(self):
        row = schema.validate_row("offers", {"id": "x", "dealer_id": "d"}, {"d"}, set())
        self.assertEqual(row["msrp_source"], "unknown")
        with self.assertRaises(ValidationError):
            schema.validate_row("offers", {"id": "x", "dealer_id": "d", "msrp_source": "rumor"}, {"d"}, set())
