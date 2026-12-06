"""Crop and straighten a photograph in one resampling step."""

import math

from commun import cv2, np, pyvips, to_srgb


FULL_WINDOW = (0.0, 0.0, 1.0, 1.0)


def sheet_size(corners):
    """Return the width and the height of a quadrilateral from the mean length of opposite sides."""
    top, right, bottom, left = np.linalg.norm(corners - np.roll(corners, -1, axis=0), axis=1)
    return (top + bottom) / 2 + 1, (left + right) / 2 + 1


def is_axis_aligned(corners):
    return bool((corners[0][1] == corners[1][1] and corners[3][1] == corners[2][1]
                 and corners[0][0] == corners[3][0] and corners[1][0] == corners[2][0]))


def output_size(corners, window, limit):
    """Return the output size in pixels of a window of the sheet, at most limit pixels on its long side."""
    width, height = sheet_size(corners)
    left, top, right, bottom = window
    width, height = width * (right - left), height * (bottom - top)
    scale = min(1.0, limit / max(width, height))
    return max(2, round(width * scale)), max(2, round(height * scale))


def rectify(image, corners, window, limit):
    """Return the window of the quadrilateral as an sRGB array of at most limit pixels.

    The window holds the fractions [left, top, right, bottom] of the quadrilateral.
    The image is resampled once. For a source much larger than the output, an integer
    box reduction first averages whole pixels without interpolation, so that the warp
    reads at most about two source pixels per output pixel and does not alias.
    """
    width, height = output_size(corners, window, limit)
    left, top, right, bottom = window
    if is_axis_aligned(corners):
        x0, y0, x1, y1 = (int(round(value)) for value in (corners[0][0], corners[0][1], corners[2][0], corners[2][1]))
        sheet_width, sheet_height = x1 - x0 + 1, y1 - y0 + 1
        box = [x0 + round(left * (sheet_width - 1)), y0 + round(top * (sheet_height - 1)),
               x0 + round(right * (sheet_width - 1)), y0 + round(bottom * (sheet_height - 1))]
        region = image.crop(box[0], box[1], box[2] - box[0] + 1, box[3] - box[1] + 1)
        region = to_srgb(region)
        if (region.width, region.height) != (width, height):
            region = region.thumbnail_image(width, height=height, size="force", no_rotate=True)
        return region.numpy()

    unit = np.float32([[0, 0], [1, 0], [1, 1], [0, 1]])
    mapping = cv2.getPerspectiveTransform(unit, corners.astype(np.float32))
    margin = 4
    x0, y0 = np.floor(corners.min(axis=0)).astype(int) - margin
    x1, y1 = np.ceil(corners.max(axis=0)).astype(int) + margin
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(image.width - 1, x1), min(image.height - 1, y1)
    region = image.crop(int(x0), int(y0), int(x1 - x0 + 1), int(y1 - y0 + 1))
    sheet_width, sheet_height = sheet_size(corners)
    reduction = max(1, math.floor(min(sheet_width / (width / (right - left)), sheet_height / (height / (bottom - top)))))
    if reduction > 1:
        region = region.shrink(reduction, reduction)
    region = to_srgb(region).copy_memory()
    horizontal, vertical = pyvips.Image.xyz(width, height).bandsplit()
    unit_horizontal = left + (right - left) * horizontal / max(1, width - 1)
    unit_vertical = top + (bottom - top) * vertical / max(1, height - 1)
    # The homography maps the unit square to source pixels. Convert them to the pixels of the reduced region.
    mapped_horizontal, mapped_vertical, denominator = (
        unit_horizontal * horizontal_term + unit_vertical * vertical_term + offset
        for horizontal_term, vertical_term, offset in mapping.tolist()
    )
    centre = (reduction - 1) / 2
    coordinates = (((mapped_horizontal / denominator) - x0 - centre) / reduction).bandjoin(
        ((mapped_vertical / denominator) - y0 - centre) / reduction)
    return region.mapim(coordinates, interpolate=pyvips.Interpolate.new("bicubic"), extend="copy").numpy()
