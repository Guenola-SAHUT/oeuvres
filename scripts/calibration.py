"""Find the calibration sheet in a photograph, measure its grey card and the size of the work.

The sheet carries ArUco markers at known positions (calibration/disposition.yaml). The markers
give a homography between the plane of the sheet, in millimetres, and the pixels of the
photograph. The printed sheet is trusted for geometry only. The colour reference is a grey card
that lies on the sheet, in a zone that the layout marks.

All pixel coordinates of this module are source pixels (after the orientation of the file),
unless a name says otherwise. The homography `sheet.homography` maps millimetres to source pixels.
"""

from dataclasses import dataclass, field

from commun import REPOSITORY, check_keys, cv2, np, oriented_size, read_yaml, to_srgb
from correction import LUMINANCE, decode, linear_level


LAYOUT_PATH = REPOSITORY / "calibration" / "disposition.yaml"
REFERENCE = "carte-grise"
DETECTION_LIMITS = (1600, 3200, 6400)
MINIMUM_MARKERS = 3
RESIDUAL_LIMIT_MM = 1.5
RESIDUAL_WARNING_MM = 0.8
RESIDUAL_FAILURE_MM = 3.0
LOW_SCALE = 1.0
ZONE_INSET_MM = 1.2
FLAT_LIMIT = 0.03
PAPER_RATIO_LIMIT = 0.75
MINIMUM_CARD_AREA_MM2 = 1500
CARD_ERODE_MM = 2.0
SPREAD_WARNING = 0.05
SPECULAR_WARNING = 0.02
COVERAGE_WARNING = 0.85
CLIPPED_LEVEL = 0.955
CAST_WARNING = 1.8
SIZE_DIFFERENCE = 0.03
SIDE_DIFFERENCE = 0.03
ANGLE_DIFFERENCE = 2.5
OVERLAP_LIMIT = 0.01


@dataclass
class Sheet:
    """A sheet found in a photograph."""
    variant: str
    plan: dict
    homography: np.ndarray
    identifiers: list
    residual: float
    scale: float
    width: int
    height: int
    warnings: list = field(default_factory=list)

    @property
    def outline(self):
        """Return the four corners of the sheet in source pixels, clockwise from the top left."""
        width, height = self.plan["sheet_mm"]
        return project(self.homography, [[0, 0], [width, 0], [width, height], [0, height]])


def project(matrix, points):
    """Apply a homography to a list of points."""
    array = np.asarray(points, dtype=np.float64).reshape(1, -1, 2)
    return cv2.perspectiveTransform(array, np.asarray(matrix, dtype=np.float64))[0]


def inside(rectangle, sheet_mm, label):
    left, top, width, height = rectangle
    if not (isinstance(rectangle, list) and len(rectangle) == 4 and width > 0 and height > 0
            and left >= 0 and top >= 0 and left + width <= sheet_mm[0] and top + height <= sheet_mm[1]):
        raise ValueError(f"{label} doit être un rectangle [gauche, haut, largeur, hauteur] dans la feuille.")


