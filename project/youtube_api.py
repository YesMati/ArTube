"""
core/youtube_api.py
--------------------
Cliente para la YouTube Data API v3 usando las credenciales OAuth
ya vinculadas al perfil. Proporciona acceso a:
  - Trending / mostPopular
  - Suscripciones del usuario
  - Videos con "Me gusta"
  - Búsqueda por API oficial
  - Información de canales
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from config import GOOGLE_SCOPES
from core.player import VideoResult as PlayerVideoResult

logger = logging.getLogger(__name__)


@dataclass
class YTChannel:
    channel_id: str
    title: str
    thumbnail_url: str
    subscriber_count: int = 0
    video_count: int = 0


@dataclass
class YTVideo:
    video_id: str
    title: str
    channel_id: str
    channel_title: str
    thumbnail_url: str
    published_at: str
    view_count: int = 0
    like_count: int = 0
    comment_count: int = 0
    duration_seconds: int = 0


class YouTubeAPI:
    """
    Wrapper sobre la API de YouTube Data v3.

    Requiere google-auth-oauthlib y google-api-python-client instalados.
    Las credenciales se cargan desde el token.json de un perfil.

    Uso:
        api = YouTubeAPI("path/to/token.json")
        trending = api.get_trending_videos()
        subs = api.get_subscriptions()
    """

    def __init__(self, token_path: str | Path) -> None:
        self.token_path = Path(token_path)
        self._service = None
        self.last_error: Optional[str] = None

    @property
    def available(self) -> bool:
        """Indica si el token existe y es parseable (sin hacer llamadas de red)."""
        self.last_error = None
        if not self.token_path.exists():
            self.last_error = f"No existe el token en {self.token_path}"
            return False
        try:
            from google.oauth2.credentials import Credentials
            creds = Credentials.from_authorized_user_file(
                str(self.token_path), GOOGLE_SCOPES
            )
            if not creds or not creds.valid:
                self.last_error = "El token de Google no es válido o expiró"
                return False
        except ImportError as exc:
            self.last_error = (
                "Faltan dependencias de Google: pip install google-auth-oauthlib "
                f"google-api-python-client ({exc})"
            )
            return False
        except Exception as exc:
            self.last_error = f"Error al cargar credenciales: {exc}"
            return False
        return True

    def _get_service(self):
        """Obtiene (o crea) el objeto service de la API de YouTube."""
        if self._service is not None:
            return self._service

        try:
            from google.oauth2.credentials import Credentials
            from google.auth.transport.requests import Request
            from googleapiclient.discovery import build
        except ImportError:
            raise RuntimeError(
                "Faltan dependencias: pip install google-auth-oauthlib google-api-python-client"
            )

        # IMPORTANTE: se deben pedir los MISMOS scopes con los que se generó
        # el token (GOOGLE_SCOPES), o la librería considera la credencial
        # inválida y las llamadas fallan silenciosamente.
        creds = Credentials.from_authorized_user_file(str(self.token_path), GOOGLE_SCOPES)

        if creds and not creds.valid:
            if creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                    self.token_path.write_text(creds.to_json(), encoding="utf-8")
                except Exception as exc:
                    logger.error("No se pudo refrescar el token de Google: %s", exc)
                    raise RuntimeError(
                        f"El token de Google expiró y no se pudo refrescar: {exc}. "
                        "Volvé a vincular la cuenta desde el selector de perfiles."
                    )
            else:
                raise RuntimeError(
                    "El token de Google no es válido y no tiene refresh_token. "
                    "Volvé a vincular la cuenta desde el selector de perfiles."
                )

        self._service = build("youtube", "v3", credentials=creds, cache_discovery=True)
        return self._service

    # -- Trending ------------------------------------------------------------

    def get_trending_videos(
        self, region_code: str = "AR", max_results: int = 12,
        subscription_channels: list[str] | None = None,
    ) -> list[YTVideo]:
        """
        Videos más populares de la región.

        Si se proporciona subscription_channels (lista de channel_id),
        se mezclan resultados de categorías afines a esos canales
        para personalizar las tendencias.
        """
        service = self._get_service()

        if subscription_channels:
            category_ids = self.get_subscription_category_ids(subscription_channels, max_results=3)
        else:
            category_ids = []

        all_videos: list[YTVideo] = []
        seen_ids: set[str] = set()

        if category_ids:
            per_category = max(2, max_results // len(category_ids))
            for cat_id in category_ids:
                try:
                    request = service.videos().list(
                        part="snippet,contentDetails,statistics",
                        chart="mostPopular",
                        regionCode=region_code,
                        videoCategoryId=cat_id,
                        maxResults=per_category,
                    )
                    response = request.execute()
                    for item in response.get("items", []):
                        vid = self._parse_video(item)
                        if vid.video_id not in seen_ids:
                            seen_ids.add(vid.video_id)
                            all_videos.append(vid)
                except Exception as exc:
                    logger.debug("Fallo trending por categoría %s: %s", cat_id, exc)
                    continue

        remaining = max_results - len(all_videos)
        if remaining > 0:
            request = service.videos().list(
                part="snippet,contentDetails,statistics",
                chart="mostPopular",
                regionCode=region_code,
                maxResults=remaining,
            )
            response = request.execute()
            for item in response.get("items", []):
                vid = self._parse_video(item)
                if vid.video_id not in seen_ids:
                    seen_ids.add(vid.video_id)
                    all_videos.append(vid)

        return all_videos[:max_results]

    def get_watch_history_channels(
        self, history: list[dict], max_channels: int = 5
    ) -> list[YTChannel]:
        """
        A partir del historial local de reproducción, determina los canales
        más vistos por el usuario. Útil para personalizar tendencias.
        """
        from collections import Counter
        channel_ids: list[str] = []
        for entry in history:
            cid = entry.get("channel_id") or entry.get("channelId", "")
            if cid:
                channel_ids.append(cid)

        if not channel_ids:
            return []

        top_ids = [cid for cid, _ in Counter(channel_ids).most_common(max_channels)]

        service = self._get_service()
        channels: list[YTChannel] = []
        for i in range(0, len(top_ids), 50):
            batch = top_ids[i:i + 50]
            try:
                request = service.channels().list(
                    part="snippet,statistics",
                    id=",".join(batch),
                )
                response = request.execute()
                for item in response.get("items", []):
                    snippet = item.get("snippet", {})
                    stats = item.get("statistics", {})
                    thumbnails = snippet.get("thumbnails", {})
                    thumb = thumbnails.get("high", thumbnails.get("default", {}))
                    channels.append(YTChannel(
                        channel_id=item.get("id", ""),
                        title=snippet.get("title", ""),
                        thumbnail_url=thumb.get("url", ""),
                        subscriber_count=int(stats.get("subscriberCount", 0)),
                        video_count=int(stats.get("videoCount", 0)),
                    ))
            except Exception as exc:
                logger.debug("Fallo channels().list() para batch %s: %s", batch, exc)
                continue

        return channels

    def get_subscription_category_ids(
        self, channel_ids: list[str], max_results: int = 3
    ) -> list[str]:
        """
        Obtiene los IDs de categorías de video más usadas por los canales
        a los que el usuario está suscrito.
        """
        if not channel_ids:
            return []

        service = self._get_service()
        category_counter: dict[str, int] = {}

        for cid in channel_ids[:10]:
            try:
                request = service.search().list(
                    part="snippet",
                    channelId=cid,
                    type="video",
                    maxResults=5,
                )
                response = request.execute()
                for item in response.get("items", []):
                    cat_id = item.get("snippet", {}).get("categoryId", "")
                    if cat_id:
                        category_counter[cat_id] = category_counter.get(cat_id, 0) + 1
            except Exception as exc:
                logger.debug("Fallo search() para canal %s: %s", cid, exc)
                continue

        sorted_cats = sorted(category_counter, key=category_counter.get, reverse=True)
        return sorted_cats[:max_results]

    # -- Suscripciones ------------------------------------------------------

    def get_subscriptions(self, max_results: int = 50) -> list[YTChannel]:
        """Canales a los que el usuario está suscrito."""
        service = self._get_service()
        channels: list[YTChannel] = []
        page_token = None

        while len(channels) < max_results:
            request = service.subscriptions().list(
                part="snippet",
                mine=True,
                maxResults=min(50, max_results - len(channels)),
                pageToken=page_token,
            )
            response = request.execute()

            for item in response.get("items", []):
                snippet = item.get("snippet", {})
                resource = snippet.get("resourceId", {})
                thumbnails = snippet.get("thumbnails", {})
                thumb = thumbnails.get("high", thumbnails.get("default", {}))

                channels.append(YTChannel(
                    channel_id=resource.get("channelId", ""),
                    title=snippet.get("title", ""),
                    thumbnail_url=thumb.get("url", ""),
                ))

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        return channels

    # -- Videos de un canal -------------------------------------------------

    def get_channel_videos(
        self, channel_id: str, max_results: int = 10
    ) -> list[YTVideo]:
        """Últimos videos de un canal específico."""
        service = self._get_service()

        # Primero obtener el id de la playlist "uploads"
        chan_request = service.channels().list(
            part="contentDetails",
            id=channel_id,
        )
        chan_response = chan_request.execute()
        items = chan_response.get("items", [])
        if not items:
            return []
        uploads_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

        # Obtener los videos de esa playlist
        playlist_request = service.playlistItems().list(
            part="snippet",
            playlistId=uploads_id,
            maxResults=max_results,
        )
        playlist_response = playlist_request.execute()

        videos: list[YTVideo] = []
        for item in playlist_response.get("items", []):
            snippet = item.get("snippet", {})
            resource = snippet.get("resourceId", {})
            thumbnails = snippet.get("thumbnails", {})
            thumb = thumbnails.get("high", thumbnails.get("default", {}))

            videos.append(YTVideo(
                video_id=resource.get("videoId", ""),
                title=snippet.get("title", ""),
                channel_id=snippet.get("channelId", ""),
                channel_title=snippet.get("channelTitle", ""),
                thumbnail_url=thumb.get("url", ""),
                published_at=snippet.get("publishedAt", ""),
            ))

        return videos

    # -- Videos con "Me gusta" ----------------------------------------------

    def get_liked_videos(self, max_results: int = 20) -> list[YTVideo]:
        """Videos que el usuario marcó con Me gusta."""
        service = self._get_service()
        videos: list[YTVideo] = []
        page_token = None

        while len(videos) < max_results:
            request = service.videos().list(
                part="snippet,contentDetails,statistics",
                myRating="like",
                maxResults=min(50, max_results - len(videos)),
                pageToken=page_token,
            )
            response = request.execute()

            for item in response.get("items", []):
                videos.append(self._parse_video(item))

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        return videos

    # -- Búsqueda oficial ---------------------------------------------------

    def search(self, query: str, max_results: int = 20) -> list[PlayerVideoResult]:
        """Busca videos usando la API oficial de YouTube (search.list + videos.list).
        Retorna list[PlayerVideoResult] con título, canal, duración y miniatura."""
        service = self._get_service()

        # 1) search.list → obtener IDs de video
        search_req = service.search().list(
            part="snippet",
            q=query,
            type="video",
            maxResults=max_results,
        )
        search_resp = search_req.execute()
        items = search_resp.get("items", [])
        if not items:
            return []

        video_ids = []
        id_to_snippet = {}
        for item in items:
            vid = item.get("id", {})
            video_id = vid.get("videoId", "")
            if not video_id:
                continue
            video_ids.append(video_id)
            snippet = item.get("snippet", {})
            thumbnails = snippet.get("thumbnails", {})
            thumb = thumbnails.get("high", thumbnails.get("default", {}))
            id_to_snippet[video_id] = {
                "title": snippet.get("title", ""),
                "channel": snippet.get("channelTitle", ""),
                "thumbnail_url": thumb.get("url", ""),
            }

        # 2) videos.list con contentDetails → obtener duración
        results: list[PlayerVideoResult] = []
        for i in range(0, len(video_ids), 50):
            batch = video_ids[i:i + 50]
            try:
                vid_req = service.videos().list(
                    part="contentDetails,snippet",
                    id=",".join(batch),
                )
                vid_resp = vid_req.execute()
                for vitem in vid_resp.get("items", []):
                    v_id = vitem.get("id", "")
                    info = id_to_snippet.get(v_id, {})
                    duration_seconds = 0
                    content = vitem.get("contentDetails", {})
                    dur_str = content.get("duration", "PT0S")
                    try:
                        import isodate
                        duration_seconds = int(isodate.parse_duration(dur_str).total_seconds())
                    except Exception:
                        pass
                    snippet = vitem.get("snippet", {})
                    results.append(PlayerVideoResult(
                        video_id=v_id,
                        title=info.get("title", snippet.get("title", "")),
                        channel=info.get("channel", snippet.get("channelTitle", "")),
                        duration=duration_seconds,
                        thumbnail_url=info.get("thumbnail_url", ""),
                        webpage_url=f"https://www.youtube.com/watch?v={v_id}",
                    ))
            except Exception as exc:
                logger.debug("Fallo videos.list batch: %s", exc)
                continue

        # Fallback: si videos.list falló, devolver con lo que tenemos de search
        if not results:
            for v_id, info in id_to_snippet.items():
                results.append(PlayerVideoResult(
                    video_id=v_id,
                    title=info["title"],
                    channel=info["channel"],
                    duration=0,
                    thumbnail_url=info["thumbnail_url"],
                    webpage_url=f"https://www.youtube.com/watch?v={v_id}",
                ))

        return results

    # -- Parseo interno -----------------------------------------------------

    @staticmethod
    def _parse_video(item: dict) -> YTVideo:
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        content = item.get("contentDetails", {})
        thumbnails = snippet.get("thumbnails", {})
        thumb = thumbnails.get("high", thumbnails.get("default", {}))

        # Convertir duración ISO 8601 a segundos
        duration_str = content.get("duration", "PT0S")
        seconds = 0
        try:
            import isodate
            seconds = int(isodate.parse_duration(duration_str).total_seconds())
        except Exception as exc:
            logger.debug("No se pudo parsear duración %s: %s", duration_str, exc)

        return YTVideo(
            video_id=item.get("id", ""),
            title=snippet.get("title", ""),
            channel_id=snippet.get("channelId", ""),
            channel_title=snippet.get("channelTitle", ""),
            thumbnail_url=thumb.get("url", ""),
            published_at=snippet.get("publishedAt", ""),
            view_count=int(stats.get("viewCount", 0)),
            like_count=int(stats.get("likeCount", 0)),
            comment_count=int(stats.get("commentCount", 0)),
            duration_seconds=seconds,
        )