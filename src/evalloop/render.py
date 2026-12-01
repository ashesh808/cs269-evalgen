"""Render a self-contained SVG sample to a PNG data URL without an open tab."""

import asyncio
import base64
import re
import shutil
from xml.etree import ElementTree

# The judge and proposer read 384 px renders, small enough to pack many in one request
SIZE = 384

# A pathological SVG must not stall a round
TIMEOUT = 20.0

MAX_SVG_BYTES = 256 * 1024
MAX_SVG_ELEMENTS = 2000
XML_RESOURCES = re.compile(r"<!\s*(?:doctype|entity)\b|<\?\s*xml-stylesheet\b", re.I)
CSS_URL = re.compile(r"url\s*\(([^)]*)\)", re.I)


def _safe_css(value: str) -> bool:
    if "\\" in value or "@import" in value.casefold():
        return False
    return all(url.strip().strip("\"'").strip().startswith("#") for url in CSS_URL.findall(value))


def _standalone_svg(svg: str) -> bool:
    if len(svg) > MAX_SVG_BYTES or XML_RESOURCES.search(svg):
        return False
    try:
        if len(svg.encode()) > MAX_SVG_BYTES:
            return False
        root = ElementTree.fromstring(svg)
    except (ElementTree.ParseError, UnicodeError):
        return False
    if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
        return False
    for index, element in enumerate(root.iter()):
        tag = element.tag.rsplit("}", 1)[-1].lower()
        if index >= MAX_SVG_ELEMENTS or tag in ("script", "foreignobject"):
            return False
        if tag == "style" and not _safe_css(element.text or ""):
            return False
        for key, value in element.attrib.items():
            name = key.rsplit("}", 1)[-1].lower()
            if name.startswith("on") or key == "{http://www.w3.org/XML/1998/namespace}base":
                return False
            if name in ("href", "src") and not value.strip().startswith("#"):
                return False
            if not _safe_css(value):
                return False
    return True


def _png_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _hosted_png(svg: str) -> str | None:
    if not _standalone_svg(svg):
        return None
    from resvg_py import svg_to_bytes

    try:
        png = svg_to_bytes(svg_string=svg, width=SIZE, height=SIZE, background="white")
    except ValueError:
        return None
    return _png_url(png)


async def render_hosted_png(svg: str) -> str | None:
    """Rasterize a bounded SVG using the packaged renderer on Vercel."""
    return await asyncio.to_thread(_hosted_png, svg)


async def render_png(svg: str) -> str | None:
    """
    Rasterizes an SVG on a white background

    Args:
        svg: The SVG document.

    Returns:
        A PNG data URL, or None when ImageMagick is missing, fails or times out.
    """
    binary = shutil.which("magick")
    if binary is None or not _standalone_svg(svg):
        return None
    process = await asyncio.create_subprocess_exec(
        binary,
        "-background",
        "white",
        "-density",
        "150",
        "svg:-",
        "-resize",
        f"{SIZE}x{SIZE}",
        "-flatten",
        "png:-",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        png, _ = await asyncio.wait_for(process.communicate(svg.encode()), TIMEOUT)
    except TimeoutError:
        if process.returncode is None:
            process.kill()
        await process.wait()
        return None
    if process.returncode != 0 or not png:
        return None
    return _png_url(png)
