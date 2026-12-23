"""Who is 1st, 2nd and 3rd on each vehicle, and why a quote takes no place."""

import unittest

from tests.test_rivals import ALPHA, BETA, GAMMA, RivalTestCase

DELTA, EPSILON = "delta", "epsilon"
# TODAY in the harness is 2027-03-10.
PAST, SOON, LATER = "2027-03-09", "2027-03-12", "2027-04-30"


class DealTestCase(RivalTestCase):
    def setUp(self):
        super().setUp()
        for name in (DELTA, EPSILON):
            self.ws.add_row("dealers", {"name": name.title(), "email": f"sales@{name}.example"})

    def deals(self, vehicle="ex"):
        (found,) = [v for v in self.state()["best_deals"]["vehicles"] if v["vehicle_id"] == vehicle]
        return found

    def places(self, condition="without", vehicle="ex"):
        return [(e["place"], e["dealer_id"], e["otd"]) for e in self.deals(vehicle)["lists"][condition]]

    def not_ranked(self):
        return [
            (h["dealer_id"], h["otd"], h["reasons"], {w["condition"]: w["place"] for w in h["would"]})
            for h in self.deals()["not_ranked"]
        ]


class PlaceTests(DealTestCase):
    def test_one_entry_per_dealer_with_gaps_and_only_three_places(self):
        self.offer(ALPHA, 30000, vin="5XYEXAMPLE0000001")
        self.offer(ALPHA, 30500, vin="5XYEXAMPLE0000002")
        self.offer(BETA, 31000)
        self.offer(GAMMA, 32000)
        self.offer(DELTA, 33000)
        self.assertEqual(self.places(), [(1, ALPHA, 30000), (2, BETA, 31000), (3, GAMMA, 32000)])
        self.assertEqual([e["behind"] for e in self.deals()["lists"]["without"]], [0, 1000, 2000])
        self.assertEqual(self.places("with"), [])

    def test_the_two_lists_are_never_merged(self):
        self.offer(ALPHA, 30000, "dealer_financing")
        self.offer(BETA, 31000, "cash")
        self.offer(GAMMA, 32000, "outside_loan")
        self.assertEqual(self.places("with"), [(1, ALPHA, 30000)])
        self.assertEqual(self.places("without"), [(1, BETA, 31000), (2, GAMMA, 32000)])

    def test_equal_totals_share_a_place(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.offer(GAMMA, 31000)
        self.offer(DELTA, 32000)
        self.assertEqual([place for place, _, _ in self.places()], [1, 2, 2])

    def test_every_dealer_tied_for_third_is_listed(self):
        for dealer, total in ((ALPHA, 30000), (BETA, 31000), (GAMMA, 32000), (DELTA, 32000)):
            self.offer(dealer, total)
        self.assertEqual([place for place, _, _ in self.places()], [1, 2, 3, 3])

    def test_replaced_and_sold_quotes_take_no_place_and_are_not_listed(self):
        self.offer(ALPHA, 29000, date="2027-03-01")
        self.offer(ALPHA, 33000, date="2027-03-05")
        self.offer(BETA, 28000, vin="5XYEXAMPLE0000009")
        self.ws.save_car("5XYEXAMPLE0000009", {"availability": "sold"})
        self.assertEqual(self.places(), [(1, ALPHA, 33000)])
        self.assertEqual(self.not_ranked(), [])

    def test_notes_for_a_total_only_price_and_one_expiring_soon(self):
        self.offer(ALPHA, 30000, otd_kind="", expiry=SOON)
        self.offer(BETA, 31000, expiry=LATER)
        first, second = self.deals()["lists"]["without"]
        self.assertEqual((first["not_itemized"], first["expires_soon"]), (True, SOON))
        self.assertEqual((second["not_itemized"], second["expires_soon"]), (False, ""))

    def test_vehicles_follow_their_rank(self):
        self.ws.update_row("vehicles", "lx", {"rank": "1"})
        self.offer(ALPHA, 30000, vehicle="ex")
        self.offer(ALPHA, 29000, vehicle="lx")
        self.offer(BETA, 28000, vehicle="")
        self.assertEqual([v["vehicle_id"] for v in self.state()["best_deals"]["vehicles"]], ["lx", "ex"])


class NotRankedTests(DealTestCase):
    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.offer(GAMMA, 32000)

    def test_each_reason_and_the_place_the_quote_would_take(self):
        self.offer(DELTA, 29000, expiry=PAST)
        self.offer(EPSILON, 31500, otd_kind="estimate")
        self.assertEqual(
            self.not_ranked(),
            [
                (DELTA, 29000, ["expired"], {"without": 1}),
                (EPSILON, 31500, ["estimate"], {"without": 3}),
            ],
        )
        self.assertEqual(self.places()[0], (1, ALPHA, 30000))

    def test_an_advertised_price_takes_no_place(self):
        self.offer(DELTA, 29000, otd_kind="advertised")
        self.assertEqual(self.not_ranked(), [(DELTA, 29000, ["advertised price"], {"without": 1})])

    def test_unstated_financing_names_the_place_in_each_list_it_would_reach(self):
        self.offer(DELTA, 30500, "")
        self.assertEqual(
            self.not_ranked(), [(DELTA, 30500, ["financing not stated"], {"with": 1, "without": 2})]
        )

    def test_one_below_the_top_three_is_left_to_the_tables(self):
        self.offer(DELTA, 34000, expiry=PAST)
        self.assertEqual(self.not_ranked(), [])

    def test_a_tie_for_third_counts_as_third(self):
        self.offer(DELTA, 32000, expiry=PAST)
        self.assertEqual(self.not_ranked(), [(DELTA, 32000, ["expired"], {"without": 3})])

    def test_a_lower_quote_kept_out_does_not_hide_the_valid_one(self):
        self.offer(DELTA, 29000, expiry=PAST, vin="5XYEXAMPLE0000001")
        self.offer(DELTA, 30500, vin="5XYEXAMPLE0000002")
        self.assertEqual(self.places()[1], (2, DELTA, 30500))
        self.assertEqual(self.not_ranked(), [(DELTA, 29000, ["expired"], {"without": 1})])

    def test_a_quote_no_better_than_the_dealers_own_place_is_not_listed(self):
        self.offer(DELTA, 30500, vin="5XYEXAMPLE0000001")
        self.offer(DELTA, 30700, expiry=PAST, vin="5XYEXAMPLE0000002")
        self.assertEqual(self.not_ranked(), [])


class SeveralKeptOutTests(DealTestCase):
    """One dealer with more than one quote that takes no place, each on its own car."""

    def setUp(self):
        super().setUp()
        self.offer(ALPHA, 30000)

    def quote(self, total, method="cash", **fields):
        car = f"5XYEXAMPLE{total:07d}"
        return self.offer(DELTA, total, method, vin=car, **fields)

    def test_an_expired_price_does_not_hide_one_that_only_lacks_the_financing_answer(self):
        self.quote(29000, expiry=PAST)
        self.quote(29500, "")
        self.assertEqual(
            self.not_ranked(),
            [
                (DELTA, 29000, ["expired"], {"without": 1}),
                (DELTA, 29500, ["financing not stated"], {"with": 1, "without": 1}),
            ],
        )

    def test_an_expired_unstated_price_does_not_hide_a_live_unstated_one(self):
        self.quote(29000, "", expiry=PAST)
        self.quote(29500, "")
        self.assertEqual(
            [(total, reasons) for _, total, reasons, _ in self.not_ranked()],
            [
                (29000, ["expired", "financing not stated"]),
                (29500, ["financing not stated"]),
            ],
        )

    def test_a_price_with_stated_financing_does_not_take_a_list_from_an_unstated_one(self):
        self.quote(29000, expiry=PAST)
        self.quote(29500, "", expiry=PAST)
        self.assertEqual(self.not_ranked()[1][3], {"with": 1, "without": 1})

    def test_a_lower_price_held_back_for_no_more_reasons_hides_the_higher(self):
        self.quote(29000, expiry=PAST)
        self.quote(29500, expiry=PAST, otd_kind="estimate")
        self.assertEqual([total for _, total, _, _ in self.not_ranked()], [29000])


class RealTotalTests(DealTestCase):
    LOAN = {"term_months": "60", "min_financed": "0", "payoff_after_months": "0"}

    def set_plan(self):
        self.ws.set_setting("payment_plan.down_payment", "3500")
        self.ws.set_setting("payment_plan.payoff_months", "10")

    def financed(self, dealer, total, apr, **fields):
        return self.offer(dealer, total, "dealer_financing", apr=apr, **{**self.LOAN, **fields})

    def test_without_a_plan_there_are_no_real_totals_or_flags(self):
        self.financed(ALPHA, 30000, "12")
        self.financed(BETA, 30100, "1")
        self.assertFalse(self.state()["best_deals"]["plan_set"])
        self.assertEqual([e["real"] for e in self.deals()["lists"]["with"]], [None, None])
        self.assertEqual(self.deals()["flags"], [])

    def test_the_order_stays_by_written_total_and_a_flip_is_flagged(self):
        self.set_plan()
        self.financed(ALPHA, 30000, "12")
        self.financed(BETA, 30100, "1")
        self.assertTrue(self.state()["best_deals"]["plan_set"])
        self.assertEqual(self.places("with"), [(1, ALPHA, 30000), (2, BETA, 30100)])
        (flag,) = self.deals()["flags"]
        self.assertIn("Alpha is written lower than Beta, but its real total is higher", flag)

    def test_equal_written_totals_say_which_is_cheaper_with_interest(self):
        self.set_plan()
        self.financed(ALPHA, 30000, "12")
        self.financed(BETA, 30000, "1")
        (flag,) = self.deals()["flags"]
        self.assertIn("Beta is cheaper than Alpha once interest is counted", flag)

    def test_a_financed_real_total_above_a_cash_price_it_beats_is_flagged(self):
        self.set_plan()
        self.financed(ALPHA, 30000, "12")
        self.offer(BETA, 30100, "cash")
        self.offer(GAMMA, 30200, "cash")
        (flag,) = self.deals()["flags"]
        self.assertIn("Alpha with financing is written lower than these without it", flag)
        self.assertIn("Beta ($30,100), Gamma ($30,200)", flag)

    def test_no_flag_when_the_real_total_stays_below(self):
        self.set_plan()
        self.financed(ALPHA, 30000, "1")
        self.offer(BETA, 34000, "cash")
        self.assertEqual(self.deals()["flags"], [])

    def test_unconfirmed_terms_are_marked_and_no_apr_is_unknown(self):
        self.set_plan()
        self.financed(ALPHA, 30000, "6")
        self.financed(BETA, 31000, "6", min_financed="")
        self.financed(GAMMA, 32000, "")
        confirmed, unconfirmed, unknown = [e["real"] for e in self.deals()["lists"]["with"]]
        self.assertEqual((confirmed["unconfirmed"], unconfirmed["unconfirmed"]), (False, True))
        self.assertGreater(confirmed["total"], 30000)
        self.assertIsNone(unknown)


if __name__ == "__main__":
    unittest.main()
