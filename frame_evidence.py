#!/usr/bin/env python3
"""Pixel evidence shared by live capture and automatic retirement.

A lightly dithered clear is not a game image. Two 2026-12-09
NS1 captures and an older one had the same four off-white colors.
Require visible contrast and spatial extent after discounting tiny outlier noise.
No per-title colors, hashes, game IDs or emulator instrumentation.
"""
from collections import Counter

HEADER = b"P6\n1280 720\n255\n"
PIXELS = 1280 * 720
BYTES = len(HEADER) + PIXELS * 3

def qualifies_frame(image):
    if not isinstance(image, bytes) or len(image) != BYTES or not image.startswith(HEADER):
        return False
    pixels = image[len(HEADER):]
    if pixels == pixels[:3] * PIXELS:
        return False
    # More than a single spurious changed pixel must have visual weight.
    # Quantiles trim 64 extreme samples per channel, leaving legitimate
    # two-color black/white games and ordinary pixel-art unrestricted.
    for offset in range(3):
        hist = Counter(pixels[offset::3])
        low_count = high_count = 0
        low = high = 0
        for color in range(256):
            low_count += hist.get(color, 0)
            if low_count >= 64:
                low = color
                break
        for color in range(255, -1, -1):
            high_count += hist.get(color, 0)
            if high_count >= 64:
                high = color
                break
        # A near-black, four-tone dither can span the whole screen and
        # still show no identifiable guest content. At least one channel
        # needs visible foreground intensity in addition to contrast.
        # This is content-agnostic: no game IDs, shaders, or palette hashes.
        if high - low >= 16 and high >= 32:
            return (_has_readable_luminance(pixels)
                    and _has_visible_spatial_footprint(pixels))
    return False


def _has_readable_luminance(pixels):
    """Require a visible signal, not only contrast in a dark RGB channel.

    A gray/black dither with one faint colored symbol previously passed
    channel contrast and footprint while remaining unreadable by eye.
    This conservative content-agnostic gate is shared with retirement.
    """
    visible = 0
    for start in range(0, len(pixels), 3):
        # Integer Rec. 709 luminance approximation; coefficients sum to 256.
        luma = (54 * pixels[start] + 183 * pixels[start + 1]
                + 19 * pixels[start + 2])
        if luma >= 32 * 256:
            visible += 1
            if visible >= 64:
                return True
    return False


def _has_visible_spatial_footprint(pixels):
    """Reject tiny corner markers, not legitimate monochrome pixel art.

    Pick the most frequent RGB triplet from a deterministic sparse grid:
    unlike pixels[0:3], this cannot mistake a tiny corner marker for the
    image background. Do not tie this oracle to specific games or colors.
    """
    width, height = 1280, 720
    probes = Counter(
        pixels[3 * (y * width + x):3 * (y * width + x) + 3]
        for j in range(9)
        for i in range(16)
        for y in ((2 * j + 1) * height // 18,)
        for x in ((2 * i + 1) * width // 32,)
    )
    background = probes.most_common(1)[0][0]
    min_x, min_y, max_x, max_y = width, height, -1, -1
    count = 0
    for start in range(0, len(pixels), 3):
        if (abs(pixels[start] - background[0]) < 16
                and abs(pixels[start + 1] - background[1]) < 16
                and abs(pixels[start + 2] - background[2]) < 16):
            continue
        count += 1
        pos = start // 3
        y, x = divmod(pos, width)
        min_x, max_x = min(min_x, x), max(max_x, x)
        min_y, max_y = min(min_y, y), max(max_y, y)
    # A tiny loader/progress bar that touches a screen edge is not a
    # recognizable guest scene, even if its width and contrast exceed the
    # normal spatial oracle. DDLC once rendered only a 256x10 bottom-left
    # white strip and was incorrectly promoted to a qualified game frame.
    # Preserve thin in-scene lines by limiting this rule to edge-only bands.
    if max_y - min_y + 1 <= 16 and (min_y <= 4 or max_y >= height - 5):
        return False
    if max_x - min_x + 1 <= 16 and (min_x <= 4 or max_x >= width - 5):
        return False
    # Require spatially meaningful content without relying on title names.
    return (count >= 256 and
            max(max_x - min_x + 1, max_y - min_y + 1) >= 32)
