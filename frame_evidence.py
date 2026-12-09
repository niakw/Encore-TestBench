#!/usr/bin/env python3
"""Pixel evidence shared by live capture and automatic retirement.

A lightly dithered clear is not a game image. Two 2026-12-09
NS1 captures and an older one had the same four off-white colors.
Require real visible contrast after discounting tiny outlier noise.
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
        if high - low >= 16:
            return True
    return False
