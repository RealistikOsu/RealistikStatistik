from __future__ import annotations

from typing import Any
from typing import Mapping

from app.common.context import Context

# The (variant, mode) of a user_stats row for each of this service's mode numbers.
STATS_MODES = ((0, 0), (0, 1), (0, 2), (0, 3), (1, 0), (1, 1), (1, 2), (2, 0))


class PPRepo:

    READ_PARAMS = """\
        `user_id`, `mode`, `captured_at`, `pp`
    """

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx

    async def fetch_current(self, user_id: int, mode: int) -> int | None:
        variant, game_mode = STATS_MODES[mode]
        query = """\
            SELECT `pp`
              FROM `user_stats`
             WHERE `user_id` = :user_id AND `client` = 0 AND `variant` = :variant AND `mode` = :mode
        """
        params = {
            "user_id": user_id,
            "variant": variant,
            "mode": game_mode,
        }
        return await self.ctx.db.fetch_val(query, params)

    async def fetch_many(
        self,
        user_id: int,
        mode: int,
        limit: int = 90,
    ) -> list[Mapping[str, Any]]:

        query = f"""\
            SELECT {self.READ_PARAMS}
              FROM `user_profile_history`
             WHERE `user_id` = :user_id AND `mode` = :mode AND NOT `pp` IS NULL
             ORDER BY `captured_at`
             DESC LIMIT :limit
        """
        params = {
            "user_id": user_id,
            "mode": mode,
            "limit": limit,
        }
        return await self.ctx.db.fetch_all(query, params)
