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
PAPER_BRIGHTNESS = 0.7
PAPER_RATIO_TOLERANCE = 0.06
MINIMUM_PAPER_SHARE = 0.1
CLIPPED_SHARE = 0.5
CLIPPED_MINIMUM = 0.25
VARIATION_WARNING = 0.15
VEIL_GRID = 6
VEIL_AGREEMENT = 8
VEIL_NEUTRAL = 12
VEIL_MINIMUM = 5


def decode(pixels):
    """Convert 8-bit or 16-bit sRGB values to linear light."""
    table = np.arange(np.iinfo(pixels.dtype).max + 1, dtype=np.float32) / np.iinfo(pixels.dtype).max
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
    all of them. The black point maps to the floor level. Below the black point, a
    linear toe maps the range from 0 to the black point onto the range from 0 to the
    floor, so that no value is cut to zero and the order of the tones stays unchanged.
    """
    if black == 0 and white == 255:
        return linear
    low, high, base = linear_level(black), linear_level(white), linear_level(floor) if black > 0 else 0.0
    straight = base + (1 - base) * (linear - low) / (high - low)
    if black == 0:
        return straight
    return np.where(linear < low, base * linear / low, straight)


def roll_off(linear, knee):
    """Compress the highest channel above the knee smoothly toward 1, with the slope of the identity at the knee.

    The other channels of the pixel follow with the same ratio, so that the hue does not move.
    """
    peak = linear.max(axis=2)
    over = peak > knee
    if not over.any():
        return linear
    span = 1 - knee
    scale = np.ones_like(peak)
    scale[over] = (knee + span * np.tanh((peak[over] - knee) / span)) / peak[over]
    return linear * scale[..., None]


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
    """Return a mask of pixels that can be paper.

    A paper candidate lies in the region, close to the local maximum of the luminance,
    below the clipping level and above an absolute brightness floor, which is a share of
    the paper level of the region. Its two colour ratios (red over green and blue over
    green) stay close to the median ratios of the candidates. A pale stroke is as bright
    as the paper in places, but its colour ratios differ, so the ratio test removes it.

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
    if mask.sum() < 12:
        return mask
    mask &= luminance >= PAPER_BRIGHTNESS * np.percentile(luminance[mask], 90)
    green = np.maximum(small[..., 1], 1e-4)
    ratios = np.log(np.maximum(small[..., [0, 2]], 1e-4) / green[..., None])
    # Two passes, so that the median ratios settle on the paper and not on the strokes.
    for _ in range(2):
        if mask.sum() < 12:
            return mask
        mask &= chroma <= np.median(chroma[mask]) + 0.09
        centre = np.median(ratios[mask], axis=0)
        mask &= (np.abs(ratios - centre) <= PAPER_RATIO_TOLERANCE).all(axis=2)
    return mask


def design(columns, rows, degree, use_columns=True, use_rows=True):
    """Return the polynomial terms of two coordinates in [-1, 1].

    An axis that the paper pixels do not span has no terms: the surface is constant along it.
    """
    return np.stack([columns ** i * rows ** j for i in range(degree + 1) for j in range(degree + 1 - i)
                     if (use_columns or i == 0) and (use_rows or j == 0)], axis=-1)


def fit_surface(luminance, mask, degree):
    """Fit a polynomial surface to the luminance of the paper pixels.

    Return None for the surface when the paper pixels are too few. A direction in which
    the paper pixels cover less than 40 % of the sheet has no terms, since an extrapolation
    from a narrow strip is not reliable. The fit uses the luminance only: the lighting is
    one shape, and the colour of the paper is one value for the whole sheet.
    """
    height, width = luminance.shape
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
        coefficients = np.linalg.lstsq(terms[selected], luminance[selected], rcond=None)[0]
        residual = np.abs(luminance / np.maximum(terms @ coefficients, 1e-4) - 1)
        limit = tolerance or max(0.03, 3 * 1.4826 * np.median(residual[selected]))
        selected = mask & (residual <= limit)
    terms = design(columns, rows, degree, spans_columns, spans_rows)
    coefficients = np.linalg.lstsq(terms[selected], luminance[selected], rcond=None)[0]
    return terms @ coefficients, int(selected.sum()), selected


