"""Check whether a captured PNG actually contains information.

Reports the colour count over the full image and over the centre band, plus the
distinct-row count, so a flat image cannot hide behind a small byte size.
"""

import struct
import sys
import zlib


def decode(path):
    d = open(path, "rb").read()
    assert d[:8] == b"\x89PNG\r\n\x1a\n", "not a png"
    pos, w = 8, None
    idat = b""
    while pos < len(d):
        ln = struct.unpack(">I", d[pos:pos + 4])[0]
        tag = d[pos + 4:pos + 8]
        data = d[pos + 8:pos + 8 + ln]
        if tag == b"IHDR":
            w, h = struct.unpack(">II", data[:8])
        elif tag == b"IDAT":
            idat += data
        pos += 12 + ln
    raw = zlib.decompress(idat)
    stride = w * 3 + 1
    rows = []
    for y in range(h):
        start = y * stride + 1
        rows.append(raw[start:start + w * 3])
    return w, h, rows


def analyse(path):
    w, h, rows = decode(path)
    all_colours = set()
    for row in rows:
        for x in range(0, w, 2):
            all_colours.add(row[x * 3:x * 3 + 3])
    distinct_rows = len(set(rows))
    cy0, cy1 = h // 3, max(h // 3 + 1, 2 * h // 3)
    centre = set()
    for row in rows[cy0:cy1]:
        for x in range(0, w, 2):
            centre.add(row[x * 3:x * 3 + 3])
    print(f"{path}")
    print(f"  size            : {w}x{h}")
    print(f"  distinct colours: {len(all_colours)}")
    print(f"  distinct rows   : {distinct_rows}")
    print(f"  centre colours  : {len(centre)}")
    verdict = "HAS CONTENT" if len(all_colours) > 2 and distinct_rows > 1 else "FLAT - blank"
    print(f"  verdict         : {verdict}")
    return verdict


if __name__ == "__main__":
    for p in sys.argv[1:]:
        analyse(p)
        print()
