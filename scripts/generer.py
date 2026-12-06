"""Generate web images from the catalogue."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from commun import (
    COPYRIGHT, catalogue_files, crop_corners, cv2, load_settings, load_source,
    np, output_path, pyvips, rectangle, selection_parser, source_path, source_root, thumbnail, to_srgb,
)


WEB_LIMIT = 2500


def rectify(image, corners):
    left, top = np.floor(corners.min(axis=0)).astype(int).tolist()
    right, bottom = np.ceil(corners.max(axis=0)).astype(int).tolist()
    region = image.crop(left, top, right - left + 1, bottom - top + 1)
    region = to_srgb(region)
    if corners.tolist() == (np.array(rectangle(region.width, region.height)) + [left, top]).tolist():
        return region.thumbnail_image(WEB_LIMIT, size="down", no_rotate=True)

    top_edge, right_edge, bottom_edge, left_edge = np.linalg.norm(corners - np.roll(corners, -1, axis=0), axis=1)
    width = (top_edge + bottom_edge) / 2 + 1
    height = (left_edge + right_edge) / 2 + 1
    scale = min(1, WEB_LIMIT / max(width, height))
    width, height = max(2, round(width * scale)), max(2, round(height * scale))

    # Bound the number of source pixels that a projective transform can access at random.
    reduction = min(1, 1.25 * WEB_LIMIT / max(region.width, region.height))
    reduced_corners = (corners - [left, top] + 0.5) * reduction - 0.5
    region = region.resize(reduction).copy_memory()
    mapping = cv2.getPerspectiveTransform(np.float32(rectangle(width, height)), reduced_corners.astype(np.float32))
    horizontal, vertical = pyvips.Image.xyz(width, height).bandsplit()
    mapped_horizontal, mapped_vertical, denominator = (
        horizontal * horizontal_term + vertical * vertical_term + offset
        for horizontal_term, vertical_term, offset in mapping.tolist()
    )
    coordinates = (mapped_horizontal / denominator).bandjoin(mapped_vertical / denominator)
    return region.mapim(coordinates, extend="copy")


def white_balance(image, reference):
    if reference is None:
        return [1.0, 1.0, 1.0]
    left, top, width, height = reference["rectangle"]
    strength = reference["strength"]
    if not (0 <= left < left + width <= image.width and 0 <= top < top + height <= image.height):
        raise ValueError("La référence de blanc doit être dans la source.")
    if not 0 <= strength <= 1:
        raise ValueError("La force de la balance des blancs doit être comprise entre 0 et 1.")
    patch = to_srgb(image.crop(left, top, width, height)).thumbnail_image(128, size="down", no_rotate=True)
    sample = np.median(patch.numpy(), axis=(0, 1))
    if sample.min() <= 0 or sample.max() >= 255:
        raise ValueError("La référence de blanc contient un canal médian saturé.")
    luminance = sample @ np.array([0.2126, 0.7152, 0.0722])
    return (1 + strength * (luminance / sample - 1)).tolist()


def generate(settings_path, root):
    settings = load_settings(settings_path)
    source = source_path(root, settings["source"])
    original = load_source(source)
    corners = crop_corners(settings["crop"], original.width, original.height)
    gain = white_balance(original, settings["white_reference"])
    black, white = settings["black_point"], settings["white_point"]
    if not 0 <= black < white <= 255:
        raise ValueError("Les points noir et blanc doivent être croissants, entre 0 et 255.")
    rotation = settings.get("rotation") or 0
    if rotation not in (0, 90, 180, 270):
        raise ValueError("La rotation doit être de 0, 90, 180 ou 270 degrés.")
    scale = 255 / (white - black)
    if settings["crop"] == rectangle(original.width, original.height):
        corrected = thumbnail(source, WEB_LIMIT)
    else:
        corrected = rectify(original, corners)
    corrected = corrected.rot(f"d{int(rotation)}").linear([scale * channel for channel in gain], -black * scale).rint().cast("uchar")
    corrected.set_type(pyvips.GValue.blob_type, "xmp-data", COPYRIGHT)
    destination = output_path(settings_path, settings)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".jpg", delete=False) as temporary:
        staged = Path(temporary.name)
    try:
        corrected.jpegsave(staged, Q=90, subsample_mode="off", optimize_coding=True, keep=pyvips.ForeignKeep.XMP)
        staged.chmod(0o644)
        staged.replace(destination)
    finally:
        staged.unlink(missing_ok=True)
    return destination


def main():
    parser = selection_parser("Génère les images web à partir des sources et du catalogue.")
    arguments = parser.parse_args()
    try:
        root = source_root()
        paths = catalogue_files(arguments.settings)
        if not paths:
            raise ValueError("Aucune œuvre dans le catalogue.")
        for path in paths:
            print(generate(path, root))
    except (OSError, ValueError, KeyError, TypeError, pyvips.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