def load_layout(path=LAYOUT_PATH):
    """Read and check the layout of the sheets."""
    layout = read_yaml(path)
    where = str(path)
    check_keys(layout, {"version", "dictionary", "cards", "card_tolerance", "variants"}, where)
    if not isinstance(layout.get("dictionary"), str) or not hasattr(cv2.aruco, layout["dictionary"]):
        raise ValueError(f"{where} : dictionary doit nommer un dictionnaire ArUco d’OpenCV.")
    for name, card in layout["cards"].items():
        check_keys(card, {"label", "size_mm"}, f"{where} cards.{name}")
        size = card["size_mm"]
        if len(size) != 2 or not size[0] >= size[1] > 0:
            raise ValueError(f"{where} cards.{name}.size_mm doit contenir la longueur puis la largeur.")
    if not 0 < layout["card_tolerance"] < 0.5:
        raise ValueError(f"{where} : card_tolerance doit être une fraction entre 0 et 0,5.")
    identifiers = {}
    for variant_name, variant in layout["variants"].items():
        where_variant = f"{where} variants.{variant_name}"
        check_keys(variant, {"label", "sheet_mm", "markers", "rulers", "print_check", "references"}, where_variant)
        sheet_mm = variant["sheet_mm"]
        for marker in variant["markers"]:
            check_keys(marker, {"identifier", "position_mm", "size_mm"}, where_variant)
            identifier = marker["identifier"]
            if identifier in identifiers:
                raise ValueError(f"{where_variant} : l’identifiant {identifier} existe déjà dans « {identifiers[identifier] } ».")
            identifiers[identifier] = variant_name
            inside([*marker["position_mm"], marker["size_mm"], marker["size_mm"]], sheet_mm, f"{where_variant} marqueur {identifier}")
        if len(variant["markers"]) < MINIMUM_MARKERS:
            raise ValueError(f"{where_variant} : il faut au moins {MINIMUM_MARKERS} marqueurs.")
        for name, reference in variant["references"].items():
            kind = reference.get("type")
            if kind == "grey_card":
                check_keys(reference, {"type", "zone_mm", "outlines", "paper_mm"}, f"{where_variant} {name}")
                inside(reference["zone_mm"], sheet_mm, f"{where_variant} {name}.zone_mm")
                inside(reference["paper_mm"], sheet_mm, f"{where_variant} {name}.paper_mm")
                for card in reference["outlines"]:
                    if card not in layout["cards"]:
                        raise ValueError(f"{where_variant} {name} : carte inconnue « {card} ».")
    layout["owners"] = identifiers
    return layout


def marker_corners(marker):
    """Return the four corners of a marker in millimetres, in the order of the ArUco detector."""
    left, top = marker["position_mm"]
    size = marker["size_mm"]
    return np.array([[left, top], [left + size, top], [left + size, top + size], [left, top + size]], dtype=np.float64)


def make_detector(layout):
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout["dictionary"]))
    parameters = cv2.aruco.DetectorParameters()
    parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    parameters.minMarkerPerimeterRate = 0.01
    parameters.adaptiveThreshWinSizeMax = 63
    parameters.errorCorrectionRate = 0.4
    return cv2.aruco.ArucoDetector(dictionary, parameters)


def find_markers(original, layout, detector):
    """Detect the markers of the layout on downscaled copies of the photograph.

    Try three sizes, from 1600 pixels to 6400 pixels on the long side (never larger than the
    photograph). Return the variant, the corners of each marker in source pixels and the size of
    the copy that gave them, or None when no marker of the layout exists in the photograph.
    A larger copy wins when it shows as many markers as a smaller one: its corners are more precise.
    """
    longest = max(original.width, original.height)
    best = None
    for limit in sorted({min(value, longest) for value in DETECTION_LIMITS}):
        small = to_srgb(original.thumbnail_image(limit, size="down", no_rotate=True)).numpy()
        corners, identifiers, _ = detector.detectMarkers(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY))
        if identifiers is None:
            continue
        factor_x, factor_y = original.width / small.shape[1], original.height / small.shape[0]
        found = {}
        for quad, identifier in zip(corners, identifiers.ravel()):
            if int(identifier) not in layout["owners"]:
                continue
            quad = quad.reshape(4, 2).astype(np.float64)
            quad = np.column_stack([(quad[:, 0] + 0.5) * factor_x - 0.5, (quad[:, 1] + 0.5) * factor_y - 0.5])
            found.setdefault(int(identifier), []).append(quad)
        repeated = sorted(identifier for identifier, quads in found.items() if len(quads) > 1)
        if repeated:
            raise ValueError(f"Le marqueur {repeated[0]} apparaît plusieurs fois dans la photographie. "
                             "Une seule feuille doit être visible : découpez la bande, ou retirez l’autre feuille.")
        variants = {layout["owners"][identifier] for identifier in found}
        if len(variants) > 1:
            raise ValueError("Des marqueurs de deux feuilles différentes sont visibles : "
                             + ", ".join(sorted(variants)) + ". Une seule feuille doit être visible.")
        if not found:
            continue
        # A larger copy gives more precise corners. Keep it unless it shows fewer markers.
        if best is None or len(found) >= len(best[1]):
            best = (variants.pop(), {identifier: quads[0] for identifier, quads in found.items()}, limit)
    return best


