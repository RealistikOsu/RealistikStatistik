from __future__ import annotations

from typing import Any

import orjson

from app.common.context import Context

redis_map = {
    0: ("vn", "std"),
    1: ("vn", "taiko"),
    2: ("vn", "ctb"),
    3: ("vn", "mania"),
    4: ("rx", "std"),
    5: ("rx", "taiko"),
    6: ("rx", "ctb"),
    7: ("ap", "std"),
}


class TopScoreRepo:

    REDIS_KEY = "statistik:cache:top:{}:{}"

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx

    async def fetch_all(self) -> list[dict[str, Any] | None]:

        keys = [self.REDIS_KEY.format(*names) for names in redis_map.values()]
        raw_data = await self.ctx.redis.mget(keys)

        return [None if raw is None else orjson.loads(raw) for raw in raw_data]
