"""Image evidence for GUI inspection, comparison and sharp frame selection."""

from __future__ import annotations

from pathlib import Path


def analyze_image(path, crop=None, compare=None, output=None):
    path = Path(path)
    result = {"path": str(path), "size_bytes": path.stat().st_size}
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
    except ImportError:
        return {**result, "limitations": ["Pillow unavailable"]}

    def load(source):
        with Image.open(source) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
        if crop:
            x, y, width, height = crop
            if (
                min(x, y) < 0
                or min(width, height) < 1
                or x + width > image.width
                or y + height > image.height
            ):
                raise ValueError("crop exceeds oriented image bounds")
            image = image.crop((x, y, x + width, y + height))
        return image

    image = load(path)
    if output:
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        image.save(output / "region.png")
        result["region"] = str(output / "region.png")
    if compare:
        before = load(compare)
        if before.size != image.size:
            raise ValueError("comparison requires matching image dimensions")
        diff = ImageChops.difference(before, image)
        result["mean_difference"] = round(sum(ImageStat.Stat(diff).mean) / (3 * 255), 6)
        if output:
            diff.save(output / "difference.png")
            result["difference"] = str(output / "difference.png")
    result.update(width=image.width, height=image.height)
    image.thumbnail((1024, 1024))
    gray = image.convert("L")
    brightness = ImageStat.Stat(gray).mean[0]
    edge = gray.filter(ImageFilter.FIND_EDGES)
    if min(edge.size) > 2:
        edge = edge.crop((1, 1, edge.width - 1, edge.height - 1))
    result.update(
        brightness=round(brightness / 255, 4),
        black_frame=brightness < 5,
        edge_variance=round(ImageStat.Stat(edge).var[0], 3),
    )
    return result
