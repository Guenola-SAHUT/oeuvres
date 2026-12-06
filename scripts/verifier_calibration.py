"""Check the calibration pipeline on synthetic photographs. No real photograph is needed.

    uv run --locked python scripts/verifier_calibration.py

The script builds a wall, an existing catalogue image (the artwork), the printed sheet (rendered
from the SVG file of the generator) and a grey card in one plane. It photographs the plane with a
pinhole camera at a known pose, under a known colour cast, with sensor noise, a specular
highlight on the card and JPEG compression. It then checks that the pipeline recovers:

- the sheet position and the scale (within 1 %),
- the white balance gains (within 2 %),
- the size of the work (within 1 %),
- the colours of the work after the correction (within 2 %).

It also checks the errors: a missing card, a sheet with only two visible markers, no sheet.
Every synthetic image goes to ~/.cache/guenola-sahut-scratch/calibration/, never to the repository.
The command exits with a non-zero status when a check fails.
"""

import argparse
import struct
import subprocess
import sys
import time

from calibration import calibrate, compare_sizes, detect_sheet, load_layout, project, sheet_scale, white_balance_gains
from commun import (
    SCRATCH, catalogue_files, cv2, load_catalogue, load_settings, load_source, np, pyvips, read_yaml, save_settings,
    source_digest, source_path, source_root, thumbnail,
)
from correction import LUMINANCE, decode, encode, linear_level
from feuille_calibration import build_page
from generer import correct, prepare
import proposer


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
SRGB_PRIMARIES = ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))
P3_PRIMARIES = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))
D65 = (0.3127, 0.3290)

