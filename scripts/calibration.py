"""Find the calibration sheet in a photograph, measure its grey card and the size of the work.

The sheet carries ArUco markers at known positions (calibration/disposition.yaml). The markers
give the position of the sheet plane in the photograph, in millimetres. The printed sheet is
trusted for geometry only. The colour reference is a grey card that lies on the sheet, in a zone
that the layout marks.

Two models give the position of the sheet plane. The pose model solves the position and the
orientation of the camera from the focal length that the EXIF data of the photograph gives
(FocalLengthIn35mmFilm, 26 mm on the main lens of the iPhone 11). It has six unknowns and stays
precise far from the sheet, so that one A4 sheet can measure a large work. The homography model has
eight unknowns and needs no focal length, but its error grows quickly outside the sheet. The
detector uses the pose model and falls back to the homography when the focal length is missing or
does not agree with the markers.

All pixel coordinates of this module are source pixels (after the orientation of the file),
unless a name says otherwise. The matrix `sheet.homography` maps millimetres of the sheet plane
to source pixels.
"""

import math
from dataclasses import dataclass, field

from commun import DEPTH_RANGE, REPOSITORY, check_keys, cv2, focal_length_35mm, np, oriented_size, read_yaml, to_srgb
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
# In linear light, read noise has a floor and shot noise grows with the square root of the signal.
# Use a noise allowance below the level of a normally exposed grey card.
DARK_NOISE_FLOOR = 0.035
DARK_NOISE_COEFFICIENT = 0.18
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
# Diagonal of a 35 mm film frame. FocalLengthIn35mmFilm is the focal length that gives the same
# angle of view on that frame, so that focal pixels = value * image diagonal in pixels / this diagonal.
FULL_FRAME_DIAGONAL_MM = 43.267
WIDE_FOCAL_35MM = 20
# The pose model replaces the homography when its residual stays close to the residual of the homography.
POSE_RESIDUAL_FACTOR = 1.5
POSE_RESIDUAL_MARGIN_MM = 0.2
POSE_REBUILD_MM = 0.3
# Uncertainty of the size: noise of the marker corners, focal length and optical centre of the
# camera, and a floor for the errors that the model does not describe (lens distortion).
NOISE_FLOOR_PIXELS = 0.3
FOCAL_UNCERTAINTY = 0.03
CENTRE_UNCERTAINTY_PIXELS = 15.0
MODEL_UNCERTAINTY = 0.005
SIMULATIONS = 300
# A grey card of 18 % on white office paper is about 0.2 times as bright as the paper.
CARD_RATIO_RANGE = (0.12, 0.35)
# After the gains, the white paper and the black ink of the sheet must be nearly neutral. The paper
# has optical brighteners, so that a slight blue stays acceptable.
PAPER_NEUTRAL_LIMIT = 0.06
PAPER_BLUE_LIMIT = 0.10
INK_NEUTRAL_LIMIT = 0.15
# The warm paper target differs from neutral by about 4 %. Allow 4 % more.
# This flags ivory paper (250, 246, 232) and accepts slightly blue paper (242, 244, 247).
# Neutral chroma limits accept the catalogue target (-3.9 % blue) and blue paper (+11.4 %).
# They flag ivory (-12.5 %) and cream (-26 %), while allowing optical brighteners.
PAPER_WARM_LIMIT = 0.08
PAPER_COOL_LIMIT = 0.15
PAPER_CHANNEL_LIMIT = 0.06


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
    focal: float | None = None
    noise: float = 0.5
    mode: str = "homographie"
    warnings: list = field(default_factory=list)

    @property
    def outline(self):
        """Return the four corners of the sheet in source pixels, clockwise from the top left."""
        width, height = self.plan["sheet_mm"]
        return project(self.homography, [[0, 0], [width, 0], [width, height], [0, height]])


