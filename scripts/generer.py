"""Generate web images (AVIF) from the catalogue.

Every image goes to the scratch review folder. Only a work with `valide: true` also goes
to `images/`. With `--apercu`, other works also go to `apercus/`.
"""

from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from commun import (
    ANALYSIS_SIZE, AVIF_CHROMA, JPEG_SUFFIXES, REPOSITORY, artwork_source, catalogue_files, crop_corners, find_web_image, load_catalogue, load_settings, load_source, np,
    oriented_size, output_path, pyvips, rectangle, scratch_path, selection_parser, source_digest,
    source_root, thumbnail, to_srgb,
)
from calibration import OVERLAP_LIMIT, compare_sizes, load_layout, measure_work, overlap_share, paper_card_warning, white_balance_gains
from correction import LUMINANCE, decode, encode, levels, linear_level, paper_gain, roll_off, variant_gain
from geometrie import FULL_WINDOW, rectify, sheet_size
from metadonnees import with_metadata


PREVIEW_DIRECTORY = REPOSITORY / "apercus"
PREVIEW_SIZE_LIMIT = 2560


@dataclass
class Prepared:
    """A work after the geometry step and before the colour correction.

    The pixels are the output window, as 8-bit sRGB. An oil painting with a calibration has no
    8-bit pixels: it has `linear` instead, the output window in linear light as float32 values
    that the conversion to sRGB did not clip, so that the gains of the grey card act on the true
    colours. The sheet is the whole straightened sheet at the analysis size, or None when the work
    needs no paper estimate. The estimate of the paper uses the sheet, so that it does not depend on the window.
    """
    path: Path
    settings: dict
    source: Path
    pixels: np.ndarray | None
    linear: np.ndarray | None
    sheet: np.ndarray | None
    window: tuple
    margin_pixels: float
    reference: np.ndarray | None
    warnings: list = field(default_factory=list)


def is_card_calibrated(settings):
    """Tell whether the grey card of the calibration sheet gives the colour of the work (oil paintings only)."""
    return bool(settings["calibration"]) and settings["technique"] == "huile"


def painted_window(settings, corners, catalogue):
    """Return the window of the sheet to keep, as fractions, and the margin in output units of the sheet."""
    zone = settings["painted_zone"]
    if zone is None:
        return FULL_WINDOW, 0.0, []
    left, top, right, bottom = zone
    if settings["presentation"] == "image":
        return tuple(zone), 0.0, []
    sheet_width, sheet_height = sheet_size(corners)
    margin = catalogue["paper_margin"] * max((right - left) * sheet_width, (bottom - top) * sheet_height)
    window = (left - margin / sheet_width, top - margin / sheet_height, right + margin / sheet_width, bottom + margin / sheet_height)
    # A side is short when the sheet holds less than the standard margin there. The margin is then not uniform.
    available = (left * sheet_width, top * sheet_height, (1 - right) * sheet_width, (1 - bottom) * sheet_height)
    short = [name for name, space in zip(("gauche", "haut", "droite", "bas"), available) if space < 0.98 * margin]
    warnings = [f"Marge de papier inférieure à la norme ({', '.join(short)}) : la feuille n’offre pas plus de papier, "
                "la marge n’est pas uniforme."] if short else []
    window = tuple(min(1.0, max(0.0, value)) for value in window)
    return window, margin, warnings


def check_calibration_geometry(settings_path, settings, corners, image_size):
    """Stop when the crop contains the calibration sheet. Measure the crop again and return the warnings.

    The size comes from the sheet corners and the current crop on every run, so that a change of
    `crop` never leaves an old measure. A warning says when the size differs from `size_cm` by more
    than 3 % or twice the uncertainty of the measure.
    """
    calibration = settings["calibration"]
    if not calibration:
        return []
    share = overlap_share(corners, calibration["feuille"])
    if share > OVERLAP_LIMIT:
        raise ValueError(f"{settings_path} : le cadrage contient la feuille de calibration ({share:.0%} du cadrage). "
                         "Réglez crop sur les coins de l’œuvre, sans la feuille.")
    measured, uncertainty, warnings = measure_work(calibration, load_layout(), corners, image_size)
    if measured and settings["size_cm"]:
        difference = compare_sizes(measured, settings["size_cm"], uncertainty)
        if difference:
            warnings.append(difference + " Vérifiez le cadrage et la feuille.")
    return warnings


