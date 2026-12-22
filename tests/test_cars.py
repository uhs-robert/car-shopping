"""The cars section: matching by VIN, what a car inherits, what stays unknown, and what never changes."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import unittest.mock
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from carshop import analysis, cars, cli, draft, export, schema
from carshop.schema import ValidationError
from carshop.web import server
from carshop.workspace import Workspace

TODAY = "2026-12-21"
VIN = "5XYEXAMPLE0000001"


def state_of(ws: Workspace) -> dict:
    return cars.with_cars(ws, analysis.build_state(ws, TODAY))


def car_of(ws: Workspace, vin: str) -> dict:
    return next(c for c in state_of(ws)["cars"] if c["id"] == vin)


def files_of(ws: Workspace) -> dict[str, str]:
    return {
        str(p.relative_to(ws.path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in ws.path.rglob("*")
        if p.is_file()
    }


class CarTestCase(unittest.TestCase):
    """A workspace as it was before cars existed: offers and vehicles only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "ws")
        self.ws.init()
        for name in ("cars", "specs"):
            self.ws.table_path(name).unlink()
        for name in ("Alpha Motors", "Beta Motors"):
            self.ws.add_row("dealers", {"name": name})
        self.ws.add_row("vehicles", {"id": "suv", "make": "Kia", "model": "Sportage"})
        self.ws.add_row("vehicles", {"id": "other", "make": "Kia", "model": "Seltos", "rank": "1"})

    def offer(self, dealer="alpha-motors", otd="30000", vin=VIN, **fields):
        base = {"dealer_id": dealer, "vehicle_id": "suv", "otd": otd, "otd_kind": "itemized", "vin": vin,
                "payment_method": "cash"}  # fmt: skip
        return self.ws.add_row("offers", {**base, **fields})


class ListingTests(CarTestCase):
    def test_every_offer_vin_is_a_car_and_reading_writes_nothing(self):
        self.offer()
        self.offer(vin="5xy example-0000001", dealer="beta-motors", round="2")
        self.offer(vin="SHORT123")
        self.offer(vin="")
        self.offer(vin="TBD")
        before = files_of(self.ws)
        for path in ("/api/state", "/api/cars", "/api/specs", "/api/schema", "/api/export.zip"):
            self.assertEqual(server.dispatch(self.ws, "GET", path).status, 200, path)
        state = state_of(self.ws)
        self.assertEqual(files_of(self.ws), before)
        found = {c["id"]: c for c in state["cars"]}
        self.assertEqual(set(found), {VIN, "SHORT123"})
        self.assertEqual(len(found[VIN]["offer_ids"]), 2)
        self.assertFalse(found["SHORT123"]["vin_complete"])
        self.assertEqual(found[VIN]["vehicle_id"], "suv")
        suv = next(m for m in state["models"] if m["id"] == "suv")
        self.assertEqual(len(suv["loose_offer_ids"]), 2)

    def test_cars_are_listed_by_the_price_the_list_shows_for_each(self):
        written, spoken, advertised = "5XYEXAMPLE0000001", "5XYEXAMPLE0000002", "5XYEXAMPLE0000003"
        unpriced = "5XYEXAMPLE0000000"
        self.offer(vin=written, otd="32000")
        self.offer(vin=spoken, otd="31000", otd_kind="estimate")
        self.offer(vin=advertised, otd="", otd_kind="advertised", advertised_price="20000")
        self.ws.save_car(unpriced, {"interest": "favorite"})
        # A quote nobody can cite still sorts by its number, and cars with no number come last.
        state = state_of(self.ws)
        by_price = [spoken, written, advertised, unpriced]
        self.assertEqual([c["id"] for c in state["cars"]], by_price)
        suv = next(m for m in state["models"] if m["id"] == "suv")
        self.assertEqual(suv["car_ids"], by_price[:3])

    def test_unrecorded_facts_stay_unknown(self):
        self.offer()
        car = car_of(self.ws, VIN)
        self.assertTrue(all(s["value"] is None for s in car["specs"].values()))
        self.assertEqual(
            (car["availability"], car["advertised"], car["msrp"], car["dealer_id"]), ("", None, None, "")
        )
        self.assertEqual(car["quoted_by"], "alpha-motors")
        self.assertFalse(car["stale"])

    def test_sticker_msrp_wins_and_disagreement_is_listed(self):
        self.offer(msrp="33000", msrp_source="sticker", date="2026-12-01")
        self.offer(msrp="34000", msrp_source="quoted", date="2026-12-10")
        car = car_of(self.ws, VIN)
        self.assertEqual((car["msrp"], car["msrp_disagrees"]), (33000.0, [33000.0, 34000.0]))

    def test_listing_link_must_be_http(self):
        for url in ("javascript:alert(1)", "file:///etc/passwd", "//evil.example"):
            with self.assertRaises(ValidationError, msg=url):
                self.ws.save_car(VIN, {"listing_url": url})
        self.ws.table_path("cars").write_text(f"id,listing_url\n{VIN},javascript:alert(1)\n")
        self.assertEqual(car_of(self.ws, VIN)["listing_url"], "")

    def test_availability_is_dated_and_goes_stale(self):
        self.offer()
        row = self.ws.save_car(VIN.lower(), {"availability": "for_sale"})
        self.assertEqual(row["id"], VIN)
        self.assertTrue(row["checked_on"])
        self.ws.save_car(VIN, {"checked_on": "2026-12-17"})
        self.assertTrue(car_of(self.ws, VIN)["stale"])
        again = self.ws.save_car(VIN, {"availability": "sold", "checked_on": "2026-12-17"})
        self.assertNotEqual(again["checked_on"], "2026-12-17")
        self.assertFalse(car_of(self.ws, VIN)["stale"])


