"""Test the hard case: does the ladder still produce an image for a minimised window?

Picks a window, records its state, minimises it, captures, restores it, and
reports which path was used. Restoration runs in a finally block so the window
is put back even if the capture raises.
"""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import winshot  # noqa: E402

user32 = winshot.user32
SW_MINIMIZE = 6
SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4


def title_of(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 2)
    user32.GetWindowTextW(hwnd, buf, n + 2)
    return buf.value


def find_window(substr):
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    hit = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            t = title_of(hwnd)
            if substr.lower() in t.lower():
                hit.append((hwnd, t))
                return False
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return hit[0] if hit else (0, "")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "ChatGPT"
    hwnd, title = find_window(target)
    if not hwnd:
        print(f"NOT FOUND: no visible window containing {target!r}")
        raise SystemExit(1)
    print(f"target: hwnd={hwnd} title={title!r}")

    # baseline while visible
    try:
        png, path = winshot.capture(hwnd)
        print(f"visible : ok  path={path!r} bytes={len(png)}")
    except winshot.CaptureError as e:
        print(f"visible : FAIL {e}")

    try:
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        time.sleep(0.6)
        print(f"minimised: isIconic={bool(user32.IsIconic(hwnd))}")
        try:
            png, path = winshot.capture(hwnd)
            print(f"minimised: ok  path={path!r} bytes={len(png)}")
            with open("_probe/minimised.png", "wb") as f:
                f.write(png)
        except winshot.CaptureError as e:
            print(f"minimised: FAIL {e}")
            print("  attempts:", e.attempts)
    finally:
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.4)
        print(f"restored : isIconic={bool(user32.IsIconic(hwnd))}")
