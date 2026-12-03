"""
Search (under /api/v1, login required; Phase 6):

    GET /search?q=corou                    every group, 5 hits each (the Search screen)
    GET /search?q=room&kind=TOPIC&offset=20  one group, 20 at a time ("See all")

What it does with your text (app/domain/search_text.py, app/services/search_service.py):
  - words, not letters: "coroutine" finds "Coroutines" (stemming), "cafe" finds "Café";
  - the LAST word is a prefix while you type: "corou" finds "Coroutines";
  - websearch syntax: "jetpack compose" (phrase), -android (exclude), kotlin or swift;
  - a title match ranks above an objective match, above a description match;
  - nothing found? misspelled words are corrected ("corutines" -> "coroutines")
    and `correctedQuery` says so;
  - notes: only YOUR notes, never someone else's.

Login required: the notes group is personal, and the rate limit counts per learner.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SearchServiceDep
from app.models import SearchKind
from app.schemas.search import SearchResponse
from app.services.search_service import MAX_LIMIT, MAX_OFFSET

router = APIRouter(tags=["Search"])


@router.get("/search", response_model=SearchResponse)
async def search(
    service: SearchServiceDep,
    q: Annotated[str, Query(min_length=1, max_length=200, pattern=r"\S", description="What you typed.")],
    kind: Annotated[SearchKind | None, Query(description="Only this group (the others are null).")] = None,
    limit: Annotated[
        int | None, Query(ge=1, le=MAX_LIMIT, description="Hits per group. Default 5 for all groups, 20 for one.")
    ] = None,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
):
    """
    Grouped results, best first in each group, with highlighted titles and
    snippets (`[{text, highlighted}]`). **422** an empty or blank `q` ·
    **429** more than 120 searches a minute.
    """
    return await service.search(q, kind, limit, offset)
