"""
core/plugin_manager.py
-----------------------
Sistema de plugins dinámico. Carga automáticamente cualquier archivo .py
dentro de /plugins que exponga una clase que herede de `PluginBase`.

Cada plugin define en qué "hooks" (puntos de extensión) quiere participar,
sobrescribiendo los métodos correspondientes de `PluginBase`. El
`PluginManager` se encarga de descubrir, instanciar y disparar esos hooks
en el momento adecuado desde el resto de la aplicación.

Ejemplos de uso de hooks:
    - on_search_results: filtrar/reordenar resultados de búsqueda
      (ej. un plugin "bloqueador de anuncios/patrocinados").
    - on_before_play: interceptar antes de reproducir un video
      (ej. un plugin que descarga el audio en vez de solo reproducirlo).
    - on_video_loaded: reaccionar cuando un video empieza a reproducirse.
    - get_menu_actions: agregar entradas al menú de la app.
"""

from __future__ import annotations

import importlib.util
import inspect
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from config import PLUGINS_DIR


# ---------------------------------------------------------------------------
# Clase base que deben heredar los plugins
# ---------------------------------------------------------------------------

class PluginBase:
    """
    Clase base para todos los plugins. Un plugin NO necesita sobrescribir
    todos los métodos: solo los hooks que le interesen. Los valores de
    retorno por defecto son "no-ops" seguros.
    """

    # Metadatos que cada plugin debería declarar
    name: str = "Plugin sin nombre"
    description: str = ""
    version: str = "0.1.0"
    author: str = ""

    def __init__(self, app_context: "PluginContext") -> None:
        self.app_context = app_context

    # -- Hooks disponibles ---------------------------------------------------

    def on_load(self) -> None:
        """Se llama una vez, justo después de instanciar el plugin."""

    def on_search_results(self, query: str, results: list) -> list:
        """
        Recibe la lista de resultados (VideoResult) de una búsqueda y debe
        devolver la lista (posiblemente filtrada/reordenada/modificada).
        """
        return results

    def on_before_play(self, video_id: str) -> None:
        """Se llama justo antes de resolver/reproducir un video."""

    def on_video_loaded(self, video_id: str, title: str) -> None:
        """Se llama cuando un video terminó de cargarse en el reproductor."""

    def get_menu_actions(self) -> list[tuple[str, Callable[[], None]]]:
        """
        Devuelve una lista de tuplas (etiqueta_del_menu, callback) para que
        la UI las agregue a un menú de "Plugins" o similar.
        """
        return []


@dataclass
class PluginContext:
    """
    Contexto compartido que se inyecta a cada plugin en su constructor,
    para que puedan interactuar con el resto de la app (perfil activo,
    reproductor, etc.) sin necesidad de imports circulares.
    """
    profile_manager: Any = None
    stream_extractor: Any = None
    extra: dict = field(default_factory=dict)


@dataclass
class LoadedPlugin:
    module_name: str
    file_path: Path
    instance: PluginBase
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Gestor de plugins
# ---------------------------------------------------------------------------

class PluginManager:
    def __init__(self, context: PluginContext, plugins_dir: Path = PLUGINS_DIR) -> None:
        self.context = context
        self.plugins_dir = plugins_dir
        self.plugins: list[LoadedPlugin] = []
        self.failed: list[tuple[str, str]] = []  # (archivo, error)

    def discover_and_load(self) -> None:
        """Escanea /plugins y carga cada .py que no empiece con '_'."""
        self.plugins.clear()
        self.failed.clear()

        if not self.plugins_dir.exists():
            return

        for file_path in sorted(self.plugins_dir.glob("*.py")):
            if file_path.name.startswith("_"):
                continue
            self._load_single_plugin(file_path)

    def _load_single_plugin(self, file_path: Path) -> None:
        module_name = f"ytclient_plugin_{file_path.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, file_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"No se pudo crear el spec para {file_path}")

            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)

            plugin_class = self._find_plugin_class(module)
            if plugin_class is None:
                raise ValueError(
                    "El archivo no define ninguna clase que herede de PluginBase."
                )

            instance = plugin_class(self.context)
            instance.on_load()

            self.plugins.append(
                LoadedPlugin(module_name=module_name, file_path=file_path, instance=instance)
            )

        except Exception as exc:  # noqa: BLE001 - queremos capturar cualquier error de plugin
            error_msg = f"{exc}\n{traceback.format_exc()}"
            self.failed.append((file_path.name, str(exc)))
            print(f"[PluginManager] Error cargando '{file_path.name}': {error_msg}")

    @staticmethod
    def _find_plugin_class(module) -> Optional[type]:
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, PluginBase) and obj is not PluginBase:
                return obj
        return None

    # -- Disparadores de hooks (usados por la UI / core) ----------------------

    def run_on_search_results(self, query: str, results: list) -> list:
        for loaded in self.plugins:
            try:
                results = loaded.instance.on_search_results(query, results)
            except Exception as exc:  # noqa: BLE001
                print(f"[PluginManager] Error en on_search_results de "
                      f"'{loaded.instance.name}': {exc}")
        return results

    def run_on_before_play(self, video_id: str) -> None:
        for loaded in self.plugins:
            try:
                loaded.instance.on_before_play(video_id)
            except Exception as exc:  # noqa: BLE001
                print(f"[PluginManager] Error en on_before_play de "
                      f"'{loaded.instance.name}': {exc}")

    def run_on_video_loaded(self, video_id: str, title: str) -> None:
        for loaded in self.plugins:
            try:
                loaded.instance.on_video_loaded(video_id, title)
            except Exception as exc:  # noqa: BLE001
                print(f"[PluginManager] Error en on_video_loaded de "
                      f"'{loaded.instance.name}': {exc}")

    def collect_menu_actions(self) -> list[tuple[str, Callable[[], None]]]:
        actions: list[tuple[str, Callable[[], None]]] = []
        for loaded in self.plugins:
            try:
                actions.extend(loaded.instance.get_menu_actions())
            except Exception as exc:  # noqa: BLE001
                print(f"[PluginManager] Error en get_menu_actions de "
                      f"'{loaded.instance.name}': {exc}")
        return actions