class SpecTests(CarTestCase):
    def test_own_fact_wins_model_fact_is_inherited_and_varies_is_not(self):
        self.offer()
        self.ws.set_specs(
            {"heated_seats": "Y", "sunroof": "varies", "mpg": "28"}, "brochure", vehicle_id="suv"
        )
        self.ws.set_specs({"mpg": "25 mpg"}, "sticker", vin=VIN)
        specs = car_of(self.ws, VIN)["specs"]
        self.assertEqual((specs["heated_seats"]["value"], specs["heated_seats"]["from_model"]), ("yes", True))
        self.assertEqual((specs["mpg"]["value"], specs["mpg"]["source"]), ("25", "sticker"))
        self.assertEqual((specs["sunroof"]["value"], specs["sunroof"]["source"]), (None, ""))

    def test_a_weaker_source_never_replaces_a_stronger_one(self):
        self.ws.set_specs({"drivetrain": "awd"}, "owner", vin=VIN)
        self.ws.set_specs({"mpg": "25"}, "sticker", vin=VIN)
        written, skipped = self.ws.set_specs(
            {"drivetrain": "FWD", "mpg": "28", "odometer": "1,840"}, "listing", vin=VIN
        )
        self.assertEqual([r["name"] for r in written], ["odometer"])
        self.assertEqual(len(skipped), 2)
        specs = car_of(self.ws, VIN)["specs"]
        self.assertEqual((specs["drivetrain"]["value"], specs["odometer"]["value"]), ("AWD", "1840"))

    def test_a_makers_figure_never_replaces_a_magazine_test(self):
        self.ws.set_specs({"zero_to_sixty": "8.5"}, "brochure", vehicle_id="suv")
        self.ws.set_specs({"zero_to_sixty": "9.1"}, "magazine", vehicle_id="suv", note="Tested:\n AWD")
        _, skipped = self.ws.set_specs({"zero_to_sixty": "8.5"}, "brochure", vehicle_id="suv")
        self.assertEqual(len(skipped), 1)
        self.offer()
        fact = car_of(self.ws, VIN)["specs"]["zero_to_sixty"]
        self.assertEqual((fact["value"], fact["source"], fact["note"]), ("9.1", "magazine", "Tested: AWD"))

    def test_only_the_owner_replaces_an_agency_rating(self):
        def record(stars, source):
            _, skipped = self.ws.set_specs({"government_stars": stars}, source, vin=VIN)
            (row,) = self.ws.read_table("specs")
            return row["value"], row["source"], len(skipped)

        record("4 of 5 stars", "sticker")
        self.assertEqual(record("5 of 5 stars", "agency"), ("5 of 5 stars", "agency", 0))
        self.assertEqual(record("4 of 5 stars", "sticker"), ("5 of 5 stars", "agency", 1))
        self.assertEqual(record("3 of 5 stars", "owner"), ("3 of 5 stars", "owner", 0))

    def test_a_models_agency_rating_beats_a_cars_weaker_facts(self):
        self.offer()
        self.ws.set_specs({"government_stars": "5 of 5 stars"}, "agency", vehicle_id="suv")

        def shown():
            fact = car_of(self.ws, VIN)["specs"]["government_stars"]
            return fact["value"], fact["source"], fact["from_model"]

        for source in ("listing", "sticker"):
            self.ws.set_specs({"government_stars": "4 of 5 stars"}, source, vin=VIN)
            self.assertEqual(shown(), ("5 of 5 stars", "agency", True))
        self.ws.set_specs({"government_stars": "2 of 5 stars"}, "agency", vin=VIN)
        self.assertEqual(shown(), ("2 of 5 stars", "agency", False))
        self.ws.set_specs({"government_stars": "3 of 5 stars"}, "owner", vin=VIN)
        self.assertEqual(shown(), ("3 of 5 stars", "owner", False))

    def test_a_cars_own_fact_beats_a_model_fact_that_is_not_an_agency_rating(self):
        self.offer()
        self.ws.set_specs({"government_stars": "4 of 5 stars"}, "listing", vin=VIN)
        for stars, source in (("5 of 5 stars", "sticker"), ("varies", "agency")):
            self.ws.set_specs({"government_stars": stars}, source, vehicle_id="suv")
            fact = car_of(self.ws, VIN)["specs"]["government_stars"]
            self.assertEqual((fact["value"], fact["source"], fact["from_model"]), ("4 of 5 stars", "listing", False))

    def test_a_note_never_outlives_its_value(self):
        written, _ = self.ws.set_specs({"mpg": "25"}, "magazine", vin=VIN, note="Tested on AWD")
        self.ws.update_row("specs", written[0]["id"], {"checked_on": "2026-12-01"})
        self.assertEqual(self.ws.read_table("specs")[0]["note"], "Tested on AWD")
        self.ws.update_row("specs", written[0]["id"], {"value": "26"})
        self.assertEqual(self.ws.read_table("specs")[0]["note"], "")
        self.ws.set_specs({"mpg": "25"}, "sticker", vin=VIN, note="City")
        self.ws.set_specs({"mpg": "27"}, "owner", vin=VIN)
        self.assertEqual(self.ws.read_table("specs")[0]["note"], "")

    def test_a_specs_file_from_before_notes_loads_and_saves(self):
        self.ws.table_path("specs").write_text(
            "id,vehicle_id,vin,name,value,source,source_url,checked_on\n"
            f"s1,,{VIN},mpg,25,sticker,,2026-12-01\n",
            encoding="utf-8",
        )
        self.assertEqual(car_of(self.ws, VIN)["specs"]["mpg"]["note"], "")
        self.ws.set_specs({"cargo": "39"}, "listing", vin=VIN)
        self.assertEqual([(r["value"], r["note"]) for r in self.ws.read_table("specs")], [("25", ""), ("39", "")])

    def test_bad_values_change_nothing(self):
        for values, subject in (
            ({"mpg": "25", "drivetrain": "both"}, {"vin": VIN}),
            ({"heated_seats": "unknown"}, {"vin": VIN}),
            ({"drivetrain": "varies"}, {"vin": VIN}),
            ({"exterior_color": "Red"}, {"vehicle_id": "suv"}),
            ({"nonsense": "1"}, {"vin": VIN}),
            ({"mpg": ""}, {"vin": VIN}),
            ({"mpg": "25"}, {"vin": VIN, "vehicle_id": "suv"}),
        ):
            with self.assertRaises(ValidationError, msg=values):
                self.ws.set_specs(values, "listing", **subject)
        self.assertEqual(self.ws.read_table("specs"), [])

    def test_owner_removes_a_fact_and_one_subject_has_one_fact(self):
        self.ws.set_specs({"mpg": "25"}, "sticker", vin=VIN)
        with self.assertRaises(ValidationError):
            self.ws.add_row("specs", {"vin": VIN.lower(), "name": "mpg", "value": "30", "source": "listing"})
        self.ws.set_specs({"mpg": ""}, "owner", vin=VIN)
        self.assertEqual(self.ws.read_table("specs"), [])

    def test_set_specs_cannot_replace_the_owners_value(self):
        written, _ = self.ws.set_specs({"drivetrain": "FWD"}, "owner", vin=VIN)
        argv = ["--workspace", str(self.ws.path), "set", "specs", written[0]["id"], "value=AWD"]
        err = StringIO()
        with redirect_stderr(err), redirect_stdout(StringIO()):
            self.assertNotEqual(cli.main(argv), 0)
        self.assertIn("specs set", err.getvalue())
        self.assertEqual(self.ws.read_table("specs")[0]["value"], "FWD")

    def test_a_padded_vehicle_id_names_the_same_model(self):
        self.ws.set_specs({"cargo": "39"}, "owner", vehicle_id="suv")
        _, skipped = self.ws.set_specs({"cargo": "52"}, "listing", vehicle_id="suv ")
        self.assertEqual((len(skipped), len(self.ws.read_table("specs"))), (1, 1))

    def test_removing_an_unknown_spec_or_model_is_an_error(self):
        self.ws.set_specs({"drivetrain": "AWD"}, "owner", vin=VIN)
        for values, subject in (({"drivetrian": ""}, {"vin": VIN}), ({"mpg": ""}, {"vehicle_id": "sux"})):
            with self.assertRaises(ValidationError, msg=values):
                self.ws.set_specs(values, "owner", **subject)
        self.assertEqual(self.ws.set_specs({"mpg": ""}, "owner", vin=VIN), ([], []))

    def test_a_spec_added_to_the_list_needs_nothing_else(self):
        self.offer()
        spec = {"key": "towing", "label": "Towing limit", "kind": "number", "unit": "lb", "group": "size"}
        with unittest.mock.patch.dict(schema.SPECS, {"towing": spec}):
            self.ws.set_specs({"towing": "2,500 lb"}, "brochure", vehicle_id="suv")
            state = state_of(self.ws)
        self.assertEqual(state["cars"][0]["specs"]["towing"]["value"], "2500")
        self.assertIn(spec, state["spec_list"])


