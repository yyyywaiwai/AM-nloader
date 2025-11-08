from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import httpx


class ItunesSearchError(Exception):
    """Raised when the iTunes Search API call fails."""


@dataclass(slots=True)
class ItunesTrackResult:
    title: str
    artist: str
    view_url: str
    collection: str | None = None
    artwork_url: str | None = None
    country: str | None = None


@dataclass(slots=True)
class ItunesAlbumResult:
    title: str
    artist: str
    view_url: str
    track_count: int | None = None
    release_date: str | None = None
    artwork_url: str | None = None
    country: str | None = None


class ItunesSearchClient:
    """
    Small client for Apple's iTunes Search API.

    The Search API parameters follow the public documentation that is also
    summarized in the Context7 knowledge base entry for ``itunespy``.
    """

    def __init__(
        self,
        *,
        base_url: str = "https://itunes.apple.com/search",
        default_country: str = "US",
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url
        self.default_country = default_country
        self.timeout = timeout

    async def search_tracks(
        self,
        term: str,
        *,
        country: str | None = None,
        limit: int = 5,
        media: str = "music",
        entity: str = "song",
    ) -> list[ItunesTrackResult]:
        params = {
            "term": term,
            "country": (country or self.default_country).lower(),
            "limit": limit,
            "media": media,
            "entity": entity,
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(self.base_url, params=params)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ItunesSearchError(
                    f"iTunes Search API returned {response.status_code}"
                ) from exc

        payload = response.json()
        results = payload.get("results", [])
        return [
            ItunesTrackResult(
                title=item.get("trackName") or item.get("collectionName") or term,
                artist=item.get("artistName", "Unknown Artist"),
                view_url=item.get("trackViewUrl") or item.get("collectionViewUrl"),
                collection=item.get("collectionName"),
                artwork_url=item.get("artworkUrl100"),
                country=item.get("country"),
            )
            for item in results
            if item.get("trackViewUrl") or item.get("collectionViewUrl")
        ]

    async def search_albums(
        self,
        term: str,
        *,
        country: str | None = None,
        limit: int = 5,
    ) -> list[ItunesAlbumResult]:
        params = {
            "term": term,
            "country": (country or self.default_country).lower(),
            "limit": limit,
            "media": "music",
            "entity": "album",
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(self.base_url, params=params)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ItunesSearchError(
                    f"iTunes Search API returned {response.status_code}"
                ) from exc

        payload = response.json()
        results = payload.get("results", [])
        return [
            ItunesAlbumResult(
                title=item.get("collectionName") or term,
                artist=item.get("artistName", "Unknown Artist"),
                view_url=item.get("collectionViewUrl") or item.get("artistViewUrl"),
                track_count=item.get("trackCount"),
                release_date=item.get("releaseDate"),
                artwork_url=item.get("artworkUrl100"),
                country=item.get("country"),
            )
            for item in results
            if item.get("collectionViewUrl")
        ]

    @staticmethod
    def format_results(
        results: Iterable[ItunesTrackResult],
        *,
        kind: str = "track",
    ) -> str:
        prefix = "[ALBUM] " if kind == "album" else ""
        lines = []
        for result in results:
            extra = ""
            if kind == "album" and hasattr(result, "track_count"):
                count = getattr(result, "track_count", None)
                if count:
                    extra = f" ({count}曲)"
            lines.append(f"- {prefix}{result.title} / {result.artist}{extra}")
        return "\n".join(lines) or "No matches."
