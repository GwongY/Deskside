"""Read the words in a window's picture with the text recognition built into Windows. Offline, stdlib only.

Some apps (Gemini, games, many others) draw their own window and tell Windows accessibility nothing about it. For
those the window's picture is read here: every piece of text comes back with the place it was drawn, so it can be
numbered and clicked like an ordinary control. The picture stays in memory and never leaves this PC.
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass
from typing import Any

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_OCR_ENGINE = ("Windows.Media.Ocr.OcrEngine", "5bffa85a-3384-3540-9940-699120d428a8")
_LANGUAGE = ("Windows.Globalization.Language", "9b0252ac-0c27-44f8-b792-9793fb66c63e")
_BITMAP = ("Windows.Graphics.Imaging.SoftwareBitmap", "df0385db-672f-4a9d-806e-c2442f343e86")
_BUFFER = ("Windows.Storage.Streams.Buffer", "71af914d-c10f-484b-bc50-14bc623b3a27")
_IID_BYTES = "905a0fef-bc53-11df-8c49-001e4fc686da"  # IBufferByteAccess
_IID_ASYNC_INFO = "00000036-0000-0000-c000-000000000046"
_BGRA8 = 87
_WAIT_S = 5.0


@dataclass(frozen=True)
class Word:
    text: str
    left: float
    top: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.left + self.width

    @property
    def bottom(self) -> float:
        return self.top + self.height


@dataclass(frozen=True)
class Piece:
    """Words that stand together, such as one button's name."""

    text: str
    left: int
    top: int
    right: int
    bottom: int


def join_words(words: list[Word]) -> str:
    """Chinese words come one by one and are written without spaces."""
    out = ""
    for w in words:
        if out and not (_CJK_RE.match(w.text[:1]) and _CJK_RE.match(out[-1])):
            out += " "
        out += w.text
    return out


