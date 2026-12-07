"""Check the calibration pipeline on synthetic photographs. No real photograph is needed.

    uv run --locked python scripts/verifier_calibration.py

The script builds a wall, an existing catalogue image (the artwork), the printed sheet (rendered
from the SVG file of the generator) and a grey card. It photographs the scene with a pinhole
camera at a known pose, under a known colour cast, with sensor noise, a specular highlight on the
card and JPEG compression. Each photograph carries the EXIF focal length of the iPhone 11 (26 mm),
unless a scenario removes it. It then checks that the pipeline recovers:

- the sheet position and the scale (within 1 %),
- the white balance gains (within 2 %),
- the size of the work (within 1 %),
- the colours of the work after the correction (within 2 %).

Special scenes check the limits:

- a front face 30 mm in front of the sheet, with and without `profondeur_millimetres`,
- a work of 150 x 80 cm next to one A4 sheet, with 4 and 3 markers, with and without a focal length,
- a black card or a grey card in shadow (warning, and stop with the exposure option),
- a watercolour with the sheet in the frame (sheet hidden from the crop, size measured, paper target kept),
- a tone curve that one gain cannot cancel (the residual warning of the paper and of the ink),
- a colour that leaves the gamut of sRGB (a gain acts before the final clipping).

It also checks the errors: a missing card, a sheet with only two visible markers, no sheet.
Every synthetic image goes to ~/.cache/guenola-sahut-scratch/calibration/, never to the repository.
The command exits with a non-zero status when a check fails.
"""

import argparse
import struct
import sys
import time
import traceback
from contextlib import contextmanager
from functools import partial

from calibration import (
    calibrate, compare_sizes, detect_sheet, fit_geometry, load_layout, measure_reference, measure_work, neutrality, paper_card_warning, project, rebuild_geometry,
    sheet_scale, white_balance_gains,
)
from commun import (
    SCRATCH, SRGB_PRIMARIES, catalogue_files, chromaticity_matrix, cv2, load_catalogue, load_settings, load_source, np,
    pyvips, read_yaml, save_settings, source_digest, source_path, source_root, thumbnail, to_linear, to_srgb,
)
from correction import LUMINANCE, decode, encode, levels, linear_level
from feuille_calibration import build_page
from generer import Prepared, correct, prepare
from geometrie import FULL_WINDOW
import proposer
import revue


FOLDER = SCRATCH / "calibration"
PLANE_RESOLUTION = 3
IMAGE_SIZE = (4032, 3024)
FOCAL = 3000.0
GAIN_TOLERANCE = 0.02
SIZE_TOLERANCE = 0.01
SCALE_TOLERANCE = 0.01
COLOUR_TOLERANCE = 0.02
PAPER_REFLECTANCE = 0.88
INK_REFLECTANCE = 0.04
CARD_REFLECTANCE = 0.18
EXPOSURE = 0.85
P3_PRIMARIES = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))
# The camera rounds the focal length of the EXIF tag to whole millimetres: 26 mm for 3000 pixels
# on a 4032 x 3024 image is 25.75 mm, so the tag is 1 % away from the true focal length.
FOCAL_35MM = 26

SCENARIOS = [
    {"name": "a4-calibrite-srgb", "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.20, 1.00, 0.80),
     "profile": "srgb", "format": "jpg", "pose": (7, 4, 1.5), "seed": 1},
    {"name": "a4-caruba-p3", "variant": "a4", "card": "caruba-charte-de-gris", "cast": (0.86, 1.00, 1.22),
     "profile": "p3", "format": "jpg", "pose": (-9, 3, -2.0), "seed": 2},
    {"name": "bande-calibrite-srgb", "variant": "bande", "card": "calibrite-gray-balance-mini", "cast": (1.10, 1.00, 0.88),
     "profile": "srgb", "format": "jpg", "pose": (5, -5, 1.0), "seed": 3, "focal35": None},
    {"name": "a4-calibrite-p3-heic", "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.15, 1.00, 0.85),
     "profile": "p3", "format": "heic", "pose": (4, 6, -1.0), "seed": 4},
]


class Check:
    """Collect the results of the checks and print one line for each."""

    def __init__(self):
        self.failures = 0

    def __call__(self, label, value, limit, unit="%"):
        good = abs(value) <= limit
        self.failures += not good
        print(f"  {'ok  ' if good else 'ÉCHEC'} {label}: {value * (100 if unit == '%' else 1):.2f} {unit} (limite {limit * (100 if unit == '%' else 1):.2f} {unit})")

    def require(self, label, condition, detail=""):
        self.failures += not condition
        print(f"  {'ok  ' if condition else 'ÉCHEC'} {label}{(' : ' + detail) if detail else ''}")

    @contextmanager
    def scenario(self, name):
        """Record errors from one scenario so the next scenario can run."""
        try:
            yield
        except Exception as error:
            traceback.print_exc()
            self.require(name, False, f"{type(error).__name__} : {error}")


def display_p3_profile():
    """Build a matrix and curve ICC profile of Display P3 (ICC version 2, D50 connection space)."""
    bradford = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
    d65, d50 = np.array([0.95047, 1.0, 1.08883]), np.array([0.9642, 1.0, 0.8249])
    adaptation = np.linalg.inv(bradford) @ np.diag((bradford @ d50) / (bradford @ d65)) @ bradford
    colorants = adaptation @ chromaticity_matrix(P3_PRIMARIES)

    def fixed(value):
        return struct.pack(">i", round(value * 65536))

    def xyz(values):
        return b"XYZ \0\0\0\0" + b"".join(fixed(value) for value in values)

    ramp = np.arange(1024) / 1023
    table = np.where(ramp <= 0.04045, ramp / 12.92, ((ramp + 0.055) / 1.055) ** 2.4)
    curve = b"curv\0\0\0\0" + struct.pack(">I", 1024) + b"".join(struct.pack(">H", round(value * 65535)) for value in table)
    text = b"Display P3 (synthetic)\0"
    description = b"desc\0\0\0\0" + struct.pack(">I", len(text)) + text + b"\0" * (4 + 4 + 2 + 1 + 67)
    copyright_text = b"text\0\0\0\0Public domain\0"
    tags = [(b"desc", description), (b"cprt", copyright_text), (b"wtpt", xyz(d50)),
            (b"rXYZ", xyz(colorants[:, 0])), (b"gXYZ", xyz(colorants[:, 1])), (b"bXYZ", xyz(colorants[:, 2])),
            (b"rTRC", curve), (b"gTRC", curve), (b"bTRC", curve)]
    offset = 128 + 4 + 12 * len(tags)
    table_bytes, body, placed = b"", b"", {}
    for signature, data in tags:
        if data not in placed:
            placed[data] = offset + len(body)
            body += data + b"\0" * (-len(data) % 4)
        table_bytes += signature + struct.pack(">II", placed[data], len(data))
    header = struct.pack(">I4sI4s4s4s", 128 + 4 + 12 * len(tags) + len(body), b"\0\0\0\0", 0x02400000, b"mntr", b"RGB ", b"XYZ ")
    header += struct.pack(">6H", 2020, 1, 1, 0, 0, 0) + b"acsp" + b"\0" * 24 + struct.pack(">I", 0)
    header += b"".join(fixed(value) for value in d50) + b"\0" * 4 + b"\0" * 16 + b"\0" * 28
    assert len(header) == 128
    return header + struct.pack(">I", len(tags)) + table_bytes + body


