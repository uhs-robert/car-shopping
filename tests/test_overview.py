"""What the Overview page says: the price per car, one group and one step per dealer."""

import unittest

from tests.test_rivals import ALPHA, BETA, GAMMA, RivalTestCase

GROUPS = ("your_move", "waiting", "on_hold")
UNLISTED = ("declined", "not_contacted", "quiet")
EX = "2027 Kia Sportage EX"


class OverviewTestCase(RivalTestCase):
    def overview(self):
        return self.state()["overview"]

    def ids(self, group):
        return [row["dealer_id"] for row in self.overview()[group]]

    def row(self, dealer):
        (row,) = [r for group in GROUPS for r in self.overview()[group] if r["dealer_id"] == dealer]
        return row

    def car(self, vehicle="ex"):
        return next(c for c in self.overview()["cars"] if c["vehicle_id"] == vehicle)

    def task(self, dealer="", title="Call them", due=""):
        return self.ws.add_row("tasks", {"dealer_id": dealer, "title": title, "due": due, "status": "open"})


class StripTests(OverviewTestCase):
    def test_the_price_is_the_top_row_of_the_offers_table_even_when_it_cannot_be_cited(self):
        self.offer(ALPHA, 31000)
        self.offer(BETA, 30000, otd_kind="estimate")
        self.offer(GAMMA, 32000)
        car = self.car()
        top = self.state()["board"]["tables"][0]["rows"][0]
        self.assertEqual((car["price"], car["dealer_id"]), (top["price"], top["dealer_id"]))
        self.assertEqual((car["price"], car["citable"], car["notes"]), (30000, False, ["spoken"]))
        self.assertEqual(car["cite"], {"otd": 31000, "notes": []})

    def test_each_reason_is_named(self):
        for fields, words in (
            ({"otd_kind": ""}, ["total only"]),
            ({"otd_kind": "advertised"}, ["advertised"]),
            ({"add_ons": "Tint:200"}, ["add-ons"]),
            ({"payment_method": ""}, ["ask about financing"]),
        ):
            offer = self.offer(ALPHA, 30000, **fields)
            self.assertEqual(self.car()["notes"], words)
            self.assertIsNone(self.car()["cite"])
            self.ws.delete_row("offers", offer["id"])

    def test_a_citable_price_still_says_what_is_wrong_with_it(self):
        self.ws.save_car("5XYEXAMPLE0000001", {"availability": "sold"})
        self.offer(ALPHA, 30000, "dealer_financing", vin="5XYEXAMPLE0000001", expiry="2027-03-01")
        self.ws.update_row("dealers", ALPHA, {"status": "declined"})
        self.assertEqual(
            self.car()["notes"], ["needs their financing", "expired", "car sold", "dealer declined"]
        )

    def test_a_car_without_a_price_or_a_target_is_still_listed(self):
        self.offer(ALPHA, 30000)
        self.assertEqual((self.car("ex")["to_target"], self.car("lx")["price"]), (None, None))
        self.assertEqual([c["car"] for c in self.overview()["cars"]], [EX, "2027 Kia Sportage LX"])


