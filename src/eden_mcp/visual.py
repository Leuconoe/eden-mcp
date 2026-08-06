from __future__ import annotations

import hashlib
import io
from typing import Any

from PIL import Image

THUMBNAIL_SIZE = (64, 64)


def analyze_frame_sequence(frames: list[bytes], *, threshold: float = 0.01) -> dict[str, Any]:
    if len(frames) < 2:
        raise ValueError("At least two frames are required")
    if threshold < 0 or threshold > 0.25:
        raise ValueError("threshold must be between 0 and 0.25")

    pixels = [_thumbnail(frame) for frame in frames]
    hashes = [_average_hash(item) for item in pixels]
    adjacent = [_difference(pixels[index - 1], pixels[index]) for index in range(1, len(pixels))]

    classification = "moving"
    period: int | None = None
    compared_pairs = len(adjacent)
    confidence = "medium"
    if all(value <= threshold for value in adjacent):
        classification = "frozen"
        period = 1
        confidence = "high" if len(adjacent) >= 2 else "medium"
    else:
        for candidate in range(2, len(pixels) // 2 + 1):
            differences = [
                _difference(pixels[index - candidate], pixels[index])
                for index in range(candidate, len(pixels))
            ]
            if len(differences) >= 2 and all(value <= threshold for value in differences):
                classification = "periodic"
                period = candidate
                compared_pairs = len(differences)
                confidence = "high" if len(differences) >= 3 else "medium"
                break

    return {
        "classification": classification,
        "confidence": confidence,
        "period_frames": period,
        "compared_pairs": compared_pairs,
        "threshold": threshold,
        "adjacent_differences": adjacent,
        "perceptual_hashes": hashes,
        "unique_perceptual_hashes": len(set(hashes)),
    }


def frame_metadata(data: bytes) -> dict[str, Any]:
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
    pixels = _thumbnail(data)
    return {
        "width": width,
        "height": height,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "perceptual_hash": _average_hash(pixels),
    }


def frame_difference(left: bytes, right: bytes) -> float:
    return _difference(_thumbnail(left), _thumbnail(right))


def _thumbnail(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as image:
        grayscale = image.convert("L").resize(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
        return grayscale.tobytes()


def _difference(left: bytes, right: bytes) -> float:
    return sum(abs(a - b) for a, b in zip(left, right, strict=True)) / (len(left) * 255)


def _average_hash(pixels: bytes) -> str:
    average = sum(pixels) / len(pixels)
    bits = 0
    output = bytearray()
    for index, value in enumerate(pixels, start=1):
        bits = (bits << 1) | int(value >= average)
        if index % 8 == 0:
            output.append(bits)
            bits = 0
    return output.hex()
