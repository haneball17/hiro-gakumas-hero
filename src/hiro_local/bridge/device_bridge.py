"""Host bridge isolating upstream Device method names and factory wiring from hiro_local_core."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HostDeviceMethodMap:
    """Maps host-facing Device method names onto the underlying device implementation."""

    connect: str = "connect"
    close: str = "close"
    screenshot: str = "screenshot"
    tap: str = "tap"
    swipe: str = "swipe"
    alive: str = "alive"
    type_text: str = "type_text"
    backspace: str = "backspace"
    orientation: str = "orientation"


class GakuDeviceBridge:
    """Thin adapter translating upstream Device calls without letting core depend on host signatures."""

    def __init__(self, device: Any, *, method_map: HostDeviceMethodMap | None = None) -> None:
        self._device = device
        self._map = method_map or HostDeviceMethodMap()

    @property
    def name(self) -> str:
        return str(getattr(self._device, "name", "dmm-gakuautotools"))

    @property
    def orientation(self) -> str:
        return str(getattr(self._device, self._map.orientation))

    def connect(self) -> None:
        getattr(self._device, self._map.connect)()

    def close(self) -> None:
        getattr(self._device, self._map.close)()

    def screenshot(self) -> Any:
        return getattr(self._device, self._map.screenshot)()

    def tap(self, x: int, y: int) -> None:
        getattr(self._device, self._map.tap)(x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        getattr(self._device, self._map.swipe)(x1, y1, x2, y2, duration=duration, hold=hold)

    def alive(self) -> bool:
        return bool(getattr(self._device, self._map.alive)())

    def type_text(self, text: str) -> None:
        getattr(self._device, self._map.type_text)(text)

    def backspace(self, n: int = 1) -> None:
        getattr(self._device, self._map.backspace)(n)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._device, name)


def create_gaku_device(**kwargs: Any) -> Any:
    """Construct the host GakuAutoToolsDevice with local identity resolver."""
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, resolve_local_port_identity

    kwargs["require_identity"] = True
    kwargs.setdefault("identity_resolver", resolve_local_port_identity)
    return GakuAutoToolsDevice(**kwargs)
