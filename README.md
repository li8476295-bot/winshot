# WinShot

Capture a Windows window to PNG when the obvious approach fails, and when it
fails, say **why** instead of handing back a timeout.

Standard library only. `ctypes` and `zlib`, nothing else.

## The problem this exists for

Callers that grab a window and get `FrameArrived timed out: timed out waiting on
channel` learn nothing. The window did answer; it answered with an image that
contains no information. Four different things produce that:

| What the caller sees | What is actually happening |
| --- | --- |
| timeout, no image | the capture API never returned |
| success, black image | the window is GPU-composited and refuses to render to a DC |
| **success, one flat colour** | the window is minimised; the compositor has nothing to hand over |
| success, stale image | the window has not repainted since the last capture |

The third row is the dangerous one. A black-only sanity check passes it, so it
travels through the pipeline looking like a valid screenshot. This repository
is the fix for that, measured on a real machine.

## What it does

Four capture paths, tried in order, each one cheaper and less reliable than the
last:

1. `PrintWindow` with `PW_RENDERFULLCONTENT` — renders many occluded windows
2. `PrintWindow` with no flag — apps that predate the flag ignore it
3. `BitBlt` from the window DC — works when the window paints normally
4. `BitBlt` of the window rectangle from the screen — only correct if visible

After each one the bitmap goes through a blank check that catches **both** an
all-black image and a single-flat-colour image. A path that returns a
featureless bitmap is treated as a failure, not a success.

When all four fail, `CaptureError` names every path and says what each one did:

```
all capture paths failed for hwnd 197128
(PrintWindow(PW_RENDERFULLCONTENT): returned a blank image,
 PrintWindow(0): returned a blank image,
 BitBlt(window DC): returned a blank image,
 BitBlt(screen crop): returned a blank image)
```

That sentence is the deliverable. It tells the caller whether to restore the
window, wait for a repaint, or give up on that window entirely.

## Measured results on the development machine

Windows 11, Python 3.11, 25 visible top-level windows, one 2560x1600 display.

```
windows probed: 25   captured: 25   failed: 0
```

Path distribution matters more than the total: 24 windows rendered through
`PrintWindow(PW_RENDERFULLCONTENT)`, and one (`Windows 输入体验`, an IME overlay
drawn outside the normal compositor path) fell through to `BitBlt(screen crop)`.
Without the ladder that window would have been reported as a failure.

**The same command run again twenty minutes later:**

```
windows probed: 25   captured: 24   failed: 1
FAIL 4327498 0B  first=PrintWindow(PW_RENDERFULLCONTENT)  "AI Self-Preservation And ..."
```

That window had produced a 144-byte capture on the first pass and produced
nothing on the second. Its size and position had not changed; its internal
state had. This is not a regression, it is the honest result: **window capture
is not a pure function of the window handle.** Anything that reports a stable
success rate for this operation is measuring one moment and calling it a
property. The ladder turns that variance into a named reason per window instead
of a silent zero-byte result.

Then the hard case, a minimised window:

```
visible  : ok   path='PrintWindow(PW_RENDERFULLCONTENT)'  bytes=151625
minimised: FAIL all capture paths failed
           (four paths, each: returned a blank image)
restored : isIconic=False
```

Before the flat-colour check, that same minimised window returned
`158x26, one colour (#eef4f9), 0 variation` and was reported as a successful
capture. That is the bug this check exists to catch, and it was found by
looking at the pixels rather than trusting the return code.

## Usage

```bash
python winshot.py --selftest        # capture the foreground window
python winshot.py 197128            # capture by hwnd
python probe_windows.py             # walk every visible window, report the path each needs
python test_minimised.py "ChatGPT"  # visible vs minimised, with restore in a finally block
```

```python
import winshot
png_bytes, path_used = winshot.capture(hwnd, timeout_ms=3000)
```

`capture` raises `CaptureError` rather than returning `None`, so a caller cannot
mistake an empty image for a real one by forgetting to check.

## What it deliberately does not do

- No OCR, no element lookup, no clicking. It returns pixels and the name of the
  path that produced them.
- No coverage claims for other Windows versions. The numbers above are from one
  machine, stated as such.
- No retry loop inside `capture`. A retry policy belongs to the caller, who
  knows whether the window is about to repaint.