def paper_surface(linear, degree, border=BORDER, region=None):
    """Estimate the lighting and the colour of the paper from the paper pixels of the border.

    The image is the whole sheet, before any crop, so that the estimate does not depend
    on the part of the sheet that the output shows. Return None when too few paper pixels
    exist. Otherwise return a dictionary with:

    - `shape`: the lighting at a reduced size, relative to its median over the paper pixels;
    - `colour`: the median colour of the paper pixels at the reference lighting, one value for the whole sheet;
    - `surface`: the paper (colour times shape) at the size of the image, for the painted zone;
    - `share`: the share of the pixels of the image that serve as paper;
    - `sides`: the coverage of each side of the border by paper pixels;
    - `mask`: the mask of the paper pixels at the reduced size;
    - `variation`: the spread of the shape over the sheet, as a fraction of its median;
    - `clipped`: true when the photograph clipped the paper to white, which gives no surface.
    """
    height, width = linear.shape[:2]
    scale = SURFACE_SIZE / max(height, width)
    small = cv2.resize(linear, (max(8, round(width * scale)), max(8, round(height * scale))), interpolation=cv2.INTER_AREA)
    mask = paper_candidates(small, border, RIM, region)
    saturated = small.min(axis=2) >= SATURATED
    bands = border_band(small.shape[0], small.shape[1], border, RIM)
    union = np.any(list(bands.values()), axis=0)
    surface, count, selected = fit_surface(small @ LUMINANCE, mask, degree)
    # Paper that the photograph clipped to white counts as paper, but it cannot give a surface.
    coverage = {name: float((selected[band] | saturated[band]).mean()) for name, band in bands.items()}
    clipped = float(saturated[union].mean())
    # Most of the border is clipped, or the paper pixels are too few: the fit would follow the paint,
    # for example the pale edge of a wash. A large clipped share still shows that the paper is
    # white, so the estimate falls back to a uniform gain. Without it, no estimate exists.
    scarce = surface is None or selected[union].mean() < MINIMUM_PAPER_SHARE
    if clipped >= CLIPPED_SHARE or scarce:
        if clipped < (CLIPPED_MINIMUM if scarce else CLIPPED_SHARE):
            return None
        shape = np.ones(small.shape[:2], dtype=np.float32)
        return {"shape": shape, "colour": np.ones(3, dtype=np.float32), "surface": np.ones((height, width, 3), dtype=np.float32),
                "share": float(saturated.mean()), "sides": coverage, "mask": saturated, "variation": 0.0, "clipped": True}
    reference = float(np.median(surface[selected]))
    shape = (surface / reference).astype(np.float32)
    colour = np.median(small[selected] / np.maximum(shape[selected], 1e-4)[:, None], axis=0)
    low, high = np.percentile(shape, (5, 95))
    return {
        "shape": shape, "colour": colour,
        "surface": cv2.resize(shape, (width, height), interpolation=cv2.INTER_LINEAR)[..., None] * colour,
        "share": count / max(1, mask.size), "sides": coverage, "mask": selected,
        "variation": float((high - low) / np.median(shape)), "clipped": False,
    }


def reliable_sides(estimate, minimum=SIDE_COVERAGE):
    """Count the sides of the border where at least the minimum share of pixels is paper."""
    return sum(value >= minimum for value in estimate["sides"].values())


def window_shape(estimate, window, width, height):
    """Return the lighting shape of a window of the sheet, at a size in pixels.

    The window holds the fractions [left, top, right, bottom] of the sheet.
    """
    shape = estimate["shape"]
    rows, columns = shape.shape
    left, top, right, bottom = window
    x0, x1 = left * (columns - 1), right * (columns - 1)
    y0, y1 = top * (rows - 1), bottom * (rows - 1)
    # Sample the reduced shape at the pixel centres of the output window.
    xs = x0 + (x1 - x0) * (np.arange(width, dtype=np.float32) + 0.5) / width
    ys = y0 + (y1 - y0) * (np.arange(height, dtype=np.float32) + 0.5) / height
    return cv2.remap(shape, np.tile(xs, (height, 1)), np.tile(ys[:, None], (1, width)), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)


