import io

from PIL import Image, ImageDraw

from eden_mcp.visual import analyze_frame_sequence, frame_metadata


def _frame(color: str, marker: int = 0) -> bytes:
    image = Image.new("RGB", (128, 72), color)
    if marker:
        draw = ImageDraw.Draw(image)
        draw.rectangle((marker, 10, marker + 20, 30), fill="white")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_identical_frames_are_classified_as_frozen() -> None:
    frame = _frame("black")

    result = analyze_frame_sequence([frame, frame, frame])

    assert result["classification"] == "frozen"
    assert result["period_frames"] == 1
    assert result["unique_perceptual_hashes"] == 1


def test_alternating_frames_are_classified_as_periodic() -> None:
    left = _frame("black", 5)
    right = _frame("black", 90)

    result = analyze_frame_sequence([left, right, left, right])

    assert result["classification"] == "periodic"
    assert result["period_frames"] == 2


def test_changing_frames_are_not_reported_as_a_loop() -> None:
    frames = [_frame("black", marker) for marker in (5, 30, 60, 90)]

    result = analyze_frame_sequence(frames, threshold=0.001)

    assert result["classification"] == "moving"


def test_frame_metadata_contains_dimensions_and_hashes() -> None:
    metadata = frame_metadata(_frame("navy"))

    assert metadata["width"] == 128
    assert metadata["height"] == 72
    assert len(metadata["sha256"]) == 64
    assert len(metadata["perceptual_hash"]) == 1_024