@dataclass
class Geometry:
    """The position of the sheet plane and of the camera, rebuilt from a `calibration` block.

    The pose is None when the photograph has no focal length. The homography then comes from the
    four corners of the sheet alone.
    """
    homography: np.ndarray
    camera: np.ndarray | None
    pose: tuple | None

    def plane(self, depth=0.0):
        """Return the matrix from millimetres to pixels of a plane parallel to the sheet, `depth` mm nearer to the camera."""
        return pose_homography(self.camera, self.pose, depth) if self.pose is not None else self.homography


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
    photograph). Return the variant, the corners of each marker in source pixels, the size of
    the copy that gave them and a list of notes, or None when no marker of the layout exists in the photograph.
    A larger copy wins when it shows as many markers as a smaller one: its corners are more precise.
    A copy that shows one marker twice, or markers of two sheets, is not used. The function stops
    with an error only when no copy is free of this problem. When another copy is free of it, the
    note says that one copy had the problem.
    """
    longest = max(original.width, original.height)
    best, problem = None, None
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
        variants = {layout["owners"][identifier] for identifier in found}
        if repeated:
            problem = problem or (f"Le marqueur {repeated[0]} apparaît plusieurs fois dans la photographie. "
                                  "Une seule feuille doit être visible : découpez la bande, ou retirez l’autre feuille.")
            continue
        if len(variants) > 1:
            problem = problem or ("Des marqueurs de deux feuilles différentes sont visibles : "
                                  + ", ".join(sorted(variants)) + ". Une seule feuille doit être visible.")
            continue
        if not found:
            continue
        # A larger copy gives more precise corners. Keep it unless it shows fewer markers.
        if best is None or len(found) >= len(best[1]):
            best = (variants.pop(), {identifier: quads[0] for identifier, quads in found.items()}, limit)
    if best is None:
        if problem:
            raise ValueError(problem)
        return None
    notes = [f"À une des tailles d’analyse, la détection a vu un problème : {problem[0].lower() + problem[1:]} "
             "Vérifiez qu’une seule feuille est visible."] if problem else []
    return (*best, notes)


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


def camera_matrix(focal, width, height):
    """Return the intrinsic matrix of a pinhole camera with its optical centre at the centre of the image."""
    return np.array([[focal, 0, (width - 1) / 2], [0, focal, (height - 1) / 2], [0, 0, 1]], dtype=np.float64)


def focal_pixels(original):
    """Return the focal length in source pixels and in millimetres of 35 mm film, or (None, None) without EXIF data."""
    millimetres = focal_length_35mm(original)
    if not millimetres:
        return None, None
    return millimetres * math.hypot(original.width, original.height) / FULL_FRAME_DIAGONAL_MM, millimetres


def solve_pose(objects, images, camera):
    """Solve the pose of the camera from points of the sheet plane (millimetres) and their pixels.

    Return the rotation vector and the translation vector of the transform from the sheet to the
    camera, or None when no pose in front of the camera exists. The solution of a planar solver
    is refined by a least squares fit of the reprojection error.
    """
    points = np.column_stack([np.asarray(objects, dtype=np.float64), np.zeros(len(objects))])
    images = np.ascontiguousarray(images, dtype=np.float64)
    try:
        found, rotation, translation = cv2.solvePnP(points, images, camera, None, flags=cv2.SOLVEPNP_IPPE)
        if not found:
            return None
        rotation, translation = cv2.solvePnPRefineLM(points, images, camera, None, rotation, translation)
    except cv2.error:
        return None
    if translation[2, 0] <= 0 or not np.isfinite(rotation).all() or not np.isfinite(translation).all():
        return None
    return rotation, translation


def pose_homography(camera, pose, depth=0.0):
    """Return the matrix from millimetres to source pixels of a plane parallel to the sheet.

    A positive depth moves the plane toward the camera, by that many millimetres: the front face
    of a thick canvas lies at the thickness of its stretcher in front of a sheet that touches the wall.
    A negative depth moves the plane away from the camera.
    """
    rotation, translation = pose
    matrix, _ = cv2.Rodrigues(rotation)
    translation = translation.reshape(3)
    if depth:
        side = math.copysign(1.0, float((-matrix.T @ translation)[2]))
        translation = translation + side * depth * matrix[:, 2]
    return camera @ np.column_stack([matrix[:, 0], matrix[:, 1], translation])


def fit_geometry(layout, variant, observed, camera):
    """Fit the position of the sheet plane to the observed marker corners.

    First fit a homography and drop a marker that does not agree (see `fit_homography`). With a
    camera matrix, solve the pose of the camera next. The pose replaces the homography when it
    explains the corners nearly as well. Return a dictionary with the matrix, the mode ("pose"
    or "homographie"), the identifiers used, the dropped identifiers, the largest residual in
    millimetres, the noise of the corners in pixels (one standard deviation) and notes.
    """
    matrix, identifiers, residual, dropped = fit_homography(layout, variant, observed)
    markers = {marker["identifier"]: marker for marker in layout["variants"][variant]["markers"]}
    objects = np.concatenate([marker_corners(markers[identifier]) for identifier in identifiers])
    images = np.concatenate([observed[identifier] for identifier in identifiers])
    mode, notes = "homographie", []
    if camera is not None:
        pose = solve_pose(objects, images, camera)
        candidate = pose_homography(camera, pose) if pose is not None else None
        pose_residual = float(residuals(candidate, objects, images).max()) if pose is not None else None
        if pose is not None and pose_residual <= max(RESIDUAL_WARNING_MM, POSE_RESIDUAL_FACTOR * residual + POSE_RESIDUAL_MARGIN_MM):
            matrix, residual, mode = candidate, pose_residual, "pose"
        else:
            notes.append("La focale des données EXIF ne s’accorde pas avec les marqueurs (photographie recadrée, objectif 0,5x ou image déformée) : "
                         "la mesure n’utilise que les marqueurs, elle est moins précise pour une grande œuvre.")
    error = images - project(matrix, objects)
    count, unknowns = error.size, 6 if mode == "pose" else 8
    noise = max(NOISE_FLOOR_PIXELS, float(np.sqrt((error ** 2).mean() * count / max(count - unknowns, 1))))
    return {"matrix": matrix, "mode": mode, "identifiers": identifiers, "dropped": dropped, "residual": residual,
            "noise": noise, "notes": notes}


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
    variant, observed, _, notes = found
    if len(observed) < MINIMUM_MARKERS:
        raise ValueError(f"Seulement {len(observed)} marqueur(s) de la feuille « {variant} » visible(s). "
                         f"Il en faut au moins {MINIMUM_MARKERS}, sur les {len(layout['variants'][variant]['markers'])} de la feuille. "
                         "Ne cachez aucun carré noir et gardez la feuille entière dans la photographie.")
    focal, focal_35mm = focal_pixels(original)
    camera = camera_matrix(focal, original.width, original.height) if focal else None
    fit = fit_geometry(layout, variant, observed, camera)
    matrix, identifiers, residual, dropped = fit["matrix"], fit["identifiers"], fit["residual"], fit["dropped"]
    sheet_mm = layout["variants"][variant]["sheet_mm"]
    scale = sheet_scale(matrix, sheet_mm)
    warnings = list(notes) + fit["notes"]
    total = len(layout["variants"][variant]["markers"])
    if len(identifiers) < total:
        warnings.append(f"{len(identifiers)} marqueurs sur {total} utilisés (marqueurs {', '.join(str(i) for i in identifiers)}) : "
                        "la précision de la mesure est réduite.")
    if dropped:
        warnings.append(f"Le marqueur {dropped[0]} ne correspond pas aux autres et n’est pas utilisé.")
    if residual > RESIDUAL_WARNING_MM:
        warnings.append(f"Les marqueurs s’écartent de {residual:.1f} mm de leur position dans le plan de la feuille : "
                        "la feuille est peut-être pliée ou gondolée.")
    if scale < LOW_SCALE:
        warnings.append(f"La feuille est petite dans la photographie ({scale:.2f} pixel par millimètre) : rapprochez-vous.")
    if focal is None:
        warnings.append("La photographie n’a pas de focale dans ses données EXIF (fichier recompressé ou réduit par une messagerie) : "
                        "la taille d’une grande œuvre est moins précise.")
    elif focal_35mm < WIDE_FOCAL_35MM:
        warnings.append(f"Objectif ultra grand angle (focale équivalente de {focal_35mm} mm) : l’image est déformée. Utilisez l’objectif 1x.")
    return Sheet(variant, layout["variants"][variant], matrix, identifiers, residual, scale, original.width, original.height,
                 focal if fit["mode"] == "pose" else None, fit["noise"], fit["mode"], warnings)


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
    noise_allowance = np.sqrt(DARK_NOISE_FLOOR ** 2 + DARK_NOISE_COEFFICIENT * smooth)
    variation = gradient / np.maximum(smooth, noise_allowance) * scale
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
        # A large dark area can fail the flatness test even when the exposed paper passes it.
        dark = (smooth < CARD_RATIO_RANGE[1] * paper_luminance).astype(np.uint8)
        _, _, dark_statistics, _ = cv2.connectedComponentsWithStats(dark, connectivity=4)
        if np.any(dark_statistics[1:, cv2.CC_STAT_AREA] >= MINIMUM_CARD_AREA_MM2 * scale ** 2):
            reason = ("La zone contient une grande surface sombre, mais sa luminosité varie trop pour mesurer la carte. "
                      "Vérifiez l’éclairage, les ombres et le bruit de la photographie.")
        elif bright:
            reason = ("La zone est aussi claire que le papier blanc : la carte grise n’est pas posée, ou un reflet la rend blanche. "
                      "Si vous avez posé une carte, vérifiez qu’il s’agit de la carte grise.")
        else:
            reason = "Aucune surface grise uniforme dans la zone : la carte est cachée ou trop petite."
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
    (_, _), (box_width, box_height), _ = cv2.minAreaRect(points)
    width_mm, height_mm = box_width / scale, box_height / scale
    name, error = name_card(layout, width_mm, height_mm, forced)
    if name is None:
        if forced is None:
            raise ValueError(f"La surface grise mesure {max(width_mm, height_mm):.0f} × {min(width_mm, height_mm):.0f} mm : aucune carte connue. Indiquez la carte avec --carte.")
        warnings.append(f"La surface grise mesure {max(width_mm, height_mm):.0f} × {min(width_mm, height_mm):.0f} mm : aucune carte connue. La carte indiquée avec --carte est utilisée.")
        name = forced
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


def plane_size(matrix, corners):
    """Return the size [width, height] in centimetres of a quadrilateral that lies in a plane, and warnings.

    The matrix maps millimetres of that plane to source pixels. The corners are source pixels,
    clockwise from the top left. The width is the mean of the top and bottom sides and the height
    is the mean of the left and right sides. In the plane of the work, a rectangular work has
    parallel sides and right angles. A work that lies in another plane (for example a thick canvas
    that the sheet does not touch, when `profondeur_millimetres` does not say so) does not.
    """
    mapped = project(np.linalg.inv(matrix), corners)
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


def plane_dimensions(matrix, corners):
    """Return the width and the height in millimetres of a quadrilateral that lies in a plane, without checks."""
    mapped = project(np.linalg.inv(matrix), corners)
    top, right, bottom, left = np.linalg.norm(mapped - np.roll(mapped, -1, axis=0), axis=1)
    return np.array([(top + bottom) / 2, (left + right) / 2])


def rebuild_geometry(calibration, layout, image_size):
    """Rebuild the Geometry of a photograph from its `calibration` block and the size of the image.

    The four corners of the sheet (`feuille`) give the homography exactly, since they are its
    projection. When the block stores a focal length, the same four corners give the pose of the camera.
    """
    width, height = layout["variants"][calibration["disposition"]]["sheet_mm"]
    objects = np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=np.float64)
    images = np.asarray(calibration["feuille"], dtype=np.float64)
    homography, _ = cv2.findHomography(objects, images, 0)
    if homography is None or not np.isfinite(homography).all():
        raise ValueError("Les coins de la feuille (calibration.feuille) ne forment pas un quadrilatère valide.")
    focal = calibration.get("focale_pixels")
    if focal:
        camera = camera_matrix(focal, *image_size)
        pose = solve_pose(objects, images, camera)
        if pose is not None and residuals(pose_homography(camera, pose), objects, images).max() <= POSE_REBUILD_MM:
            return Geometry(pose_homography(camera, pose), camera, pose)
    return Geometry(homography, None, None)


def size_uncertainty(plan, identifiers, geometry, depth, crop, noise):
    """Return the relative uncertainty (one standard deviation) of the size of the work.

    The function simulates the measure: it projects the corners of the markers that the detection
    used, adds the noise of the corners (in pixels), draws a focal length and an optical centre
    with their own uncertainty, fits the position of the sheet plane again and measures the crop.
    The spread of the simulated sizes around the size of the exact geometry, with a floor for the
    errors that the model does not describe, is the uncertainty. The random numbers have a fixed
    seed, so that the same settings always give the same uncertainty.
    """
    markers = {marker["identifier"]: marker for marker in plan["markers"]}
    objects = np.concatenate([marker_corners(markers[identifier]) for identifier in identifiers if identifier in markers])
    exact = project(geometry.homography, objects)
    base = plane_dimensions(geometry.plane(depth), crop)
    generator = np.random.default_rng(0)
    sizes = []
    for _ in range(SIMULATIONS):
        noisy = exact + generator.normal(0, noise, exact.shape)
        if geometry.camera is not None:
            camera = geometry.camera.copy()
            camera[0, 0] *= 1 + generator.normal(0, FOCAL_UNCERTAINTY)
            camera[1, 1] = camera[0, 0]
            camera[:2, 2] += generator.normal(0, CENTRE_UNCERTAINTY_PIXELS, 2)
            pose = solve_pose(objects, noisy, camera)
            if pose is None:
                continue
            matrix = pose_homography(camera, pose, depth)
        else:
            matrix, _ = cv2.findHomography(objects, noisy, 0)
            if matrix is None or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-12:
                continue
        sizes.append(plane_dimensions(matrix, crop))
    if len(sizes) < SIMULATIONS // 2:
        return float("inf")
    spread = float(np.max(np.std(np.array(sizes) / base - 1, axis=0)))
    return float(np.hypot(spread, MODEL_UNCERTAINTY))


def measure_work(calibration, layout, crop, image_size):
    """Measure the size of the work inside `crop` from a `calibration` block.

    Return the size [width, height] in centimetres, its relative uncertainty (one standard
    deviation) and warnings. The size is None when the uncertainty is too large to be useful:
    twice the uncertainty exceeds the tolerance of the comparison with the declared size. This
    happens with few markers and a work much larger than the sheet, without a focal length.
    The block can set `profondeur_millimetres`: the front face of the work lies that many
    millimetres nearer to the camera than the sheet.
    """
    geometry = rebuild_geometry(calibration, layout, image_size)
    stored_depth = float(calibration.get("profondeur_millimetres") or 0.0)
    depth = stored_depth if geometry.pose is not None else 0.0
    size, warnings = plane_size(geometry.plane(depth), crop)
    if stored_depth > 0 and geometry.pose is None:
        warnings.append("profondeur_millimetres est ignorée : la position de l’appareil ne peut pas être déterminée sans focale EXIF.")
    plan = layout["variants"][calibration["disposition"]]
    identifiers = calibration.get("marqueurs") or [marker["identifier"] for marker in plan["markers"]]
    uncertainty = size_uncertainty(plan, identifiers, geometry, depth, crop, calibration.get("bruit_pixels") or 0.5)
    if 2 * uncertainty > SIZE_DIFFERENCE:
        ratio = max(size) * 10 / max(plan["sheet_mm"])
        warnings.append(f"La taille de l’œuvre n’est pas mesurée : avec {len(identifiers)} marqueurs sur {len(plan['markers'])} et "
                        f"{'sans focale (EXIF)' if geometry.pose is None else 'avec la focale (EXIF)'}, une œuvre {ratio:.1f} fois plus grande que la feuille "
                        f"({size[0]:.0f} × {size[1]:.0f} cm) a une incertitude de ± {min(2 * uncertainty, 9.99):.0%} (deux écarts-types), "
                        f"au-dessus de {SIZE_DIFFERENCE:.0%}. Ne cachez aucun marqueur et posez la feuille près du milieu d’un grand côté de l’œuvre.")
        return None, uncertainty, warnings
    return size, uncertainty, warnings


def compare_sizes(measured, declared, uncertainty=0.0):
    """Return a warning when the measured size differs from the declared size by too much, else None.

    The limit is 3 % or twice the uncertainty of the measure, whichever is larger. The declared size is
    turned to the orientation of the measured size.
    """
    declared = oriented_size(declared, measured[0], measured[1])
    differences = [abs(value / reference - 1) for value, reference in zip(measured, declared)]
    limit = max(SIZE_DIFFERENCE, 2 * uncertainty)
    if max(differences) > limit:
        return (f"La taille mesurée ({measured[0]:.1f} × {measured[1]:.1f} cm) diffère de {max(differences):.1%} "
                f"de la taille déclarée ({declared[0]:g} × {declared[1]:g} cm), au-delà de la tolérance de {limit:.1%}.")
    return None


def ink_colour(original, sheet, scale):
    """Return the median colour (linear light) of the black border of the markers that the detection used."""
    samples = []
    for marker in sheet.plan["markers"]:
        if marker["identifier"] not in sheet.identifiers:
            continue
        left, top = marker["position_mm"]
        size = marker["size_mm"]
        pixels = decode(rectified(original, sheet, [left, top, size, size], scale))
        rows, columns = pixels.shape[:2]
        x, y = (np.arange(columns) + 0.5) / scale, (np.arange(rows) + 0.5) / scale
        edge = np.minimum(np.minimum(x[None, :], size - x[None, :]), np.minimum(y[:, None], size - y[:, None]))
        module = size / 6
        samples.append(pixels[(edge > 0.25 * module) & (edge < 0.75 * module)])
    return np.median(np.concatenate(samples), axis=0)


def neutrality(original, sheet, reference, gains):
    """Measure how neutral the white paper and the black ink of the sheet are after the gains.

    One gain makes the grey card neutral. The tone curve of a phone is not a gain, so that lighter
    and darker tones can keep a cast. The sheet shows both ends: its blank paper and the black
    border of its markers. Each result holds the deviation of the red, green and blue channels from a neutral
    colour of the same luminance (0.02 is a 2 % excess of the channel). Return the paper, the ink and the warnings.
    """
    scale = float(np.clip(sheet.scale, 1.0, 4.0))
    paper = np.median(decode(rectified(original, sheet, reference["paper_mm"], scale)).reshape(-1, 3), axis=0)
    ink = ink_colour(original, sheet, scale)
    results = {}
    for name, colour in (("paper", paper), ("ink", ink)):
        corrected = colour * gains
        results[name] = corrected / float(corrected @ LUMINANCE) - 1
    warnings = []
    red, green, blue = results["paper"]
    if max(abs(red), abs(green)) > PAPER_NEUTRAL_LIMIT or not -PAPER_NEUTRAL_LIMIT <= blue <= PAPER_BLUE_LIMIT:
        warnings.append(f"Après les gains, le papier blanc de la feuille n’est pas neutre (rouge {red:+.0%}, vert {green:+.0%}, bleu {blue:+.0%}) : "
                        "un seul gain ne compense pas la courbe de tons de l’appareil. Les tons clairs gardent une dominante. "
                        "Si l’icône de lune (mode Nuit) est jaune, éteignez-la.")
    if np.abs(results["ink"]).max() > INK_NEUTRAL_LIMIT:
        red, green, blue = results["ink"]
        warnings.append(f"Après les gains, l’encre noire de la feuille n’est pas neutre (rouge {red:+.0%}, vert {green:+.0%}, bleu {blue:+.0%}) : "
                        "les tons sombres gardent une dominante.")
    return {"paper": results["paper"], "ink": results["ink"], "warnings": warnings}


def paper_card_difference(paper, card):
    """Return the red, green and blue chroma differences from neutral after card correction."""
    corrected = np.asarray(paper, dtype=np.float64) * white_balance_gains(np.asarray(card, dtype=np.float64))
    return corrected / (corrected @ LUMINANCE) - 1


def paper_card_warning(paper, card):
    """Return a warning when card gains show tinted paper, else None."""
    red, green, blue = paper_card_difference(paper, card)
    tinted = (blue < -PAPER_WARM_LIMIT or blue > PAPER_COOL_LIMIT
              or max(abs(red), abs(green)) > PAPER_CHANNEL_LIMIT)
    if tinted:
        return (f"Le papier, corrigé avec la carte grise, présente un écart bleu de {blue:+.0%} par rapport au gris neutre : "
                "le papier est teinté, ou la lumière n’est pas la même sur la carte et sur l’œuvre. La couleur suit la cible du papier du catalogue ; la carte sert de contrôle.")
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


def calibrate(original, sheet, crop=None, catalogue=None, exposure=False, forced=None, layout=None, depth=0.0, oil=True):
    """Return the settings block `calibration` for a photograph and the warnings.

    The crop (four source pixel corners, or None) gives the size of the work. The depth is the
    distance in millimetres from the sheet to the front face of the work (see `measure_work`).
    For an oil painting, the grey card gives the gains. With the exposure option, the gains
    also set the luminance of the card to the level of the catalogue (`card_level`, an sRGB level from 0 to
    255) and a card that is not an 18 % grey stops the function. For a watercolour or a sanguine
    (`oil` false), the block gives the geometry only: the paper target of the catalogue stays the colour correction.
    """
    layout = layout or load_layout()
    if not DEPTH_RANGE[0] <= depth <= DEPTH_RANGE[1]:
        raise ValueError(f"La profondeur doit être de {DEPTH_RANGE[0]:g} à {DEPTH_RANGE[1]:g} mm.")
    reference = sheet.plan["references"][REFERENCE]
    measure = measure_reference(original, sheet, layout, REFERENCE, forced)
    warnings = list(sheet.warnings) + measure["warnings"]
    if exposure and not oil:
        warnings.append("--exposition est réservée aux huiles. La couleur du papier suit la cible du catalogue.")
    exposure = bool(exposure and oil)
    ratio = measure["level"]
    if not CARD_RATIO_RANGE[0] <= ratio <= CARD_RATIO_RANGE[1]:
        problem = (f"La carte est {ratio:.2f} fois aussi claire que le papier de la feuille ; une carte grise à 18 % donne environ 0,2 "
                   f"(de {CARD_RATIO_RANGE[0]} à {CARD_RATIO_RANGE[1]}). C’est peut-être la carte noire du jeu, ou une carte à moitié dans l’ombre.")
        if exposure:
            raise ValueError(problem + " Avec --exposition, la carte doit être la carte grise à 18 %.")
        warnings.append(problem + " Les gains supposent une carte grise.")
    level = linear_level(catalogue["card_level"]) if exposure and catalogue else None
    gains = white_balance_gains(measure["colour"], level)
    warnings.extend(neutrality(original, sheet, reference, white_balance_gains(measure["colour"]))["warnings"])
    block = {
        "source": "feuille", "disposition": sheet.variant, "carte": measure["carte"],
        "gains": [round(float(value), 4) for value in gains],
        "couleur_carte": [round(float(value), 5) for value in measure["colour"]],
        "exposition": exposure,
        "echelle_millimetres_par_pixel": round(1 / sheet.scale, 5),
        "feuille": [[round(float(x), 1), round(float(y), 1)] for x, y in sheet.outline],
        "marqueurs": [int(identifier) for identifier in sheet.identifiers],
        "focale_pixels": round(float(sheet.focal), 1) if sheet.focal else None,
        "bruit_pixels": round(float(sheet.noise), 3),
        "profondeur_millimetres": float(depth),
        "taille_mesuree_cm": None,
        "incertitude_taille_pourcent": None,
    }
    if depth and rebuild_geometry(block, layout, (original.width, original.height)).pose is None:
        warnings.append("profondeur_millimetres est ignorée : la position de l’appareil ne peut pas être déterminée. "
                        "Posez la feuille au niveau de la face avant de l’œuvre.")
        block["profondeur_millimetres"] = 0.0
    if crop is not None:
        size, uncertainty, size_warnings = measure_work(block, layout, crop, (original.width, original.height))
        warnings.extend(size_warnings)
        if size is not None:
            block["taille_mesuree_cm"] = [round(size[0], 1), round(size[1], 1)]
            block["incertitude_taille_pourcent"] = round(100 * uncertainty, 2)
    return block, warnings


def describe(block):
    """Return short French lines that describe a calibration block, for the review sheet."""
    size, uncertainty = block.get("taille_mesuree_cm"), block.get("incertitude_taille_pourcent")
    return [f"carte {block['carte']}",
            "gains " + " ".join(f"{value:.2f}" for value in block["gains"]) + (" (exposition)" if block["exposition"] else ""),
            (f"{size[0]:.0f} × {size[1]:.0f} cm" + (f" ± {uncertainty:.1f} %" if uncertainty else "") + ", " if size else "")
            + f"{block['echelle_millimetres_par_pixel']:.3f} mm/pixel"]