def painting_image(limit=1800):
    """Return an existing catalogue image as an sRGB array: the artwork of the scene.

    The image is the first oil painting of the catalogue whose source exists. Without sources, a
    procedural image of coloured shapes with a grain replaces it.
    """
    try:
        root = source_root()
        for path in catalogue_files([]):
            settings = read_yaml(path)
            if settings.get("technique") == "huile":
                try:
                    return thumbnail(source_path(root, settings["source"]), limit).numpy(), f"catalogue : {settings['source']}", settings["source"]
                except (OSError, ValueError, pyvips.Error):
                    continue
    except (OSError, ValueError):
        pass
    rng = np.random.default_rng(0)
    image = np.zeros((1200, 1800, 3), np.float32)
    for _ in range(60):
        colour = rng.uniform(0.05, 0.95, 3).astype(np.float32)
        centre, axes = (int(rng.integers(0, 1800)), int(rng.integers(0, 1200))), (int(rng.integers(40, 300)), int(rng.integers(40, 200)))
        cv2.ellipse(image, centre, axes, float(rng.uniform(0, 180)), 0, 360, colour.tolist(), -1)
    image = cv2.GaussianBlur(image, (0, 0), 3) + rng.normal(0, 0.02, image.shape).astype(np.float32)
    return encode(np.clip(image, 0, 1)), "procédural", None


def render_sheet(variant, layout, resolution=PLANE_RESOLUTION):
    """Render the printed sheet from its SVG file as a coverage array from 0 (ink) to 1 (paper).

    The page of the strip variant holds two strips: the function keeps the first one.
    """
    page = build_page(variant, layout)
    width, height = layout["variants"][variant]["sheet_mm"]
    size = (round(width * resolution), round(height * resolution))
    page_size = (round(page.width * resolution), round(page.height * resolution))
    # Give the SVG root a size in pixels. The viewBox in millimetres then maps exactly onto it.
    svg = page.svg().replace(f'width="{page.width}mm" height="{page.height}mm"', f'width="{page_size[0]}" height="{page_size[1]}"', 1)
    image = pyvips.Image.new_from_buffer(svg.encode("utf-8"), "")
    assert (image.width, image.height) == page_size, (image.width, image.height, page_size)
    grey = image.flatten(background=[255]).colourspace("b-w").numpy()[:size[1], :size[0]]
    return grey.astype(np.float32) / 255