def residuals(matrix, objects, images):
    """Return the distance in millimetres between each image point mapped to the sheet and its object point."""
    mapped = project(np.linalg.inv(matrix), images)
    return np.linalg.norm(mapped - objects, axis=1)


def fit_homography(layout, variant, observed):
    """Fit the homography from the millimetres of the sheet to source pixels.

    Drop the marker with the largest residual while it exceeds the limit and at least
    MINIMUM_MARKERS remain. Return the homography, the identifiers that it uses, the largest
    residual in millimetres and the identifiers that it dropped.
    """
    markers = {marker["identifier"]: marker for marker in layout["variants"][variant]["markers"]}
    identifiers, dropped = sorted(observed), []
    while True:
        objects = np.concatenate([marker_corners(markers[identifier]) for identifier in identifiers])
        images = np.concatenate([observed[identifier] for identifier in identifiers])
        matrix, _ = cv2.findHomography(objects, images, 0)
        if matrix is None or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-12:
            raise ValueError("Les marqueurs ne permettent pas de calculer la position de la feuille.")
        errors = residuals(matrix, objects, images).reshape(len(identifiers), 4).max(axis=1)
        worst = int(np.argmax(errors))
        if errors[worst] > RESIDUAL_LIMIT_MM and len(identifiers) > MINIMUM_MARKERS:
            dropped.append(identifiers.pop(worst))
            continue
        if errors[worst] > RESIDUAL_FAILURE_MM:
            raise ValueError(f"Les marqueurs ne forment pas une feuille plane (écart de {errors[worst]:.1f} mm). "
                             "La feuille est pliée, gondolée ou un marqueur est mal lu.")
        return matrix, identifiers, float(errors.max()), dropped


def sheet_scale(matrix, sheet_mm):
    """Return the source pixels per millimetre at the centre of the sheet (geometric mean of the two axes)."""
    centre = np.array(sheet_mm, dtype=np.float64) / 2
    points = project(matrix, [centre, centre + [50, 0], centre + [0, 50]])
    return float(np.sqrt(np.linalg.norm(points[1] - points[0]) * np.linalg.norm(points[2] - points[0])) / 50)


def detect_sheet(original, layout=None):
    """Return the Sheet found in a photograph, or None when the photograph shows no marker.

    Raise a ValueError when markers exist but too few of them, or when they do not agree.
    """
    layout = layout or load_layout()
    found = find_markers(original, layout, make_detector(layout))
    if found is None:
        return None
    variant, observed, _ = found
    if len(observed) < MINIMUM_MARKERS:
        raise ValueError(f"Seulement {len(observed)} marqueur(s) de la feuille « {variant} » visible(s). "
                         f"Il en faut au moins {MINIMUM_MARKERS}, sur les {len(layout['variants'][variant]['markers'])} de la feuille. "
                         "Ne cachez aucun carré noir et gardez la feuille entière dans la photographie.")
    matrix, identifiers, residual, dropped = fit_homography(layout, variant, observed)
    sheet_mm = layout["variants"][variant]["sheet_mm"]
    scale = sheet_scale(matrix, sheet_mm)
    warnings = []
    total = len(layout["variants"][variant]["markers"])
    if len(identifiers) < total:
        warnings.append(f"{len(identifiers)} marqueurs sur {total} utilisés (marqueurs {', '.join(str(i) for i in identifiers)}) : "
                        "la précision de la mesure est réduite.")
    if dropped:
        warnings.append(f"Le marqueur {dropped[0]} ne correspond pas aux autres et n’est pas utilisé.")
    if residual > RESIDUAL_WARNING_MM:
        warnings.append(f"Les marqueurs s’écartent de {residual:.1f} mm d’un plan : la feuille est peut-être pliée ou gondolée.")
    if scale < LOW_SCALE:
        warnings.append(f"La feuille est petite dans la photographie ({scale:.2f} pixel par millimètre) : rapprochez-vous.")
    return Sheet(variant, layout["variants"][variant], matrix, identifiers, residual, scale,
                 original.width, original.height, warnings)