class RenameAndDeleteTests(CarTestCase):
    def test_rename_moves_notes_specs_and_offers(self):
        self.offer(vin="5xyexample000000l")
        self.ws.save_car("5XYEXAMPLE000000L", {"pros": "Quiet; Roomy", "notes": "Ask for Pat\nthen Lee"})
        self.ws.set_specs({"mpg": "25"}, "sticker", vin="5XYEXAMPLE000000L", note="Combined")
        self.ws.rename_car("5xyexample000000l", VIN)
        state = state_of(self.ws)
        self.assertEqual([c["id"] for c in state["cars"]], [VIN])
        car = state["cars"][0]
        self.assertEqual((car["pros"], car["specs"]["mpg"]["value"]), (["Quiet", "Roomy"], "25"))
        self.assertEqual((car["specs"]["mpg"]["note"], len(car["offer_ids"])), ("Combined", 1))
        self.assertEqual(car["notes"], "Ask for Pat\nthen Lee")

    def test_a_cars_file_from_before_general_notes_loads_and_saves(self):
        self.ws.table_path("cars").write_text(
            "id,vehicle_id,dealer_id,listing_url,availability,checked_on,interest,pros,cons,drive_notes\n"
            f"{VIN},suv,,,,,,Quiet,,\n",
            encoding="utf-8",
        )
        self.assertEqual(car_of(self.ws, VIN)["notes"], "")
        self.ws.save_car(VIN, {"notes": "Roof rack is optional"})
        car = car_of(self.ws, VIN)
        self.assertEqual((car["pros"], car["notes"]), (["Quiet"], "Roof rack is optional"))

    def test_rename_refuses_to_merge_two_sets_of_notes(self):
        self.ws.save_car(VIN, {"pros": "a"})
        self.ws.save_car("5XYEXAMPLE0000002", {"pros": "b"})
        with self.assertRaises(ValidationError):
            self.ws.rename_car(VIN, "5XYEXAMPLE0000002")
        self.assertEqual(len(self.ws.read_table("cars")), 2)

    def test_rename_onto_the_car_that_holds_the_only_notes_keeps_them(self):
        self.offer(vin="5XYEXAMPLE000000L")
        self.ws.save_car(VIN, {"pros": "Quiet"})
        self.ws.set_specs({"mpg": "25"}, "sticker", vin=VIN)
        self.ws.save_car("5XYEXAMPLE000000L", {"interest": ""})
        self.ws.rename_car("5XYEXAMPLE000000L", VIN)
        car = car_of(self.ws, VIN)
        self.assertEqual(
            (car["pros"], car["specs"]["mpg"]["value"], len(car["offer_ids"])), (["Quiet"], "25", 1)
        )
        self.assertEqual([r["id"] for r in self.ws.read_table("cars")], [VIN])

    def test_a_half_finished_rename_completes_on_retry(self):
        typo = "5XYEXAMPLE000000L"
        self.offer(vin=typo)
        self.ws.save_car(typo, {"pros": "Quiet"})
        self.ws.set_specs({"mpg": "25"}, "sticker", vin=typo)
        write = self.ws.write_table

        def fail_on_specs(table, rows):
            if table == "specs":
                raise OSError("locked")
            write(table, rows)

        with unittest.mock.patch.object(self.ws, "write_table", fail_on_specs), self.assertRaises(OSError):
            self.ws.rename_car(typo, VIN)
        self.ws.rename_car(typo, VIN)
        car = car_of(self.ws, VIN)
        self.assertEqual(
            (car["pros"], car["specs"]["mpg"]["value"], len(car["offer_ids"])), (["Quiet"], "25", 1)
        )
        self.assertEqual([c["id"] for c in state_of(self.ws)["cars"]], [VIN])

    def test_a_refused_rename_never_advises_deleting(self):
        self.ws.set_specs({"mpg": "25"}, "owner", vin=VIN)
        self.ws.set_specs({"mpg": "30"}, "listing", vin="5XYEXAMPLE0000002")
        with self.assertRaises(ValidationError) as refusal:
            self.ws.rename_car(VIN, "5XYEXAMPLE0000002")
        self.assertNotIn("delete", str(refusal.exception))
        self.assertEqual(len(self.ws.read_table("specs")), 2)

    def test_a_car_with_notes_but_no_offers_stays_listed(self):
        offer = self.offer()
        self.ws.save_car(VIN, {"drive_notes": "Quiet"})
        self.ws.update_row("offers", offer["id"], {"vin": "5XYEXAMPLE0000009"})
        self.assertEqual({c["id"] for c in state_of(self.ws)["cars"]}, {VIN, "5XYEXAMPLE0000009"})

    def test_referenced_models_and_dealers_cannot_be_deleted(self):
        self.ws.save_car(VIN, {"vehicle_id": "suv", "dealer_id": "beta-motors"})
        self.ws.set_specs({"mpg": "25"}, "brochure", vehicle_id="other")
        for table, row_id in (("vehicles", "suv"), ("vehicles", "other"), ("dealers", "beta-motors")):
            with self.assertRaises(ValidationError, msg=row_id):
                self.ws.delete_row(table, row_id)

    def test_model_notes_survive_the_config_round_trip(self):
        self.ws.update_row("vehicles", "suv", {"pros": "a; b", "drive_notes": 'Line "one"\nline two\x7f'})
        row = next(v for v in self.ws.read_table("vehicles") if v["id"] == "suv")
        self.assertEqual((row["pros"], row["drive_notes"]), ("a; b", 'Line "one"\nline two\x7f'))


