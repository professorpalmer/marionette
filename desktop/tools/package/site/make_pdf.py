#!/usr/bin/env python3
"""Writes sample.pdf beside this script: one A5 page with a title, two lines and a box.

    python3 tools/package/site/make_pdf.py

The PDF has no date and no producer name, so each run writes the same bytes.
"""
from __future__ import annotations

from pathlib import Path

CONTENT = b"""BT /F1 22 Tf 40 520 Td (Parity test PDF) Tj ET
BT /F1 12 Tf 40 490 Td (A small static PDF for the PDF preview.) Tj ET
BT /F1 12 Tf 40 472 Td (Page 1 of 1.) Tj ET
0.18 0.36 0.31 rg 40 380 200 60 re f
"""


def build() -> bytes:
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 420 595] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(CONTENT) + CONTENT + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


if __name__ == "__main__":
    (Path(__file__).resolve().parent / "sample.pdf").write_bytes(build())
