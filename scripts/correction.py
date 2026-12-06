"""Correct the colour of a rectified photograph in linear light.

All functions take and return float32 arrays of shape (height, width, 3). The values are
in linear light unless a name says otherwise. The corrections remove what the camera or
the light added. They never change the saturation or the contrast of the painting.
"""

from commun import cv2, np


LUMINANCE = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
SURFACE_SIZE = 192
BORDER = 0.12
RIM = 0.015
SIDE_COVERAGE = 0.12
SATURATED = 0.985


def decode(pixels):
    """Convert 8-bit sRGB values to linear light."""
    table = np.arange(256, dtype=np.float32) / 255
    table = np.where(table <= 0.04045, table / 12.92, ((table + 0.055) / 1.055) ** 2.4).astype(np.float32)
    return table[pixels]


def encode(linear):
    """Convert linear light to 8-bit sRGB values."""
    clipped = np.clip(linear, 0, 1)
    encoded = np.where(clipped <= 0.0031308, clipped * 12.92, 1.055 * np.power(clipped, 1 / 2.4) - 0.055)
    return np.rint(encoded * 255).astype(np.uint8)


def linear_level(value):
    """Convert one sRGB level from 0 to 255 to linear light."""
    encoded = value / 255
    return float(encoded / 12.92 if encoded <= 0.04045 else ((encoded + 0.055) / 1.055) ** 2.4)


def levels(linear, black, white, floor):
    """Remove the haze with a black point and apply the white point, as sRGB levels from 0 to 255.

    The same offset applies to the three channels, since haze adds the same veil to
    all of them. The black point maps to the floor level, so that shadows keep detail.
    """
    if black == 0 and white == 255:
        return linear
    low, high, base = linear_level(black), linear_level(white), linear_level(floor) if black > 0 else 0.0
    return base + (1 - base) * (linear - low) / (high - low)


def roll_off(linear, knee):
    """Compress the values above the knee smoothly toward 1, with the slope of the identity at the knee."""
    over = linear > knee
    if not over.any():
        return linear
    span = 1 - knee
    result = linear.copy()
    result[over] = knee + span * np.tanh((linear[over] - knee) / span)
    return result


def border_band(height, width, border, rim):
    """Return the band along the four edges, without the outer rim, as four masks and their union."""
    thickness_x, thickness_y = max(2, round(width * border)), max(2, round(height * border))
    rim_x, rim_y = max(1, round(width * rim)), max(1, round(height * rim))
    inner = np.zeros((height, width), dtype=bool)
    inner[rim_y:height - rim_y, rim_x:width - rim_x] = True
    sides = {name: np.zeros((height, width), dtype=bool) for name in ("gauche", "droite", "haut", "bas")}
    sides["haut"][:thickness_y] = sides["bas"][-thickness_y:] = True
    sides["gauche"][:, :thickness_x] = sides["droite"][:, -thickness_x:] = True
    return {name: mask & inner for name, mask in sides.items()}


def paper_candidates(small, border, rim, region=None):
    """Return a mask of pixels that can be paper: in the region, bright and nearly neutral.

    Without an explicit region, the region is the band along the four edges.
    """
    height, width = small.shape[:2]
    luminance = small @ LUMINANCE
    if region is None:
        band = np.any(list(border_band(height, width, border, rim).values()), axis=0)
    else:
        left, top, right, bottom = region
        band = np.zeros((height, width), dtype=bool)
        band[round(top * height):round(bottom * height), round(left * width):round(right * width)] = True
    # Strokes are darker than the paper around them. Keep the pixels close to the local maximum.
    kernel = max(3, round(min(height, width) * 0.08)) | 1
    local_maximum = cv2.dilate(luminance, np.ones((kernel, kernel), np.uint8))
    bright = luminance >= 0.9 * local_maximum
    chroma = (small.max(axis=2) - small.min(axis=2)) / np.maximum(small.max(axis=2), 1e-4)
    mask = band & bright & (small.max(axis=2) < SATURATED)
    if mask.sum() >= 12:
        mask &= chroma <= np.median(chroma[mask]) + 0.09
    return mask


def design(columns, rows, degree, use_columns=True, use_rows=True):
    """Return the polynomial terms of two coordinates in [-1, 1].

    An axis that the paper pixels do not span has no terms: the surface is constant along it.
    """
    return np.stack([columns ** i * rows ** j for i in range(degree + 1) for j in range(degree + 1 - i)
                     if (use_columns or i == 0) and (use_rows or j == 0)], axis=-1)


