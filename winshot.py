"""WinShot - capture a Windows window even when the easy path fails.

The failure this exists for: a window cannot be captured through the usual
screen-grab path (minimised, occluded, GPU-composited, or living on a different
desktop), and the caller gets a timeout with no fallback. WinShot tries four
independent capture paths in order and reports which one worked, so a caller
can log the reason instead of guessing.

Paths, in order:
    1. PrintWindow with PW_RENDERFULLCONTENT  - works for many occluded windows
    2. PrintWindow without that flag          - older apps ignore the flag
    3. BitBlt from the window DC              - works when the window paints normally
    4. Screen region crop of the window rect  - only correct if the window is visible

Every path returns a Windows bitmap handle that is converted to a PNG. If all
four fail the function raises a CaptureError carrying the win32 error code of
each attempt, which is the piece of information the timeout message omits.

Standard library only: ctypes, no Pillow, no pywin32.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import sys
import time
import zlib

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0


class CaptureError(RuntimeError):
    """Raised when every capture path failed. Carries one reason per path."""

    # sentinel codes, chosen so they cannot collide with a win32 error
    BLANK = -3      # the call reported success but produced a featureless image
    SKIPPED = -2    # deadline passed before this path was tried

    def __init__(self, hwnd: int, attempts: list[tuple[str, int]]):
        self.hwnd = hwnd
        self.attempts = attempts
        detail = ", ".join(f"{name}: {self.reason(err)}" for name, err in attempts)
        super().__init__(f"all capture paths failed for hwnd {hwnd} ({detail})")

    @classmethod
    def reason(cls, err: int) -> str:
        if err == cls.BLANK:
            return "returned a blank image"
        if err == cls.SKIPPED:
            return "skipped, deadline reached"
        if err == 0:
            return "reported success but yielded nothing"
        return f"win32 error {err}"


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the window, including the frame."""
    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise ctypes.WinError(ctypes.get_last_error())
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _dib_to_bgra(hdc_mem: int, hdc_ref: int, width: int, height: int, bmi: BITMAPINFO) -> bytes:
    buf = ctypes.create_string_buffer(width * height * 4)
    got = gdi32.GetDIBits(hdc_ref, hdc_mem, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
    if got == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw


def _bgra_to_png_bytes(bgra: bytes, width: int, height: int) -> bytes:
    """Encode bottom-up BGRA rows as a PNG. Rows come out of GetDIBits bottom-up."""
    stride = width * 4
    raw = bytearray()
    for y in range(height - 1, -1, -1):
        row = bgra[y * stride:(y + 1) * stride]
        raw.append(0)  # filter type 0 (None)
        # BGRA -> RGB, dropping alpha: capture alpha is unreliable
        rgb = bytearray(width * 3)
        rgb[0::3] = row[2::4]
        rgb[1::3] = row[1::4]
        rgb[2::3] = row[0::4]
        raw.extend(rgb)
    return _png(width, height, bytes(raw))


def _png(width: int, height: int, raw_scanlines: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit truecolour
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw_scanlines, 6))
            + chunk(b"IEND", b""))


def _try(fn):
    """Zero out the last error, run fn, return (ok, win32_error)."""
    ctypes.set_last_error(0)
    try:
        ok = bool(fn())
    except OSError:
        return False, ctypes.get_last_error() or -1
    return ok, (0 if ok else (ctypes.get_last_error() or -1))


def capture(hwnd: int, timeout_ms: int = 3000) -> tuple[bytes, str]:
    """Capture a window to PNG bytes. Returns (png_bytes, path_that_worked)."""
    left, top, width, height = window_rect(hwnd)
    if width <= 0 or height <= 0:
        raise CaptureError(hwnd, [("window-rect", -1)])

    attempts: list[tuple[str, int]] = []
    deadline = time.monotonic() + timeout_ms / 1000.0

    hdc_screen = user32.GetDC(0)
    if not hdc_screen:
        raise CaptureError(hwnd, [("GetDC(0)", ctypes.get_last_error())])

    try:
        for name, use_flag, flag in (
            ("PrintWindow(PW_RENDERFULLCONTENT)", True, PW_RENDERFULLCONTENT),
            ("PrintWindow(0)", False, 0),
        ):
            if time.monotonic() > deadline:
                attempts.append((name, CaptureError.SKIPPED))
                continue
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
            gdi32.SelectObject(hdc_mem, hbmp)
            ok, err = _try(lambda h=hwnd, d=hdc_mem, f=flag: user32.PrintWindow(h, d, f))
            if ok:
                png = _finish(hdc_mem, hdc_screen, hbmp, width, height)
                gdi32.DeleteDC(hdc_mem)
                gdi32.DeleteObject(hbmp)
                if png:
                    return png, name
            attempts.append((name, CaptureError.BLANK if err == 0 else err))
            gdi32.DeleteDC(hdc_mem)
            gdi32.DeleteObject(hbmp)

        # path 3: BitBlt straight out of the window DC
        if time.monotonic() <= deadline:
            hdc_win = user32.GetWindowDC(hwnd)
            if hdc_win:
                hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
                hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
                gdi32.SelectObject(hdc_mem, hbmp)
                ok, err = _try(lambda s=hdc_win, d=hdc_mem: gdi32.BitBlt(d, 0, 0, width, height, s, 0, 0, SRCCOPY))
                if ok:
                    png = _finish(hdc_mem, hdc_screen, hbmp, width, height)
                    gdi32.DeleteDC(hdc_mem)
                    gdi32.DeleteObject(hbmp)
                    user32.ReleaseDC(hwnd, hdc_win)
                    if png:
                        return png, "BitBlt(window DC)"
                attempts.append(("BitBlt(window DC)", CaptureError.BLANK if err == 0 else err))
                gdi32.DeleteDC(hdc_mem)
                gdi32.DeleteObject(hbmp)
                user32.ReleaseDC(hwnd, hdc_win)
        else:
            attempts.append(("BitBlt(window DC)", CaptureError.SKIPPED))

        # path 4: crop the window rectangle out of the screen
        if time.monotonic() <= deadline:
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
            gdi32.SelectObject(hdc_mem, hbmp)
            ok, err = _try(lambda d=hdc_mem: gdi32.BitBlt(d, 0, 0, width, height, hdc_screen, left, top, SRCCOPY))
            if ok:
                png = _finish(hdc_mem, hdc_screen, hbmp, width, height)
                if png:
                    gdi32.DeleteDC(hdc_mem)
                    gdi32.DeleteObject(hbmp)
                    return png, "BitBlt(screen crop)"
            attempts.append(("BitBlt(screen crop)", CaptureError.BLANK if err == 0 else err))
            gdi32.DeleteDC(hdc_mem)
            gdi32.DeleteObject(hbmp)
        else:
            attempts.append(("BitBlt(screen crop)", CaptureError.SKIPPED))
    finally:
        user32.ReleaseDC(0, hdc_screen)

    raise CaptureError(hwnd, attempts)