class ModelTests(CarTestCase):
    def test_a_models_prices_follow_the_car_not_the_offers_model(self):
        offer = self.offer(vehicle_id="")
        self.ws.save_car(VIN, {"vehicle_id": "suv"})
        moved = self.offer(vin="5XYEXAMPLE0000002", otd="29000")
        self.ws.save_car("5XYEXAMPLE0000002", {"vehicle_id": "other"})
        models = {m["id"]: m for m in state_of(self.ws)["models"]}
        self.assertEqual(
            (models["suv"]["best_offer"], models["other"]["best_offer"]), (offer["id"], moved["id"])
        )


class BestOfferAndSoldTests(CarTestCase):
    def setUp(self):
        super().setUp()
        self.offer(dealer="alpha-motors", otd="30000")
        self.offer(dealer="beta-motors", otd="31000", vin="5XYEXAMPLE0000002")

    def best(self):
        return analysis.build_state(self.ws, TODAY)["best"]

    def test_interest_and_availability_never_change_the_best_offer(self):
        before = self.best()
        self.ws.save_car(VIN, {"interest": "ruled_out", "availability": "sold"})
        self.ws.save_car("5XYEXAMPLE0000002", {"interest": "favorite", "availability": "for_sale"})
        self.assertEqual(self.best(), before)

    def test_a_sold_price_to_beat_is_warned_about_everywhere_it_is_used(self):
        self.ws.set_setting("rounds.current", 2)
        self.ws.save_car(VIN, {"availability": "sold"})
        state = analysis.build_state(self.ws, TODAY)
        self.assertEqual([o["car_sold"] for o in state["offers"]], [True, False])
        self.assertTrue(
            any("marked sold" in a["text"] for a in state["actions"] if a["dealer_id"] == "beta-motors")
        )
        context = draft.draft_context(self.ws, "beta-motors", today=TODAY)
        self.assertTrue(context["best_competing"]["sold"])
        self.assertTrue(any("marked sold" in w and "Alpha" not in w for w in context["warnings"]))
        out = StringIO()
        with redirect_stdout(out):
            cli.main(["--workspace", str(self.ws.path), "status"])
        self.assertIn("marked sold", out.getvalue())
        brief = export.visit_brief(self.ws, "beta-motors", TODAY)
        self.assertTrue(brief["best_competing"]["sold"])
        sheet = export.render_brief_text(brief)
        self.assertGreater(sheet.index("has been sold"), sheet.index("fold back"))

    def test_visit_says_so_only_in_the_limits_window_data(self):
        self.ws.save_car(VIN, {"availability": "sold"})
        offer = self.ws.read_table("offers")[1]
        words = export.load_tactics_data()["visit_lines"]
        request = {"offer_id": offer["id"], "spoken": 30500}
        result = analysis.visit_decision(self.ws, "beta-motors", request, words)
        self.assertEqual((result["code"], result["cls"]), ("spoken_no_beat", "leave"))
        note = result["limits"]["sold_note"]
        self.assertIn("has been sold", note)
        for secret in ("Alpha", "target", "walk"):
            self.assertNotIn(secret, note)
        page_text = " ".join(str(result[k]) for k in ("word", "why", "line", "push_line"))
        self.assertNotIn("sold", page_text)

    def test_no_note_while_the_other_car_is_for_sale(self):
        offer = self.ws.read_table("offers")[1]
        words = export.load_tactics_data()["visit_lines"]
        result = analysis.visit_decision(self.ws, "beta-motors", {"offer_id": offer["id"]}, words)
        self.assertEqual(result["limits"]["sold_note"], "")