def rectified(original, sheet, rectangle, scale):
    """Return a rectangle of the sheet plane as a 16-bit sRGB array at the given pixels per millimetre.

    The function reads only the part of the photograph that the rectangle covers. A colour
    profile of the file (for example Display P3) is converted to sRGB.
    """
    left, top, width, height = rectangle
    quad = project(sheet.homography, [[left, top], [left + width, top], [left + width, top + height], [left, top + height]])
    if (quad < -1).any() or (quad[:, 0] > sheet.width).any() or (quad[:, 1] > sheet.height).any():
        raise ValueError("Une zone de la feuille n’est pas entièrement dans la photographie. "
                         "Reculez un peu : la feuille et la carte grise doivent être entières dans l’image.")
    x0, y0 = np.maximum(np.floor(quad.min(axis=0)).astype(int) - 2, 0)
    x1, y1 = np.minimum(np.ceil(quad.max(axis=0)).astype(int) + 2, [sheet.width, sheet.height])
    region = to_srgb(original.crop(int(x0), int(y0), int(x1 - x0), int(y1 - y0)), depth=16).numpy()
    to_millimetres = np.array([[1 / scale, 0, left + 0.5 / scale], [0, 1 / scale, top + 0.5 / scale], [0, 0, 1]])
    to_region = np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], dtype=np.float64)
    matrix = to_region @ sheet.homography @ to_millimetres
    size = (int(np.ceil(width * scale)), int(np.ceil(height * scale)))
    return cv2.warpPerspective(region, matrix, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)


def interquartile_mean(values):
    """Return the mean of the values between the 25th and the 75th percentile, for each column."""
    low, high = np.percentile(values, (25, 75), axis=0)
    selected = (values >= low) & (values <= high)
    return (values * selected).sum(axis=0) / np.maximum(selected.sum(axis=0), 1)


def name_card(layout, width, height, forced=None):
    """Return the name of the card whose size is the closest to the measured size, or None."""
    long_side, short_side = max(width, height), min(width, height)
    best, best_error = None, None
    for name, card in layout["cards"].items():
        nominal_long, nominal_short = card["size_mm"]
        error = max(abs(long_side / nominal_long - 1), abs(short_side / nominal_short - 1))
        if best_error is None or error < best_error:
            best, best_error = name, error
    if forced:
        return forced, best_error if best == forced else None
    return (best, best_error) if best_error <= layout["card_tolerance"] else (None, best_error)