def split_pieces(lines: list[list[Word]]) -> list[Piece]:
    """One recognised line can hold several buttons ("Chat     Task"): a wide gap starts a new piece."""
    out: list[Piece] = []
    for line in lines:
        group: list[Word] = []
        for w in [*sorted(line, key=lambda w: w.left), None]:
            if group and (w is None or w.left - group[-1].right > 1.1 * max(w.height, group[-1].height)):
                out.append(Piece(join_words(group), int(min(g.left for g in group)), int(min(g.top for g in group)),
                                 int(max(g.right for g in group)), int(max(g.bottom for g in group))))
                group = []
            if w is not None and w.text.strip():
                group.append(w)
    return sorted((p for p in out if p.text.strip()), key=lambda p: (p.top // 12, p.left))


def merge_languages(latin: list[Piece], chinese: list[Piece]) -> list[Piece]:
    """Latin text is read best by the English reader and Chinese only by the Chinese one: where the Chinese reader
    sees Chinese, its piece replaces whatever the English reader made of the same place."""
    keep = [p for p in chinese if _CJK_RE.search(p.text)]

    def covered(p: Piece) -> bool:
        cx, cy = (p.left + p.right) / 2, (p.top + p.bottom) / 2
        return any(k.left - 4 <= cx <= k.right + 4 and k.top - 4 <= cy <= k.bottom + 4 for k in keep)

    return sorted([p for p in latin if not covered(p)] + keep, key=lambda p: (p.top // 12, p.left))


class ScreenReader:
    """Windows.Media.Ocr through its plain COM interfaces. `read` returns [] when the PC has no reader."""

    def __init__(self) -> None:
        self._ready = False
        self._engines: list[Any] = []
        if sys.platform != "win32":
            return
        import ctypes  # noqa: PLC0415

        self._c = ctypes
        self._base = ctypes.WinDLL("combase")
        try:
            self._start()
        except OSError:
            self._engines = []

    # ---- small COM helpers

    def _iid(self, text: str) -> Any:
        import uuid  # noqa: PLC0415

        return (self._c.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)

    def _call(self, ptr: Any, index: int, *args: Any, types: tuple = ()) -> None:
        c = self._c
        table = c.cast(ptr, c.POINTER(c.POINTER(c.c_void_p))).contents
        hr = c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[index])(ptr, *args)
        if hr < 0:
            raise OSError(f"Windows text recognition failed ({hr & 0xFFFFFFFF:08x})")

    def _get(self, ptr: Any, index: int, *args: Any, types: tuple = ()) -> Any:
        c = self._c
        out = c.c_void_p()
        self._call(ptr, index, *args, c.byref(out), types=(*types, c.c_void_p))
        return out

    def _query(self, ptr: Any, iid: str) -> Any:
        c = self._c
        return self._get(ptr, 0, c.byref(self._iid(iid)), types=(c.c_void_p,))

    def _free(self, *ptrs: Any) -> None:
        c = self._c
        for p in ptrs:
            if p is not None and p.value:
                table = c.cast(p, c.POINTER(c.POINTER(c.c_void_p))).contents
                c.WINFUNCTYPE(c.c_ulong, c.c_void_p)(table[2])(p)

    def _hstring(self, text: str) -> Any:
        c = self._c
        out = c.c_void_p()
        self._base.WindowsCreateString(c.c_wchar_p(text), c.c_uint32(len(text)), c.byref(out))
        return out

    def _text(self, h: Any) -> str:
        c = self._c
        n = c.c_uint32()
        self._base.WindowsGetStringRawBuffer.restype = c.c_wchar_p
        raw = self._base.WindowsGetStringRawBuffer(h, c.byref(n))
        text = raw or ""
        self._base.WindowsDeleteString(h)
        return text

    def _factory(self, name_iid: tuple[str, str]) -> Any:
        c = self._c
        name, out = self._hstring(name_iid[0]), c.c_void_p()
        hr = self._base.RoGetActivationFactory(name, c.byref(self._iid(name_iid[1])), c.byref(out))
        self._base.WindowsDeleteString(name)
        if hr != 0 or not out.value:
            raise OSError("This Windows has no text recognition.")
        return out

    # ---- set-up and reading

    def _start(self) -> None:
        c = self._c
        self._base.RoInitialize(c.c_int(1))  # an apartment chosen earlier on this thread is fine too
        ocr, languages = self._factory(_OCR_ENGINE), self._factory(_LANGUAGE)
        self._bitmaps, self._buffers = self._factory(_BITMAP), self._factory(_BUFFER)
        for wanted in (("en-US", "en-GB"), ("zh-Hant-HK", "zh-Hant-TW", "zh-Hans-CN")):
            for tag in wanted:
                engine = self._engine(ocr, languages, tag)
                if engine is not None:
                    self._engines.append((tag, engine))
                    break
        if not self._engines:
            engine = self._get(ocr, 10)
            if engine.value:
                self._engines.append(("en", engine))
        self._free(ocr, languages)

    def _engine(self, ocr: Any, languages: Any, tag: str) -> Any:
        c = self._c
        name = self._hstring(tag)
        try:
            language = self._get(languages, 6, name, types=(c.c_void_p,))
        except OSError:
            return None
        finally:
            self._base.WindowsDeleteString(name)
        try:
            ok = c.c_ubyte()
            self._call(ocr, 8, language, c.byref(ok), types=(c.c_void_p, c.c_void_p))
            engine = self._get(ocr, 9, language, types=(c.c_void_p,)) if ok.value else None
            return engine if engine is not None and engine.value else None
        except OSError:
            return None
        finally:
            self._free(language)

    @property
    def available(self) -> bool:
        return bool(self._engines)

    def _software_bitmap(self, width: int, height: int, bgra: bytes) -> Any:
        c = self._c
        size = width * height * 4
        buffer = self._get(self._buffers, 6, c.c_uint32(size), types=(c.c_uint32,))
        view = raw = None
        try:
            view = self._query(buffer, "905a0fe0-bc53-11df-8c49-001e4fc686da")
            self._call(view, 8, c.c_uint32(size), types=(c.c_uint32,))
            raw = self._query(buffer, _IID_BYTES)
            c.memmove(self._get(raw, 3), bgra, size)
            return self._get(self._bitmaps, 9, view, _BGRA8, width, height,
                             types=(c.c_void_p, c.c_int, c.c_int, c.c_int))
        finally:
            self._free(raw, view, buffer)

    def _start_reading(self, engine: Any, bitmap: Any) -> Any:
        return self._get(engine, 6, bitmap, types=(self._c.c_void_p,))

    def _words(self, job: Any) -> list[list[Word]]:
        c = self._c

        class _Rect(c.Structure):
            _fields_ = [("x", c.c_float), ("y", c.c_float), ("w", c.c_float), ("h", c.c_float)]

        info = result = lines = None
        out: list[list[Word]] = []
        try:
            info = self._query(job, _IID_ASYNC_INFO)
            status, end = c.c_int(), time.monotonic() + _WAIT_S
            while True:
                self._call(info, 7, c.byref(status), types=(c.c_void_p,))
                if status.value or time.monotonic() > end:
                    break
                time.sleep(0.003)
            if status.value != 1:
                raise OSError("Windows text recognition did not finish.")
            result = self._get(job, 8)
            lines = self._get(result, 6)
            for i in range(self._count(lines)):
                line = self._get(lines, 6, c.c_uint32(i), types=(c.c_uint32,))
                words = self._get(line, 6)
                row: list[Word] = []
                for k in range(self._count(words)):
                    word = self._get(words, 6, c.c_uint32(k), types=(c.c_uint32,))
                    box = _Rect()
                    self._call(word, 6, c.byref(box), types=(c.c_void_p,))
                    row.append(Word(self._text(self._get(word, 7)), box.x, box.y, box.w, box.h))
                    self._free(word)
                self._free(words, line)
                out.append(row)
            return out
        finally:
            self._free(lines, result, info, job)

    def _count(self, vector: Any) -> int:
        n = self._c.c_uint32()
        self._call(vector, 7, self._c.byref(n), types=(self._c.c_void_p,))
        return n.value

    def read(self, width: int, height: int, bgra: bytes) -> list[Piece]:
        """The pieces of text in a picture (top-down BGRA), in reading order, in picture pixels."""
        if not self._engines or width < 40 or height < 20 or len(bgra) < width * height * 4:
            return []
        bitmap = None
        try:
            bitmap = self._software_bitmap(width, height, bgra)
            # both languages at the same time: a 4K window takes half a second one after the other
            jobs = [(tag[:2], self._start_reading(engine, bitmap)) for tag, engine in self._engines]
            found = {tag: split_pieces(self._words(job)) for tag, job in jobs}
        except OSError:
            return []
        finally:
            self._free(bitmap)
        if "en" in found and "zh" in found:
            return merge_languages(found["en"], found["zh"])
        return next(iter(found.values()))
