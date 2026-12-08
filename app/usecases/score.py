from __future__ import annotations

from typing import Any

from app.common.context import Context
from app.common.errors import ServiceError
from app.models.homepage import TopScore
from app.repositories.score import TopScoreRepo


async def fetch_all(
    ctx: Context,
) -> list[dict[str, Any]] | ServiceError:
    r_repo = TopScoreRepo(ctx)
    resp = await r_repo.fetch_all()

    if None in resp:
        return ServiceError.TOP_SCORE_NOT_FOUND

    return resp