def measure_grey_card(original, sheet, layout, reference, forced=None):
    """Measure the colour of the grey card inside its zone.

    The card can be any supported model, placed anywhere in the zone. The function does not
    assume its size. It finds the flat areas of the zone (a card, or blank paper), drops the
    areas that are as bright as the blank paper of the sheet, and keeps the largest flat area
    that remains. It then measures the colour inside that area, away from its edges.
    Return a dictionary with the colour (linear light), the card name, the size of the area
    and the warnings. Raise a ValueError when no card is visible.
    """
    scale = float(np.clip(sheet.scale, 1.0, 4.0))
    zone = [reference["zone_mm"][0] + ZONE_INSET_MM, reference["zone_mm"][1] + ZONE_INSET_MM,
            reference["zone_mm"][2] - 2 * ZONE_INSET_MM, reference["zone_mm"][3] - 2 * ZONE_INSET_MM]
    pixels = decode(rectified(original, sheet, zone, scale))
    paper = decode(rectified(original, sheet, reference["paper_mm"], scale)).reshape(-1, 3)
    paper_luminance = float(np.median(paper @ LUMINANCE))
    luminance = pixels @ LUMINANCE
    smooth = cv2.GaussianBlur(luminance, (0, 0), 0.6 * scale)
    gradient = np.hypot(cv2.Sobel(smooth, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(smooth, cv2.CV_32F, 0, 1, ksize=3)) / 8
    variation = gradient / np.maximum(smooth, 1e-4) * scale
    valid = (pixels.max(axis=2) < CLIPPED_LEVEL) & (pixels.min(axis=2) > 0.0005)
    flat = ((variation < FLAT_LIMIT) & valid).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * round(0.75 * scale) + 1,) * 2)
    flat = cv2.morphologyEx(cv2.morphologyEx(flat, cv2.MORPH_OPEN, kernel), cv2.MORPH_CLOSE, kernel)
    count, labels, statistics, _ = cv2.connectedComponentsWithStats(flat, connectivity=4)
    candidates, bright = [], False
    for index in range(1, count):
        area = statistics[index, cv2.CC_STAT_AREA] / scale ** 2
        if area < MINIMUM_CARD_AREA_MM2:
            continue
        level = float(np.median(luminance[labels == index]))
        if level >= PAPER_RATIO_LIMIT * paper_luminance:
            bright = True
        else:
            candidates.append((area, index, level))
    if not candidates:
        reason = ("La zone est aussi claire que le papier blanc : la carte grise n’est pas posée, ou un reflet la rend blanche."
                  if bright else "Aucune surface grise uniforme dans la zone : la carte est cachée, trop dans l’ombre ou trop petite.")
        raise ValueError(f"La carte grise n’est pas visible dans la zone prévue. {reason} "
                         "Posez la carte à plat dans le cadre « Posez ici la carte grise », sous la même lumière que l’œuvre.")
    candidates.sort(reverse=True)
    area, index, level = candidates[0]
    warnings = []
    for other_area, _, other_level in candidates[1:]:
        if other_area >= 0.2 * area and abs(other_level / level - 1) > 0.05:
            warnings.append("La zone grise se partage en deux niveaux de luminosité : une ombre tombe peut-être sur la carte.")
            break
    region = (labels == index).astype(np.uint8)
    points = cv2.findNonZero(region)
    (_, _), (rect_width, rect_height), _ = cv2.minAreaRect(points)
    width_mm, height_mm = rect_width / scale, rect_height / scale
    name, error = name_card(layout, width_mm, height_mm, forced)
    if name is None:
        warnings.append(f"La surface grise mesure {max(width_mm, height_mm):.0f} × {min(width_mm, height_mm):.0f} mm : "
                        "aucune carte connue (" + ", ".join(layout["cards"]) + "). La carte est peut-être en partie cachée.")
        name = "inconnue"
    else:
        nominal = layout["cards"][name]["size_mm"]
        if error is None or area < COVERAGE_WARNING * nominal[0] * nominal[1]:
            warnings.append(f"La surface grise mesure {max(width_mm, height_mm):.0f} × {min(width_mm, height_mm):.0f} mm, "
                            f"la carte « {name} » mesure {nominal[0]:.0f} × {nominal[1]:.0f} mm : la carte est en partie cachée ou mal posée.")
    radius = max(1, round(CARD_ERODE_MM * scale))
    core = cv2.erode(region, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)).astype(bool)
    if core.sum() < 200:
        raise ValueError("La surface grise de la carte est trop petite pour mesurer sa couleur.")
    samples = pixels[core]
    sample_luminance = samples @ LUMINANCE
    centre = float(np.median(sample_luminance))
    spread = float(1.4826 * np.median(np.abs(sample_luminance - centre)) / centre)
    limit = max(3 * 1.4826 * np.median(np.abs(sample_luminance - centre)), 0.02 * centre)
    specular = sample_luminance > centre + limit
    kept = (np.abs(sample_luminance - centre) <= limit) & (samples.max(axis=1) < CLIPPED_LEVEL)
    if specular.mean() > SPECULAR_WARNING:
        warnings.append(f"{specular.mean():.0%} de la carte brille (reflet) : changez l’angle des lampes ou de l’appareil.")
    if spread > SPREAD_WARNING:
        warnings.append(f"La carte est inégalement éclairée (écart de {spread:.0%}) : vérifiez l’ombre et le reflet.")
    colour = interquartile_mean(samples[kept])
    if colour.max() / max(colour.min(), 1e-4) > CAST_WARNING:
        warnings.append("La carte a une forte dominante de couleur : vérifiez que c’est bien une carte grise et que la lumière est correcte.")
    return {"colour": colour, "carte": name, "area_mm2": float(area), "size_mm": [float(max(width_mm, height_mm)), float(min(width_mm, height_mm))],
            "spread": spread, "level": level / paper_luminance, "warnings": warnings}


