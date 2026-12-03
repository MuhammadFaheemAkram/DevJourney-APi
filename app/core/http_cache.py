"""
HTTP CACHING for the catalog: ETag, If-None-Match, 304 and Cache-Control.

The catalog is read constantly (every app start, every pull-to-refresh) and
changes rarely (when editors publish). HTTP has a built-in answer for that
shape of data, and every client already speaks it (OkHttp's cache,
URLSession's URLCache, browsers, CDNs):

    1st request    GET /api/v1/catalog
                   200 + the catalog (~60 KB)
                   ETag: "catalog-r3-f1"          <- "this is version 3"
                   Cache-Control: public, max-age=300

    within 5 min   the phone's HTTP cache answers by itself: no request at all

    later          GET /api/v1/catalog
                   If-None-Match: "catalog-r3-f1"  <- "I have version 3"
                   304 Not Modified, NO body (~200 bytes)   <- "still current"

    after release 4 is published
                   If-None-Match: "catalog-r3-f1"
                   200 + the new catalog, ETag: "catalog-r4-f1"

THE ETAG IS A VERSION, NOT A HASH OF THE BODY
---------------------------------------------
Momentum's ETags were a hash of the response body (app/core/http_cache.py
there): the server had to BUILD the response to know whether it changed.
Here the catalog only changes through releases, so the release number
already says everything. The 304 path is ONE tiny query ("what is the newest
release?") and no JSON at all.

"-f1" is the response FORMAT version. If a deploy changes the JSON shape
(a new field) while the release stays 3, the old ETag must stop matching,
or phones would keep the old shape forever. Bump CATALOG_FORMAT when the
catalog responses change shape.

STRONG vs WEAK
A strong ETag ("...") promises byte-identical bodies; a weak one (W/"...")
only "equivalent". Ours are strong: the same release + format + URL always
produce the same bytes. For If-None-Match, HTTP compares WEAKLY (RFC 9110
13.1.2): W/"x" matches "x", so a proxy that weakened our tag still gets 304s.

Cache-Control: public, max-age=300
  public      a shared cache (a CDN in front of the API) may store it: the
              catalog is the same for everyone and contains nothing personal
  max-age     clients may reuse it for 5 minutes without asking. The cost:
              a new release reaches phones up to 5 minutes late. Fine for
              learning content; never do this for personal data.
"""

from fastapi import Request, Response

from app.core.config import settings

# Bump when the JSON shape of the catalog responses changes (see above).
CATALOG_FORMAT = 2  # 2: Phase 5 added prerequisiteIds / prerequisites / unlocks


def catalog_etag(release: int) -> str:
    return f'"catalog-r{release}-f{CATALOG_FORMAT}"'


def catalog_changes_etag(since: int, release: int) -> str:
    """GET /catalog/changes?since=N: the answer depends on BOTH numbers."""
    return f'"catalog-changes-{since}-r{release}-f{CATALOG_FORMAT}"'


def _opaque(tag: str) -> str:
    """W/"abc" -> "abc" (weak comparison ignores the W/ prefix)."""
    tag = tag.strip()
    if tag.startswith("W/"):
        return tag[2:]
    return tag


def if_none_match_matches(request: Request, etag: str) -> bool:
    """
    True when the client already has this version. The header may list
    several tags ("a", "b") or be "*" (= "any version you have").
    """
    header = request.headers.get("if-none-match")
    if header is None:
        return False
    if header.strip() == "*":
        return True
    for candidate in header.split(","):
        if _opaque(candidate) == etag:
            return True
    return False


def catalog_cache_headers(release: int, etag: str | None = None) -> dict[str, str]:
    """The headers every catalog answer carries, the 200s AND the 304s."""
    return {
        "ETag": etag or catalog_etag(release),
        "Cache-Control": f"public, max-age={settings.catalog_max_age_seconds}",
        # Handy for the apps and for debugging: which release is this?
        "X-Catalog-Release": str(release),
    }


def not_modified(release: int, etag: str | None = None) -> Response:
    """304: no body, but the same validators (RFC 9110 15.4.5)."""
    return Response(status_code=304, headers=catalog_cache_headers(release, etag))