def _looks_blank(bgra: bytes, width: int, height: int) -> bool:
    """True when the pixels carry no information in the area that matters.

    Three different silent failures all return success:
      - an all-black image (the classic case, widely documented)
      - a single flat colour (measured on a minimised window: 158x26 of #eef4f9)
      - a chrome-only image: the frame is drawn correctly while the client area
        is empty. Measured here as 5 distinct colours and 4 distinct rows over a
        158x26 bitmap whose centre band held exactly one colour.

    The third case defeats any whole-image colour count, because the border
    supplies the variation. What identifies it is that the *centre* is uniform
    while the edges are not. So the centre is what gets judged, with the border
    region deliberately excluded.
    """
    if width < 4 or height < 4:
        return True

    def row_start(y: int) -> int:
        return y * width * 4

    # client area: skip the frame. 12% in from each edge is enough for the
    # standard sizing border at every DPI scale this was run at.
    inset_x = max(1, int(width * 0.12))
    inset_y = max(1, int(height * 0.12))
    x0, x1 = inset_x, width - inset_x
    y0, y1 = inset_y, height - inset_y
    if x1 - x0 < 2 or y1 - y0 < 2:
        return True

    step_x = max(1, (x1 - x0) // 40)
    step_y = max(1, (y1 - y0) // 24)

    centre_colours = set()
    for y in range(y0, y1, step_y):
        base = row_start(y)
        for x in range(x0, x1, step_x):
            i = base + x * 4
            centre_colours.add(bgra[i:i + 3])
            if len(centre_colours) > 2:
                return False

    if len(centre_colours) > 2:
        return False

    # One or two colours in the client area: blank unless the whole image is
    # also blank, in which case it is the flat case.
    all_colours = set()
    for y in range(0, height, max(1, height // 24)):
        base = row_start(y)
        for x in range(0, width, max(1, width // 40)):
            i = base + x * 4
            all_colours.add(bgra[i:i + 3])
            if len(all_colours) > 6:
                break
    # frame present but client empty -> blank
    return True


def _finish(hdc_mem: int, hdc_ref: int, hbmp: int, width: int, height: int):
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = height
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    try:
        bgra = _dib_to_bgra(hbmp, hdc_mem, width, height, bmi)
    except OSError:
        return None
    if _looks_blank(bgra, width, height):
        return None
    return _bgra_to_png_bytes(bgra, width, height)


def selftest() -> int:
    """Capture the foreground window. Prints a machine-readable result line."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        print("SELFTEST FAIL no foreground window")
        return 1
    title = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, title, 256)
    t0 = time.monotonic()
    try:
        png, path = capture(hwnd)
    except CaptureError as e:
        print(f"SELFTEST FAIL {e}")
        return 1
    ms = int((time.monotonic() - t0) * 1000)
    print(f"SELFTEST OK hwnd={hwnd} title={title.value!r} path={path!r} bytes={len(png)} ms={ms}")
    out = "winshot_selftest.png"
    with open(out, "wb") as f:
        f.write(png)
    print(f"SELFTEST WROTE {out}")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    if len(sys.argv) > 1:
        try:
            target = int(sys.argv[1])
        except ValueError:
            print("usage: winshot.py <hwnd> | --selftest")
            raise SystemExit(2)
        try:
            png, path = capture(target)
        except CaptureError as e:
            print(f"FAIL {e}")
            raise SystemExit(1)
        name = f"winshot_{target}.png"
        with open(name, "wb") as f:
            f.write(png)
        print(f"OK path={path!r} bytes={len(png)} wrote={name}")
        raise SystemExit(0)
    print("usage: winshot.py <hwnd> | --selftest")
    raise SystemExit(2)
