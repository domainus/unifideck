"""Two distinct archive URLs whose server supplies the same filename."""
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from unifideck.stores.shared.http_download import (
    find_completed_staged_part,
    resumable_download_part,
)


class Server:
    status = 200
    headers = {"Content-Disposition": 'attachment; filename="game.zip"'}
    content_length = 3

    @asynccontextmanager
    async def get(self, url, **kwargs):
        self.content = self
        self.url = url
        yield self

    async def iter_chunked(self, size):
        yield self.url.rsplit("/", 1)[1].encode()


root, key = sys.argv[1:]
stage = Path(root)
asyncio.run(resumable_download_part(
    Server(), f"https://store.invalid/{key}", staging=stage,
    part_key=key, default_name=f"{key}.zip", error_label="test",
))
wrong = []
for part in ("one", "two"):
    found = find_completed_staged_part(stage, part)
    if found and found[0].read_text() != part:
        wrong.append([part, found[0].read_text()])
print(json.dumps(wrong))
