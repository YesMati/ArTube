"""
core/profiles.py
-----------------
Gestor de perfiles. Cada perfil se crea exclusivamente vinculando una
cuenta de Google mediante OAuth 2.0. No existen perfiles "invitado" ni
perfiles locales sin Google.

La app requiere que el usuario genere su propio client_secret.json
(credencial OAuth "Desktop App") desde Google Cloud Console y lo coloque
en USER_DATA_DIR/client_secret.json.
"""

from __future__ import annotations

import json
import uuid
import sys
import webbrowser
import dataclasses
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from config import (
    PROFILES_DIR,
    PROFILES_DB_FILE,
    GOOGLE_CLIENT_SECRET_FILE,
    GOOGLE_TOKEN_DIR,
    GOOGLE_SCOPES,
    ensure_directories,
    AVATARS_DIR,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Modelo de datos
# ---------------------------------------------------------------------------

@dataclass
class Profile:
    profile_id: str
    display_name: str
    avatar_path: str = ""
    is_google_linked: bool = False
    google_email: Optional[str] = None
    preferences: dict = field(default_factory=dict)
    history: list = field(default_factory=list)
    playlists: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @staticmethod
    def from_dict(data: dict) -> "Profile":
        return Profile(
            profile_id=data["profile_id"],
            display_name=data.get("display_name", "Usuario"),
            avatar_path=data.get("avatar_path", ""),
            is_google_linked=data.get("is_google_linked", False),
            google_email=data.get("google_email"),
            preferences=data.get("preferences", {}),
            history=data.get("history", []),
            playlists=data.get("playlists", {}),
        )


# ---------------------------------------------------------------------------
# Gestor de perfiles
# ---------------------------------------------------------------------------

class ProfileManager:
    def __init__(self) -> None:
        ensure_directories()
        self._profiles: dict[str, Profile] = {}
        self._active_profile_id: Optional[str] = None
        self.load()

    # -- Persistencia -------------------------------------------------------

    def load(self) -> None:
        if PROFILES_DB_FILE.exists():
            try:
                raw = json.loads(PROFILES_DB_FILE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                raw = {"profiles": []}
        else:
            raw = {"profiles": []}

        self._profiles = {
            p["profile_id"]: Profile.from_dict(p) for p in raw.get("profiles", [])
        }
        active_id = raw.get("active_profile_id")
        if active_id and active_id in self._profiles:
            self._active_profile_id = active_id

    def save(self) -> None:
        data = {
            "active_profile_id": self._active_profile_id,
            "profiles": [p.to_dict() for p in self._profiles.values()],
        }
        PROFILES_DB_FILE.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    # -- CRUD con Google obligatorio ---------------------------------------

    def list_profiles(self) -> list[Profile]:
        return list(self._profiles.values())

    def get_profile(self, profile_id: str) -> Optional[Profile]:
        return self._profiles.get(profile_id)

    def get_profile_count(self) -> int:
        return len(self._profiles)

    def login_with_google(self) -> Optional[tuple[Profile, str]]:
        """
        Ejecuta el flujo OAuth de Google, obtiene el email del usuario y
        crea o reutiliza un perfil. Sin Google no se puede crear un perfil.
        Devuelve (perfil, token_path) o None si falla.
        El token_path permite construir YouTubeAPI inmediatamente.
        """
        if not GOOGLE_CLIENT_SECRET_FILE.exists():
            logger.error("No se encuentra %s", GOOGLE_CLIENT_SECRET_FILE)
            return None

        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            from google.oauth2.credentials import Credentials
            import requests
        except ImportError:
            logger.error("Faltan dependencias: pip install google-auth-oauthlib google-api-python-client")
            return None

        def _refresh_creds(current_creds: Credentials) -> bool:
            if not current_creds or not getattr(current_creds, "expired", False):
                return False
            if not getattr(current_creds, "refresh_token", None):
                return False
            try:
                from google.auth.transport.requests import Request
                current_creds.refresh(Request())
                return True
            except Exception as exc:
                logger.debug("No se pudo refrescar el token de Google: %s", exc)
                return False

        creds: Optional[Credentials] = None
        existing_token_file = None
        for p in self._profiles.values():
            if not p.is_google_linked:
                continue
            token_candidate = GOOGLE_TOKEN_DIR / f"{p.profile_id}.json"
            if not token_candidate.exists():
                continue
            try:
                candidate_creds = Credentials.from_authorized_user_file(
                    str(token_candidate), GOOGLE_SCOPES
                )
            except Exception:
                continue

            if candidate_creds.valid:
                creds = candidate_creds
                existing_token_file = token_candidate
                break

            if _refresh_creds(candidate_creds):
                token_candidate.write_text(candidate_creds.to_json(), encoding="utf-8")
                creds = candidate_creds
                existing_token_file = token_candidate
                break

        if not creds or not creds.valid:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(GOOGLE_CLIENT_SECRET_FILE), GOOGLE_SCOPES
            )
            # Fuerza la apertura del navegador incluso si el método interno
            # de google-auth-oauthlib falla (común en Windows sin navegador
            # por defecto configurado en el registro).
            _orig_open = webbrowser.open
            def _force_open(url):
                try:
                    _orig_open(url)
                except Exception:
                    if sys.platform == "win32":
                        import subprocess
                        subprocess.Popen(
                            ["rundll32.exe", "url.dll,FileProtocolHandler", url]
                        )
            webbrowser.open = _force_open
            try:
                creds = flow.run_local_server(port=0)
            finally:
                webbrowser.open = _orig_open

        try:
            resp = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {creds.token}"},
                timeout=10,
            )
            email = resp.json().get("email") if resp.ok else None
        except Exception:
            email = None

        if not email:
            logger.error("No se pudo obtener el email de Google")
            return None

        for p in self._profiles.values():
            if p.google_email == email:
                token_path = GOOGLE_TOKEN_DIR / f"{p.profile_id}.json"
                token_path.write_text(creds.to_json(), encoding="utf-8")
                # Intentar actualizar avatar del canal si es posible
                try:
                    if getattr(creds, "token", None):
                        ch = requests.get(
                            "https://www.googleapis.com/youtube/v3/channels",
                            params={"part": "snippet", "mine": "true"},
                            headers={"Authorization": f"Bearer {creds.token}"},
                            timeout=10,
                        )
                        if ch.ok:
                            cj = ch.json()
                            items = cj.get("items") or []
                            if items:
                                thumbs = items[0].get("snippet", {}).get("thumbnails", {})
                                thumb_url = (
                                    thumbs.get("high", {}).get("url")
                                    or thumbs.get("medium", {}).get("url")
                                    or thumbs.get("default", {}).get("url")
                                )
                                if thumb_url:
                                    try:
                                        img = requests.get(thumb_url, timeout=10)
                                        if img.ok:
                                            AVATARS_DIR.mkdir(parents=True, exist_ok=True)
                                            avatar_path = AVATARS_DIR / f"{p.profile_id}.jpg"
                                            avatar_path.write_bytes(img.content)
                                            p.avatar_path = str(avatar_path)
                                            self.save()
                                    except Exception:
                                        pass
                except Exception:
                    pass
                self.set_active_profile(p.profile_id)
                return p, str(token_path)

        profile_id = uuid.uuid4().hex[:12]
        display_name = email.split("@")[0]
        profile = Profile(
            profile_id=profile_id,
            display_name=display_name,
            is_google_linked=True,
            google_email=email,
        )
        self._profiles[profile_id] = profile

        GOOGLE_TOKEN_DIR.mkdir(parents=True, exist_ok=True)
        token_path = GOOGLE_TOKEN_DIR / f"{profile_id}.json"
        token_path.write_text(creds.to_json(), encoding="utf-8")

        self.set_active_profile(profile_id)
        self.save()
        return profile, str(token_path)

    def get_token_path(self, profile_id: str) -> Optional[str]:
        """Devuelve la ruta al token OAuth de un perfil, si existe."""
        token_path = GOOGLE_TOKEN_DIR / f"{profile_id}.json"
        return str(token_path) if token_path.exists() else None

    def delete_profile(self, profile_id: str) -> None:
        if profile_id in self._profiles:
            # Eliminar token
            token_path = GOOGLE_TOKEN_DIR / f"{profile_id}.json"
            if token_path.exists():
                token_path.unlink(missing_ok=True)
            del self._profiles[profile_id]
            if self._active_profile_id == profile_id:
                self._active_profile_id = None
            self.save()

    # -- Sesión activa ------------------------------------------------------

    def set_active_profile(self, profile_id: str) -> None:
        if profile_id in self._profiles:
            self._active_profile_id = profile_id
            self.save()

    def get_active_profile(self) -> Optional[Profile]:
        if self._active_profile_id is None:
            return None
        return self._profiles.get(self._active_profile_id)

    # -- Historial / Playlists / Preferencias ------------------------------

    def add_to_history(self, profile_id: str, video_id: str, title: str = "") -> None:
        profile = self._profiles.get(profile_id)
        if not profile:
            return
        entry = {"video_id": video_id, "title": title}
        if profile.history and profile.history[-1].get("video_id") == video_id:
            return
        profile.history.append(entry)
        profile.history = profile.history[-200:]
        self.save()

    def add_to_playlist(self, profile_id: str, playlist_name: str, video_id: str) -> None:
        profile = self._profiles.get(profile_id)
        if not profile:
            return
        profile.playlists.setdefault(playlist_name, [])
        if video_id not in profile.playlists[playlist_name]:
            profile.playlists[playlist_name].append(video_id)
        self.save()

    def set_preference(self, profile_id: str, key: str, value) -> None:
        profile = self._profiles.get(profile_id)
        if not profile:
            return
        profile.preferences[key] = value
        self.save()

    # -- Utilidad -----------------------------------------------------------

    def rename_profile(self, profile_id: str, new_name: str) -> None:
        if profile_id in self._profiles:
            self._profiles[profile_id].display_name = new_name.strip() or "Usuario"
            self.save()

    def google_login_available(self) -> bool:
        return GOOGLE_CLIENT_SECRET_FILE.exists()