def fit_surface(small, mask, degree):
    """Fit a polynomial surface per channel to the paper pixels.

    Return None for the surface when the paper pixels are too few. A direction in which
    the paper pixels cover less than 40 % of the sheet has no terms, since an extrapolation
    from a narrow strip is not reliable.
    """
    height, width = small.shape[:2]
    rows, columns = np.mgrid[0:height, 0:width].astype(np.float32)
    rows, columns = rows / max(1, height - 1) * 2 - 1, columns / max(1, width - 1) * 2 - 1
    selected = mask.copy()
    # Start with a wide tolerance so that the surface follows a steep lighting gradient, then
    # tighten it to reject the strokes that remain among the paper pixels.
    for tolerance in (0.35, 0.2, 0.12, 0.07, None, None):
        if selected.sum() < 24:
            return None, int(selected.sum()), selected
        used_rows, used_columns = np.nonzero(selected)
        spans_rows = (used_rows.max() - used_rows.min()) >= 0.4 * height
        spans_columns = (used_columns.max() - used_columns.min()) >= 0.4 * width
        terms = design(columns, rows, degree, spans_columns, spans_rows)
        coefficients = np.linalg.lstsq(terms[selected], small[selected], rcond=None)[0]
        residual = np.abs(small / np.maximum(terms @ coefficients, 1e-4) - 1).max(axis=2)
        limit = tolerance or max(0.03, 3 * 1.4826 * np.median(residual[selected]))
        selected = mask & (residual <= limit)
    terms = design(columns, rows, degree, spans_columns, spans_rows)
    coefficients = np.linalg.lstsq(terms[selected], small[selected], rcond=None)[0]
    return terms @ coefficients, int(selected.sum()), selected


def paper_surface(linear, degree, border=BORDER, region=None):
    """Estimate the lighting of the paper from the paper pixels of the border.

    Return None when too few paper pixels exist. Otherwise return a dictionary with the
    surface at the size of the image, the median paper colour, the share of the pixels
    that serve as paper, the coverage of each side of the border by paper pixels and the
    mask of the paper pixels at the reduced size.
    """
    height, width = linear.shape[:2]
    scale = SURFACE_SIZE / max(height, width)
    small = cv2.resize(linear, (max(8, round(width * scale)), max(8, round(height * scale))), interpolation=cv2.INTER_AREA)
    mask = paper_candidates(small, border, RIM, region)
    saturated = small.min(axis=2) >= SATURATED
    bands = border_band(small.shape[0], small.shape[1], border, RIM)
    surface, count, selected = fit_surface(small, mask, degree)
    # Paper that the photograph clipped to white counts as paper, but it cannot give a surface.
    coverage = {name: float((selected[band] | saturated[band]).mean()) for name, band in bands.items()}
    if surface is None:
        union = np.any(list(bands.values()), axis=0)
        if saturated[union].mean() < 0.5:
            return None
        ones = np.ones((height, width, 3), dtype=np.float32)
        return {"surface": ones, "colour": np.ones(3, dtype=np.float32), "share": float(saturated.mean()),
                "sides": coverage, "mask": saturated, "clipped": True}
    return {
        "surface": cv2.resize(surface.astype(np.float32), (width, height), interpolation=cv2.INTER_LINEAR),
        "colour": np.median(small[selected], axis=0), "share": count / max(1, mask.size),
        "sides": coverage, "mask": selected, "clipped": False,
    }


def reliable_sides(estimate, minimum=SIDE_COVERAGE):
    """Count the sides of the border where at least the minimum share of pixels is paper."""
    return sum(value >= minimum for value in estimate["sides"].values())


def paper_gain(linear, target, strength_colour, strength_flat, degree, reference=None, limit=2.2, region=None):
    """Return the gain that maps the paper to the target colour, and a report.

    With a reference colour, the gain is uniform unless the flat field strength is above
    zero. Otherwise the paper colour comes from the fitted surface. A flat field strength
    above zero also removes the variation of the surface across the sheet. The strength
    of the colour correction blends the gain with the identity in logarithmic space.
    Without a reliable paper estimate the gain is the identity and the report warns.
    """
    report = {"warnings": []}
    estimate = paper_surface(linear, degree, region=region) if (strength_flat > 0 or reference is None) else None
    reliable = estimate is not None and (region is not None or reliable_sides(estimate) >= 3)
    if estimate is not None:
        report.update(paper_share=estimate["share"], sides=estimate["sides"])
    if (strength_flat > 0 or reference is None) and not reliable:
        report["warnings"].append("Le papier couvre trop peu les bords : aucune correction du papier. "
                                  "Utilisez le mode « zone », ou « aucune » si aucun papier n’est visible.")
        return np.ones(3, dtype=np.float32), report
    paper = np.asarray(reference, dtype=np.float32) if reference is not None else estimate["colour"]
    if estimate is not None and estimate["clipped"]:
        report["warnings"].append("Le papier est écrêté en blanc dans la photographie : gain uniforme, éclairage non corrigé.")
    if estimate is not None and strength_flat > 0 and not estimate["clipped"]:
        shape = (estimate["surface"] / np.maximum(estimate["colour"], 1e-4)) ** strength_flat
        effective = paper * shape
    else:
        effective = paper
    gain = (np.asarray(target, dtype=np.float32) / np.maximum(effective, 1e-4)) ** strength_colour
    peak = float(np.max(gain))
    report["gain_maximum"] = peak
    if peak > limit:
        report["warnings"].append(f"Gain {peak:.2f} supérieur à {limit} : photographie sous-exposée, bruit amplifié.")
    return gain, report


