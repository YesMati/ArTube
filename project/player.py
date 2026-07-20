from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import yt_dlp


@dataclass
class VideoResult:
    video_id: str
    title: str
    channel: str
    duration: int
    thumbnail_url: str
    webpage_url: str


@dataclass
class VideoDetails:
    video_id: str
    title: str
    channel: str
    channel_id: str
    channel_url: str
    subscriber_count: int
    duration: int
    view_count: int
    like_count: int
    comment_count: int
    description: str
    upload_date: str
    thumbnail_url: str
    webpage_url: str


@dataclass
class Comment:
    comment_id: str
    author: str
    author_thumbnail: str
    text: str
    like_count: int
    published_date: str
    is_hearted: bool


@dataclass
class StreamInfo:
    title: str
    stream_url: str
    duration: int
    thumbnail_url: str


class StreamExtractor:
    def __init__(self, quality_mode: str = "auto", max_height: Optional[int] = 1080) -> None:
        self._base_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "extractor_retries": 2,
        }
        self.quality_mode = quality_mode if quality_mode in ("auto", "progressive") else "auto"
        self.max_height = max_height

    # -- Search ---------------------------------------------------------------

    def search(self, query: str, limit: int = 20) -> list[VideoResult]:
        opts = {**self._base_opts, "extract_flat": "in_playlist"}
        search_target = f"ytsearch{limit}:{query}"

        results: list[VideoResult] = []
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(search_target, download=False)
            for entry in info.get("entries", []) or []:
                if not entry:
                    continue
                results.append(
                    VideoResult(
                        video_id=entry.get("id", ""),
                        title=entry.get("title", "Sin título"),
                        channel=entry.get("channel") or entry.get("uploader") or "",
                        duration=int(entry.get("duration") or 0),
                        thumbnail_url=self._best_thumbnail(entry),
                        webpage_url=entry.get("url")
                        or f"https://www.youtube.com/watch?v={entry.get('id', '')}",
                    )
                )
        return results

    # -- Stream resolution for HTML5 video ------------------------------------

    def resolve_stream(self, video_id_or_url: str, audio_only: bool = False) -> StreamInfo:
        url = self._normalize_url(video_id_or_url)

        # Prefer progressive (combined audio+video) for HTML5 browser playback
        opts = {**self._base_opts}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception:
            with yt_dlp.YoutubeDL({**opts, "format": "worst"}) as ydl:
                info = ydl.extract_info(url, download=False)

        title = info.get("title", "Sin título")
        duration = int(info.get("duration") or 0)
        thumb = self._best_thumbnail(info)
        formats = info.get("formats") or []

        # 1) Best progressive (a+v combined, browser-playable)
        prog = self._pick_best_progressive(formats, self.max_height or 1080)
        if prog:
            return StreamInfo(title=title, stream_url=prog["url"], duration=duration, thumbnail_url=thumb)

        # 2) Try request to get a merged format
        try:
            with yt_dlp.YoutubeDL({**opts, "format": "best[ext=mp4]/best"}) as ydl:
                info2 = ydl.extract_info(url, download=False)
            if info2.get("url"):
                return StreamInfo(title=title, stream_url=info2["url"], duration=duration, thumbnail_url=thumb)
        except Exception:
            pass

        # 3) Last resort - top-level url
        stream_url = info.get("url")
        if not stream_url and formats:
            stream_url = formats[-1].get("url")
        if not stream_url:
            raise RuntimeError("No se pudo resolver ningún stream para este video.")
        return StreamInfo(title=title, stream_url=stream_url, duration=duration, thumbnail_url=thumb)

    # -- Extended metadata ----------------------------------------------------

    def extract_info(self, video_id_or_url: str) -> VideoDetails:
        url = self._normalize_url(video_id_or_url)
        with yt_dlp.YoutubeDL({**self._base_opts}) as ydl:
            info = ydl.extract_info(url, download=False)

        return VideoDetails(
            video_id=info.get("id", ""),
            title=info.get("title", ""),
            channel=info.get("channel") or info.get("uploader") or "",
            channel_id=info.get("channel_id") or "",
            channel_url=info.get("channel_url") or "",
            subscriber_count=int(info.get("channel_subscriber_count") or 0),
            duration=int(info.get("duration") or 0),
            view_count=int(info.get("view_count") or 0),
            like_count=int(info.get("like_count") or 0),
            comment_count=int(info.get("comment_count") or 0),
            description=info.get("description") or "",
            upload_date=info.get("upload_date") or "",
            thumbnail_url=self._best_thumbnail(info),
            webpage_url=info.get("webpage_url") or url,
        )

    # -- Comments -------------------------------------------------------------

    def get_comments(self, video_id_or_url: str, limit: int = 50) -> list[Comment]:
        url = self._normalize_url(video_id_or_url)
        opts = {
            **self._base_opts,
            "getcomments": True,
            "extractor_args": {
                "youtube": {"comment_sort": ["top"], "max_comments": [str(limit)]},
            },
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

        comments: list[Comment] = []
        for c in info.get("comments", []) or []:
            ts = c.get("timestamp")
            published = ""
            if ts:
                from datetime import datetime

                published = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            comments.append(Comment(
                comment_id=c.get("id", ""),
                author=c.get("author", ""),
                author_thumbnail=c.get("author_thumbnail") or "",
                text=c.get("text", ""),
                like_count=int(c.get("like_count") or 0),
                published_date=published,
                is_hearted=c.get("is_hearted", False),
            ))
        return comments

    # -- Related videos -------------------------------------------------------

    def get_related_videos(self, video_id_or_url: str, limit: int = 15) -> list[VideoResult]:
        url = self._normalize_url(video_id_or_url)
        with yt_dlp.YoutubeDL({**self._base_opts, "extract_flat": True}) as ydl:
            info = ydl.extract_info(url, download=False)

        related: list[VideoResult] = []
        for entry in info.get("entries", []) or []:
            if not entry or not isinstance(entry, dict):
                continue
            related.append(VideoResult(
                video_id=entry.get("id", ""),
                title=entry.get("title", "") or "Sin título",
                channel=entry.get("channel") or entry.get("uploader") or "",
                duration=int(entry.get("duration") or 0),
                thumbnail_url=self._best_thumbnail(entry),
                webpage_url=entry.get("url")
                or f"https://www.youtube.com/watch?v={entry.get('id', '')}",
            ))
            if len(related) >= limit:
                break

        if not related:
            channel = info.get("channel") or info.get("uploader") or ""
            if channel:
                related = self.search(channel, limit=limit)

        return related

    # -- Helpers --------------------------------------------------------------

    @staticmethod
    def _normalize_url(video_id_or_url: str) -> str:
        if video_id_or_url.startswith("http"):
            return video_id_or_url
        return f"https://www.youtube.com/watch?v={video_id_or_url}"

    @staticmethod
    def _best_thumbnail(entry: dict) -> str:
        thumbs = entry.get("thumbnails") or []
        if thumbs:
            return thumbs[-1].get("url", "")
        return entry.get("thumbnail", "") or ""

    @staticmethod
    def _pick_best_progressive(formats: list[dict], max_height: Optional[int]) -> Optional[dict]:
        candidates = [
            f for f in formats
            if f.get("url")
            and f.get("vcodec") not in (None, "none")
            and f.get("acodec") not in (None, "none")
            and (f.get("protocol") or "").startswith(("http", "https"))
        ]
        if max_height:
            capped = [f for f in candidates if (f.get("height") or 0) <= max_height]
            if capped:
                candidates = capped
        if not candidates:
            return None
        candidates.sort(key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))
        return candidates[-1]
