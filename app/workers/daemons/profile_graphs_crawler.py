#!/usr/bin/env python3.10
# To run it you need to:
# `cd path/to/profile-history-service && venv/bin/python -m app.workers.daemons.profile_graphs_crawler`
from __future__ import annotations

import asyncio
import datetime
import time
from timeit import default_timer as timer
from typing import Any
from typing import Iterator
from typing import Mapping

from shared_modules import logger
from sqlalchemy import bindparam
from sqlalchemy import text

from app.common import settings
from app.services import database
from app.services import redis as redis_service

redis_map = {
    0: ("leaderboard", "std"),
    1: ("leaderboard", "taiko"),
    2: ("leaderboard", "ctb"),
    3: ("leaderboard", "mania"),
    4: ("leaderboard_relax", "std"),
    5: ("leaderboard_relax", "taiko"),
    6: ("leaderboard_relax", "ctb"),
    7: ("leaderboard_ap", "std"),
}

BATCH_SIZE = 50


def batches(items: list[Any]) -> Iterator[list[Any]]:
    for start in range(0, len(items), BATCH_SIZE):
        yield items[start : start + BATCH_SIZE]


def values_clause(rows: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    clause = ", ".join(
        "(" + ", ".join(f":{column}_{i}" for column in row) + ")"
        for i, row in enumerate(rows)
    )
    params = {
        f"{column}_{i}": value
        for i, row in enumerate(rows)
        for column, value in row.items()
    }
    return clause, params


async def fetch_ranks(users: list[Mapping[str, Any]]) -> Iterator[int]:
    # Global then country rank for each mode of each user, 0 when unranked.
    async with redis.pipeline(transaction=False) as pipe:
        for user in users:
            country = user["country"].lower()
            for redis_key, mode_name in redis_map.values():
                pipe.zrevrank(f"ripple:{redis_key}:{mode_name}", user["id"])
                pipe.zrevrank(f"ripple:{redis_key}:{mode_name}:{country}", user["id"])
        ranks = await pipe.execute()

    return (0 if rank is None else rank + 1 for rank in ranks)


async def fetch_pp(user_ids: list[int]) -> dict[int, Mapping[str, Any]]:
    query = text(
        """\
        SELECT `u`.`id`,
               `v`.`pp_std` AS `pp_0`, `v`.`pp_taiko` AS `pp_1`, `v`.`pp_ctb` AS `pp_2`, `v`.`pp_mania` AS `pp_3`,
               `r`.`pp_std` AS `pp_4`, `r`.`pp_taiko` AS `pp_5`, `r`.`pp_ctb` AS `pp_6`,
               `a`.`pp_std` AS `pp_7`
        FROM `users` `u`
        LEFT JOIN `users_stats` `v` ON `v`.`id` = `u`.`id`
        LEFT JOIN `rx_stats` `r` ON `r`.`id` = `u`.`id`
        LEFT JOIN `ap_stats` `a` ON `a`.`id` = `u`.`id`
        WHERE `u`.`id` IN :user_ids
        """,
    ).bindparams(bindparam("user_ids", user_ids, expanding=True))

    return {row["id"]: row for row in await db.fetch_all(query)}


async def record_peaks(rows: list[dict[str, Any]]) -> None:
    clause, params = values_clause(rows)
    await db.execute(
        f"""\
        INSERT INTO `user_profile_peaks` (`user_id`, `mode`, `rank`, `achieved_at`)
        VALUES {clause} AS new
        ON DUPLICATE KEY UPDATE
            `achieved_at` = IF(new.`rank` < `user_profile_peaks`.`rank`, new.`achieved_at`, `user_profile_peaks`.`achieved_at`),
            `rank` = LEAST(`user_profile_peaks`.`rank`, new.`rank`)
        """,
        params,
    )


def is_inactive(user: Mapping[str, Any], now: int) -> bool:
    return (now - user["latest_activity"]) / 60 / 60 / 24 > 60


async def gather_profile_history(users: list[Mapping[str, Any]]) -> None:
    pp = await fetch_pp([user["id"] for user in users])
    ranks = await fetch_ranks(users)
    captured_at = datetime.datetime.now()

    history = []
    peaks = []
    for user in users:
        user_id = user["id"]
        for mode in range(8):
            user_rank = next(ranks)
            country_rank = next(ranks)
            pp_val = pp[user_id][f"pp_{mode}"] or 0

            if not user_rank and not pp_val:
                continue

            history.append(
                {
                    "user_id": user_id,
                    "mode": mode,
                    "pp": pp_val,
                    "rank": user_rank,
                    "c_rank": country_rank,
                    "captured_at": captured_at,
                },
            )
            if user_rank:
                peaks.append(
                    {
                        "user_id": user_id,
                        "mode": mode,
                        "rank": user_rank,
                        "captured_at": captured_at,
                    },
                )

    if not history:
        return

    # One commit per batch, because each one waits on an fsync.
    async with db.write_database.transaction():
        # A restart or deploy runs the crawler again; keep one point per day, the latest.
        await db.execute(
            text(
                "DELETE FROM `user_profile_history` WHERE (`user_id`, `mode`) IN :keys AND `captured_at` >= :day_start",
            ).bindparams(
                bindparam(
                    "keys",
                    [(row["user_id"], row["mode"]) for row in history],
                    expanding=True,
                ),
                bindparam(
                    "day_start",
                    captured_at.replace(hour=0, minute=0, second=0, microsecond=0),
                ),
            ),
        )
        clause, params = values_clause(history)
        await db.execute(
            f"INSERT INTO `user_profile_history` (`user_id`, `mode`, `pp`, `rank`, `country_rank`, `captured_at`) VALUES {clause}",
            params,
        )

        if peaks:
            await record_peaks(peaks)


async def collapse_unchanged(user_ids: list[int]) -> None:
    # An unchanged row adds nothing: the value on any date is the latest row at or before it.
    await db.execute(
        text(
            """\
            DELETE h FROM `user_profile_history` h
            JOIN (
                SELECT `user_id`, `mode`, `captured_at` FROM (
                    SELECT `user_id`, `mode`, `captured_at`, `rank`, `pp`, `country_rank`,
                           LAG(`rank`) OVER w AS prev_rank,
                           LAG(`pp`) OVER w AS prev_pp,
                           LAG(`country_rank`) OVER w AS prev_country_rank
                    FROM `user_profile_history`
                    WHERE `user_id` IN :user_ids
                    WINDOW w AS (PARTITION BY `user_id`, `mode` ORDER BY `captured_at`)
                ) t
                WHERE `rank` <=> prev_rank AND `pp` <=> prev_pp AND `country_rank` <=> prev_country_rank
            ) d ON h.`user_id` IN :user_ids AND h.`user_id` = d.`user_id` AND h.`mode` = d.`mode` AND h.`captured_at` = d.`captured_at`
            """,
        ).bindparams(bindparam("user_ids", user_ids, expanding=True)),
    )


async def prune_history(users: list[Mapping[str, Any]]) -> None:
    if not users:
        return

    now = int(time.time())
    days = settings.PROFILE_HISTORY_RETENTION_DAYS
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
    by_id = {user["id"]: user for user in users}
    rows = await db.fetch_all("SELECT DISTINCT `user_id` FROM `user_profile_history`")

    inactive = []
    active = []
    for row in rows:
        user_id = row["user_id"]
        user = by_id.get(user_id)
        if user is None or is_inactive(user, now):
            inactive.append(user_id)
        else:
            active.append(user_id)

    for user_ids in batches(inactive):
        await collapse_unchanged(user_ids)

    if days > 0:
        for user_ids in batches(active):
            await db.execute(
                text(
                    "DELETE FROM `user_profile_history` WHERE `user_id` IN :user_ids AND `captured_at` < :cutoff",
                ).bindparams(
                    bindparam("user_ids", user_ids, expanding=True),
                    bindparam("cutoff", cutoff),
                ),
            )


async def async_main() -> int:
    global redis, db

    redis = await redis_service.ServiceRedis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
    )
    await redis.initialize()
    db = database.Database(
        read_dsn="mysql+asyncmy://{username}:{password}@{host}:{port}/{db}".format(
            username=settings.READ_DB_USER,
            password=settings.READ_DB_PASS,
            host=settings.READ_DB_HOST,
            port=settings.READ_DB_PORT,
            db=settings.READ_DB_NAME,
        ),
        write_dsn="mysql+asyncmy://{username}:{password}@{host}:{port}/{db}".format(
            username=settings.WRITE_DB_USER,
            password=settings.WRITE_DB_PASS,
            host=settings.WRITE_DB_HOST,
            port=settings.WRITE_DB_PORT,
            db=settings.WRITE_DB_NAME,
        ),
    )
    await db.connect()

    start = timer()
    users = await db.fetch_all(
        "SELECT id, privileges, country, latest_activity FROM users",
    )
    now = int(time.time())
    # The profile endpoints refuse these users, so a copy of their last row is never read.
    eligible = [
        user for user in users if user["privileges"] & 1 and not is_inactive(user, now)
    ]
    for batch in batches(eligible):
        await gather_profile_history(batch)

    await prune_history(users)

    end = timer()

    logger.info(f"[profile_graphs_crawler:cron] Time taken: {end - start:.2f}s")

    await db.disconnect()
    await redis.close()
    return 0


if __name__ == "__main__":
    exit_code = asyncio.run(async_main())
    raise SystemExit(exit_code)
