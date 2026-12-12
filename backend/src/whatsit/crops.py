"""Where on a photo an item's own picture is cut from."""

Box = tuple[float, float, float, float]  # left, top, width, height, each 0 to 1 of the photo

PAD = 0.08  # of the AI box's own width and height, on each side


def crop_of(box: Box | None, crop: Box | None) -> Box | None:
    """A person's crop as it is; else the AI's box with some room around it, kept inside the
    photo; else None, which means the whole photo."""
    if crop is not None:
        return crop
    if box is None:
        return None
    left, top, width, height = box
    x, y = width * PAD, height * PAD
    first_x, first_y = max(0.0, left - x), max(0.0, top - y)
    last_x, last_y = min(1.0, left + width + x), min(1.0, top + height + y)
    return (first_x, first_y, last_x - first_x, last_y - first_y)