def card_layer(shape, corners_px, rng, specular, reflectance=CARD_REFLECTANCE):
    """Return the reflectance and the coverage of a matte grey card, as full-plane arrays."""
    height, width = shape
    coverage = np.zeros((height, width), np.float32)
    cv2.fillConvexPoly(coverage, np.rint(np.array(corners_px) * 16).astype(np.int32), 1.0, lineType=cv2.LINE_AA, shift=4)
    grain = cv2.GaussianBlur(rng.normal(1.0, 0.03, shape).astype(np.float32), (0, 0), 0.7)
    low = cv2.GaussianBlur(rng.normal(1.0, 0.02, (height // 40 + 2, width // 40 + 2)).astype(np.float32), (0, 0), 2)
    low = cv2.resize(low, (width, height), interpolation=cv2.INTER_CUBIC)
    result = reflectance * grain * low
    if specular is not None:
        rows, columns = np.mgrid[0:height, 0:width].astype(np.float32)
        centre, sigma = specular
        result = result * (1 + 0.5 * np.exp(-((columns - centre[0]) ** 2 + (rows - centre[1]) ** 2) / (2 * sigma ** 2)))
    return result, coverage


def camera(plane_centre, plane_size, pose):
    """Return the intrinsic matrix, the rotation and the translation of a pinhole camera.

    The pose holds the yaw, the pitch and the roll in degrees. The distance fills the frame.
    The camera looks at a plane z = 0 from the side of negative z.
    """
    yaw, pitch, roll = (np.radians(value) for value in pose)
    distance = FOCAL / min(IMAGE_SIZE[0] / (1.12 * plane_size[0]), IMAGE_SIZE[1] / (1.12 * plane_size[1]))
    target = np.array([*plane_centre, 0.0])
    position = np.array([target[0] + distance * np.tan(yaw), target[1] + distance * np.tan(pitch), -distance])
    forward = target - position
    forward /= np.linalg.norm(forward)
    down = np.array([0.0, 1.0, 0.0])
    down = down * np.cos(roll) + np.cross(forward, down) * np.sin(roll) + forward * np.dot(forward, down) * (1 - np.cos(roll))
    right = np.cross(down, forward)
    right /= np.linalg.norm(right)
    down = np.cross(forward, right)
    rotation = np.vstack([right, down, forward])
    translation = -rotation @ position
    intrinsics = np.array([[FOCAL, 0, (IMAGE_SIZE[0] - 1) / 2], [0, FOCAL, (IMAGE_SIZE[1] - 1) / 2], [0, 0, 1]])
    return intrinsics, rotation, translation, distance


def plane_matrix(intrinsics, rotation, translation, z=0.0):
    """Return the matrix from the millimetres of the plane at height z to image pixels."""
    return intrinsics @ np.column_stack([rotation[:, 0], rotation[:, 1], translation + z * rotation[:, 2]])


def watercolour_image(painting, paper):
    """Return a watercolour: a sheet of paper of a colour (sRGB levels) with the painting in the middle, and a margin of bare paper."""
    height, width = painting.shape[:2]
    rng = np.random.default_rng(5)
    sheet = np.empty((height, width, 3), np.float32)
    sheet[:] = np.array(paper, np.float32)
    sheet += cv2.GaussianBlur(rng.normal(0, 1.5, (height, width, 1)).astype(np.float32), (0, 0), 1.0)[..., None]
    margin_x, margin_y = round(width * 0.14), round(height * 0.14)
    inner = cv2.resize(painting, (width - 2 * margin_x, height - 2 * margin_y), interpolation=cv2.INTER_AREA)
    sheet[margin_y:height - margin_y, margin_x:width - margin_x] = inner
    return np.clip(np.rint(sheet), 0, 255).astype(np.uint8)


def render_scene(scenario, painting, layout):
    """Return the 8-bit image of the scene and its truth: the matrices, the size and the gains.

    Scenario keys, besides the pose and the colour cast: `work` (width and height in millimetres),
    `sheet_position` ("middle" of a long side of the work, or "corner"), `second_sheet` (a second copy of the sheet), `hidden` (identifiers of the
    markers that the scene leaves out), `depth` (the front face of the work lies that many
    millimetres nearer to the camera than the sheet), `card_reflectance`, `curve` (one exponent for
    each channel: a tone curve that one gain cannot cancel) and `resolution` (pixels per millimetre of the plane).
    """
    variant = layout["variants"][scenario["variant"]]
    resolution = scenario.get("resolution", PLANE_RESOLUTION)
    depth = scenario.get("depth", 0.0)
    rng = np.random.default_rng(scenario["seed"])
    a4 = scenario["variant"] == "a4"
    if "work" in scenario:
        work_width, work_height = scenario["work"]
    else:
        aspect = painting.shape[1] / painting.shape[0]
        work_height = 780.0 if a4 else 200.0
        work_width = round(work_height * aspect * resolution) / resolution
    work_left, work_top = 90.0, 90.0
    if a4:
        wall = (work_left + work_width + 210 + 90, work_top + max(work_height, 297) + 90)
        middle = (work_height - 297) / 2 if scenario.get("sheet_position") == "middle" else 0.0
        origin = (work_left + work_width, work_top + middle)
    else:
        wall = (work_left + max(work_width, 297) + 90, work_top + work_height + 105 + 90)
        origin = (work_left, work_top + work_height)
    wall = (round(wall[0]), round(wall[1]))
    shape = (round(wall[1] * resolution), round(wall[0] * resolution))
    plane = np.full(shape + (3,), 0.50, np.float32)
    plane *= cv2.GaussianBlur(rng.normal(1.0, 0.04, shape).astype(np.float32), (0, 0), 1.5)[..., None]
    left, top = round(work_left * resolution), round(work_top * resolution)
    work_px = (round(work_width * resolution), round(work_height * resolution))
    work = 0.9 * decode(cv2.resize(painting, work_px, interpolation=cv2.INTER_AREA))
    if not depth:
        plane[top:top + work_px[1], left:left + work_px[0]] = work
    paper = render_sheet(scenario["variant"], layout, resolution)
    for identifier in scenario.get("hidden", []):
        marker = next(item for item in variant["markers"] if item["identifier"] == identifier)
        x0, y0 = (round((value - 1) * resolution) for value in marker["position_mm"])
        side = round((marker["size_mm"] + 2) * resolution)
        paper[y0:y0 + side, x0:x0 + side] = 1.0
    sheet_left, sheet_top = round(origin[0] * resolution), round(origin[1] * resolution)
    reflectance = INK_REFLECTANCE + (PAPER_REFLECTANCE - INK_REFLECTANCE) * paper
    plane[sheet_top:sheet_top + paper.shape[0], sheet_left:sheet_left + paper.shape[1]] = reflectance[..., None]
    if scenario.get("second_sheet"):
        # A second copy of the sheet below the first one: the same markers appear twice.
        second_top = sheet_top + round((variant["sheet_mm"][1] + 20) * resolution)
        plane[second_top:second_top + paper.shape[0], sheet_left:sheet_left + paper.shape[1]] = reflectance[..., None]
    # The card: a rectangle of the true size, slightly rotated and shifted inside the zone.
    reference = variant["references"]["carte-grise"]
    zone = reference["zone_mm"]
    card_width, card_height = layout["cards"][scenario["card"]]["size_mm"]
    offset = rng.uniform(-1.0, 1.0, 2)
    angle = np.radians(rng.uniform(-1.2, 1.2))
    if scenario["card"] == "caruba-charte-de-gris":
        centre = np.array([zone[0] + zone[2] / 2, zone[1] + zone[3] / 2]) + offset
    else:
        outline = reference["outlines"]["calibrite-gray-balance-mini"]
        centre = np.array([outline[0] + card_width / 2, outline[1] + card_height / 2]) + offset
    rotation_card = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    half = np.array([card_width / 2, card_height / 2])
    corners_mm = [centre + rotation_card @ (half * sign) for sign in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    corners_px = [((origin[0] + x) * resolution, (origin[1] + y) * resolution) for x, y in corners_mm]
    specular = ((origin[0] + centre[0] + 0.25 * card_width) * resolution, (origin[1] + centre[1] - 0.2 * card_height) * resolution), 3.0 * resolution
    card, coverage = card_layer(shape, corners_px, rng, specular, scenario.get("card_reflectance", CARD_REFLECTANCE))
    card *= scenario.get("card_illumination", 1.0)
    plane = plane * (1 - coverage[..., None]) + card[..., None] * coverage[..., None]
    cast = np.array(scenario["cast"], np.float32)

    def lighting(columns, rows):
        """Return the light at positions in millimetres: one colour cast and a smooth neutral falloff from the lamps."""
        falloff = 1 - 0.10 * (((columns - wall[0] * 0.6) ** 2)[None, :] + ((rows - wall[1] * 0.3) ** 2)[:, None]) / 1100.0 ** 2
        return (falloff * EXPOSURE)[..., None] * cast

    plane *= lighting((np.arange(shape[1]) + 0.5) / resolution, (np.arange(shape[0]) + 0.5) / resolution).astype(np.float32)
    del coverage, card
    intrinsics, rotation, translation, distance = camera((wall[0] / 2, wall[1] / 2), wall, scenario["pose"])
    plane_to_image = plane_matrix(intrinsics, rotation, translation)
    pixel_to_millimetre = np.array([[1 / resolution, 0, 0.5 / resolution], [0, 1 / resolution, 0.5 / resolution], [0, 0, 1]])
    image = cv2.warpPerspective(plane, plane_to_image @ pixel_to_millimetre, IMAGE_SIZE, flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_REPLICATE)
    del plane
    if depth:
        # The front face of the work lies nearer to the camera than the sheet: z is negative on the camera side.
        work *= lighting(work_left + (np.arange(work_px[0]) + 0.5) / resolution, work_top + (np.arange(work_px[1]) + 0.5) / resolution)
        front = plane_matrix(intrinsics, rotation, translation, -depth)
        work_to_millimetre = np.array([[1 / resolution, 0, work_left + 0.5 / resolution], [0, 1 / resolution, work_top + 0.5 / resolution], [0, 0, 1]])
        warped = cv2.warpPerspective(work, front @ work_to_millimetre, IMAGE_SIZE, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        covered = cv2.warpPerspective(np.ones(work.shape[:2], np.float32), front @ work_to_millimetre, IMAGE_SIZE,
                                      flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        image = image * (1 - covered[..., None]) + warped
        del warped, covered
    del work
    image = np.maximum(image + rng.normal(0, 1, image.shape).astype(np.float32) * (0.003 + 0.012 * np.sqrt(np.maximum(image, 0))), 0)
    if "curve" in scenario:
        image = np.power(image, np.array(scenario["curve"], np.float32))
    if scenario["profile"] == "p3":
        to_p3 = np.linalg.solve(chromaticity_matrix(P3_PRIMARIES), chromaticity_matrix(SRGB_PRIMARIES))
        image = image @ to_p3.T.astype(np.float32)
    pixels = encode(image)
    del image
    sheet_to_plane = np.array([[1, 0, origin[0]], [0, 1, origin[1]], [0, 0, 1]], dtype=np.float64)
    work_mm = [[work_left, work_top], [work_left + work_width, work_top], [work_left + work_width, work_top + work_height],
               [work_left, work_top + work_height]]
    cast = np.array(scenario["cast"])
    truth = {
        "sheet_to_image": plane_to_image @ sheet_to_plane,
        "work_corners": project(plane_matrix(intrinsics, rotation, translation, -depth if depth else 0.0), work_mm),
        "work_cm": [work_width / 10, work_height / 10], "gains": (cast @ LUMINANCE) / cast, "sheet_mm": variant["sheet_mm"],
        "distance_mm": float(distance), "depth_mm": float(depth),
    }
    return pixels, truth


def exif_block(focal):
    """Return a TIFF structure of EXIF data with the tag FocalLengthIn35mmFilm."""
    first = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
    second = struct.pack("<H", 1) + struct.pack("<HHIHH", 0xA405, 3, 1, focal, 0) + struct.pack("<I", 0)
    return b"II*\0" + struct.pack("<I", 8) + first + second


def save_photograph(pixels, scenario, profile):
    """Write the photograph as the camera would: JPEG, or HEIC, with the EXIF focal length. Return the path."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "sources").mkdir(exist_ok=True)
    target = FOLDER / "sources" / f"{scenario['name']}.{scenario['format']}"
    focal = scenario.get("focal35", FOCAL_35MM)
    if scenario["format"] == "jpg":
        image = pyvips.Image.new_from_array(np.ascontiguousarray(pixels), interpretation="srgb")
        if scenario["profile"] == "p3":
            image.set_type(pyvips.GValue.blob_type, "icc-profile-data", profile)
        data = image.jpegsave_buffer(Q=92, strip=False)
        if focal:
            tiff = exif_block(focal)
            data = data[:2] + b"\xff\xe1" + struct.pack(">H", 2 + 6 + len(tiff)) + b"Exif\0\0" + tiff + data[2:]
        target.write_bytes(data)
        return target
    import pillow_heif
    from PIL import Image
    exif = b"Exif\0\0" + exif_block(focal) if focal else None
    pillow_heif.from_pillow(Image.fromarray(np.ascontiguousarray(pixels))).save(target, quality=92, exif=exif, icc_profile=profile)
    return target


def photograph(scenario, painting, layout, profile):
    """Render a scene and write its photograph. Return the pixels, the truth and the path."""
    started = time.time()
    pixels, truth = render_scene(scenario, painting, layout)
    path = save_photograph(pixels, scenario, profile)
    print(f"  photographie : {path} ({path.stat().st_size / 1e6:.1f} Mo, rendu en {time.time() - started:.0f} s)")
    return pixels, truth, path


def size_errors(block, truth):
    """Return the relative errors of the measured width and height, or None when the block stores no size."""
    if not block["taille_mesuree_cm"]:
        return None
    return np.array(block["taille_mesuree_cm"]) / np.array(truth["work_cm"]) - 1


def check_scenario(scenario, painting, layout, catalogue, profile, check):
    focal35 = scenario.get("focal35", FOCAL_35MM)
    print(f"\n{scenario['name']} ({scenario['variant']}, carte {scenario['card']}, dominante {scenario['cast']}, profil {scenario['profile']}, "
          f"{scenario['format']}, focale {focal35 or 'absente'})")
    pixels, truth, path = photograph(scenario, painting, layout, profile)
    del pixels
    original = load_source(path)
    sheet = detect_sheet(original, layout)
    check.require("feuille détectée", sheet is not None and sheet.variant == scenario["variant"],
                  f"{sheet.variant if sheet else 'aucune'}, marqueurs {sheet.identifiers if sheet else []}")
    if sheet is None:
        return
    check.require("modèle de position", sheet.mode == ("pose" if focal35 else "homographie"), sheet.mode)
    check("résidu des marqueurs", sheet.residual, 0.6, "mm")
    expected_scale = sheet_scale(truth["sheet_to_image"], truth["sheet_mm"])
    check("échelle de la feuille", sheet.scale / expected_scale - 1, SCALE_TOLERANCE)
    rng = np.random.default_rng(scenario["seed"] + 100)
    crop = truth["work_corners"] + rng.uniform(-1, 1, (4, 2))
    block, warnings = calibrate(original, sheet, crop, catalogue, layout=layout)
    check.require("carte reconnue", block["carte"] == scenario["card"], block["carte"])
    gains = np.array(block["gains"])
    error = float(np.max(np.abs(gains / truth["gains"] - 1)))
    check("gains (erreur relative maximale)", error, GAIN_TOLERANCE)
    errors = size_errors(block, truth)
    check.require("taille mesurée", errors is not None, f"incertitude {block['incertitude_taille_pourcent']} %")
    check("largeur de l’œuvre", errors[0], SIZE_TOLERANCE)
    check("hauteur de l’œuvre", errors[1], SIZE_TOLERANCE)
    check.require("aucun avertissement de neutralité", not any("n’est pas neutre" in warning for warning in warnings),
                  "; ".join(warning[:60] for warning in warnings if "neutre" in warning))
    for warning in warnings:
        print(f"  avertissement : {warning}")
    # Exposure option: the card reaches the level of the catalogue.
    colour = np.array([1.0, 1.0, 1.0])
    exposed = white_balance_gains(colour * np.array(scenario["cast"]) * 0.15, linear_level(catalogue["card_level"]))
    level = float((colour * np.array(scenario["cast"]) * 0.15 * exposed) @ LUMINANCE)
    check("niveau de la carte avec l’exposition", level / linear_level(catalogue["card_level"]) - 1, 1e-6)
    # Whole chain: settings file, rectified artwork, colours after the correction.
    series = FOLDER / "catalogue" / "essai"
    series.mkdir(parents=True, exist_ok=True)
    name = scenario["name"]
    settings = {
        "source": f"{name}.{scenario['format']}", "source_sha256": source_digest(path), "title": name, "technique": "huile",
        "series": "essai", "size_cm": [round(value, 1) for value in truth["work_cm"]], "valide": False, "presentation": "image",
        "crop": [[round(float(x), 1), round(float(y), 1)] for x, y in crop], "painted_zone": None,
        "white_reference": {"mode": "aucune", "strength": 1}, "calibration": block, "flat_field": None, "black_point": 0,
        "white_point": 255, "rotation": 0, "notes": [],
    }
    settings_path = series / f"{name}.yaml"
    save_settings(settings_path, settings)
    load_settings(settings_path)
    root = FOLDER / "sources"
    prepared = prepare(settings_path, root, catalogue)
    check.require("taille mesurée de nouveau par le générateur : aucun avertissement de taille",
                  not any("taille" in warning.lower() for warning in prepared.warnings), "; ".join(prepared.warnings))
    corrected, report = correct(prepared, catalogue)
    before = prepared.linear.reshape(-1, 3).mean(axis=0)
    after = decode(corrected).reshape(-1, 3).mean(axis=0)
    truth_colour = (0.9 * decode(painting)).reshape(-1, 3).mean(axis=0)
    ratio = after / truth_colour
    ratio /= ratio.mean()
    ratio_before = before / truth_colour
    ratio_before /= ratio_before.mean()
    print(f"  dominante de l’œuvre avant la correction : {float(np.max(np.abs(ratio_before - 1))):.1%}")
    check("couleurs de l’œuvre après la correction", float(np.max(np.abs(ratio - 1))), COLOUR_TOLERANCE)
    for warning in report["warnings"]:
        print(f"  avertissement : {warning}")
    # Black point: the gains come from the card colour after the levels, so the card stays neutral.
    leveled = dict(settings, black_point=25)
    card = np.array(block["couleur_carte"], np.float32)
    flat = Prepared(settings_path, leveled, path, None, np.tile(card, (8, 8, 1)), None, FULL_WINDOW, 0.0, None, [])
    grey = correct(flat, catalogue)[0].reshape(-1, 3)[0].astype(int)
    check("point noir : la carte reste neutre (niveaux sRGB)", float(grey.max() - grey.min()), 1.0, "")
    wrong = levels(card, 25, 255, catalogue["black_floor"]) * np.array(block["gains"], np.float32)
    print(f"  (avec les gains de la carte brute, la carte donnerait un écart de canaux de {float((wrong.max() - wrong.min()) / wrong.mean()):.1%})")
    # Automatic proposal: crop next to the sheet, calibration filled, no sheet in the crop.
    proposal = proposer.propose(f"{name}.{scenario['format']}", "huile", "essai", name, root, catalogue)[0]
    block_automatic = proposal["calibration"]
    difference = float(np.max(np.abs(np.array(block_automatic["gains"]) / np.array(block["gains"]) - 1)))
    check("proposition : mêmes gains", difference, 0.002)
    check.require("proposition : la variante est inutile", proposal["white_reference"]["mode"] == "aucune")
    check.require("proposition : aucun point noir avec la feuille", proposal["black_point"] == 0 and "black_point" not in
                  proposer.analysis(dict(proposal), original, catalogue)[0])
    if "Vérifier le cadrage" in proposal["notes"][0]:
        automatic = np.array(proposal["crop"], dtype=float)
        distance = float(np.max(np.linalg.norm(automatic - truth["work_corners"], axis=1)))
        print(f"  cadrage automatique trouvé, écart maximal {distance:.1f} pixels")
        measured = block_automatic["taille_mesuree_cm"]
        check("proposition : largeur", measured[0] / truth["work_cm"][0] - 1, 0.02)
        check("proposition : hauteur", measured[1] / truth["work_cm"][1] - 1, 0.02)
    else:
        print("  cadrage automatique non trouvé : la proposition garde toute la photographie et demande de régler crop")


def check_depth(painting, layout, catalogue, profile, check):
    """The front face is 30 mm in front of the sheet: the size is too large, unless `profondeur_millimetres` says so."""
    scenario = {"name": "a4-face-avant-30-mm", "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.10, 1.0, 0.90),
                "profile": "srgb", "format": "jpg", "pose": (6, -3, 1.0), "seed": 11, "depth": 30.0}
    print(f"\n{scenario['name']} (la face avant de l’œuvre est à 30 mm devant la feuille)")
    pixels, truth, path = photograph(scenario, painting, layout, profile)
    del pixels
    sheet = detect_sheet(load_source(path), layout)
    original = load_source(path)
    crop = truth["work_corners"]
    block_plain, _ = calibrate(original, sheet, crop, catalogue, layout=layout)
    block_depth, warnings = calibrate(original, sheet, crop, catalogue, layout=layout, depth=30.0)
    plain, corrected = size_errors(block_plain, truth), size_errors(block_depth, truth)
    distance = float(rebuild_geometry(block_plain, layout, IMAGE_SIZE).pose[1][2, 0])
    print(f"  distance de l’appareil à la feuille : {distance:.0f} mm, erreur attendue sans correction d/(D-d) : {30 / (distance - 30):+.2%}")
    print(f"  sans profondeur : largeur {plain[0]:+.2%}, hauteur {plain[1]:+.2%}")
    check.require("sans profondeur : la taille est trop grande de plus de 1 % (la mesure a besoin de la profondeur)", plain.min() > 0.01)
    check("avec profondeur de 30 mm : largeur", corrected[0], SIZE_TOLERANCE)
    check("avec profondeur de 30 mm : hauteur", corrected[1], SIZE_TOLERANCE)
    # The generator measures again from the stored block: the depth stays in the settings.
    measured, uncertainty, _ = measure_work(block_depth, layout, crop, IMAGE_SIZE)
    check("le générateur retrouve la même taille", measured[0] / block_depth["taille_mesuree_cm"][0] - 1, 0.001)
    # Refresh of an entry: the depth stays in the settings and the sheet is measured again.
    series = FOLDER / "catalogue" / "essai"
    series.mkdir(parents=True, exist_ok=True)
    settings = {
        "source": path.name, "source_sha256": source_digest(path), "title": scenario["name"], "technique": "huile",
        "series": "essai", "size_cm": [round(value, 1) for value in truth["work_cm"]], "valide": False, "presentation": "image",
        "crop": [[round(float(x), 1), round(float(y), 1)] for x, y in crop], "painted_zone": None,
        "white_reference": {"mode": "aucune", "strength": 1}, "calibration": block_depth, "flat_field": None, "black_point": 0,
        "white_point": 255, "rotation": 0, "notes": [],
    }
    settings_path = series / f"{scenario['name']}.yaml"
    save_settings(settings_path, settings)
    proposer.refresh(settings_path, FOLDER / "sources", catalogue)
    refreshed = load_settings(settings_path)["calibration"]
    errors = np.array(refreshed["taille_mesuree_cm"]) / np.array(truth["work_cm"]) - 1
    check.require("--mettre-a-jour garde profondeur_millimetres", refreshed["profondeur_millimetres"] == 30.0, str(refreshed["profondeur_millimetres"]))
    check("--mettre-a-jour : taille mesurée avec la profondeur", float(np.max(np.abs(errors))), SIZE_TOLERANCE)
    prepared = prepare(settings_path, FOLDER / "sources", catalogue)
    check.require("le générateur ne signale aucune différence de taille avec size_cm", not any("taille" in warning.lower() for warning in prepared.warnings),
                  "; ".join(prepared.warnings))
    # Without a focal length, the camera distance is unknown: the depth is ignored and the function says so.
    bare = dict(scenario, name="a4-face-avant-sans-focale", focal35=None)
    save_photograph(render_scene(bare, painting, layout)[0], bare, profile)
    original = load_source(FOLDER / "sources" / "a4-face-avant-sans-focale.jpg")
    block_bare, warnings = calibrate(original, detect_sheet(original, layout), crop, catalogue, layout=layout, depth=30.0)
    check.require("sans focale : la profondeur est ignorée et signalée une fois",
                  sum("profondeur_millimetres est ignorée" in warning for warning in warnings) == 1
                  and block_bare["profondeur_millimetres"] == 0.0)
    manual = dict(block_bare, profondeur_millimetres=30.0)
    _, _, warnings = measure_work(manual, layout, crop, IMAGE_SIZE)
    check.require("sans focale : la profondeur manuelle est signalée", any("profondeur_millimetres est ignorée" in warning for warning in warnings))
    _, _, warnings = measure_work(block_bare, layout, crop, IMAGE_SIZE)
    check.require("sans focale : aucune alerte pour une profondeur nulle", all("profondeur_millimetres" not in warning for warning in warnings))


def check_large(painting, layout, catalogue, profile, check):
    """A work of 150 x 80 cm next to one A4 sheet, with 4 and 3 markers, with and without a focal length."""
    base = {"variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.12, 1.0, 0.88), "profile": "srgb", "format": "jpg",
            "pose": (6, 3, 1.0), "work": (1500.0, 800.0), "sheet_position": "middle", "resolution": 2}
    for markers, hidden, seed in ((4, [], 21), (3, [3], 22)):
        scenario = dict(base, name=f"a4-grande-{markers}-marqueurs", hidden=hidden, seed=seed)
        with check.scenario(scenario["name"]):
            print(f"\n{scenario['name']} (œuvre de 150 x 80 cm, feuille A4 au milieu d’un grand côté, {markers} marqueurs)")
            pixels, truth, _ = photograph(scenario, painting, layout, profile)
            rng = np.random.default_rng(seed + 100)
            crop = truth["work_corners"] + rng.uniform(-1, 1, (4, 2))
            for focal in (None, FOCAL_35MM):
                variant = dict(scenario, name=f"{scenario['name']}-{'focale' if focal else 'sans-focale'}", focal35=focal)
                path = save_photograph(pixels, variant, profile)
                original = load_source(path)
                sheet = detect_sheet(original, layout)
                block, warnings = calibrate(original, sheet, crop, catalogue, layout=layout)
                errors = size_errors(block, truth)
                label = f"{markers} marqueurs, {'avec' if focal else 'sans'} focale ({sheet.mode})"
                if errors is None:
                    print(f"  {label} : aucune taille enregistrée. {warnings[-1][:150]}")
                else:
                    print(f"  {label} : erreur {errors[0]:+.2%} × {errors[1]:+.2%}, incertitude {block['incertitude_taille_pourcent']:.2f} %")
                if markers == 3 and not focal:
                    check.require(f"{label} : aucune taille enregistrée, avec la raison",
                                  errors is None and any("n’est pas mesurée" in warning for warning in warnings))
                elif focal:
                    check.require(f"{label} : taille enregistrée", errors is not None)
                    check(f"{label} : erreur maximale", float(np.max(np.abs(errors))), SIZE_TOLERANCE)
                else:
                    check.require(f"{label} : taille enregistrée", errors is not None)
                    limit = 2 * block["incertitude_taille_pourcent"] / 100
                    check(f"{label} : erreur maximale (deux écarts-types)", float(np.max(np.abs(errors))), limit)
            del pixels


def check_dark_card(painting, layout, catalogue, profile, check, shadow=False):
    """Check that the level of a black card or a grey card in shadow prevents an exposure correction."""
    label = "carte grise dans l’ombre" if shadow else "carte noire"
    scenario = {
        "name": "a4-carte-grise-ombre" if shadow else "a4-carte-noire",
        "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.10, 1.0, 0.90),
        "profile": "srgb", "format": "jpg", "pose": (4, 3, 0.5), "seed": 42 if shadow else 41,
        "card_reflectance": CARD_REFLECTANCE if shadow else 0.03,
        "card_illumination": 0.25 if shadow else 1.0,
    }
    print(f"\n{scenario['name']} ({label})")
    pixels, _, path = photograph(scenario, painting, layout, profile)
    del pixels
    original = load_source(path)
    sheet = detect_sheet(original, layout)
    measure = measure_reference(original, sheet, layout, "carte-grise")
    print(f"  surface grise : {measure['area_mm2']:.0f} mm², rapport carte/papier : {measure['level']:.3f}")
    _, warnings = calibrate(original, sheet, None, catalogue, layout=layout)
    warning = next((warning for warning in warnings if "fois aussi claire que le papier" in warning), "")
    check.require(f"{label} : avertissement sur le rapport carte/papier", bool(warning), warning)
    try:
        calibrate(original, sheet, None, catalogue, exposure=True, layout=layout)
        check.require(f"{label} avec --exposition : arrêt", False, "aucune erreur")
    except ValueError as error:
        check.require(f"{label} avec --exposition : arrêt",
                      "--exposition" in str(error) and "fois aussi claire que le papier" in str(error))


def check_watercolour(painting, layout, catalogue, profile, check):
    """A watercolour with the sheet in the frame: the sheet is hidden from the crop, the size is measured, the paper target stays."""
    root = FOLDER / "sources"
    def linear_colour(colour):
        srgb = np.array(colour, dtype=np.float64) / 255
        return np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)

    neutral_card = linear_colour((118, 118, 118))
    nominal = (("cible catalogue, bleu -3.8 %", (246, 244, 240), False),
               ("ivoire, bleu -12.3 %", (250, 246, 232), True),
               ("papier bleuté, bleu +3.0 %", (242, 244, 247), False),
               ("papier crème, bleu -26.3 %", (238, 226, 198), True),
               ("bleu fort, bleu +18.6 %", (235, 235, 255), True),
               ("bleu juste sous la limite, bleu +9.90 %", (239, 239, 250), False),
               ("rouge fort, rouge +15.4 %", (255, 235, 235), True))
    for label, colour, should_warn in nominal:
        warning = paper_card_warning(linear_colour(colour), neutral_card)
        check.require(f"chromatisme nominal : {label}", bool(warning) == should_warn, warning or "aucun avertissement")
    for name, label, paper, tinted in (
        ("ivoire", "papier ivoire", (250, 246, 232), True),
        ("creme", "papier crème", (238, 226, 198), True),
        ("blanche", "papier blanc", (244, 242, 238), False),
        ("bleutee", "papier légèrement bleuté", (242, 244, 247), False),
    ):
        slug = f"a4-aquarelle-{name}"
        with check.scenario(slug):
            scenario = {"name": slug, "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.14, 1.0, 0.86),
                        "profile": "srgb", "format": "jpg", "pose": (5, 3, 1.0), "seed": 51 if tinted else 52}
            print(f"\n{scenario['name']} (aquarelle sur {label}, feuille dans l’image)")
            work = watercolour_image(painting, paper)
            pixels, truth = render_scene(scenario, work, layout)
            path = save_photograph(pixels, scenario, profile)
            del pixels
            options = proposer.Options(exposure=True)
            proposal, _, _, _, _, _, warnings = proposer.propose(path.name, "aquarelle", "essai", slug, root, catalogue, options)
            check.require("aquarelle : --exposition est signalée comme ignorée",
                          any("--exposition est réservée aux huiles" in warning for warning in warnings))
            found = "Vérifier le cadrage" in proposal["notes"][0]
            print(f"  proposition : cadrage {'trouvé' if found else 'non trouvé'}, mode du blanc {proposal['white_reference']['mode']}, "
                  f"taille mesurée {proposal['calibration']['taille_mesuree_cm']} ± {proposal['calibration']['incertitude_taille_pourcent']} %")
            check.require("aquarelle : la feuille est détectée", proposal["calibration"]["disposition"] == "a4")
            check.require("aquarelle : la carte ne change pas la couleur (mode papier, aucune exposition)",
                          proposal["white_reference"]["mode"] in ("papier", "aucune") and not proposal["calibration"]["exposition"])
            # The artist sets the crop on the paper when the proposal finds none.
            proposal["crop"] = [[round(float(x), 1), round(float(y), 1)] for x, y in truth["work_corners"]]
            proposal["size_cm"] = [round(value, 1) for value in truth["work_cm"]]
            original = load_source(path)
            proposal.update(proposer.analysis(proposal, original, catalogue)[0])
            proposal["calibration"], warnings = calibrate(original, detect_sheet(original, layout), np.array(proposal["crop"], float), catalogue,
                                                          layout=layout, oil=False)
            errors = size_errors(proposal["calibration"], truth)
            check("aquarelle : largeur", errors[0], SIZE_TOLERANCE)
            check("aquarelle : hauteur", errors[1], SIZE_TOLERANCE)
            settings_path = FOLDER / "catalogue" / "essai" / f"{slug}.yaml"
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            save_settings(settings_path, proposal)
            load_settings(settings_path)
            prepared = prepare(settings_path, root, catalogue)
            pixels, report = correct(prepared, catalogue)
            probe = revue.paper_probe(pixels)
            target = np.array(catalogue["paper_target"], float)
            error = float(np.max(np.abs(probe.mean(axis=0) / target - 1))) if len(probe) else 1.0
            check(f"aquarelle : le papier atteint la cible du catalogue ({len(probe)} coins)", error, COLOUR_TOLERANCE)
            flagged = any("teinté" in warning for warning in report["warnings"])
            check.require("aquarelle : la carte grise contredit le papier teinté" if tinted else "aquarelle : la carte grise s’accorde avec le papier blanc",
                          flagged == tinted, "; ".join(warning[:70] for warning in report["warnings"]))
            # Refresh of the entry keeps the paper mode and measures the sheet again.
            proposer.refresh(settings_path, root, catalogue)
            refreshed = load_settings(settings_path)
            check.require("aquarelle : --mettre-a-jour garde le mode papier et la taille mesurée",
                          refreshed["white_reference"]["mode"] == "papier" and bool(refreshed["calibration"]["taille_mesuree_cm"]))
            # A crop that contains the sheet is refused, as for an oil painting.
            wide = dict(proposal, crop=[[0, 0], [IMAGE_SIZE[0] - 1, 0], [IMAGE_SIZE[0] - 1, IMAGE_SIZE[1] - 1], [0, IMAGE_SIZE[1] - 1]])
            save_settings(settings_path, wide)
            try:
                prepare(settings_path, root, catalogue)
                check.require("aquarelle : un cadrage qui contient la feuille est refusé", False, "aucune erreur")
            except ValueError as error:
                check.require("aquarelle : un cadrage qui contient la feuille est refusé", "contient la feuille" in str(error))
            # The sheet never reaches the paper estimate of the proposal: with the sheet in the crop, no estimate is made.
            contaminated = proposer.analysis(wide, original, catalogue, True)
            check.require("aquarelle : aucune estimation du papier avec la feuille dans le cadrage", contaminated[1] is None)


def check_tone_curve(painting, layout, catalogue, profile, check):
    """A tone curve that one gain cannot cancel: the paper and the ink keep a cast and the warning fires when it is strong."""
    for label, curve, strong in (("forte", (0.94, 1.0, 1.06), True), ("très faible", (0.995, 1.0, 1.005), False)):
        scenario = {"name": f"a4-courbe-{'forte' if strong else 'faible'}", "variant": "a4", "card": "calibrite-gray-balance-mini",
                    "cast": (1.10, 1.0, 0.90), "profile": "srgb", "format": "jpg", "pose": (4, 3, 0.5), "seed": 61 if strong else 62,
                    "curve": curve}
        with check.scenario(scenario["name"]):
            print(f"\n{scenario['name']} (courbe de tons {label} : exposants {curve})")
            pixels, truth, path = photograph(scenario, painting, layout, profile)
            del pixels
            original = load_source(path)
            sheet = detect_sheet(original, layout)
            block, warnings = calibrate(original, sheet, None, catalogue, layout=layout)
            residual = neutrality(original, sheet, sheet.plan["references"]["carte-grise"], white_balance_gains(np.array(block["couleur_carte"])))
            print(f"  papier après les gains (rouge, vert, bleu) : {np.round(residual['paper'], 3).tolist()}, encre : {np.round(residual['ink'], 3).tolist()}")
            fired = any("n’est pas neutre" in warning for warning in warnings)
            check.require("courbe forte : l’avertissement de neutralité se déclenche" if strong else "courbe très faible : aucun avertissement de neutralité",
                          fired == strong)


def check_gamut(check):
    """A colour outside sRGB (a saturated Display P3 red) keeps its value in linear light, so that a gain acts before the clipping."""
    print("\ngamme de couleurs : rouge Display P3 saturé")
    pixels = np.zeros((40, 40, 3), np.uint8)
    pixels[:, :20] = [255, 0, 0]
    pixels[:, 20:] = [128, 128, 128]
    image = pyvips.Image.new_from_array(pixels, interpretation="srgb")
    image.set_type(pyvips.GValue.blob_type, "icc-profile-data", display_p3_profile())
    linear = to_linear(image).numpy()
    clipped = decode(to_srgb(image).numpy())
    print(f"  rouge P3 en lumière linéaire sRGB : {np.round(linear[0, 0], 3).tolist()} ; après écrêtage en sRGB 8 bits : {np.round(clipped[0, 0], 3).tolist()}")
    check.require("le rouge P3 dépasse 1 en lumière linéaire, sans écrêtage", linear[0, 0, 0] > 1.1 and linear[0, 0, 1] < 0)
    check("le gris de 128 est le même dans les deux conversions", float(np.abs(linear[0, 30] - clipped[0, 30]).max()), 0.002, "")
    # A gain below 1 on the red channel brings the colour back inside the gamut only when nothing clipped it before.
    gain = np.array([0.85, 1.0, 1.0])
    check.require("un gain de 0,85 sur le rouge ramène le rouge P3 à 1,04 sans écrêtage préalable",
                  abs(float((linear[0, 0] * gain)[0]) - 1.04) < 0.02 and float((clipped[0, 0] * gain)[0]) < 0.9)


def check_pose_fallback(layout, check):
    """A focal length that does not agree with the markers (a recropped photograph) falls back to the homography."""
    print("\nfocale incohérente")
    scenario = {"variant": "a4", "pose": (12, 8, 2.0)}
    intrinsics, rotation, translation, _ = camera((320, 480), (640, 960), scenario["pose"])
    markers = {marker["identifier"]: marker for marker in layout["variants"]["a4"]["markers"]}
    observed = {}
    for identifier, marker in markers.items():
        left, top = marker["position_mm"]
        size = marker["size_mm"]
        mm = [[left, top], [left + size, top], [left + size, top + size], [left, top + size]]
        observed[identifier] = project(plane_matrix(intrinsics, rotation, translation), mm)
    for factor, expected in ((1.0, "pose"), (1.01, "pose"), (3.0, "homographie")):
        camera_matrix = intrinsics.copy()
        camera_matrix[0, 0] = camera_matrix[1, 1] = FOCAL * factor
        fit = fit_geometry(layout, "a4", observed, camera_matrix)
        print(f"  focale × {factor} : {fit['mode']}, résidu {fit['residual']:.2f} mm")
        check.require(f"focale × {factor} : {expected}", fit["mode"] == expected)


def check_errors(painting, layout, catalogue, relative, check):
    """Check the clear errors (missing card, two markers, no sheet) and an old photograph without a sheet."""
    print("\nerreurs attendues")
    scenario = dict(SCENARIOS[0], name="erreur-sans-carte", card="calibrite-gray-balance-mini")
    pixels, truth = render_scene(scenario, painting, layout)
    # Missing card: repaint the frame as blank paper by rendering the scene, then removing the card region.
    quad = np.round(project(truth["sheet_to_image"], [[38, 120], [172, 120], [172, 224], [38, 224]])).astype(np.int32)
    inner = np.zeros(pixels.shape[:2], np.uint8)
    cv2.fillConvexPoly(inner, quad, 1)
    inner = cv2.erode(inner, np.ones((25, 25), np.uint8)).astype(bool)
    paper_quad = np.round(project(truth["sheet_to_image"], [[148, 230], [196, 230], [196, 246], [148, 246]])).astype(np.int32)
    paper_mask = np.zeros(pixels.shape[:2], np.uint8)
    cv2.fillConvexPoly(paper_mask, paper_quad, 1)
    paper = np.median(pixels[paper_mask.astype(bool)], axis=0).astype(np.uint8)
    pixels[inner] = paper
    image = pyvips.Image.new_from_array(np.ascontiguousarray(pixels), interpretation="srgb")
    FOLDER.mkdir(parents=True, exist_ok=True)
    target = FOLDER / "sources" / "erreur-sans-carte.jpg"
    image.jpegsave(str(target), Q=92)
    original = load_source(target)
    sheet = detect_sheet(original, layout)
    try:
        calibrate(original, sheet, None, catalogue, layout=layout)
        check.require("carte absente : erreur claire", False, "aucune erreur")
    except ValueError as error:
        check.require("carte absente : erreur claire", "carte grise n’est pas visible" in str(error), str(error)[:90])
    # Two markers only: paint over two markers with the colour of the paper.
    pixels, truth = render_scene(scenario, painting, layout)
    for identifier in (2, 3):
        marker = next(item for item in layout["variants"]["a4"]["markers"] if item["identifier"] == identifier)
        left, top = marker["position_mm"]
        size = marker["size_mm"]
        quad = np.round(project(truth["sheet_to_image"], [[left - 4, top - 4], [left + size + 4, top - 4], [left + size + 4, top + size + 4],
                                                            [left - 4, top + size + 4]])).astype(np.int32)
        cv2.fillConvexPoly(pixels, quad, [int(value) for value in paper])
    target = FOLDER / "sources" / "erreur-deux-marqueurs.jpg"
    pyvips.Image.new_from_array(np.ascontiguousarray(pixels), interpretation="srgb").jpegsave(str(target), Q=92)
    try:
        detect_sheet(load_source(target), layout)
        check.require("deux marqueurs : erreur claire", False, "aucune erreur")
    except ValueError as error:
        check.require("deux marqueurs : erreur claire", "au moins 3" in str(error), str(error)[:90])
    # Two copies of the sheet: the same markers appear twice, and every scale of the detection sees it.
    twice = dict(scenario, name="erreur-deux-feuilles", second_sheet=True, seed=7)
    pixels, _ = render_scene(twice, painting, layout)
    target = FOLDER / "sources" / "erreur-deux-feuilles.jpg"
    pyvips.Image.new_from_array(np.ascontiguousarray(pixels), interpretation="srgb").jpegsave(str(target), Q=92)
    try:
        detect_sheet(load_source(target), layout)
        check.require("deux feuilles : erreur claire", False, "aucune erreur")
    except ValueError as error:
        check.require("deux feuilles : erreur claire", "plusieurs fois" in str(error), str(error)[:90])
    # No sheet: the wall alone.
    blank = np.full((1500, 2000, 3), 128, np.uint8)
    target = FOLDER / "sources" / "sans-feuille.jpg"
    pyvips.Image.new_from_array(blank, interpretation="srgb").jpegsave(str(target), Q=92)
    check.require("sans feuille : aucune détection", detect_sheet(load_source(target), layout) is None)
    # An old photograph of the catalogue has no sheet: the proposal stays the one of the variants.
    if relative:
        old = proposer.propose(relative, "huile", "essai", "Ancienne photographie", source_root(), catalogue)[0]
        check.require("ancienne photographie : aucune calibration", "calibration" not in old and old["white_reference"]["mode"] == "variante")
    # Size comparison: a difference above 3 % raises a warning.
    check.require("taille déclarée : écart de 5 % signalé", compare_sizes([150.0, 80.0], [157.5, 80.0]) is not None)
    check.require("taille déclarée : écart de 2 % accepté", compare_sizes([150.0, 80.0], [153.0, 80.0]) is None)
    check.require("taille déclarée : écart de 3,5 % accepté avec une incertitude de 2 %", compare_sizes([150.0, 80.0], [155.4, 80.0], 0.02) is None)


SPECIAL = {
    "profondeur": check_depth, "grande-oeuvre": check_large, "carte-noire": check_dark_card,
    "carte-grise-ombre": partial(check_dark_card, shadow=True),
    "aquarelle": check_watercolour, "courbe-de-tons": check_tone_curve,
}


def main():
    parser = argparse.ArgumentParser(description="Vérifie la calibration sur des photographies synthétiques (dans ~/.cache/guenola-sahut-scratch/calibration/).")
    parser.add_argument("--scenario", action="append", help="Nom d’un scénario ou d’une vérification spéciale ("
                        + ", ".join(list(SPECIAL) + ["gamme", "focale", "erreurs"]) + "). Par défaut, tous.")
    arguments = parser.parse_args()
    layout, catalogue = load_layout(), load_catalogue()
    painting, origin, relative = painting_image()
    print(f"œuvre de la scène : {origin} ({painting.shape[1]} × {painting.shape[0]} pixels)")
    profile = display_p3_profile()
    check = Check()
    chosen = arguments.scenario
    for scenario in SCENARIOS:
        if chosen and scenario["name"] not in chosen:
            continue
        with check.scenario(scenario["name"]):
            check_scenario(scenario, painting, layout, catalogue, profile, check)
    for name, function in SPECIAL.items():
        if not chosen or name in chosen:
            with check.scenario(name):
                function(painting, layout, catalogue, profile, check)
    if not chosen or "gamme" in chosen:
        with check.scenario("gamme"):
            check_gamut(check)
    if not chosen or "focale" in chosen:
        with check.scenario("focale"):
            check_pose_fallback(layout, check)
    if not chosen or "erreurs" in chosen:
        with check.scenario("erreurs"):
            check_errors(painting, layout, catalogue, relative, check)
    print(f"\n{'Tout est conforme.' if not check.failures else str(check.failures) + ' vérification(s) en échec.'}")
    sys.exit(1 if check.failures else 0)


if __name__ == "__main__":
    main()