SCENARIOS = [
    {"name": "a4-calibrite-srgb", "variant": "a4", "card": "calibrite-gray-balance-mini", "cast": (1.20, 1.00, 0.80),
     "profile": "srgb", "format": "jpg", "pose": (7, 4, 1.5), "seed": 1},
    {"name": "a4-caruba-p3", "variant": "a4", "card": "caruba-charte-de-gris", "cast": (0.86, 1.00, 1.22),
     "profile": "p3", "format": "jpg", "pose": (-9, 3, -2.0), "seed": 2},
    {"name": "bande-calibrite-srgb", "variant": "bande", "card": "calibrite-gray-balance-mini", "cast": (1.10, 1.00, 0.88),
     "profile": "srgb", "format": "jpg", "pose": (5, -5, 1.0), "seed": 3},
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


def chromaticity_matrix(primaries, white=D65):
    """Return the matrix from linear RGB to XYZ for primaries and a white point given as xy."""
    columns = np.array([[x / y, 1.0, (1 - x - y) / y] for x, y in primaries]).T
    white_xyz = np.array([white[0] / white[1], 1.0, (1 - white[0] - white[1]) / white[1]])
    return columns * np.linalg.solve(columns, white_xyz)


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


def render_sheet(variant, layout):
    """Render the printed sheet from its SVG file as a coverage array from 0 (ink) to 1 (paper).

    The page of the strip variant holds two strips: the function keeps the first one.
    """
    page = build_page(variant, layout)
    width, height = layout["variants"][variant]["sheet_mm"]
    size = (round(width * PLANE_RESOLUTION), round(height * PLANE_RESOLUTION))
    page_size = (round(page.width * PLANE_RESOLUTION), round(page.height * PLANE_RESOLUTION))
    # Give the SVG root a size in pixels. The viewBox in millimetres then maps exactly onto it.
    svg = page.svg().replace(f'width="{page.width}mm" height="{page.height}mm"', f'width="{page_size[0]}" height="{page_size[1]}"', 1)
    image = pyvips.Image.new_from_buffer(svg.encode("utf-8"), "")
    assert (image.width, image.height) == page_size, (image.width, image.height, page_size)
    grey = image.flatten(background=[255]).colourspace("b-w").numpy()[:size[1], :size[0]]
    return grey.astype(np.float32) / 255


def card_layer(shape, corners_px, rng, specular):
    """Return the reflectance and the coverage of a matte grey card, as full-plane arrays."""
    height, width = shape
    coverage = np.zeros((height, width), np.float32)
    cv2.fillConvexPoly(coverage, np.rint(np.array(corners_px) * 16).astype(np.int32), 1.0, lineType=cv2.LINE_AA, shift=4)
    grain = cv2.GaussianBlur(rng.normal(1.0, 0.03, shape).astype(np.float32), (0, 0), 0.7)
    low = cv2.GaussianBlur(rng.normal(1.0, 0.02, (height // 40 + 2, width // 40 + 2)).astype(np.float32), (0, 0), 2)
    low = cv2.resize(low, (width, height), interpolation=cv2.INTER_CUBIC)
    reflectance = CARD_REFLECTANCE * grain * low
    if specular is not None:
        rows, columns = np.mgrid[0:height, 0:width].astype(np.float32)
        centre, sigma = specular
        reflectance = reflectance * (1 + 0.5 * np.exp(-((columns - centre[0]) ** 2 + (rows - centre[1]) ** 2) / (2 * sigma ** 2)))
    return reflectance, coverage


def camera(plane_centre, plane_size, pose):
    """Return the matrix from plane millimetres to image pixels for a pinhole camera.

    The pose holds the yaw, the pitch and the roll in degrees. The distance fills the frame.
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
    return intrinsics @ np.column_stack([rotation[:, 0], rotation[:, 1], translation])


def render_scene(scenario, painting, layout):
    """Return the 8-bit image of the scene and its truth: the matrices, the size and the gains."""
    variant = layout["variants"][scenario["variant"]]
    sheet_width, sheet_height = variant["sheet_mm"]
    rng = np.random.default_rng(scenario["seed"])
    aspect = painting.shape[1] / painting.shape[0]
    work_height = 780.0 if scenario["variant"] == "a4" else 200.0
    work_width = round(work_height * aspect * PLANE_RESOLUTION) / PLANE_RESOLUTION
    work_left, work_top = 90.0, 90.0
    if scenario["variant"] == "a4":
        wall = (work_left + work_width + 210 + 90, work_top + max(work_height, 297) + 90)
    else:
        wall = (work_left + max(work_width, 297) + 90, work_top + work_height + 105 + 90)
    wall = (round(wall[0]), round(wall[1]))
    if scenario["variant"] == "a4":
        origin = (work_left + work_width, work_top)
    else:
        origin = (work_left, work_top + work_height)
    scale = PLANE_RESOLUTION
    shape = (round(wall[1] * scale), round(wall[0] * scale))
    plane = np.full(shape + (3,), 0.50, np.float32)
    plane *= cv2.GaussianBlur(rng.normal(1.0, 0.04, shape).astype(np.float32), (0, 0), 1.5)[..., None]
    left, top = round(work_left * scale), round(work_top * scale)
    work_px = (round(work_width * scale), round(work_height * scale))
    plane[top:top + work_px[1], left:left + work_px[0]] = 0.9 * decode(cv2.resize(painting, work_px, interpolation=cv2.INTER_AREA))
    paper = render_sheet(scenario["variant"], layout)
    sheet_left, sheet_top = round(origin[0] * scale), round(origin[1] * scale)
    reflectance = INK_REFLECTANCE + (PAPER_REFLECTANCE - INK_REFLECTANCE) * paper
    plane[sheet_top:sheet_top + paper.shape[0], sheet_left:sheet_left + paper.shape[1]] = reflectance[..., None]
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
    rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    half = np.array([card_width / 2, card_height / 2])
    corners_mm = [centre + rotation @ (half * sign) for sign in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    corners_px = [((origin[0] + x) * scale, (origin[1] + y) * scale) for x, y in corners_mm]
    specular = ((origin[0] + centre[0] + 0.25 * card_width) * scale, (origin[1] + centre[1] - 0.2 * card_height) * scale), 3.0 * scale
    card, coverage = card_layer(shape, corners_px, rng, specular)
    plane = plane * (1 - coverage[..., None]) + card[..., None] * coverage[..., None]
    # Light: one colour cast, and a smooth neutral falloff from the lamps.
    rows, columns = np.mgrid[0:shape[0], 0:shape[1]].astype(np.float32)
    falloff = 1 - 0.10 * (((columns / scale - wall[0] * 0.6) ** 2 + (rows / scale - wall[1] * 0.3) ** 2) / 1100.0 ** 2)
    plane *= (falloff * EXPOSURE)[..., None] * np.array(scenario["cast"], np.float32)
    del rows, columns, falloff, coverage, card
    plane_to_image = camera((wall[0] / 2, wall[1] / 2), wall, scenario["pose"])
    pixel_to_millimetre = np.array([[1 / scale, 0, 0.5 / scale], [0, 1 / scale, 0.5 / scale], [0, 0, 1]])
    image = cv2.warpPerspective(plane, plane_to_image @ pixel_to_millimetre, IMAGE_SIZE, flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_REPLICATE)
    del plane
    image = np.maximum(image + rng.normal(0, 1, image.shape).astype(np.float32) * (0.003 + 0.012 * np.sqrt(np.maximum(image, 0))), 0)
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
        "sheet_to_image": plane_to_image @ sheet_to_plane, "work_corners": project(plane_to_image, work_mm),
        "work_cm": [work_width / 10, work_height / 10], "gains": (cast @ LUMINANCE) / cast, "sheet_mm": variant["sheet_mm"],
    }
    return pixels, truth


def save_photograph(pixels, scenario, profile):
    """Write the photograph as the camera would: JPEG, or HEIC through ImageMagick. Return the path."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "sources").mkdir(exist_ok=True)
    target = FOLDER / "sources" / f"{scenario['name']}.{scenario['format']}"
    image = pyvips.Image.new_from_array(np.ascontiguousarray(pixels), interpretation="srgb")
    if scenario["format"] == "jpg":
        if scenario["profile"] == "p3":
            image.set_type(pyvips.GValue.blob_type, "icc-profile-data", profile)
        image.jpegsave(str(target), Q=92, strip=False)
        return target
    staging, icc = FOLDER / f"{scenario['name']}.png", FOLDER / "display-p3.icc"
    cv2.imwrite(str(staging), cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR))
    icc.write_bytes(profile)
    subprocess.run(["magick", str(staging), "-profile", str(icc), "-quality", "92", str(target)], check=True)
    staging.unlink()
    return target


def check_scenario(scenario, painting, layout, catalogue, profile, check):
    print(f"\n{scenario['name']} ({scenario['variant']}, carte {scenario['card']}, dominante {scenario['cast']}, profil {scenario['profile']}, {scenario['format']})")
    started = time.time()
    pixels, truth = render_scene(scenario, painting, layout)
    path = save_photograph(pixels, scenario, profile)
    del pixels
    print(f"  photographie : {path} ({path.stat().st_size / 1e6:.1f} Mo, rendu en {time.time() - started:.0f} s)")
    original = load_source(path)
    sheet = detect_sheet(original, layout)
    check.require("feuille détectée", sheet is not None and sheet.variant == scenario["variant"],
                  f"{sheet.variant if sheet else 'aucune'}, marqueurs {sheet.identifiers if sheet else []}")
    if sheet is None:
        return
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
    size = np.array(block["taille_mesuree_cm"])
    check("largeur de l’œuvre", size[0] / truth["work_cm"][0] - 1, SIZE_TOLERANCE)
    check("hauteur de l’œuvre", size[1] / truth["work_cm"][1] - 1, SIZE_TOLERANCE)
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
    corrected, report = correct(prepared, catalogue)
    before = decode(prepared.pixels).reshape(-1, 3).mean(axis=0)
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
    # Automatic proposal: crop next to the sheet, calibration filled, no sheet in the crop.
    proposal = proposer.propose(f"{name}.{scenario['format']}", "huile", "essai", name, root, catalogue)[0]
    block_automatic = proposal["calibration"]
    difference = float(np.max(np.abs(np.array(block_automatic["gains"]) / np.array(block["gains"]) - 1)))
    check("proposition : mêmes gains", difference, 0.002)
    check.require("proposition : la variante est inutile", proposal["white_reference"]["mode"] == "aucune")
    if "Vérifier le cadrage" in proposal["notes"][0]:
        automatic = np.array(proposal["crop"], dtype=float)
        distance = float(np.max(np.linalg.norm(automatic - truth["work_corners"], axis=1)))
        print(f"  cadrage automatique trouvé, écart maximal {distance:.1f} pixels")
        measured = block_automatic["taille_mesuree_cm"]
        check("proposition : largeur", measured[0] / truth["work_cm"][0] - 1, 0.02)
        check("proposition : hauteur", measured[1] / truth["work_cm"][1] - 1, 0.02)
    else:
        print("  cadrage automatique non trouvé : la proposition garde toute la photographie et demande de régler crop")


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


def main():
    parser = argparse.ArgumentParser(description="Vérifie la calibration sur des photographies synthétiques (dans ~/.cache/guenola-sahut-scratch/calibration/).")
    parser.add_argument("--scenario", action="append", help="Nom d’un scénario à exécuter. Par défaut, tous.")
    arguments = parser.parse_args()
    layout, catalogue = load_layout(), load_catalogue()
    painting, origin, relative = painting_image()
    print(f"œuvre de la scène : {origin} ({painting.shape[1]} × {painting.shape[0]} pixels)")
    profile = display_p3_profile()
    check = Check()
    for scenario in SCENARIOS:
        if arguments.scenario and scenario["name"] not in arguments.scenario:
            continue
        if scenario["format"] == "heic" and subprocess.run(["which", "magick"], capture_output=True).returncode:
            print(f"\n{scenario['name']} : ignoré, ImageMagick (magick) est absent.")
            continue
        check_scenario(scenario, painting, layout, catalogue, profile, check)
    if not arguments.scenario:
        check_errors(painting, layout, catalogue, relative, check)
    print(f"\n{'Tout est conforme.' if not check.failures else str(check.failures) + ' vérification(s) en échec.'}")
    sys.exit(1 if check.failures else 0)


if __name__ == "__main__":
    main()
