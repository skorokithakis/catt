import io
import re
import socketserver
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional
from typing import Tuple
from .util import guess_mime

BYTE_RANGE_RE = re.compile(r"bytes=(\d+)-(\d+)?$")


def copy_byte_range(
    infile: io.BufferedIOBase,
    outfile: io.BufferedIOBase,
    start: Optional[int] = None,
    stop: Optional[int] = None,
    bufsize: int = 16 * 1024,
):
    """Like shutil.copyfileobj, but only copy a range of the streams.

    Both start and stop are inclusive.
    """
    if start is not None:
        infile.seek(start)
    while True:
        to_read = min(
            bufsize, stop + 1 - infile.tell() if stop is not None else bufsize
        )
        buf = infile.read(to_read)
        if not buf:
            break
        outfile.write(buf)


def parse_byte_range(byte_range: str) -> Tuple[Optional[int], Optional[int]]:
    """Returns the two numbers in 'bytes=123-456' or throws ValueError.

    The last number or both numbers may be None.
    """
    if byte_range.strip() == "":
        return None, None

    match = BYTE_RANGE_RE.match(byte_range)
    if not match:
        raise ValueError("Invalid byte range {}".format(byte_range))

    first, last = [int(x) if x else None for x in match.groups()]
    assert first is not None
    if last is not None and last < first:
        raise ValueError("Invalid byte range {}".format(byte_range))
    return first, last


def serve_file(
    filename: str,
    address: str = "",
    port: int = 45114,
    content_type=None,
    single_req=False,
):
    class FileHandler(BaseHTTPRequestHandler):
        def format_size(self, size):
            for size_unity in ["B", "KB", "MB", "GB", "TB"]:
                if size < 1024:
                    return size, size_unity
                size = size / 1024
            return size * 1024, size_unity

        def log_message(self, format, *args, **kwargs):
            size, size_unity = self.format_size(stats.st_size)
            format += " {} - {:0.2f} {}".format(content_type, size, size_unity)
            return super(FileHandler, self).log_message(format, *args, **kwargs)

        def do_GET(self):  # noqa
            invalid_range = False
            try:
                first, last = parse_byte_range(self.headers.get("Range", ""))
            except ValueError:
                first, last = None, None
                invalid_range = True

            try:
                if invalid_range:
                    self.send_error(400, "Invalid byte range")
                    return None

                if first is None:
                    self.send_response(200)
                    first = 0
                    last = stats.st_size - 1
                elif first >= stats.st_size:
                    self.send_response(416)
                    self.send_header(
                        "Content-Range", "bytes */{}".format(stats.st_size)
                    )
                    self.end_headers()
                    return None
                else:
                    if last is None or last >= stats.st_size:
                        last = stats.st_size - 1
                    self.send_response(206)
                    self.send_header(
                        "Content-Range",
                        "bytes {}-{}/{}".format(first, last, stats.st_size),
                    )
                response_length = last - first + 1

                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-type", content_type)
                self.send_header("Content-Length", str(response_length))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header(
                    "Last-Modified",
                    time.strftime(
                        "%a %d %b %Y %H:%M:%S GMT", time.localtime(stats.st_mtime)
                    ),
                )
                self.end_headers()

                with open(str(mediapath), "rb") as mediafile:
                    copy_byte_range(mediafile, self.wfile, first, last)
            except ConnectionResetError:
                # This is supposed to happen when the Chromecast seeks or stops.
                pass
            except BrokenPipeError:
                # This is normal when the Chromecast closes a range request after
                # seeking, track-switching, or reaching EOF.  Silently ignore it.
                pass
            except:  # noqa
                traceback.print_exc()

    if content_type is None:
        content_type = guess_mime(filename)

    mediapath = Path(filename)
    stats = mediapath.stat()

    httpd = socketserver.TCPServer((address, port), FileHandler)
    if single_req:
        httpd.handle_request()
    else:
        httpd.serve_forever()
    httpd.server_close()
