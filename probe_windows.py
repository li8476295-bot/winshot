"""Exercise WinShot against every top-level window and report which capture path each one needs.

This is the evidence that the fallback ladder actually works: if a window that
PrintWindow cannot render still yields an image through a later path, the ladder
did its job. Only sizes are printed; images are written to a scratch folder and
never read back.
"""

import ctypes
import ctypes.wintypes as wt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import winshot  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_probe")
user32 = winshot.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def visible_top_level():
    found = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buf, length + 2)
        found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return found


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    rows = []
    for hwnd, title in visible_top_level():
        try:
            png, path = winshot.capture(hwnd, timeout_ms=2500)
            rows.append((hwnd, title[:44], path, len(png)))
        except winshot.CaptureError as e:
            first = e.attempts[0] if e.attempts else ("?", 0)
            rows.append((hwnd, title[:44], f"FAILED first={first[0]} err={first[1]}", 0))

    ok = sum(1 for r in rows if r[3] > 0)
    print(f"windows probed: {len(rows)}   captured: {ok}   failed: {len(rows) - ok}")
    print()
    for hwnd, title, path, size in rows:
        mark = "ok  " if size else "FAIL"
        print(f"{mark} {hwnd:>10}  {size:>7}B  {path[:46]:46}  {title}")