class ApiAndCliTests(CarTestCase):
    def call(self, method, path, body):
        response = server.dispatch(self.ws, method, path, json.dumps(body).encode(), "application/json")
        return response.status, json.loads(response.body)

    def test_first_save_on_an_offer_car_adds_its_row(self):
        self.offer()
        status, row = self.call("PATCH", f"/api/cars/{VIN}", {"interest": "favorite"})
        self.assertEqual((status, row["interest"]), (200, "favorite"))
        status, _ = self.call("POST", "/api/spec-facts", {"vin": VIN, "name": "mpg", "value": "26"})
        self.assertEqual(status, 200)
        self.assertEqual(car_of(self.ws, VIN)["specs"]["mpg"]["source"], "owner")
        self.assertEqual(self.call("POST", "/api/cars", {"id": VIN.lower()})[0], 400)
        self.assertEqual(self.call("POST", "/api/cars", {"id": ""})[0], 400)

    def test_a_zero_or_false_value_is_saved_and_only_an_empty_one_clears(self):
        for name, value, saved in (("odometer", 0, "0"), ("heated_seats", False, "no")):
            status, _ = self.call("POST", "/api/spec-facts", {"vin": VIN, "name": name, "value": value})
            self.assertEqual(status, 200)
            self.assertEqual({r["name"]: r["value"] for r in self.ws.read_table("specs")}[name], saved)
        for body in ({"value": None}, {}):
            self.call("POST", "/api/spec-facts", {"vin": VIN, "name": "odometer", **body})
        self.assertEqual([r["name"] for r in self.ws.read_table("specs")], ["heated_seats"])

    def test_cli_fills_lists_renames_and_exports(self):
        self.offer()
        path = str(self.ws.path)

        def run(*argv):
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["--workspace", path, *argv]), 0)
            return out.getvalue()

        run("specs", "set", "--vin", VIN.lower(), "--source", "sticker", "--note", "AWD test", "drivetrain=awd", "mpg=25")
        self.assertIn("Skipped mpg", run("specs", "set", "--vin", VIN, "--source", "listing", "mpg=30"))
        self.assertIn("AWD  [sticker]  (AWD test)", run("cars", "show", VIN))
        run("set", "cars", VIN, "availability=for_sale", "notes=Ask for Pat Lee")
        self.assertIn("notes:\n  Ask for Pat Lee", run("cars", "show", VIN))
        self.assertIn("for_sale", run("cars", "list"))
        self.assertIn("drivetrain", run("specs", "names"))
        run("cars", "rename", VIN, "5XYEXAMPLE0000007")
        run("export", "csv", "--out", str(self.ws.path / "out.zip"))
        with zipfile.ZipFile(self.ws.path / "out.zip") as archive:
            self.assertIn("5XYEXAMPLE0000007", archive.read("cars.csv").decode())
            self.assertIn("Ask for Pat Lee", archive.read("cars.csv").decode())
            self.assertIn("drive_notes", archive.read("vehicles.csv").decode())
            self.assertIn("AWD test", archive.read("specs.csv").decode())


class SampleTests(unittest.TestCase):
    def test_every_spec_has_a_group_the_pages_draw(self):
        for key, spec in schema.SPECS.items():
            with self.subTest(key):
                self.assertIn(spec.get("group"), ("deciding", "performance", "size", "safety", "comfort"))

    def test_sample_cars_and_specs_are_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp) / "ws")
            ws.init(sample=True)
            dealers, vehicles = ({r["id"] for r in ws.read_table(t)} for t in ("dealers", "vehicles"))
            for table in ("cars", "specs", "offers"):
                for row in ws.read_table(table):
                    self.assertEqual(schema.validate_row(table, row, dealers, vehicles), row)


if __name__ == "__main__":
    unittest.main()