def measure_reference(original, sheet, layout, name, forced=None):
    """Measure one reference of the sheet. Only the grey card exists today."""
    reference = sheet.plan["references"][name]
    if reference["type"] == "grey_card":
        return measure_grey_card(original, sheet, layout, reference, forced)
    raise ValueError(f"La référence « {name} » est de type « {reference['type']} », que la détection ne prend pas encore en charge.")


def white_balance_gains(colour, level=None):
    """Return the gains in linear light that make the card colour neutral, with the same luminance.

    With a level (in linear light), the gains also set the luminance of the card to that level.
    """
    luminance = float(colour @ LUMINANCE)
    gains = luminance / np.maximum(colour, 1e-4)
    if level is not None:
        gains = gains * level / luminance
    return gains


def plane_size(sheet, corners):
    """Return the size [width, height] in centimetres of a quadrilateral that lies in the sheet plane, and warnings.

    The corners are source pixels, clockwise from the top left. The width is the mean of the
    top and bottom sides and the height is the mean of the left and right sides. In the plane
    of the sheet, a rectangular work has parallel sides and right angles. A work that lies in
    another plane (for example a thick canvas that the sheet does not touch) does not.
    """
    mapped = project(np.linalg.inv(sheet.homography), corners)
    top, right, bottom, left = np.linalg.norm(mapped - np.roll(mapped, -1, axis=0), axis=1)
    width, height = (top + bottom) / 2, (left + right) / 2
    warnings = []
    if abs(top - bottom) / width > SIDE_DIFFERENCE or abs(left - right) / height > SIDE_DIFFERENCE:
        warnings.append("Les côtés opposés de l’œuvre n’ont pas la même longueur dans le plan de la feuille : "
                        "la feuille n’est pas dans le plan de l’œuvre, ou le cadrage est imprécis. La taille mesurée est moins sûre.")
    edges = np.roll(mapped, -1, axis=0) - mapped
    cosines = [np.dot(edges[i], -edges[i - 1]) / np.linalg.norm(edges[i]) / np.linalg.norm(edges[i - 1]) for i in range(4)]
    if max(abs(np.degrees(np.arccos(np.clip(cosine, -1, 1))) - 90) for cosine in cosines) > ANGLE_DIFFERENCE:
        warnings.append("Les angles de l’œuvre ne sont pas droits dans le plan de la feuille : vérifiez le cadrage et le plan de la feuille.")
    return [float(width / 10), float(height / 10)], warnings


