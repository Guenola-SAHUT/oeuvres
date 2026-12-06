"""Propose catalogue settings for one source."""

import argparse
import re

from commun import REPOSITORY, TECHNIQUES, cv2, load_source, np, pyvips, rectangle, slug, source_path, source_root, thumbnail, yaml


SIZE_PATTERN = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*[x×]\s*(\d+(?:[.,]\d+)?)(?!\d)", re.IGNORECASE)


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


def detect_crop(grey):
    height, width = grey.shape
    edges = cv2.Canny(cv2.GaussianBlur(grey, (5, 5), 0), 35, 100)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        if cv2.contourArea(contour) < 0.5 * width * height:
            break
        polygon = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
        if len(polygon) == 4 and cv2.isContourConvex(polygon):
            corners = order_corners(polygon[:, 0, :])
            if edge_contrast(grey, corners) >= 12:
                return corners, True
    return np.array(rectangle(width, height)), False


def paper_reference(pixels):
    height, width = pixels.shape[:2]
    side = max(5, round(min(width, height) * 0.04))
    candidates = []
    for horizontal in (True, False):
        length, depth = (width, height) if horizontal else (height, width)
        for near_edge in (True, False):
            across = max(1, side // 2) if near_edge else depth - side - max(1, side // 2)
            if across < 0:
                continue
            for position in (0.25, 0.5, 0.75):
                along = round(length * position - side / 2)
                left, top = (along, across) if horizontal else (across, along)
                patch = pixels[top:top + side, left:left + side]
                if patch.shape[:2] != (side, side):
                    continue
                lower, centre, upper = np.percentile(patch, [10, 50, 90], axis=(0, 1))
                if 175 <= centre.min() and centre.max() <= 249 and np.ptp(centre) <= 23 and (upper - lower).max() <= 6:
                    candidates.append((horizontal, near_edge, centre, [left, top, side, side]))
    for horizontal, near_edge, centre, box in candidates:
        if any(other_axis == horizontal and other_edge != near_edge and np.max(np.abs(centre - other)) <= 8
               for other_axis, other_edge, other, _ in candidates):
            return box
    return None


def propose(relative, technique, series, title, root):
    path = source_path(root, relative)
    source = load_source(path)
    pixels = thumbnail(path, 1000).numpy()
    height, width = pixels.shape[:2]
    grey = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    corners, found = detect_crop(grey)
    notes = ["Vérifier le cadrage proposé sur la photographie." if found else "Contour incertain. Le cadrage conserve toute la source."]
    scale = np.array([source.width - 1, source.height - 1]) / [max(1, width - 1), max(1, height - 1)]
    crop = np.rint(corners * scale).astype(int).tolist()
    reference = None
    if technique == "huile":
        notes.append("Balance des blancs inchangée. Aucun repère neutre vérifié.")
    else:
        box = paper_reference(pixels)
        if box is None:
            notes.append("Les bords ne donnent pas de repère de papier fiable. Balance des blancs inchangée.")
        else:
            left, top, box_width, box_height = box
            start = np.rint([left, top] * scale).astype(int)
            end = np.rint([left + box_width, top + box_height] * scale).astype(int)
            reference = {"rectangle": [*start.tolist(), *(end - start).tolist()], "strength": 0.25}
            notes.append("Vérifier que le rectangle correspond à du papier non peint et que sa teinte est neutre.")

    mask = cv2.fillConvexPoly(np.zeros_like(grey), corners.astype(np.int32), 255)
    painted_pixels = pixels[mask != 0]
    black = min(4, int(np.percentile(painted_pixels.min(axis=1), 0.05)))
    white = max(252, int(np.ceil(np.percentile(painted_pixels.max(axis=1), 99.95))))
    if technique != "huile":
        black, white = 0, 255
    match = SIZE_PATTERN.search(path.stem)
    size = [float(value.replace(",", ".")) for value in match.groups()] if match else None
    return {
        "source": relative, "title": title, "technique": technique, "series": series,
        "size_cm": size, "crop": crop, "white_reference": reference,
        "black_point": black, "white_point": white, "rotation": 0, "notes": notes,
    }


def main():
    parser = argparse.ArgumentParser(description="Propose un cadrage, une référence de blanc et des niveaux par œuvre.")
    parser.add_argument("source", help="Chemin relatif au dossier des sources.")
    parser.add_argument("--technique", required=True, choices=TECHNIQUES)
    parser.add_argument("--serie", required=True)
    parser.add_argument("--titre", required=True)
    arguments = parser.parse_args()
    try:
        series = slug(arguments.serie)
        filename = slug(arguments.titre)
        if not series or not filename:
            raise ValueError("La série et le titre doivent former des identifiants ASCII.")
        destination = REPOSITORY / "catalogue" / series / f"{filename}.yaml"
        if destination.exists():
            raise ValueError(f"Ce fichier existe déjà : {destination}")
        settings = propose(arguments.source, arguments.technique, series, arguments.titre, source_root())
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(settings, stream, allow_unicode=True, sort_keys=False)
        print(destination)
    except (OSError, ValueError, KeyError, TypeError, pyvips.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
