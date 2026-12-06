"""Propose catalogue settings for one source, or refresh the computed values of an entry."""

import argparse
import re
from pathlib import Path

from commun import (
    ANALYSIS_SIZE, REPOSITORY, REVIEW, TECHNIQUES, cv2, load_catalogue, load_settings, load_source, np, oriented_size,
    pyvips, rectangle, save_settings, slug, source_digest, source_path, source_root, thumbnail,
)
from correction import black_point_proposal, decode, paper_surface, painted_zone, reliable_sides
from geometrie import FULL_WINDOW, rectify, sheet_size


SIZE_PATTERN = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*[x×]\s*(\d+(?:[.,]\d+)?)(?!\d)", re.IGNORECASE)
PREVIEW = REVIEW / "proposition"
MINIMUM_CONTRAST = 12
BACKGROUND_DISTANCE = 30
BACKGROUND_SATURATION = 0.30
BACKGROUND_SPREAD = 22
OUTSIDE_SHARE = 0.004


def order_corners(points):
    ordered = np.roll(points, -np.argmin(points.sum(axis=1)), axis=0)
    if cv2.contourArea(ordered, oriented=True) < 0:
        ordered = ordered[[0, 3, 2, 1]]
    return ordered


def edge_contrast(grey, corners):
    height, width = grey.shape
    offset = max(4, round(min(height, width) * 0.025))
    contrasts = []
    for first, last in zip(corners, np.roll(corners, -1, axis=0)):
        direction = last - first
        perpendicular = np.array([-direction[1], direction[0]]) / np.linalg.norm(direction)
        midpoints = first + np.linspace(0.15, 0.85, 15)[:, None] * direction
        inside = np.rint(midpoints + offset * perpendicular).astype(int)
        outside = np.rint(midpoints - offset * perpendicular).astype(int)
        for points in (inside, outside):
            points[:] = points.clip([0, 0], [width - 1, height - 1])
        difference = grey[inside[:, 1], inside[:, 0]].astype(float) - grey[outside[:, 1], outside[:, 0]]
        contrasts.append(np.median(np.abs(difference)))
    return min(contrasts)


def outside_is_background(pixels, corners):
    """Tell whether the area outside a quadrilateral is a plain wall or table, unlike the inside.

    The outside must be near-neutral (low saturation) and uniform, and its median colour
    must differ clearly from the median colour of the strip just inside the quadrilateral.
    A contour inside the artwork fails this test, since the outside is then painted.
    """
    height, width = pixels.shape[:2]
    inside_mask = cv2.fillConvexPoly(np.zeros((height, width), np.uint8), corners.astype(np.int32), 1)
    thickness = max(3, round(min(height, width) * 0.015))
    kernel = np.ones((2 * thickness + 1, 2 * thickness + 1), np.uint8)
    outside_mask = cv2.dilate(inside_mask, kernel) == 0
    strip = (inside_mask == 1) & (cv2.erode(inside_mask, kernel) == 0)
    # Skip the pixels that touch the quadrilateral, where the blur of the edge and the shadow are.
    outside = cv2.erode(outside_mask.astype(np.uint8), np.ones((3, 3), np.uint8)) == 1
    if outside.mean() < OUTSIDE_SHARE or strip.sum() < 20 or outside.sum() < 20:
        return False
    outside_pixels, inside_pixels = pixels[outside].astype(float), pixels[strip].astype(float)
    median_outside, median_inside = np.median(outside_pixels, axis=0), np.median(inside_pixels, axis=0)
    saturation = (median_outside.max() - median_outside.min()) / max(1.0, median_outside.max())
    spread = np.median(np.abs(outside_pixels.mean(axis=1) - np.median(outside_pixels.mean(axis=1))))
    distance = np.linalg.norm(median_outside - median_inside)
    return saturation <= BACKGROUND_SATURATION and spread <= BACKGROUND_SPREAD and distance >= BACKGROUND_DISTANCE


def detect_crop(pixels):
    """Return the corners of the artwork and whether they are trusted.

    A crop is proposed only when the contour is a convex quadrilateral with contrast on
    its four edges and a plain, near-neutral background outside it. Otherwise the whole
    frame is returned.
    """
    height, width = pixels.shape[:2]
    grey = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(grey, (5, 5), 0), 35, 100)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        if cv2.contourArea(contour) < 0.5 * width * height:
            break
        polygon = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
        if len(polygon) == 4 and cv2.isContourConvex(polygon):
            corners = order_corners(polygon[:, 0, :])
            top, right = corners[1] - corners[0], corners[2] - corners[1]
            if (top[0] > abs(top[1]) and right[1] > abs(right[0]) and edge_contrast(grey, corners) >= MINIMUM_CONTRAST
                    and outside_is_background(pixels, corners)):
                return corners, True
    return np.array(rectangle(width, height)), False


