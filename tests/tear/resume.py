"""A range server with two equally sized releases at one URL."""
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from unifideck.stores.shared.http_download import resumable_download_part

root, action = sys.argv[1:]


class Server:
    @asynccontextmanager
    async def get(self, url, headers, **kwargs):
        self.url = url
        self.content = self
        self.body = b"BBBB" if action == "updated" else b"AAAA"
        tag = '"v2"' if action == "updated" else '"v1"'
        self.headers = {"ETag": tag}
        self.status = 200
        if "Range" in headers and headers.get("If-Range", tag) == tag:
            start = int(headers["Range"][6:-1])
            self.status = 206
            self.headers["Content-Range"] = f"bytes {start}-3/4"
            self.body = self.body[start:]
        self.content_length = len(self.body)
        yield self

    async def iter_chunked(self, size):
        if action == "interrupt" and len(self.body) > 1:
            yield self.body[:1]
            raise ConnectionError("disconnected")
        yield self.body


try:
    path, _ = asyncio.run(resumable_download_part(
        Server(), "https://store.invalid/game.zip", staging=Path(root),
        part_key="part1", default_name="game.zip", error_label="test",
    ))
except ConnectionError:
    print("null")
else:
    print(json.dumps(path.read_text()))