def reference_colour(image, reference):
    left, top, width, height = reference["rectangle"]
    if not (0 <= left < left + width <= image.width and 0 <= top < top + height <= image.height):
        raise ValueError("La référence de blanc doit être dans la source.")
    patch = to_srgb(image.crop(left, top, width, height)).thumbnail_image(128, size="down", no_rotate=True)
    sample = np.median(patch.numpy(), axis=(0, 1))
    if sample.min() <= 0 or sample.max() >= 255:
        raise ValueError("La référence de blanc contient un canal médian saturé.")
    return decode(sample.astype(np.uint8))


def is_identity(settings, window):
    reference = settings["white_reference"]
    flat = settings["flat_field"]
    colour_free = not is_card_calibrated(settings) and (reference["mode"] == "aucune" or (
        reference["mode"] == "variante" and reference["variante"] == "aucune" and not reference.get("gains")))
    return (colour_free and not (flat and flat["strength"] > 0) and settings["black_point"] == 0
            and settings["white_point"] == 255 and not settings["rotation"] and window == FULL_WINDOW)


def prepare(settings_path, root, catalogue):
    settings = load_settings(settings_path)
    source = artwork_source(root, settings)
    if source_digest(source) != settings["source_sha256"]:
        raise ValueError(f"{settings_path} : la source a changé depuis l’ancrage (source_sha256). "
                         "Vérifiez le fichier, puis lancez python scripts/proposer.py --mettre-a-jour.")
    limit = catalogue["size_limit"]
    if not settings["valide"]:
        limit = min(limit, PREVIEW_SIZE_LIMIT)
    original = load_source(source)
    corners = crop_corners(settings["crop"], original.width, original.height)
    window, margin, warnings = painted_window(settings, corners, catalogue)
    warnings.extend(check_calibration_geometry(settings_path, settings, corners, (original.width, original.height)))
    reference = settings["white_reference"]
    colour = reference_colour(original, reference) if reference["mode"] == "zone" else None
    pixels = linear = None
    if is_card_calibrated(settings):
        linear = rectify(original, corners, window, limit, linear=True)
    elif window == FULL_WINDOW and settings["crop"] == rectangle(original.width, original.height):
        pixels = thumbnail(source, limit, original).numpy()
    else:
        pixels = rectify(original, corners, window, limit)
    rotation = settings["rotation"]
    if rotation:
        turn = lambda array: np.ascontiguousarray(np.rot90(array, -rotation // 90))
        pixels, linear = (turn(pixels) if pixels is not None else None), (turn(linear) if linear is not None else None)
    height, width = (pixels if pixels is not None else linear).shape[:2]
    size = settings["size_cm"]
    if size is not None and oriented_size(size, width, height) != list(size):
        raise ValueError(f"{settings_path} : size_cm est dans l’ordre inverse de l’image ({width} × {height} pixels). "
                         f"Écrivez {oriented_size(size, width, height)}.")
    sheet = None
    if reference["mode"] in ("papier", "zone") and not is_identity(settings, window):
        sheet = rectify(original, corners, FULL_WINDOW, ANALYSIS_SIZE)
    return Prepared(settings_path, settings, source, pixels, linear, sheet, window, margin, colour, warnings)


def correct(prepared, catalogue, variant=None, black_point=True):
    """Return the corrected 8-bit pixels and a report of the correction.

    With black_point false, the correction ignores the black point of the settings. The
    review sheet uses it to show the effect of the black point.
    """
    settings = prepared.settings
    report = {"warnings": list(prepared.warnings)}
    black = settings["black_point"] if black_point else 0
    if is_identity(settings, prepared.window) and variant in (None, "aucune") and black == settings["black_point"]:
        return prepared.pixels, report
    source = prepared.linear if prepared.linear is not None else decode(prepared.pixels)
    linear = levels(source, black, settings["white_point"], catalogue["black_floor"])
    reference = settings["white_reference"]
    mode, strength = reference["mode"], reference["strength"]
    flat = settings["flat_field"] or {"strength": 0, "degree": 2, "region": None}
    limit = catalogue["gain_limit"]
    gain = np.ones(3, dtype=np.float32)
    calibration = settings["calibration"]
    if is_card_calibrated(settings):
        # The grey card of the sheet gives the gains. They replace the guess of the variants. The
        # gains come from the card colour after the black point and the white point, since the
        # levels act on the card as on every pixel of the work.
        if calibration.get("couleur_carte"):
            card = levels(np.array(calibration["couleur_carte"], dtype=np.float32), black, settings["white_point"], catalogue["black_floor"])
            level = linear_level(catalogue["card_level"]) if calibration["exposition"] else None
            gain = white_balance_gains(card, level).astype(np.float32)
        else:
            gain = np.array(calibration["gains"], dtype=np.float32)
        report["calibration"] = calibration["carte"]
        if gain.max() > limit:
            report["warnings"].append(f"Gain {gain.max():.2f} supérieur à {limit} : photographie sous-exposée, bruit amplifié.")
    elif mode in ("papier", "zone"):
        target = np.array([linear_level(value) for value in catalogue["paper_target"]], dtype=np.float32)
        turned = settings["rotation"] in (90, 270)
        height, width = prepared.pixels.shape[:2]
        size = (height, width) if turned else (width, height)
        gain, details = paper_gain(decode(prepared.sheet), target, strength, flat["strength"], flat["degree"], prepared.reference,
                                   limit, flat["region"], prepared.window, size)
        if settings["rotation"] and gain.ndim == 3:
            gain = np.ascontiguousarray(np.rot90(gain, -settings["rotation"] // 90))
        report["warnings"].extend(details.pop("warnings"))
        report.update(details)
        if calibration and calibration.get("couleur_carte"):
            # The sheet is in the frame of a watercolour or a sanguine. The paper target stays the
            # correction. The grey card only checks it: it must agree with the paper.
            estimate = details.get("estimate")
            paper = prepared.reference if prepared.reference is not None else (
                estimate["colour"] if estimate is not None and not estimate["clipped"] else None)
            if paper is not None:
                warning = paper_card_warning(paper, calibration["couleur_carte"])
                if warning:
                    report["warnings"].append(warning)
            report["calibration"] = calibration["carte"]
    elif mode == "variante" or variant is not None:
        name = variant or reference["variante"]
        if variant is None and reference.get("gains"):
            gain = np.array(reference["gains"], dtype=np.float32)
        elif name != "aucune":
            gain = variant_gain(linear, catalogue["variants"][name] * (strength if variant is None else 1))
        report["variant"] = name
    linear = linear * gain
    peak = float(np.max(gain))
    # A pixel that the photograph already clipped to white stays white. Only the other pixels count.
    unclipped = prepared.pixels.max(axis=2) < 252 if prepared.pixels is not None else source.max(axis=2) < linear_level(252)
    over = (linear > 1).any(axis=2) & unclipped
    report["clipped"] = float(over.mean())
    if report["clipped"] > 0.005:
        report["warnings"].append(f"{report['clipped']:.1%} des pixels dépassent le blanc après le gain et sont adoucis dans les hautes lumières.")
    if peak > 1 or (prepared.linear is not None and float(linear.max()) > 1):
        linear = roll_off(linear, catalogue["highlight_knee"])
    if mode in ("papier", "zone") and strength >= 0.999:
        # Pixels that the photograph clipped to white carry no colour. They are paper highlights
        # and take the chroma of the paper, so that a clipped corner shows no colour cast. The
        # blend runs after the roll-off. It changes the chroma only: it keeps the luminance of the
        # pixel and never lowers a channel, so that a ramp of neutral greys stays in order in each channel.
        clipped_white = np.clip((decode(prepared.pixels).min(axis=2) - 0.94) / 0.045, 0, 1)[..., None]
        if clipped_white.any():
            paper = target * ((linear @ LUMINANCE) / (target @ LUMINANCE))[..., None]
            linear = np.maximum(linear * (1 - clipped_white) + paper * clipped_white, linear)
    return encode(linear), report


def encode_avif(pixels, catalogue):
    """Encode 8-bit sRGB pixels as an AVIF file, with the metadata of the catalogue.

    The settings come from the catalogue: quality, chroma sampling and effort. The encoder is AV1
    at 8 bits per channel. The effort has little effect on the size and a large effect on the time.
    """
    image = with_metadata(pyvips.Image.new_from_array(pixels, interpretation="srgb"))
    return image.heifsave_buffer(Q=catalogue["avif_quality"], compression="av1", bitdepth=8, effort=catalogue["avif_effort"],
                                 subsample_mode=AVIF_CHROMA[catalogue["avif_chroma"]])


def write_file(destination, data):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".avif", delete=False) as temporary:
        staged = Path(temporary.name)
        temporary.write(data)
    try:
        staged.chmod(0o644)
        staged.replace(destination)
    finally:
        staged.unlink(missing_ok=True)


def generate(settings_path, root, catalogue, *, publish_preview=False, preview_directory=PREVIEW_DIRECTORY, preview_only=False):
    prepared = prepare(settings_path, root, catalogue)
    settings = prepared.settings
    pixels, report = correct(prepared, catalogue)
    data = encode_avif(pixels, catalogue)
    destinations = [scratch_path(settings_path, settings)]
    final = output_path(settings_path, settings)
    preview = preview_directory / final.parent.name / final.name
    if preview_only:
        write_file(preview, data)
        return [preview], report
    if settings["valide"]:
        destinations.append(final)
        stale_jpeg = find_web_image(final, suffixes=JPEG_SUFFIXES)
        if stale_jpeg is not None:
            report["warnings"].append(f"{stale_jpeg} est un ancien format JPEG. Supprimez-le avec git rm {stale_jpeg}.")
    else:
        if existing := find_web_image(final):
            report["warnings"].append(f"{existing} existe pour une œuvre qui n’est pas validée.")
        if publish_preview and not settings["withheld"]:
            destinations.append(preview)
    for destination in destinations:
        write_file(destination, data)
    if settings["valide"]:
        preview.unlink(missing_ok=True)
    return destinations, report


def main():
    parser = selection_parser("Génère les images web à partir des sources et du catalogue.")
    parser.add_argument("--apercu", action="store_true", help="Écrit les versions de travail dans apercus/ pour le site de test.")
    parser.add_argument("--dossier-apercus", type=Path, default=PREVIEW_DIRECTORY,
                        help="Choisit le dossier des versions de travail.")
    parser.add_argument("--versions-de-travail-seulement", action="store_true",
                        help="Écrit les versions de travail des œuvres non validées uniquement.")
    parser.add_argument("--debug", action="store_true", help="Affiche la trace complète en cas d’erreur.")
    arguments = parser.parse_args()
    try:
        root = source_root()
        catalogue = load_catalogue()
        paths = catalogue_files(arguments.settings)
        if not paths:
            raise ValueError("Aucune œuvre dans le catalogue.")
        for path in paths:
            if arguments.versions_de_travail_seulement and (load_settings(path)["valide"] or load_settings(path)["withheld"]):
                continue
            destinations, report = generate(
                path, root, catalogue, publish_preview=arguments.apercu, preview_directory=arguments.dossier_apercus,
                preview_only=arguments.versions_de_travail_seulement
            )
            print(f"{path.stem}: " + " ".join(str(destination) for destination in destinations))
            for warning in report["warnings"]:
                print(f"  attention : {warning}")
    except (FileNotFoundError, ValueError, OSError, pyvips.Error, KeyError, TypeError) as error:
        if arguments.debug:
            raise
        parser.exit(1, f"{error}\n")
    except Exception as error:
        if arguments.debug:
            raise
        parser.exit(1, f"Erreur interne ({type(error).__name__}) : {error}. Relancez avec --debug pour afficher la trace complète.\n")


if __name__ == "__main__":
    main()
