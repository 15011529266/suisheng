"""The files of a release as GitHub hands them out. The first answer for every installer breaks off in the middle. Arguments: folder, port."""
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

folder, broken = Path(sys.argv[1]), set()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        if not re.fullmatch(r"/releases/(latest/download|download/v[\d.]+)/[\w.-]+", self.path) or not (folder / name).is_file():
            self.send_error(404)
            return
        data = (folder / name).read_bytes()
        start = int(m[1]) if (m := re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))) else 0
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        if name.endswith(".exe") and name not in broken:
            broken.add(name)
            self.wfile.write(data[: len(data) // 2])
            self.close_connection = True
            return
        self.wfile.write(data[start:])


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Handler).serve_forever()