def paper_gain(sheet, target, strength_colour, strength_flat, degree, reference=None, limit=2.2, region=None,
               window=(0.0, 0.0, 1.0, 1.0), size=None):
    """Return the gain map that maps the paper to the target colour, and a report.

    The sheet is the whole sheet in linear light. The window holds the fractions of the
    sheet that the output shows, and the size is its (width, height) in pixels, which
    default to the size of the sheet. With a reference colour, the gain is uniform unless
    the flat field strength is above zero. Otherwise the paper colour comes from the
    paper pixels. A flat field strength above zero also removes the variation of the
    lighting across the sheet. The strength of the colour correction blends the gain with
    the identity in logarithmic space. Without a reliable paper estimate the gain is the
    identity and the report warns.
    """
    report = {"warnings": []}
    width, height = size or sheet.shape[1::-1]
    estimate = paper_surface(sheet, degree, region=region) if (strength_flat > 0 or reference is None) else None
    reliable = estimate is not None and (region is not None or reliable_sides(estimate) >= 3)
    if estimate is not None:
        report.update(paper_share=estimate["share"], sides=estimate["sides"], estimate=estimate)
    if (strength_flat > 0 or reference is None) and not reliable:
        report["warnings"].append("Le papier couvre trop peu les bords : aucune correction du papier. "
                                  "Utilisez le mode « zone », ou « aucune » si aucun papier n’est visible.")
        return np.ones(3, dtype=np.float32), report
    target = np.asarray(target, dtype=np.float32)
    paper = np.asarray(reference, dtype=np.float32) if reference is not None else estimate["colour"]
    if estimate is not None and estimate["clipped"]:
        report["warnings"].append("Le papier est écrêté en blanc dans la photographie : gain uniforme, éclairage non corrigé.")
        if reference is None:
            # The clipped paper has no measurable colour. The gain only scales the luminance
            # to that of the target, so that it does not tint the painting. The generator gives
            # the clipped pixels themselves the chroma of the target.
            paper = target / (target @ LUMINANCE)
    if estimate is not None and strength_flat > 0 and not estimate["clipped"]:
        shape = window_shape(estimate, window, width, height) ** strength_flat
        effective = paper * shape[..., None]
        report["variation"] = estimate["variation"]
        if estimate["variation"] > VARIATION_WARNING:
            report["warnings"].append(f"L’éclairage du papier varie de {estimate['variation']:.0%} sur la feuille : "
                                      "vérifier les bords et les coins sur la planche de revue.")
    else:
        effective = paper
    gain = (target / np.maximum(effective, 1e-4)) ** strength_colour
    peak = float(np.max(gain))
    report["gain_maximum"] = peak
    if peak > limit:
        report["warnings"].append(f"Gain {peak:.2f} supérieur à {limit} : photographie sous-exposée, bruit amplifié.")
    return gain.astype(np.float32), report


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
    """Propose a black point from 8-bit sRGB values, or 0 when no uniform veil of haze exists.

    Haze adds the same veil to the three channels of every pixel. The sheet is cut into
    tiles. Each tile has a dark level, the mean of its darkest 2 % of pixels. A veil shows
    when at least one sixth of the tiles have dark levels that agree within a few levels
    and are near-neutral, which means that the darkest areas of the work share one grey
    floor. A dark painted colour, a coloured shadow or a single dark corner does not
    qualify, so the proposal stays 0 for them. The proposal does not exceed the limit
    of the catalogue.
    """
    height, width = pixels.shape[:2]
    levels_found, chromas = [], []
    for row in range(VEIL_GRID):
        for column in range(VEIL_GRID):
            tile = pixels[row * height // VEIL_GRID:(row + 1) * height // VEIL_GRID,
                          column * width // VEIL_GRID:(column + 1) * width // VEIL_GRID].reshape(-1, 3)
            darkest = tile.min(axis=1)
            dark = tile[darkest <= np.percentile(darkest, 2)].astype(np.float32).mean(axis=0)
            levels_found.append(dark.min())
            chromas.append(dark.max() - dark.min())
    levels_found, chromas = np.array(levels_found), np.array(chromas)
    neutral = chromas <= VEIL_NEUTRAL
    if not neutral.any():
        return 0
    agree = neutral & (levels_found <= levels_found[neutral].min() + VEIL_AGREEMENT)
    if agree.sum() < VEIL_GRID ** 2 / 6:
        return 0
    proposal = int(min(limit, np.median(levels_found[agree])))
    return proposal if proposal >= VEIL_MINIMUM else 0


def painted_zone(pixels, tolerance=0.07, region=None, estimate=None):
    """Return [left, top, right, bottom] fractions of the area that differs from the paper.

    Compare the sheet with its fitted paper surface. A pixel is painted when a channel
    differs from the surface by more than the tolerance. The outer border is ignored,
    since the deckled edge and the shadow of the sheet can differ from the paper.

    Two masks are combined. The coarse mask compares the sheet at a size of 300 pixels,
    where the paper grain averages out, and removes the specks with a 2 by 2 opening. The
    fine mask keeps the strong, thin strokes (a pencil signature in the margin) that the
    averaging weakens: a pixel of the full-size comparison that differs by more than
    three times the tolerance. A speck of dust is a single pixel and does not survive
    the check on the extent of the zone.
    """
    linear = decode(pixels)
    estimate = estimate or paper_surface(linear, 2, region=region)
    if estimate is None:
        return None
    difference = np.abs(linear / np.maximum(estimate["surface"], 1e-4) - 1).max(axis=2)
    height, width = difference.shape
    scale = 300 / max(height, width)
    size = (round(width * scale), round(height * scale))
    coarse = (cv2.resize(difference, size, interpolation=cv2.INTER_AREA) > tolerance).astype(np.uint8)
    coarse = cv2.morphologyEx(coarse, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    fine = cv2.resize((cv2.GaussianBlur(difference, (0, 0), 1.0) > 3 * tolerance).astype(np.uint8), size, interpolation=cv2.INTER_AREA) > 0
    mask = cv2.morphologyEx(coarse | fine.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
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
