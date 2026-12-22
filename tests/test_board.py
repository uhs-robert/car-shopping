"""What the Offers page shows, when a written total outdates an itemized price, and dealers on hold."""

import io
import unittest
from contextlib import redirect_stdout

from carshop import analysis, cli, export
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


class OlderWorkspaceTests(BoardTestCase):
    def test_files_without_the_new_columns_load_and_gain_them_on_save(self):
        self.offer(ALPHA, 31000)
        for table, column in (("offers", "expiry"), ("dealers", "hold_until")):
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