class GroupTests(OverviewTestCase):
    def test_counters_come_first_then_whoever_has_waited_longest(self):
        self.offer(ALPHA, 30000, date="2027-03-02")
        self.offer(BETA, 31000, date="2027-03-05")
        self.offer(GAMMA, 32000, "", date="2027-03-01")
        for dealer, day in ((ALPHA, "2027-03-02"), (BETA, "2027-03-05"), (GAMMA, "2027-03-01")):
            self.message(dealer, "in", day)
        self.assertEqual(self.ids("your_move"), [GAMMA, BETA, ALPHA])
        self.assertEqual(self.row(BETA)["step"], "Counter: ask them to beat $30,000.")
        self.assertEqual(self.row(ALPHA)["step"], "Ask them to confirm that quote.")
        self.assertEqual(self.row(BETA)["theirs"], {"car": EX, "otd": 31000, "notes": []})

    def test_setting_the_car_is_the_step_before_a_counter(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 29000, vehicle="")
        self.offer(BETA, 31000)
        row = self.row(BETA)
        self.assertEqual(row["step"], "Set which car their quote is for.")
        self.assertEqual(row["more"], ["Counter: ask them to beat $30,000."])
        self.assertEqual(row["draft_rounds"], [])

    def test_a_dealer_we_wrote_waits_and_says_when_to_remind_them(self):
        self.message(ALPHA, "out", "2027-03-09", purpose="price_request")
        self.assertIn(ALPHA, self.ids("waiting"))
        self.assertEqual(self.row(ALPHA)["step"], "Asked for a price Mar 9. Remind them Mar 17.")

    def test_a_reply_nothing_else_answers_is_still_your_move(self):
        self.ws.set_setting("rounds.current", 3)
        self.message(ALPHA, "out", "2027-03-05", "3")
        self.message(ALPHA, "in", "2027-03-06", "3")
        self.assertEqual(self.row(ALPHA)["step"], "Reply to them.")
        self.assertIn(ALPHA, self.ids("your_move"))

    def test_a_hold_wins_and_a_due_task_is_not_hidden_by_it(self):
        self.ws.update_row("dealers", ALPHA, {"hold_until": "2027-03-25"})
        self.task(ALPHA, "Ask for the lines", "2027-03-11")
        self.task(ALPHA, "Look again", "2027-04-01")
        self.assertEqual(self.ids("on_hold"), [ALPHA])
        self.assertEqual(self.row(ALPHA)["step"], "Until Mar 25. Your task: Ask for the lines, due Mar 11.")
        self.assertEqual(self.row(ALPHA)["more"], ["Your task: Look again, due Apr 1."])

    def test_only_a_task_that_is_due_moves_a_waiting_dealer(self):
        self.message(ALPHA, "out", "2027-03-09")
        task = self.task(ALPHA, due="2027-03-14")
        self.assertIn(ALPHA, self.ids("waiting"))
        self.assertEqual(self.row(ALPHA)["more"], ["Your task: Call them, due Mar 14."])
        self.ws.update_row("tasks", task["id"], {"due": "2027-03-13"})
        self.assertIn(ALPHA, self.ids("your_move"))

    def test_declined_dealers_and_tasks_without_a_dealer(self):
        self.ws.update_row("dealers", ALPHA, {"status": "declined"})
        self.task(title="Check the credit union rate")
        overview = self.overview()
        self.assertEqual(overview["declined"], [ALPHA])
        self.assertEqual(overview["your_move"][-1]["dealer_id"], "")
        self.assertEqual(overview["your_move"][-1]["step"], "Check the credit union rate.")

    def test_a_dealer_with_neither_message_nor_price(self):
        self.assertEqual(self.row(ALPHA)["step"], "Send your first price request.")
        self.assertEqual(self.row(ALPHA)["draft_rounds"], [2, 1])
        self.message(ALPHA, "out", "2027-03-01", "1")
        self.message(ALPHA, "in", "2027-03-02", "1")
        self.assertEqual(self.row(ALPHA)["draft_rounds"], [2])

    def test_round_four_visits_one_dealer_and_leaves_the_rest_unlisted_by_group(self):
        self.ws.set_setting("rounds.current", 4)
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000, round="3")
        self.message(BETA, "out", "2027-03-02", "3", purpose="counter")
        self.message(BETA, "in", "2027-03-03", "3")
        overview = self.overview()
        self.assertEqual(self.row(ALPHA)["kind"], "buyers_order")
        self.assertEqual(overview["quiet"], [])
        self.assertEqual(overview["not_contacted"], [GAMMA])

    def test_an_empty_workspace(self):
        for dealer in (ALPHA, BETA, GAMMA):
            self.ws.delete_row("dealers", dealer)
        overview = self.overview()
        self.assertEqual([overview[name] for name in GROUPS + UNLISTED], [[]] * 6)
        self.assertEqual(overview["days_left"], None)
        self.assertEqual(overview["round_ends_in"], 10)

    def test_a_raised_total_names_no_amount_when_the_action_names_none(self):
        self.offer(ALPHA, 30000, vehicle="", date="2027-03-01")
        self.offer(ALPHA, 31000, vehicle="", date="2027-03-02", otd_kind="")
        self.offer(ALPHA, 30500, vehicle="lx", date="2027-03-02", otd_kind="")
        steps = [self.row(ALPHA)["step"], *self.row(ALPHA)["more"]]
        self.assertIn("Ask for their latest total, itemized.", steps)
        self.assertNotIn("31,000", " ".join(steps))


class RoundFourTests(OverviewTestCase):
    current_round = 4

    def test_the_visit_is_the_first_row_and_the_first_step_of_its_dealer(self):
        self.offer(ALPHA, 28000)
        self.offer(ALPHA, 32000, vehicle="lx")
        self.offer(BETA, 31000, vehicle="lx")
        self.offer(GAMMA, 33000)
        self.message(GAMMA, "out", "2027-03-01", "3", purpose="price_request")
        self.message(GAMMA, "in", "2027-03-02", "3")
        overview = self.overview()
        first = overview["your_move"][0]
        self.assertEqual((first["dealer_id"], first["kind"]), (ALPHA, "buyers_order"))
        self.assertIn("Counter missed in round 2", " ".join(first["more"]))
        self.assertEqual(self.ids("your_move"), [ALPHA, GAMMA])