def gain_panel(sheet, estimate):
    """Draw the straightened sheet with the lighting gain and the paper pixels of the estimate.

    The gain colours run from violet (0.8, the lighting is brighter than the reference)
    to yellow (1.4, the lighting is darker). The paper pixels that the estimate uses
    carry a red tint. The text gives the smallest and the largest gain.
    """
    height, width = sheet.shape[:2]
    gain = 1 / np.maximum(cv2.resize(estimate["shape"], (width, height), interpolation=cv2.INTER_LINEAR), 1e-3)
    colours = cv2.applyColorMap(np.clip((gain - 0.8) / 0.6 * 255, 0, 255).astype(np.uint8), cv2.COLORMAP_VIRIDIS)
    canvas = (0.6 * cv2.cvtColor(sheet, cv2.COLOR_RGB2BGR) + 0.4 * colours).astype(np.uint8)
    mask = cv2.resize(estimate["mask"].astype(np.uint8), (width, height), interpolation=cv2.INTER_NEAREST) == 1
    canvas[mask] = (0.5 * canvas[mask] + 0.5 * np.array([0, 0, 255])).astype(np.uint8)
    text = f"gain {gain.min():.2f} a {gain.max():.2f}" + (" (papier ecrete)" if estimate["clipped"] else "")
    cv2.putText(canvas, text, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4)
    cv2.putText(canvas, text, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    return canvas


def write_preview(pixels, corners, name, reference=None, zone=None, estimate=None, sheet=None):
    """Save the thumbnail with the crop (green), the white reference (red) and the painted zone (blue).

    With a paper estimate, a second panel shows the straightened sheet with the gain map.
    """
    PREVIEW.mkdir(parents=True, exist_ok=True)
    canvas = cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR).copy()
    height, width = canvas.shape[:2]
    cv2.polylines(canvas, [np.rint(corners).astype(np.int32)], True, (0, 200, 0), 3)
    if reference is not None:
        left, top, box_width, box_height = reference
        cv2.rectangle(canvas, (left, top), (left + box_width, top + box_height), (0, 0, 255), 3)
    if zone is not None:
        quad = np.array(corners, dtype=np.float32)
        mapping = cv2.getPerspectiveTransform(np.float32([[0, 0], [1, 0], [1, 1], [0, 1]]), quad)
        points = cv2.perspectiveTransform(np.float32([[[zone[0], zone[1]], [zone[2], zone[1]], [zone[2], zone[3]], [zone[0], zone[3]]]]), mapping)
        cv2.polylines(canvas, [np.rint(points[0]).astype(np.int32)], True, (255, 120, 0), 2)
    if estimate is not None and sheet is not None:
        panel = gain_panel(sheet, estimate)
        panel = cv2.resize(panel, (round(panel.shape[1] * height / panel.shape[0]), height), interpolation=cv2.INTER_AREA)
        canvas = np.hstack([canvas, np.full((height, 8, 3), 255, np.uint8), panel])
    destination = PREVIEW / f"{name}.jpg"
    cv2.imwrite(str(destination), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return destination


def analysis(settings, original, catalogue):
    """Compute the values that depend on the pixels: black point and painted zone.

    The paper is estimated on the whole straightened sheet. Return a dictionary of
    settings values, the paper estimate (or None) and the sheet.
    """
    corners = np.array(settings["crop"], dtype=np.float32)
    sheet = rectify(original, corners, FULL_WINDOW, ANALYSIS_SIZE)
    if settings["technique"] == "huile":
        return {"black_point": black_point_proposal(sheet, catalogue["black_limit"])}, None, sheet
    if settings["white_reference"]["mode"] != "papier" or (settings["flat_field"] or {}).get("region"):
        # Without a reliable paper estimate, or with a region that the artist set, the painted zone stays as set.
        return {"painted_zone": settings["painted_zone"]}, None, sheet
    estimate = paper_surface(decode(sheet), 2)
    if estimate is None or reliable_sides(estimate) < 3:
        return {"painted_zone": None, "white_reference": {"mode": "aucune", "strength": 1}, "flat_field": None}, None, sheet
    return {"painted_zone": painted_zone(sheet, estimate=estimate)}, estimate, sheet


def propose(relative, technique, series, title, root, catalogue):
    path = source_path(root, relative)
    original = load_source(path)
    pixels = thumbnail(path, ANALYSIS_SIZE).numpy()
    height, width = pixels.shape[:2]
    corners, found = detect_crop(pixels)
    notes = ["Vérifier le cadrage proposé sur la photographie." if found else
             "Aucun contour net avec un fond uni. Le cadrage conserve toute la source."]
    scale = np.array([original.width - 1, original.height - 1]) / [max(1, width - 1), max(1, height - 1)]
    crop = np.rint(corners * scale).astype(int).tolist()
    match = SIZE_PATTERN.search(path.stem)
    size = [float(value.replace(",", ".")) for value in match.groups()] if match else None
    oil = technique == "huile"
    settings = {
        "source": relative, "source_sha256": source_digest(path), "title": title, "technique": technique,
        "series": series, "size_cm": size, "valide": False, "presentation": "image" if oil else "papier",
        "crop": crop, "painted_zone": None,
        "white_reference": {"mode": "variante", "strength": 1, "variante": "aucune"} if oil
        else {"mode": "papier", "strength": 1},
        "flat_field": None if oil else {"strength": 1, "degree": 2},
        "black_point": 0, "white_point": 255, "rotation": 0, "notes": notes,
    }
    if oil:
        notes.append("Les trois variantes de balance des blancs sont sur la planche de revue. L’artiste choisit.")
    values, estimate, sheet = analysis(settings, original, catalogue)
    settings.update(values)
    if not oil and settings["white_reference"]["mode"] == "aucune":
        notes.append("Les bords ne donnent pas assez de papier. Aucune correction du papier.")
    if size:
        settings["size_cm"] = oriented_size(size, *sheet_size(np.array(crop, dtype=np.float32)))
    return settings, pixels, corners, estimate, sheet


def refresh(settings_path, root, catalogue):
    """Update source_sha256 and the values computed from the pixels of an existing entry."""
    settings = load_settings(settings_path)
    path = source_path(root, settings["source"])
    settings["source_sha256"] = source_digest(path)
    original = load_source(path)
    values, estimate, sheet = analysis(settings, original, catalogue)
    for key in ("painted_zone", "black_point"):
        if key in values:
            settings[key] = values[key]
    if "white_reference" in values:
        print(f"{settings_path.stem} : les bords ne donnent pas assez de papier. Vérifiez white_reference et flat_field.")
    save_settings(settings_path, settings)
    pixels = thumbnail(path, ANALYSIS_SIZE).numpy()
    scale = np.array(pixels.shape[1::-1]) - 1
    corners = np.array(settings["crop"], dtype=np.float32) * scale / [original.width - 1, original.height - 1]
    reference = settings["white_reference"].get("rectangle")
    if reference:
        factor = (scale / [original.width - 1, original.height - 1])
        reference = [round(reference[0] * factor[0]), round(reference[1] * factor[1]), round(reference[2] * factor[0]), round(reference[3] * factor[1])]
    return write_preview(pixels, corners, settings_path.stem, reference, settings["painted_zone"], estimate, sheet)


def main():
    parser = argparse.ArgumentParser(description="Propose un cadrage, des réglages de couleur et des niveaux par œuvre.")
    parser.add_argument("source", nargs="?", help="Chemin relatif au dossier des sources.")
    parser.add_argument("--technique", choices=TECHNIQUES)
    parser.add_argument("--serie")
    parser.add_argument("--titre")
    parser.add_argument("--mettre-a-jour", nargs="+", metavar="YAML",
                        help="Recalcule source_sha256 de fichiers existants, painted_zone (aquarelles et sanguines en mode papier) "
                             "et black_point (huiles).")
    arguments = parser.parse_args()
    try:
        root, catalogue = source_root(), load_catalogue()
        if arguments.mettre_a_jour:
            for name in arguments.mettre_a_jour:
                print(refresh(Path(name), root, catalogue))
            return
        if not (arguments.source and arguments.technique and arguments.serie and arguments.titre):
            parser.error("Indiquez la source, --technique, --serie et --titre, ou utilisez --mettre-a-jour.")
        series, filename = slug(arguments.serie), slug(arguments.titre)
        if not series or not filename:
            raise ValueError("La série et le titre doivent former des identifiants ASCII.")
        destination = REPOSITORY / "catalogue" / series / f"{filename}.yaml"
        if destination.exists():
            raise ValueError(f"Ce fichier existe déjà : {destination}")
        settings, pixels, corners, estimate, sheet = propose(arguments.source, arguments.technique, series, arguments.titre, root, catalogue)
        destination.parent.mkdir(parents=True, exist_ok=True)
        save_settings(destination, settings)
        print(destination)
        print(write_preview(pixels, corners, filename, None, settings["painted_zone"], estimate, sheet))
    except (OSError, ValueError, KeyError, TypeError, pyvips.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
