"""Picture records: what is accepted, and that rows and files never get out of step."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from carshop import cli, export, pictures, schema
from carshop.schema import ValidationError
from carshop.web import server
from carshop.workspace import REPO_ROOT, SAMPLE_WORKSPACE, Workspace
from tests.test_cars import VIN, CarTestCase, state_of

# Tiny real files: a drawing tool made them, so their structure is not this module's own idea.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAAAAABX3VL4AAAADklEQVQI12OsY2BiYAAAAogAgvUbKvUAAAAASUVORK5CYII="
)
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8Q"
    "EBEQCgwSExIQEw8QEBD/wAALCAACAAIBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAAA//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAI"
    "AQEAAD8AJ//Z"
)
PROGRESSIVE_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8Q"
    "EBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQ"
    "EBAQEBAQEBD/wgARCAAIAAgDAREAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAAB//EABUBAQEAAAAAAAAAAAAAAAAAAAYH/9oA"
    "DAMBAAIQAxAAAAEacUf/xAAVEAEBAAAAAAAAAAAAAAAAAAAAFP/aAAgBAQABBQK9/8QAFhEAAwAAAAAAAAAAAAAAAAAAABdi/9oA"
    "CAEDAQE/AWBR/8QAFhEAAwAAAAAAAAAAAAAAAAAAABdi/9oACAECAQE/AVrB/8QAFRABAQAAAAAAAAAAAAAAAAAAADH/2gAIAQEA"
    "Bj8Cr//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAT8hP//aAAwDAQACAAMAAAAQ3//EABYRAAMAAAAAAAAAAAAAAAAAAAAR"
    "8P/aAAgBAwEBPxC2f//EABYRAAMAAAAAAAAAAAAAAAAAAAAR8P/aAAgBAgEBPxCEf//EABYQAAMAAAAAAAAAAAAAAAAAAABxkf/a"
    "AAgBAQABPxBVP//Z"
)
WEBP = base64.b64decode("UklGRiQAAABXRUJQVlA4IBgAAABQAQCdASoCAAIAAgA0JaQABHQAAP5oAAA=")
LOSSLESS_WEBP = base64.b64decode("UklGRh4AAABXRUJQVlA4TBEAAAAvAUAAAAdQv/rVr/+BiOh/AAA=")


class PictureTestCase(CarTestCase):
    def setUp(self):
        super().setUp()
        self.outside = self.ws.path.parent

    def source(self, data: bytes = PNG, name: str = "source.png") -> Path:
        path = self.outside / name
        path.write_bytes(data)
        return path

    def add(self, data: bytes = PNG, **fields) -> dict:
        view = "exterior" if fields.get("vehicle_id") else "listing"
        fields = {"view": view, "credit": "Alpha", **fields}
        if "vehicle_id" not in fields:
            fields.setdefault("vin", VIN)
        return pictures.add_picture(self.ws, self.source(data), **fields)

    def files(self) -> list[str]:
        if not self.ws.pictures_dir.is_dir():
            return []
        return sorted(p.name for p in self.ws.pictures_dir.iterdir() if not p.name.startswith("."))

    def ids(self) -> list[str]:
        return [r["id"] for r in self.ws.read_table("pictures")]

    def assert_refused(self, message: str, action) -> None:
        with self.assertRaises(ValidationError) as caught:
            action()
        self.assertIn(message, str(caught.exception))

    def cli(self, *argv: str) -> tuple[int, str]:
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = cli.main(["--workspace", str(self.ws.path), *argv])
        return code, out.getvalue()


class ContentTests(PictureTestCase):
    def test_the_content_decides_the_type_not_the_name(self):
        samples = {
            "jpg": (JPEG, PROGRESSIVE_JPEG, JPEG + b"appended"),
            "png": (PNG,),
            "webp": (WEBP, LOSSLESS_WEBP),
        }
        for extension, group in samples.items():
            for data in group:
                path = self.source(data, "misleading.gif")
                row = pictures.add_picture(self.ws, path, "exterior", vehicle_id="suv", credit="Kia")
                self.assertEqual(row["file"], f"{row['id']}.{extension}")
                self.assertEqual((self.ws.pictures_dir / row["file"]).read_bytes(), data)

    def test_other_content_is_refused_under_any_name(self):
        for data in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html></html>", b"GIF89a" + b"\0" * 20):
            for name in ("car.png", "car.jpg", "car.webp"):
                path = self.source(data, name)
                self.assert_refused(
                    "not a complete",
                    lambda path=path: pictures.add_picture(self.ws, path, "listing", vin=VIN, credit="Alpha"),
                )
        self.assertEqual((self.ids(), self.files()), ([], []))

    def test_cut_off_and_empty_files_are_refused(self):
        for data in (PNG, JPEG, PROGRESSIVE_JPEG, WEBP, LOSSLESS_WEBP):
            for length in range(len(data)):
                self.assertIsNone(pictures.image_type(data[:length]), length)
        self.assert_refused("is empty", lambda: self.add(b""))
        self.assert_refused("not a complete", lambda: self.add(PNG[:-1]))
        self.assertEqual(self.files(), [])

    def test_a_thumbnail_does_not_make_a_cut_off_jpeg_whole(self):
        app1 = b"\xff\xe1" + (len(JPEG) + 2).to_bytes(2, "big") + JPEG
        whole = JPEG[:2] + app1 + JPEG[2:]
        self.assertEqual(pictures.image_type(whole), "jpg")
        self.assertIsNone(pictures.image_type(whole[:-2]))

    def test_the_size_limit_is_five_megabytes(self):
        padded = JPEG + b"\0" * (schema.MAX_PICTURE_BYTES - len(JPEG))
        self.add(padded)
        self.assert_refused("over 5 MB", lambda: self.add(padded + b"\0"))
        self.assertEqual(self.files(), ["p1.jpg"])

    def test_a_source_that_is_not_a_plain_file_is_refused(self):
        link = self.outside / "link.png"
        link.symlink_to(self.source())
        fifo = self.outside / "pipe.png"
        os.mkfifo(fifo)
        cases = ((link, "symlink"), (fifo, ""), (self.outside, ""), (self.outside / "no.png", "cannot read"))
        for path, message in cases:
            self.assert_refused(
                message, lambda path=path: pictures.add_picture(self.ws, path, "listing", vin=VIN, credit="Alpha")
            )
        self.assertEqual(self.files(), [])

    def test_a_refused_row_writes_no_file(self):
        self.assert_refused("exactly one", lambda: self.add(vin="", vehicle_id=""))
        self.assert_refused("exactly one", lambda: self.add(vin=VIN, vehicle_id="suv"))
        self.assert_refused("must be a VIN", lambda: self.add(vin="TBD"))
        self.assert_refused("not a known vehicle", lambda: self.add(vehicle_id="nope"))
        self.assert_refused("view must be", lambda: self.add(view="top"))
        self.assert_refused("http", lambda: self.add(source_url="javascript:alert(1)"))
        self.assertFalse(self.ws.pictures_dir.exists())

    def test_the_view_must_fit_a_car_or_a_model(self):
        for view in ("exterior", "interior"):
            self.assert_refused("a car (vin) takes listing", lambda view=view: self.add(view=view))
        self.assert_refused(
            "a model (vehicle_id) takes exterior or interior",
            lambda: self.add(view="listing", vehicle_id="suv"),
        )
        self.assertEqual(self.files(), [])
        self.add()
        self.add(view="interior", vehicle_id="suv")
        self.assert_refused("takes listing", lambda: self.ws.update_row("pictures", "p1", {"view": "exterior"}))
        self.assert_refused("takes exterior", lambda: self.ws.update_row("pictures", "p2", {"view": "listing"}))

    def test_a_picture_must_show_its_source(self):
        self.assert_refused("page address or a credit", lambda: self.add(credit="  "))
        self.assertEqual(self.files(), [])
        self.add(credit="", source_url="https://example.com/car")
        self.add()
        for row_id, column in (("p1", "source_url"), ("p2", "credit")):
            self.assert_refused(
                "page address or a credit",
                lambda row_id=row_id, column=column: self.ws.update_row("pictures", row_id, {column: ""}),
            )

    def test_eight_per_car_or_model(self):
        for _ in range(schema.MAX_PICTURES):
            self.add()
        self.assert_refused("already 8", self.add)
        self.add(vehicle_id="suv")
        self.assertEqual(len(self.files()), 9)


class ConsistencyTests(PictureTestCase):
    def test_a_save_that_fails_leaves_only_a_leftover_that_is_never_reused(self):
        for error in (OSError("disk full"), KeyboardInterrupt()):
            with unittest.mock.patch.object(self.ws, "write_table", side_effect=error):
                self.assertRaises(type(error), self.add)
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.files(), ["p1.png", "p2.png"])
        self.assertEqual(self.add()["id"], "p3")

    def test_a_file_that_cannot_be_written_gets_no_row(self):
        real = Path.replace

        def fail_on_the_picture(path, target):
            if Path(target).name == "p1.png":
                raise OSError("disk full")
            return real(path, target)

        with unittest.mock.patch.object(Path, "replace", fail_on_the_picture):
            self.assertRaises(OSError, self.add)
        self.assertEqual(self.ids(), [])
        self.assertNotIn("p1.png", self.files())
        self.assertEqual(self.add()["id"], "p2")

    def test_a_remove_that_cannot_save_keeps_the_picture(self):
        self.add()
        with unittest.mock.patch.object(self.ws, "write_table", side_effect=OSError("disk full")):
            self.assertRaises(OSError, pictures.remove_picture, self.ws, "p1")
        self.assertEqual((self.ids(), self.files()), (["p1"], ["p1.png"]))

    def test_a_remove_that_cannot_delete_leaves_a_leftover_and_says_so(self):
        self.add()
        real = Path.unlink

        def refuse_the_picture(path, missing_ok=False):
            if path.name == "p1.png":
                raise PermissionError("not allowed")
            real(path, missing_ok=missing_ok)

        with unittest.mock.patch.object(Path, "unlink", refuse_the_picture):
            _, warning = pictures.remove_picture(self.ws, "p1")
        self.assertIn("could not delete", warning)
        self.assertEqual((self.ids(), self.files()), ([], ["p1.png"]))
        self.assertEqual(self.add()["id"], "p2")

    def test_a_removed_id_is_never_used_again(self):
        self.add()
        self.add()
        pictures.remove_picture(self.ws, "p2")
        self.assertEqual(self.add()["id"], "p3")
        pictures.remove_picture(self.ws, "p3")
        pictures.remove_picture(self.ws, "p1")
        self.assertEqual(self.add()["id"], "p4")

    def test_rows_without_a_counter_are_not_reused_either(self):
        self.add()
        self.add()
        (self.ws.pictures_dir / pictures.LAST_ID_FILE).unlink()
        pictures.remove_picture(self.ws, "p2")
        self.assertEqual(self.add()["id"], "p3")

    def test_adds_at_the_same_time_keep_every_row(self):
        real = pictures._highest_number

        def slow(*args):
            number = real(*args)
            time.sleep(0.02)
            return number

        source, errors = self.source(), []

        def add():
            try:
                pictures.add_picture(Workspace(self.ws.path), source, "listing", vin=VIN, credit="Alpha")
            except ValidationError as exc:
                errors.append(exc)

        with unittest.mock.patch.object(pictures, "_highest_number", slow):
            threads = [threading.Thread(target=add) for _ in range(10)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        # Ten tried and eight fit, so the limit held under the race too.
        self.assertEqual(len(errors), 2, errors)
        self.assertEqual(sorted(self.ids()), [f"p{n}" for n in range(1, 9)])
        self.assertEqual(self.files(), [f"p{n}.png" for n in range(1, 9)])

    def test_a_model_cannot_be_deleted_while_a_picture_of_it_is_being_added(self):
        real = pictures._write_durably
        refusals = []

        def delete():
            try:
                Workspace(self.ws.path).delete_row("vehicles", "suv")
            except ValidationError as exc:
                refusals.append(str(exc))

        deleting = threading.Thread(target=delete)

        def delete_midway(*args):
            # After the add has checked the model exists, and before it saves the row.
            if not deleting.ident:
                deleting.start()
                deleting.join(timeout=0.5)
            real(*args)

        with unittest.mock.patch.object(pictures, "_write_durably", delete_midway):
            self.add(vehicle_id="suv")
        deleting.join(timeout=20)
        self.assertIn("suv", [v["id"] for v in self.ws.read_table("vehicles")])
        self.assertIn("still has pictures", "".join(refusals))

    def test_another_process_waits_for_the_lock(self):
        command = [sys.executable, "-m", "carshop", "--workspace", str(self.ws.path), "pictures", "add"]
        command += ["--vin", VIN, "--view", "listing", "--credit", "Alpha", "--file", str(self.source())]
        with self.ws.pictures_lock():
            child = subprocess.Popen(command, cwd=REPO_ROOT, stdout=subprocess.DEVNULL)
            self.addCleanup(child.kill)
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=1)
            self.assertEqual(self.ids(), [])
        self.assertEqual(child.wait(timeout=20), 0)
        self.assertEqual(self.ids(), ["p1"])


class HandEditedTests(PictureTestCase):
    """pictures.csv and the folder can be changed by hand, so neither is trusted."""

    def set_file(self, name: str) -> None:
        rows = self.ws.read_table("pictures")
        rows[0]["file"] = name
        self.ws.write_table("pictures", rows)

    def test_a_name_outside_the_folder_is_never_opened_or_deleted(self):
        target = self.source(name="keep.png")
        for name in ("../../keep.png", str(target), "../config.toml", "p1.png/..", "p1.svg", ""):
            self.add()
            self.set_file(name)
            row = self.ws.read_table("pictures")[0]
            self.assertIsNone(pictures.stored_file(self.ws, row), name)
            self.assertTrue(pictures.list_pictures(self.ws)[0]["missing"])
            _, warning = pictures.remove_picture(self.ws, row["id"])
            self.assertIn("left", warning)
            self.assertTrue(target.is_file() and self.ws.config_path.is_file())

    def test_removing_a_symlink_keeps_what_it_points_at(self):
        target = self.source(name="keep.png")
        row = self.add()
        stored = self.ws.pictures_dir / row["file"]
        stored.unlink()
        stored.symlink_to(target)
        self.assertIsNone(pictures.stored_file(self.ws, row))
        pictures.remove_picture(self.ws, row["id"])
        self.assertEqual(target.read_bytes(), PNG)
        self.assertEqual(self.files(), [])

    def test_a_planted_symlink_is_never_written_through(self):
        target = self.outside / "keep.txt"
        target.write_text("keep")
        self.ws.pictures_dir.mkdir()
        for name in ("p1.png", "p3.png.tmp", ".last_id.tmp"):
            (self.ws.pictures_dir / name).symlink_to(target)
        self.assertEqual(self.add()["id"], "p4")
        self.assertEqual(target.read_text(), "keep")

    def test_a_symlinked_folder_is_refused(self):
        row = self.add()
        elsewhere = self.outside / "elsewhere"
        self.ws.pictures_dir.rename(elsewhere)
        self.ws.pictures_dir.symlink_to(elsewhere)
        self.assert_refused("symlink", self.add)
        self.assertIsNone(pictures.stored_file(self.ws, row))
        _, warning = pictures.remove_picture(self.ws, row["id"])
        self.assertIn("left", warning)
        self.assertTrue((elsewhere / row["file"]).is_file())

    def test_the_table_commands_cannot_part_a_row_from_its_file(self):
        self.add()
        for action in (
            lambda: self.ws.add_row("pictures", {"vin": VIN, "view": "listing", "file": "p9.png"}),
            lambda: self.ws.delete_row("pictures", "p1"),
            lambda: self.ws.update_row("pictures", "p1", {"file": "p9.png"}),
            lambda: self.ws.update_row("pictures", "p1", {"vin": "", "vehicle_id": "suv"}),
        ):
            self.assertRaises(ValidationError, action)
        self.assertEqual(server.dispatch(self.ws, "DELETE", "/api/pictures/p1").status, 400)
        self.assertEqual((self.ids(), self.files()), (["p1"], ["p1.png"]))
        self.assertEqual(self.ws.update_row("pictures", "p1", {"credit": "Kia"})["credit"], "Kia")


class SideEffectTests(PictureTestCase):
    def test_a_car_with_only_a_picture_is_listed(self):
        self.add()
        car = next(c for c in state_of(self.ws)["cars"] if c["id"] == VIN)
        self.assertEqual(car["offer_ids"], [])

    def test_the_state_gives_the_pages_each_picture_in_view_order_without_file_names(self):
        self.add(vehicle_id="suv", view="interior")
        self.add(vehicle_id="suv", view="exterior")
        self.add(source_url="https://dealer.example/car")
        rows = self.ws.read_table("pictures")
        # Edited by hand: a script address, and a maker's view on a car, which must not be drawn as that car.
        rows[1]["source_url"] = "javascript:alert(1)"
        self.ws.write_table("pictures", [*rows, {**rows[0], "id": "p9", "vehicle_id": "", "vin": VIN}])
        state = state_of(self.ws)
        car = next(c for c in state["cars"] if c["id"] == VIN)
        model = next(m for m in state["models"] if m["id"] == "suv")
        self.assertEqual([p["id"] for p in car["pictures"]], ["p3"])
        self.assertEqual(car["pictures"][0]["source_url"], "https://dealer.example/car")
        self.assertEqual([(p["id"], p["view"]) for p in model["pictures"]], [("p2", "exterior"), ("p1", "interior")])
        self.assertEqual(model["pictures"][0]["source_url"], "")
        self.assertEqual(set(car["pictures"][0]), {"id", "view", "source_url", "credit", "saved_on"})

    def test_renaming_a_car_moves_its_pictures(self):
        self.add()
        self.add(vehicle_id="suv")
        self.ws.rename_car(VIN, "NEWVIN0001")
        self.assertEqual([r["vin"] for r in self.ws.read_table("pictures")], ["NEWVIN0001", ""])
        self.assertEqual([c["id"] for c in state_of(self.ws)["cars"]], ["NEWVIN0001"])

    def test_a_rename_cannot_put_more_than_eight_on_one_car(self):
        for _ in range(5):
            self.add()
            self.add(vin="NEWVIN0001")
        self.assert_refused("pictures", lambda: self.ws.rename_car(VIN, "NEWVIN0001"))
        self.assertEqual(sum(r["vin"] == VIN for r in self.ws.read_table("pictures")), 5)

    def test_a_model_with_pictures_cannot_be_deleted(self):
        self.add(vehicle_id="suv")
        self.assert_refused("still has pictures", lambda: self.ws.delete_row("vehicles", "suv"))
        pictures.remove_picture(self.ws, "p1")
        self.ws.delete_row("vehicles", "suv")

    def test_the_export_holds_the_table_and_no_files(self):
        self.add()
        out = self.outside / "export.zip"
        export.export_csv(self.ws, out)
        with zipfile.ZipFile(out) as archive:
            self.assertIn("p1.png", archive.read("pictures.csv").decode())
            self.assertTrue(all(name.endswith(".csv") for name in archive.namelist()))

    def test_a_workspace_without_pictures_loads_and_reading_creates_nothing(self):
        self.offer()
        self.ws.table_path("pictures").unlink()
        state_of(self.ws)
        self.assertEqual(pictures.list_pictures(self.ws), [])
        self.assertFalse(self.ws.pictures_dir.exists())
        self.assertFalse(self.ws.table_path("pictures").exists())

    def test_the_commands(self):
        add = ("pictures", "add", "--vin", VIN, "--view", "listing", "--file", str(self.source()))
        self.assertEqual(self.cli(*add, "--page", "https://example.com/car", "--credit", "Alpha")[0], 0)
        code, text = self.cli("pictures", "list", "--vin", VIN)
        self.assertEqual(code, 0)
        self.assertIn("p1.png  Alpha  https://example.com/car", text)
        self.assertEqual(self.cli("pictures", "remove", "p1")[0], 0)
        self.assertIn("(no pictures)", self.cli("pictures", "list")[1])
        self.assertEqual(self.cli("pictures", "remove", "p1")[0], 2)


class SampleTests(unittest.TestCase):
    def test_every_sample_row_is_valid_and_has_its_drawing(self):
        ws = Workspace(SAMPLE_WORKSPACE)
        vehicles = {v["id"] for v in ws.read_table("vehicles")}
        rows = ws.read_table("pictures")
        self.assertTrue(rows)
        for row in rows:
            schema.validate_row("pictures", row, vehicle_ids=vehicles)
            path = pictures.stored_file(ws, row)
            self.assertEqual(pictures.image_type(path.read_bytes()), "png")
        self.assertEqual({p.name for p in ws.pictures_dir.iterdir()}, {r["file"] for r in rows})


if __name__ == "__main__":
    unittest.main()