class TaskTests(OverviewTestCase):
    def test_a_task_does_not_hide_a_reply_that_is_owed(self):
        self.ws.set_setting("rounds.current", 3)
        self.message(ALPHA, "out", "2027-03-05", "3")
        self.message(ALPHA, "in", "2027-03-06", "3")
        self.task(ALPHA, "Look up their reviews")
        self.assertEqual(self.row(ALPHA)["step"], "Reply to them.")
        self.assertEqual(self.row(ALPHA)["more"], ["Your task: Look up their reviews."])

    def test_a_due_task_of_a_declined_dealer_is_a_row_and_not_also_a_name(self):
        self.ws.update_row("dealers", ALPHA, {"status": "declined"})
        self.task(ALPHA, "Get the deposit back", "2027-03-01")
        self.assertEqual(self.row(ALPHA)["step"], "Your task: Get the deposit back, due Mar 1.")
        self.assertEqual(self.row(ALPHA)["kind"], "task")
        self.assertEqual(self.overview()["declined"], [])

    def test_tasks_without_a_dealer_show_when_due_dated_ones_first(self):
        self.task(title="Undated")
        self.task(title="Far off", due="2027-09-01")
        self.task(title="Soon", due="2027-03-12")
        steps = [r["step"] for r in self.overview()["your_move"] if not r["dealer_id"]]
        self.assertEqual(steps, ["Soon, due Mar 12.", "Undated."])

    def test_an_overdue_task_is_never_behind_show_more(self):
        for number in range(9):
            self.ws.add_row("dealers", {"name": f"Extra {number}"})
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.task(title="Late", due="2027-03-01")
        overview = self.overview()
        steps = [r["step"] for r in overview["your_move"]]
        self.assertLess(steps.index("Late, due Mar 1."), overview["your_move_shown"])
        self.assertEqual(overview["your_move"][0]["kind"], "counter")


class WordingTests(OverviewTestCase):
    def test_the_counter_step_asks_about_financing_when_next_does(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.offer(BETA, 30800, "")
        self.assertIn("Also ask whether", self.actions(BETA)["counter"]["text"])
        self.assertEqual(
            self.row(BETA)["step"], "Counter: ask them to beat $30,000. Also ask about financing."
        )

    def test_only_the_first_price_request_looks_for_a_round_one_draft(self):
        self.offer(ALPHA, 30000)
        self.offer(BETA, 31000)
        self.assertEqual(self.row(BETA)["draft_rounds"], [2])
        self.assertEqual(self.row(GAMMA)["draft_rounds"], [2, 1])

    def test_the_latest_message_is_picked_in_log_order(self):
        self.message(ALPHA, "out", "2027-03-01")
        self.message(ALPHA, "in", "2027-03-09")
        self.message(ALPHA, "out", "", purpose="price_request")
        self.message(ALPHA, "out", "2027-03-05", purpose="counter")
        self.assertTrue(self.row(ALPHA)["step"].startswith("Asked for a price."))


class DraftAmountTests(OverviewTestCase):
    def test_a_row_sends_the_quote_the_message_uses_not_the_price_it_displays(self):
        self.offer(ALPHA, 30000, add_ons="Tint:200", vin="5XYEXAMPLE0000001")
        self.offer(ALPHA, 31000, vin="5XYEXAMPLE0000002")
        row = self.row(ALPHA)
        self.assertEqual((row["kind"], row["theirs"]["otd"]), ("confirm_quote", 30000))
        self.assertEqual(row["own_amounts"], [31000])

    def test_a_replaced_price_is_not_sent(self):
        self.offer(ALPHA, 33000, date="2027-03-01")
        self.offer(ALPHA, 31500, date="2027-03-02")
        self.assertEqual(self.row(ALPHA)["own_amounts"], [31500])


class FoldTests(OverviewTestCase):
    def test_counters_alone_fold_after_eight_rows(self):
        self.offer(ALPHA, 30000)
        for number in range(10):
            dealer = self.ws.add_row("dealers", {"name": f"Extra {number}"})["id"]
            self.offer(dealer, 31000)
        self.assertEqual(self.overview()["your_move_shown"], 8)


if __name__ == "__main__":
    unittest.main()