def compare_sizes(measured, declared):
    """Return a warning when the measured size differs from the declared size by more than 3 %, else None.

    The declared size is turned to the orientation of the measured size.
    """
    declared = oriented_size(declared, measured[0], measured[1])
    differences = [abs(value / reference - 1) for value, reference in zip(measured, declared)]
    if max(differences) > SIZE_DIFFERENCE:
        return (f"La taille mesurée ({measured[0]:.1f} × {measured[1]:.1f} cm) diffère de {max(differences):.1%} "
                f"de la taille déclarée ({declared[0]:g} × {declared[1]:g} cm).")
    return None


def overlap_share(crop, outline):
    """Return the share of the crop quadrilateral that the sheet outline covers."""
    crop, outline = np.asarray(crop, dtype=np.float32), np.asarray(outline, dtype=np.float32)
    if cv2.contourArea(crop, oriented=True) < 0:
        crop = crop[::-1].copy()
    if cv2.contourArea(outline, oriented=True) < 0:
        outline = outline[::-1].copy()
    area, _ = cv2.intersectConvexConvex(crop, outline)
    return float(area / max(cv2.contourArea(crop), 1.0))


def mask_sheet(pixels, outline):
    """Paint the sheet with the colour of the wall around the photograph, so that it hides no contour of the work.

    The outline is in the pixel coordinates of the array. The wall colour is the median of the
    outer border of the image outside the sheet. The mask grows by two pixels to cover the edge.
    """
    height, width = pixels.shape[:2]
    mask = cv2.fillConvexPoly(np.zeros((height, width), np.uint8), np.rint(outline).astype(np.int32), 1)
    mask = cv2.dilate(mask, np.ones((5, 5), np.uint8)).astype(bool)
    ring = np.zeros((height, width), dtype=bool)
    thickness = max(2, round(min(height, width) * 0.03))
    ring[:thickness] = ring[-thickness:] = True
    ring[:, :thickness] = ring[:, -thickness:] = True
    ring &= ~mask
    wall = np.median(pixels[ring], axis=0) if ring.sum() >= 20 else np.median(pixels[~mask], axis=0)
    masked = pixels.copy()
    masked[mask] = wall.astype(pixels.dtype)
    return masked


def calibrate(original, sheet, crop=None, catalogue=None, exposure=False, forced=None, layout=None):
    """Return the settings block `calibration` for a photograph and the warnings.

    The crop (four source pixel corners, or None) gives the size of the work.
    With the exposure option, the gains also set the luminance of the card to the level of the
    catalogue (`card_level`, an sRGB level from 0 to 255).
    """
    layout = layout or load_layout()
    measure = measure_reference(original, sheet, layout, REFERENCE, forced)
    level = linear_level(catalogue["card_level"]) if exposure and catalogue else None
    gains = white_balance_gains(measure["colour"], level)
    warnings = list(sheet.warnings) + measure["warnings"]
    size = None
    if crop is not None:
        size, size_warnings = plane_size(sheet, crop)
        warnings.extend(size_warnings)
    block = {
        "source": "feuille", "disposition": sheet.variant, "carte": measure["carte"],
        "gains": [round(float(value), 4) for value in gains], "exposition": bool(exposure),
        "echelle_millimetres_par_pixel": round(1 / sheet.scale, 5),
        "feuille": [[round(float(x), 1), round(float(y), 1)] for x, y in sheet.outline],
        "taille_mesuree_cm": [round(size[0], 1), round(size[1], 1)] if size else None,
    }
    return block, warnings


def describe(block):
    """Return short French lines that describe a calibration block, for the review sheet."""
    size = block.get("taille_mesuree_cm")
    return [f"carte {block['carte']}",
            "gains " + " ".join(f"{value:.2f}" for value in block["gains"]) + (" (exposition)" if block["exposition"] else ""),
            (f"{size[0]:.0f} × {size[1]:.0f} cm, " if size else "") + f"{block['echelle_millimetres_par_pixel']:.3f} mm/pixel"]
