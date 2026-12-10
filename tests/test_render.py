"""The hosted renderer accepts bounded, self-contained SVG samples."""

import asyncio
import base64
import struct

import pytest

from evalfinity.render import MAX_SVG_BYTES, render_hosted_png

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">{}</svg>'


def test_hosted_render_fits_svg_to_png_without_distortion() -> None:
    svg = SVG.format(
        '<defs><rect id="shape" width="100" height="100" fill="#1f9651"/></defs>'
        '<use href="#shape" x="50"/>'
    )
    result = asyncio.run(render_hosted_png(svg))
    assert result is not None and result.startswith("data:image/png;base64,")
    png = base64.b64decode(result.split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", png[16:24]) == (384, 192)


@pytest.mark.parametrize(
    "svg",
    [
        '<!DOCTYPE svg SYSTEM "https://example.invalid/draft.dtd">' + SVG.format(""),
        SVG.format('<image href="https://example.invalid/draft.png"/>'),
        SVG.format('<rect width="10" height="10" fill="url(https://example.invalid/fill.svg)"/>'),
        SVG.format('<style>@import "https://example.invalid/style.css";</style>'),
        SVG.format('<script>console.log("script")</script>'),
        SVG.format(" " * MAX_SVG_BYTES),
        '<svg width="10">',
    ],
)
def test_hosted_render_skips_invalid_or_external_resources(svg: str) -> None:
    assert asyncio.run(render_hosted_png(svg)) is None
