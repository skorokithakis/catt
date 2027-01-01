import io
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from unittest import mock

from catt import http_server
from catt.http_server import copy_byte_range


class _ResponseBuffer(io.BytesIO):
    def close(self) -> None:
        pass


class _MemoryConnection:
    def __init__(self, request: bytes) -> None:
        self._request = io.BytesIO(request)
        self._response = _ResponseBuffer()

    def makefile(self, mode: str, buffering: int = -1) -> io.BytesIO:
        if "r" in mode:
            return self._request
        return self._response

    def sendall(self, data: bytes) -> None:
        self._response.write(data)

    def get_response(self) -> bytes:
        return self._response.getvalue()


def _build_request(headers: dict[str, str] | None = None) -> bytes:
    header_lines = ["GET / HTTP/1.1", "Host: localhost"]
    for name, value in (headers or {}).items():
        header_lines.append("{}: {}".format(name, value))
    return ("\r\n".join(header_lines) + "\r\n\r\n").encode("iso-8859-1")


def _parse_response(response: bytes) -> tuple[int, dict[str, str], bytes]:
    header_block, _, body = response.partition(b"\r\n\r\n")
    lines = header_block.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return status, headers, body


def _serve(content: bytes, request: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as directory:
        media = Path(directory) / "media.bin"
        media.write_bytes(content)
        response = bytearray()

        class FakeServer:
            def __init__(
                self,
                server_address: tuple[str, int],
                handler_class: type[Any],
            ) -> None:
                self.server_address = server_address
                self.server_name = "localhost"
                self.server_port = 0
                self.handler_class = handler_class

            def handle_request(self) -> None:
                connection = _MemoryConnection(request)
                self.handler_class(connection, ("127.0.0.1", 0), self)
                response.extend(connection.get_response())

            def server_close(self) -> None:
                pass

        with mock.patch.object(http_server.socketserver, "TCPServer", FakeServer):
            http_server.serve_file(str(media), single_req=True)
        return bytes(response)


def _request_media(
    content: bytes,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    return _parse_response(_serve(content, _build_request(headers)))


class TestCopyByteRange(unittest.TestCase):
    def test_stop_zero_copies_only_first_byte(self) -> None:
        output = io.BytesIO()
        copy_byte_range(io.BytesIO(b"abcdef"), output, 0, 0)
        self.assertEqual(output.getvalue(), b"a")


class TestServeFile(unittest.TestCase):
    def test_early_disconnect_before_file_open_does_not_raise(self) -> None:
        for headers in ({}, {"Range": "bytes=5-0"}):
            with (
                self.subTest(headers=headers),
                mock.patch.object(
                    BaseHTTPRequestHandler,
                    "end_headers",
                    side_effect=ConnectionResetError,
                ),
            ):
                response = _serve(b"abcdef", _build_request(headers))
            self.assertEqual(response, b"")

    def test_early_disconnect_during_unsatisfiable_response_does_not_raise(
        self,
    ) -> None:
        with mock.patch.object(
            BaseHTTPRequestHandler,
            "end_headers",
            side_effect=ConnectionResetError,
        ):
            response = _serve(b"0123456789", _build_request({"Range": "bytes=10-"}))
        self.assertEqual(response, b"")

    def test_missing_or_empty_range_returns_full_response(self) -> None:
        for headers in ({}, {"Range": ""}, {"Range": "   "}):
            with self.subTest(headers=headers):
                status, response_headers, body = _request_media(b"0123456789", headers)
                self.assertEqual(status, 200)
                self.assertNotIn("content-range", response_headers)
                self.assertEqual(response_headers.get("content-length"), "10")
                self.assertEqual(body, b"0123456789")

    def test_valid_partial_ranges(self) -> None:
        cases = [
            ("bytes=0-0", "bytes 0-0/10", "1", b"0"),
            ("bytes=0-3", "bytes 0-3/10", "4", b"0123"),
            ("bytes=5-", "bytes 5-9/10", "5", b"56789"),
            ("bytes=2-100", "bytes 2-9/10", "8", b"23456789"),
        ]
        for header, expected_range, expected_length, expected_body in cases:
            with self.subTest(header=header):
                status, response_headers, body = _request_media(
                    b"0123456789", {"Range": header}
                )
                self.assertEqual(status, 206)
                self.assertEqual(response_headers.get("content-range"), expected_range)
                self.assertEqual(
                    response_headers.get("content-length"), expected_length
                )
                self.assertEqual(body, expected_body)

    def test_reversed_ranges_return_400(self) -> None:
        for header in ("bytes=5-0", "bytes=5-4"):
            with self.subTest(header=header):
                status, response_headers, _ = _request_media(
                    b"0123456789", {"Range": header}
                )
                self.assertEqual(status, 400)
                self.assertNotIn("content-range", response_headers)

    def test_unsatisfiable_ranges_return_416(self) -> None:
        for header in ("bytes=10-", "bytes=10-20", "bytes=200-300"):
            with self.subTest(header=header):
                status, response_headers, body = _request_media(
                    b"0123456789", {"Range": header}
                )
                self.assertEqual(status, 416)
                self.assertEqual(response_headers.get("content-range"), "bytes */10")
                self.assertEqual(body, b"")

    def test_empty_file_responses(self) -> None:
        status, response_headers, body = _request_media(b"")
        self.assertEqual(status, 200)
        self.assertNotIn("content-range", response_headers)
        self.assertEqual(response_headers.get("content-length"), "0")
        self.assertEqual(body, b"")

        status, response_headers, body = _request_media(b"", {"Range": "bytes=0-"})
        self.assertEqual(status, 416)
        self.assertEqual(response_headers.get("content-range"), "bytes */0")
        self.assertEqual(body, b"")


if __name__ == "__main__":
    unittest.main()
