"""Replace the macOS Python Dock icon with a CLIS mark.

Homebrew and python.org launch ``clis`` through ``Python.app``, so the Dock
shows the Python rocket. Setting the application icon image swaps that mark
for the current process.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from typing import Any

from clis.utils.platform import get_clis_dir

# 5x5 block letters, same shapes as the welcome word.
_GLYPHS = {
    "C": ("1111", "1000", "1000", "1000", "1111"),
    "L": ("1000", "1000", "1000", "1000", "1111"),
    "I": ("111", "010", "010", "010", "111"),
    "S": ("1111", "1000", "1111", "0001", "1111"),
}
_BG = (28, 32, 40, 255)
_FG = (232, 236, 241, 255)
_EDGE = (88, 166, 255, 255)


def apply_clis_dock_icon() -> bool:
    """Show the CLIS icon in the Dock. No-op off macOS or if AppKit is unavailable."""
    if sys.platform != "darwin":
        return False
    try:
        path = _icon_path()
        _write_png(path, _render_icon(256))
        return _set_dock_icon(path)
    except Exception:
        return False


def _icon_path() -> Path:
    directory = get_clis_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "clis-icon.png"


def _render_icon(size: int) -> list[list[tuple[int, int, int, int]]]:
    pixels = [[_BG for _ in range(size)] for _ in range(size)]
    margin = size // 16
    radius = size // 6
    for y in range(size):
        for x in range(size):
            if not _inside_round_rect(x, y, size, margin, radius):
                pixels[y][x] = (0, 0, 0, 0)
            elif _on_round_edge(x, y, size, margin, radius):
                pixels[y][x] = _EDGE
    _paint_word(pixels, size)
    return pixels


def _inside_round_rect(x: int, y: int, size: int, margin: int, radius: int) -> bool:
    left = margin
    top = margin
    right = size - margin - 1
    bottom = size - margin - 1
    if x < left or x > right or y < top or y > bottom:
        return False
    cx = left + radius if x < left + radius else right - radius if x > right - radius else x
    cy = top + radius if y < top + radius else bottom - radius if y > bottom - radius else y
    if cx == x or cy == y:
        return True
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius**2


def _on_round_edge(x: int, y: int, size: int, margin: int, radius: int) -> bool:
    if not _inside_round_rect(x, y, size, margin, radius):
        return False
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        if not _inside_round_rect(x + dx, y + dy, size, margin, radius):
            return True
    return False


def _paint_word(pixels: list[list[tuple[int, int, int, int]]], size: int) -> None:
    letters = "CLIS"
    cell = max(2, size // 28)
    gap = cell
    widths = [len(_GLYPHS[ch][0]) * cell for ch in letters]
    total = sum(widths) + gap * (len(letters) - 1)
    x0 = (size - total) // 2
    y0 = (size - 5 * cell) // 2
    x = x0
    for ch in letters:
        glyph = _GLYPHS[ch]
        for row, line in enumerate(glyph):
            for col, bit in enumerate(line):
                if bit != "1":
                    continue
                for dy in range(cell):
                    for dx in range(cell):
                        px = x + col * cell + dx
                        py = y0 + row * cell + dy
                        if 0 <= px < size and 0 <= py < size and pixels[py][px][3]:
                            pixels[py][px] = _FG
        x += len(glyph[0]) * cell + gap


def _write_png(path: Path, pixels: list[list[tuple[int, int, int, int]]]) -> None:
    height = len(pixels)
    width = len(pixels[0]) if pixels else 0
    raw = bytearray()
    for row in pixels:
        raw.append(0)
        for red, green, blue, alpha in row:
            raw.extend((red, green, blue, alpha))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    payload = b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)),
            chunk(b"IDAT", zlib.compress(bytes(raw), 9)),
            chunk(b"IEND", b""),
        ]
    )
    path.write_bytes(payload)


def _set_dock_icon(path: Path) -> bool:
    import ctypes
    import ctypes.util

    appkit = ctypes.util.find_library("AppKit")
    if not appkit:
        return False
    ctypes.cdll.LoadLibrary(appkit)
    objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]

    def send(
        obj: Any,
        selector: str,
        *args: Any,
        restype: Any = ctypes.c_void_p,
        argtypes: tuple = (),
    ) -> Any:
        objc.objc_msgSend.restype = restype
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *argtypes]
        return objc.objc_msgSend(obj, objc.sel_registerName(selector.encode()), *args)

    ns_path = send(
        objc.objc_getClass(b"NSString"),
        "stringWithUTF8String:",
        str(path).encode("utf-8"),
        argtypes=(ctypes.c_char_p,),
    )
    image_cls = objc.objc_getClass(b"NSImage")
    image = send(
        send(image_cls, "alloc"), "initWithContentsOfFile:", ns_path, argtypes=(ctypes.c_void_p,)
    )
    if not image:
        return False
    app = send(objc.objc_getClass(b"NSApplication"), "sharedApplication")
    send(app, "setApplicationIconImage:", image, restype=None, argtypes=(ctypes.c_void_p,))
    return True
