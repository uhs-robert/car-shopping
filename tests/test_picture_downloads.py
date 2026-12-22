"""Downloading a picture: what address is connected to, what is refused, and that nothing is stored
after a failure. Every server is a local stub, and no test can reach anything else."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from carshop import pictures, schema
from carshop.schema import ValidationError
from tests.test_cars import VIN
from tests.test_pictures import JPEG, PNG, PictureTestCase

STUB = "127.0.0.1"
HOST = "cars.test"


def respond(status: int = 200, body: bytes = PNG, headers: dict | None = None, length: bool = True):
    def handler(request: BaseHTTPRequestHandler) -> None:
        request.send_response_only(status)
        for name, value in (headers or {}).items():
            request.send_header(name, value)
        if length and "Content-Length" not in (headers or {}):
            request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)

    return handler


def redirect(location: str, status: int = 302):
    return respond(status, b"", {"Location": location})


def drip(start: bytes):
    """`start` at once, then a byte at a time, well inside any one socket timeout."""

    def handler(request: BaseHTTPRequestHandler) -> None:
        request.wfile.write(start)
        for _ in range(200):
            request.wfile.write(b"a")
            time.sleep(0.05)

    return handler


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, routes: dict):
        self.routes, self.requests = routes, []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                self.requests.append((handler.path, dict(handler.headers)))
                with contextlib.suppress(OSError):
                    self.routes[handler.path](handler)

            def log_message(handler, *args):
                pass

        super().__init__((STUB, 0), Handler)

    def handle_error(self, request, client_address):
        pass


class DownloadTestCase(PictureTestCase):
    def setUp(self):
        super().setUp()
        self.routes: dict = {"/car.png": respond()}
        self.names = {HOST: [[STUB]]}
        self.lookups: list[str] = []
        self.connected: list[str] = []
        self.stub = self.serve(self.routes)
        self.port = self.stub.server_port
        self.base = f"http://{HOST}:{self.port}"

        real_getaddrinfo, real_connect, is_public = socket.getaddrinfo, socket.socket.connect, pictures._is_public

        def getaddrinfo(host, port, *args, **kwargs):
            answers = self.names.get(host)
            if answers is None:
                # Address literals need no lookup; any other name would leave this machine.
                return real_getaddrinfo(host, port, *args, flags=socket.AI_NUMERICHOST, **kwargs)
            self.lookups.append(host)
            addresses = answers.pop(0) if len(answers) > 1 else answers[0]
            return [
                entry
                for address in addresses
                for entry in real_getaddrinfo(address, port, *args, flags=socket.AI_NUMERICHOST, **kwargs)
            ]

        def connect(sock, address):
            self.connected.append(address[0])
            assert ipaddress.ip_address(address[0]).is_loopback, f"a test reached out to {address}"
            real_connect(sock, address)

        # The one way past the public address rule: patched here, out of reach of any user.
        self.patch(pictures, "_is_public", lambda address: address == STUB or is_public(address))
        self.patch(pictures, "_PORTS", (80, 443, self.port))
        self.patch(socket, "getaddrinfo", getaddrinfo)
        self.patch(socket.socket, "connect", connect)

    def patch(self, target, name: str, value) -> None:
        patcher = unittest.mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, routes: dict, context: ssl.SSLContext | None = None) -> Stub:
        stub = Stub(routes)
        if context:
            stub.socket = context.wrap_socket(stub.socket, server_side=True)
        threading.Thread(target=stub.serve_forever, args=[0.05], daemon=True).start()
        self.addCleanup(stub.server_close)
        self.addCleanup(stub.shutdown)
        return stub

    def fetch(self, url: str, **fields) -> dict:
        return pictures.add_picture_from_url(self.ws, url, "listing", vin=VIN, **fields)

    def assert_nothing_stored(self) -> None:
        self.assertEqual((self.ids(), self.files()), ([], []))
        self.assertFalse(self.ws.pictures_dir.exists())

    def assert_fetch_refused(self, message: str, url: str) -> str:
        with self.assertRaises(ValidationError) as caught:
            self.fetch(url)
        text = str(caught.exception)
        self.assertIn(message, text)
        self.assertTrue(text.isprintable(), repr(text))
        self.assert_nothing_stored()
        return text


class GoodDownloadTests(DownloadTestCase):
    def test_a_picture_is_saved_with_its_address_as_the_source(self):
        row = self.fetch(f"{self.base}/car.png")
        self.assertEqual((row["file"], row["source_url"]), ("p1.png", f"{self.base}/car.png"))
        self.assertEqual((self.ws.pictures_dir / "p1.png").read_bytes(), PNG)

    def test_the_page_address_wins_as_the_source(self):
        row = self.fetch(f"{self.base}/car.png", source_url="https://example.com/car")
        self.assertEqual(row["source_url"], "https://example.com/car")

    def test_the_request_names_the_tool_and_carries_nothing_else(self):
        self.routes["/first"] = respond(302, b"", {"Location": "/car.png?w=1", "Set-Cookie": "id=1"})
        self.routes["/car.png?w=1"] = respond()
        self.fetch(f"{self.base}/first")
        self.assertEqual([path for path, _ in self.stub.requests], ["/first", "/car.png?w=1"])
        for _, headers in self.stub.requests:
            self.assertEqual(
                headers,
                {
                    "Host": f"{HOST}:{self.port}",
                    "Accept-Encoding": "identity",
                    "User-Agent": "carshop",
                    "Accept": "image/jpeg, image/png, image/webp",
                    "Connection": "close",
                },
            )

    def test_proxy_settings_are_ignored(self):
        proxy = "http://127.0.0.2:9"
        names = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
        with unittest.mock.patch.dict(os.environ, dict.fromkeys(names, proxy)):
            self.fetch(f"{self.base}/car.png")
        self.assertEqual(self.connected, [STUB])

    def test_a_length_is_not_needed(self):
        self.routes["/car.png"] = respond(body=JPEG, length=False)
        self.assertEqual(self.fetch(f"{self.base}/car.png")["file"], "p1.jpg")


class RefusalTests(DownloadTestCase):
    def test_a_refusal_is_reported_once_and_not_retried(self):
        for status in (401, 403, 404, 429, 500, 503, 206):
            self.routes["/car.png"] = respond(status)
            self.stub.requests.clear()
            text = self.assert_fetch_refused(f"HTTP {status}", f"{self.base}/car.png")
            self.assertIn("add it with --file", text)
            self.assertEqual(len(self.stub.requests), 1)

    def test_what_is_not_a_picture_is_refused(self):
        page = b"<html><title>Just a moment...</title></html>"
        for body in (page, b"", PNG[:-4], b"<svg xmlns='http://www.w3.org/2000/svg'/>"):
            self.routes["/car.png"] = respond(body=body, headers={"Content-Type": "image/png"})
            self.assertIn("--file", self.assert_fetch_refused("did not return", f"{self.base}/car.png"))

    def test_a_compressed_body_is_refused(self):
        self.routes["/car.png"] = respond(headers={"Content-Encoding": "gzip"})
        self.assert_fetch_refused("compressed", f"{self.base}/car.png")

    def test_the_size_limit_holds_whatever_the_length_says(self):
        big = JPEG + b"\0" * schema.MAX_PICTURE_BYTES
        chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(big), big)
        for handler in (
            respond(body=big),
            respond(body=big, length=False),
            respond(body=chunked, headers={"Transfer-Encoding": "chunked"}, length=False),
            # Only the announced size is too big.
            respond(headers={"Content-Length": str(10**12)}),
        ):
            self.routes["/car.png"] = handler
            self.assert_fetch_refused("over 5 MB", f"{self.base}/car.png")

    def test_a_body_shorter_than_announced_is_refused(self):
        self.routes["/car.png"] = respond(body=JPEG, headers={"Content-Length": str(len(JPEG) + 10)})
        self.assert_fetch_refused("cut off", f"{self.base}/car.png")

    def test_a_slow_drip_cannot_beat_the_time_limit(self):
        self.patch(pictures, "_DOWNLOAD_SECONDS", 0.5)
        for start in (
            b"HTTP/1.1 200 OK\r\nX-Slow: ",
            b"HTTP/1.1 200 OK\r\n\r\n",
            b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n",
        ):
            self.routes["/car.png"] = drip(start)
            began = time.monotonic()
            self.assert_fetch_refused("took longer than", f"{self.base}/car.png")
            self.assertLess(time.monotonic() - began, 3)

    def test_silence_runs_into_the_socket_timeout(self):
        self.patch(pictures, "_SOCKET_SECONDS", 0.2)
        self.routes["/car.png"] = lambda request: time.sleep(1)
        self.assert_fetch_refused("took too long", f"{self.base}/car.png")

    def test_nothing_from_the_response_reaches_the_message(self):
        for reply in (b"\x1b]0;owned\x07 nonsense\r\n\r\n", b"HTTP/1.1 403 \x1b[2J\r\n\r\n"):
            self.routes["/car.png"] = lambda request, reply=reply: request.wfile.write(reply)
            self.assertNotIn("owned", self.assert_fetch_refused("", f"{self.base}/car.png"))


class AddressTests(DownloadTestCase):
    PRIVATE = (
        "127.0.0.2",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "100.127.255.254",
        "0.0.0.0",
        "224.0.0.1",
        "239.255.255.250",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fd7a:115c:a1e0::1",
        "ff02::1",
        "::ffff:10.0.0.1",
        "::ffff:8.8.8.8",
        "::10.0.0.1",
        "64:ff9b::a00:1",
        "64:ff9b:1::a00:1",
        "2002:a00:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "2606:4700::5efe:10.0.0.1",
        "2606:4700::200:5efe:10.0.0.1",
        "2001:db8::1",
    )

    def test_only_public_addresses_pass_the_real_rule(self):
        self.doCleanups()
        for address in (*self.PRIVATE, STUB):
            self.assertFalse(pictures._is_public(address), address)
        for address in ("8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"):
            self.assertTrue(pictures._is_public(address), address)

    def test_private_addresses_are_never_connected_to(self):
        for address in self.PRIVATE:
            host = f"[{address}]" if ":" in address else address
            self.assert_fetch_refused("not a public", f"http://{host}/car.png")
        # Loopback written as one number.
        self.assert_fetch_refused("not a public", "http://2130706434/car.png")
        self.assertEqual(self.connected, [])

    def test_every_address_of_a_name_is_checked(self):
        for answers in (["10.0.0.1"], [STUB, "10.0.0.1"], ["::1"], ["::ffff:127.0.0.1"]):
            self.names[HOST] = [answers]
            self.assert_fetch_refused("not a public", f"{self.base}/car.png")
        self.assertEqual(self.connected, [])

    def test_a_second_dns_answer_is_never_asked_for(self):
        self.names[HOST] = [[STUB], ["10.0.0.1"]]
        self.fetch(f"{self.base}/car.png")
        self.assertEqual((self.lookups, self.connected), ([HOST], [STUB]))

    def test_an_unknown_name_is_reported(self):
        self.assert_fetch_refused("cannot find", "http://nowhere.invalid/car.png")

    def test_addresses_refused_before_any_lookup(self):
        cases = (
            ("only http and https", "file:///etc/passwd"),
            ("only http and https", "ftp://cars.test/car.png"),
            ("only http and https", "cars.test/car.png"),
            ("user name", "http://me:secret@cars.test/car.png"),
            ("user name", "http://@cars.test/car.png"),
            ("ports 80 and 443", "http://cars.test:8765/car.png"),
            ("ports 80 and 443", "http://cars.test:0/car.png"),
            ("not a valid", "http://cars.test:99999/car.png"),
            ("no usable host", "http:///car.png"),
            ("no usable host", "http://[fe80::1%25lo]/car.png"),
            ("control characters", "http://cars.test/\x1b[2J.png"),
            ("control characters", "http://cars.test/a\r\nCookie:x"),
            ("control characters", "http://cars.te\tst/car.png"),
            ("control characters", "http://cars.test/a b.png"),
            ("control characters", "http://c\u00e4rs.test/car.png"),
        )
        for message, url in cases:
            self.assert_fetch_refused(message, url)
        self.assertEqual((self.lookups, self.connected), ([], []))


class RedirectTests(DownloadTestCase):
    def test_each_redirect_is_checked(self):
        self.names["inside.test"] = [["192.168.1.1"]]
        for message, location in (
            ("not a public", f"http://10.0.0.1:{self.port}/car.png"),
            ("not a public", "http://[::ffff:127.0.0.1]/car.png"),
            ("not a public", "//inside.test/car.png"),
            ("only http and https", "file:///etc/passwd"),
            ("only http and https", "gopher://cars.test/"),
            ("ports 80 and 443", "http://cars.test:22/"),
            ("user name", "http://me@cars.test/car.png"),
            ("control characters", "/a\tb"),
            ("not valid", "http://[::1/car.png"),
            ("control characters", "/\x1b[2J.png"),
            ("cannot find", "http://nowhere.invalid/car.png"),
        ):
            with self.subTest(location=location):
                self.routes["/go"] = redirect(location)
                text = self.assert_fetch_refused(message, f"{self.base}/go")
                self.assert_blames_the_redirect(text)
        self.assertEqual(set(self.connected), {STUB})

    def assert_blames_the_redirect(self, text: str) -> None:
        self.assertIn("the site redirected to an address the tool does not follow", text)
        self.assertEqual(text.count("add it with --file"), 1, text)

    def test_a_loop_ends(self):
        for status in (301, 302, 303, 307, 308):
            self.routes["/go"] = redirect("/go", status)
            self.stub.requests.clear()
            self.assert_fetch_refused("more than 3 times", f"{self.base}/go")
            self.assertEqual(len(self.stub.requests), 4)


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command to make a certificate")
class TlsTests(DownloadTestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.cert, cls.key = Path(folder.name, "cert.pem"), Path(folder.name, "key.pem")
        command = "openssl req -x509 -newkey rsa:2048 -nodes -days 2".split()
        command += ["-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST}"]
        subprocess.run([*command, "-keyout", cls.key, "-out", cls.cert], check=True, capture_output=True)

    def setUp(self):
        super().setUp()
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(self.cert, self.key)
        self.secure = self.serve(self.routes, context)
        self.patch(pictures, "_PORTS", (80, 443, self.port, self.secure.server_port))
        self.url = f"https://{HOST}:{self.secure.server_port}"

    def trust_the_stub(self) -> None:
        self.patch(pictures, "_tls_context", lambda: ssl.create_default_context(cafile=self.cert))

    def test_the_certificate_is_checked_against_the_host_name(self):
        self.trust_the_stub()
        self.names["other.test"] = [[STUB]]
        self.assert_fetch_refused("could not be verified", f"https://other.test:{self.secure.server_port}/car.png")
        self.assertEqual(self.secure.requests, [])
        self.fetch(f"{self.url}/car.png")
        self.assertEqual(self.connected, [STUB, STUB])

    def test_the_real_settings_check_the_certificate_and_the_host_name(self):
        context = pictures._tls_context()
        self.assertEqual((context.check_hostname, context.verify_mode), (True, ssl.CERT_REQUIRED))

    def test_an_untrusted_certificate_is_refused(self):
        self.assert_fetch_refused("could not be verified", f"{self.url}/car.png")

    def test_http_may_move_to_https_but_never_back(self):
        self.trust_the_stub()
        self.routes["/down"] = redirect(f"{self.base}/car.png")
        text = self.assert_fetch_refused("from https to http", f"{self.url}/down")
        self.assertIn("the site redirected to an address the tool does not follow", text)
        self.assertIn("add it with --file", text)
        self.assertEqual(self.stub.requests, [])
        self.routes["/up"] = redirect(f"{self.url}/car.png")
        self.fetch(f"{self.base}/up")


class MistakeTests(DownloadTestCase):
    """What can be known to be wrong without the picture never reaches the site."""

    def assert_no_request(self, message: str, view: str = "listing", **fields) -> None:
        url = f"{self.base}/car.png"
        with self.assertRaises(ValidationError) as caught:
            pictures.add_picture_from_url(self.ws, url, view, **fields)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.stub.requests, self.lookups, self.connected), ([], [], []))

    def test_a_wrong_car_model_view_or_page(self):
        for message, fields in (
            ("must be a VIN", {"vin": "TBD"}),
            ("not a known vehicle", {"vehicle_id": "nope", "view": "exterior"}),
            ("exactly one", {}),
            ("view must be", {"vin": VIN, "view": "top"}),
            ("a car (vin) takes listing", {"vin": VIN, "view": "exterior"}),
            ("a model (vehicle_id) takes", {"vehicle_id": "suv"}),
            ("http", {"vin": VIN, "source_url": "javascript:alert(1)"}),
        ):
            with self.subTest(message):
                self.assert_no_request(message, **fields)
        self.assert_nothing_stored()

    def test_a_full_set(self):
        for _ in range(schema.MAX_PICTURES):
            self.add()
        self.assert_no_request("already 8", vin=VIN)
        self.assertEqual(len(self.ids()), schema.MAX_PICTURES)

    def test_the_limit_is_checked_again_when_saving(self):
        for _ in range(schema.MAX_PICTURES - 1):
            self.add()

        def filled_meanwhile(request):
            self.add()
            respond()(request)

        self.routes["/car.png"] = filled_meanwhile
        with self.assertRaises(ValidationError) as caught:
            self.fetch(f"{self.base}/car.png")
        self.assertIn("already 8", str(caught.exception))
        self.assertEqual(len(self.ids()), schema.MAX_PICTURES)


class CommandTests(DownloadTestCase):
    def add(self, *origin: str) -> tuple[int, str]:
        return self.cli("pictures", "add", "--vin", VIN, "--view", "listing", *origin)

    def test_the_url_option(self):
        self.assertEqual(self.add("--url", f"{self.base}/car.png")[0], 0)
        self.assertIn(f"p1.png  {self.base}/car.png", self.cli("pictures", "list")[1])

    def test_a_refusal_prints_plain_words(self):
        self.routes["/car.png"] = respond(403)
        code, text = self.add("--url", f"{self.base}/car.png")
        self.assertEqual(code, 2)
        self.assertIn("error: the site refused (HTTP 403). Save the picture by hand", text)
        self.assert_nothing_stored()

    def test_one_of_file_and_url(self):
        for origin in ((), ("--url", f"{self.base}/car.png", "--file", str(self.source()))):
            with self.assertRaises(SystemExit):
                self.add(*origin)
        self.assert_nothing_stored()


if __name__ == "__main__":
    unittest.main()