def unclipped_pixels(linear):
    """Return the pixels of a reduced copy of the image that no channel clips to white."""
    scale = 400 / max(linear.shape[:2])
    small = cv2.resize(linear, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else linear
    pixels = small.reshape(-1, 3)
    return pixels[pixels.max(axis=1) < SATURATED]


def bright_neutral_estimate(pixels, share=0.05, saturation=0.3):
    """Estimate the colour of the light from the brightest near-neutral pixels (white patch).

    Keep the brightest share of the pixels. Among them, keep those with a saturation
    (chroma over maximum) up to the limit, which drops painted colours such as sunlit
    leaves. An absolute limit keeps a real colour cast: a limit relative to the other
    pixels would always select the most neutral pixels and hide the cast.
    """
    luminance = pixels @ LUMINANCE
    bright = pixels[luminance >= np.quantile(luminance, 1 - share)]
    chroma = (bright.max(axis=1) - bright.min(axis=1)) / np.maximum(bright.max(axis=1), 1e-4)
    neutral = bright[chroma <= saturation]
    return (neutral if len(neutral) >= 20 else bright).mean(axis=0)


def shades_of_grey_estimate(pixels, norm=6):
    """Estimate the colour of the light with a Minkowski norm of the pixels.

    A norm of 1 is the grey world assumption and an infinite norm is the white patch.
    The norm of 6 lies between them and depends less on one dominant colour.
    """
    return (pixels ** norm).mean(axis=0) ** (1 / norm)


def variant_gain(linear, strength, limit=1.4):
    """Return the gain of a white balance variant for an oil painting.

    The full gain turns the estimated light to a neutral grey of the same luminance. It is
    the geometric mean of the gains of the white patch and of the shades of grey estimates.
    The variant applies the share given by the strength, in logarithmic space. The gain
    stays within a factor of limit so that a wrong estimate cannot shift the colours far.
    """
    pixels = unclipped_pixels(linear)
    gains = [(estimate @ LUMINANCE) / np.maximum(estimate, 1e-4)
             for estimate in (bright_neutral_estimate(pixels), shades_of_grey_estimate(pixels))]
    full = np.clip(np.sqrt(gains[0] * gains[1]), 1 / limit, limit)
    return (full ** strength).astype(np.float32)


def black_point_proposal(pixels, limit):
    """Propose a black point from the darkest 0.1 % of the pixels of 8-bit sRGB values.

    The darkest channel of each pixel estimates the veil of haze, since a dark area has
    no light in any channel. The proposal does not exceed the limit of the catalogue.
    """
    darkest = pixels.reshape(-1, 3).min(axis=1)
    return int(min(limit, np.percentile(darkest, 0.1)))


def painted_zone(pixels, tolerance=0.07, region=None):
    """Return [left, top, right, bottom] fractions of the area that differs from the paper.

    Compare the sheet with its fitted paper surface. A pixel is painted when a channel
    differs from the surface by more than the tolerance. The outer border is ignored,
    since the deckled edge and the shadow of the sheet can differ from the paper.
    """
    linear = decode(pixels)
    estimate = paper_surface(linear, 2, region=region)
    if estimate is None:
        return None
    surface = estimate["surface"]
    difference = np.abs(linear / np.maximum(surface, 1e-4) - 1).max(axis=2)
    height, width = difference.shape
    scale = 300 / max(height, width)
    difference = cv2.resize(difference, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    mask = (difference > tolerance).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    rim_y, rim_x = max(2, round(mask.shape[0] * 0.02)), max(2, round(mask.shape[1] * 0.02))
    mask[:rim_y] = mask[-rim_y:] = 0
    mask[:, :rim_x] = mask[:, -rim_x:] = 0
    if mask.sum() < 20:
        return None
    # Ignore isolated specks: a side of the zone starts where a few painted pixels appear.
    columns, rows = np.nonzero(mask.sum(axis=0) >= 2)[0], np.nonzero(mask.sum(axis=1) >= 2)[0]
    if not len(columns) or not len(rows):
        return None
    size_y, size_x = mask.shape
    return [round(float(columns[0] / size_x), 4), round(float(rows[0] / size_y), 4),
            round(float((columns[-1] + 1) / size_x), 4), round(float((rows[-1] + 1) / size_y), 4)]
