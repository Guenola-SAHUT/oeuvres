"""Read catalogue settings and prepare bounded image data."""

import argparse
import difflib
import hashlib
import os
import re
import time
import tomllib
import unicodedata
from http.client import IncompleteRead
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


REPOSITORY = Path(__file__).resolve().parents[1]
SCRATCH = Path.home() / ".cache" / "guenola-sahut-scratch"
REVIEW = SCRATCH / "revue"
GENERATED = REVIEW / "images"
ANALYSIS_SIZE = 1000
SCRATCH.mkdir(parents=True, exist_ok=True)
(SCRATCH / "temporaire").mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(SCRATCH / "temporaire")
os.environ.setdefault("VIPS_DISC_THRESHOLD", "32m")
os.environ["VIPS_CONCURRENCY"] = "2"

import cv2
import numpy as np
import pillow_heif
import pyvips
import tifffile
import yaml


pyvips.cache_set_max(0)
cv2.setNumThreads(1)
LARGE_TIFF = 150_000_000
DECODED_LIMIT = 1_500_000_000
STREAMED_SUFFIXES = {".jpg", ".jpeg", ".png"}
HEIF_SUFFIXES = {".heic", ".heif"}
EXIF_IFD, FOCAL_35MM_TAG, FOCAL_FIELD = 0x8769, 0xA405, "focale-35mm"
LOSSLESS_SUFFIXES = {".tif", ".tiff", ".png"}
LARGE_SOURCE = 200_000_000
DIGEST_EDGE = 8 * 1024 * 1024
TECHNIQUES = ("huile", "aquarelle", "sanguine")
PRIVATE_DIRECTORIES = {"Contacts", "Devis & Factures"}
PRESENTATIONS = ("papier", "image")
WHITE_MODES = ("aucune", "papier", "zone", "variante")
VARIANTS = ("aucune", "douce", "forte")
# Format of the web images. The generator writes AVIF. A reader of `images/` also accepts JPEG
# during the transition from the former format, and prefers AVIF when both files exist.
WEB_SUFFIX = ".avif"
JPEG_SUFFIXES = (".jpg", ".jpeg")
WEB_SUFFIXES = (WEB_SUFFIX, *JPEG_SUFFIXES)
# Chroma sampling of the AVIF encoder, and the value of the `subsample_mode` option of libvips.
AVIF_CHROMA = {"4:4:4": "off", "4:2:0": "on"}
IMAGE_SUFFIXES = {*JPEG_SUFFIXES, *LOSSLESS_SUFFIXES, *HEIF_SUFFIXES}

# Keys of a settings file, in the order in which the scripts write them.
KEYS = (
    "source", "source_scope", "source_url", "source_sha256", "title", "description", "title_english", "description_english", "detail", "technique", "series", "size_cm", "order", "valide", "withheld", "presentation",
    "crop", "painted_zone", "white_reference", "calibration", "flat_field", "black_point", "white_point",
    "rotation", "notes",
)
OPTIONAL_KEYS = {"withheld", "description", "title_english", "description_english", "detail", "source_scope", "source_url", "order", "painted_zone", "flat_field", "rotation", "notes", "presentation", "size_cm", "calibration"}
CALIBRATION_KEYS = {"source", "disposition", "carte", "gains", "couleur_carte", "exposition", "echelle_millimetres_par_pixel",
                    "feuille", "marqueurs", "focale_pixels", "bruit_pixels", "profondeur_millimetres", "taille_mesuree_cm",
                    "incertitude_taille_pourcent"}
DEPTH_RANGE = (-200.0, 500.0)
# Primaries of sRGB and the white point D65. The matrix maps XYZ (scale 100) to linear sRGB.
SRGB_PRIMARIES = ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))
D65 = (0.3127, 0.3290)
CATALOGUE_KEYS = {
    "paper_target": "Target colour of the paper, three values from 0 to 255.",
    "paper_margin": "Margin around the painted zone, as a fraction of its long side.",
    "black_floor": "Output level, from 0 to 255, of the black point after haze removal.",
    "black_limit": "Highest black point that the proposer suggests.",
    "highlight_knee": "Linear level above which highlights roll off to white.",
    "gain_limit": "Highest gain that a colour correction can apply.",
    "variants": "Strength of each variant of the white balance of oil paintings.",
    "size_limit": "Longest side of a web image, in pixels.",
    "avif_quality": "AVIF quality from 1 to 100.",
    "avif_chroma": "AVIF chroma sampling: \"4:4:4\" (full resolution) or \"4:2:0\" (half resolution).",
    "avif_effort": "AVIF encoder effort from 0 (fastest) to 9 (slowest).",
    "card_level": "Output level, from 0 to 255, of the grey card when a calibration sets the exposure.",
}


def slug(text):
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def source_root():
    location = os.environ.get("GUENOLA_SOURCES")
    if not location:
        settings_path = REPOSITORY / ".local" / "configuration.toml"
        if not settings_path.is_file():
            raise ValueError("Indiquez le dossier des sources avec GUENOLA_SOURCES ou .local/configuration.toml.")
        with settings_path.open("rb") as stream:
            location = tomllib.load(stream)["sources"]["root"]
    root = Path(location).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Le dossier des sources est invalide : {root}")
    return root


def source_path(root, relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Le chemin de la source doit être relatif au dossier des sources.")
    if PRIVATE_DIRECTORIES.intersection(path.parts):
        raise ValueError(f"Source invalide : {relative}")
    path = (root / path).resolve(strict=True)
    if (not path.is_relative_to(root) or PRIVATE_DIRECTORIES.intersection(path.relative_to(root).parts)
            or not path.is_file()):
        raise ValueError(f"Source invalide : {relative}")
    return path


def is_odoo_image_url(url):
    address = urlsplit(url)
    return (address.scheme == "https" and address.netloc == "www.guenola-sahut.fr"
            and address.path.startswith("/web/image/") and not address.query and not address.fragment)


def download_export(url, expected):
    """Retry transient failures and return only bytes that match the catalogue."""
    limit = 32 * 1024 * 1024
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                if urlsplit(response.url).netloc != urlsplit(url).netloc:
                    raise ValueError(f"Redirection inattendue : {url}")
                data = response.read(limit + 1)
            break
        except HTTPError as error:
            if attempt == 2 or (error.code not in {408, 429} and error.code < 500):
                raise
        except (URLError, TimeoutError, ConnectionError, IncompleteRead):
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"L’empreinte SHA-256 de l’export ne correspond pas au catalogue : {url}")
    return data


def artwork_source(root, settings):
    """Use a verified local copy or fetch the archived export before trying its original URL."""
    if settings.get("source_scope") == "documents":
        root = root.parent
    url = settings.get("source_url")
    relative = settings["source"]
    if not url:
        return source_path(root, relative)

    expected = settings.get("source_sha256")
    path = Path(relative)
    if (not is_odoo_image_url(url) or not re.fullmatch(r"[0-9a-f]{64}", expected or "")
            or len(path.parts) != 2 or path.parts[0] != "Archives Odoo"
            or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}):
        raise ValueError(f"Source provisoire incomplète ou invalide : {relative}")
    try:
        local = source_path(root, relative)
    except FileNotFoundError:
        pass
    else:
        if source_digest(local) == expected:
            return local

    directory = SCRATCH / "catalogue-odoo" / "sources"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (expected + path.suffix)
    if destination.is_file() and source_digest(destination) == expected:
        return destination

    archive = "https://raw.githubusercontent.com/Guenola-SAHUT/oeuvres/sources-odoo/"
    try:
        data = download_export(archive + quote(path.as_posix()), expected)
    except (OSError, IncompleteRead, ValueError) as archive_error:
        try:
            data = download_export(url, expected)
        except (OSError, IncompleteRead, ValueError) as origin_error:
            raise ValueError(f"Impossible d’obtenir l’export vérifié {relative}. "
                             f"Archive : {archive_error}. Ancien site : {origin_error}") from origin_error

    with NamedTemporaryFile(dir=directory, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            staged.replace(destination)
        finally:
            staged.unlink(missing_ok=True)
    return destination


def source_digest(path):
    """Return the SHA-256 fingerprint of a source.

    A file of at most LARGE_SOURCE bytes is hashed completely. A larger file is hashed
    from its first DIGEST_EDGE bytes, its last DIGEST_EDGE bytes and its size in bytes
    (eight bytes, big endian), so that a check does not read hundreds of megabytes.
    """
    size = path.stat().st_size
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if size <= LARGE_SOURCE:
            while block := stream.read(1 << 20):
                digest.update(block)
        else:
            digest.update(stream.read(DIGEST_EDGE))
            stream.seek(size - DIGEST_EDGE)
            digest.update(stream.read(DIGEST_EDGE))
            digest.update(size.to_bytes(8, "big"))
    return digest.hexdigest()


def catalogue_files(arguments):
    if arguments:
        return [Path(argument) for argument in arguments]
    return sorted((REPOSITORY / "catalogue").glob("*/*.yaml"))


def selection_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("settings", nargs="*", metavar="YAML", help="Fichiers YAML. Par défaut, tout le catalogue.")
    return parser


def read_yaml(path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"Fichier YAML invalide : {path}\n{error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"Le fichier doit contenir un dictionnaire : {path}")
    return data


def check_keys(data, allowed, where):
    for key in data:
        if key not in allowed:
            hint = difflib.get_close_matches(str(key), allowed, n=1)
            suffix = f" Vouliez-vous écrire « {hint[0]} » ?" if hint else ""
            raise ValueError(f"{where} : clé inconnue « {key} ».{suffix} Clés valides : {', '.join(sorted(allowed))}.")


def check_number(value, where, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{where} doit être un nombre de {low} à {high}.")
    return float(value)


def load_catalogue():
    path = REPOSITORY / "catalogue" / "catalogue.yaml"
    data = read_yaml(path)
    check_keys(data, CATALOGUE_KEYS, str(path))
    missing = [key for key in CATALOGUE_KEYS if key not in data]
    if missing:
        raise ValueError(f"{path} : clés manquantes : {', '.join(missing)}.")
    target = data["paper_target"]
    if not isinstance(target, list) or len(target) != 3:
        raise ValueError("paper_target doit contenir trois valeurs.")
    data["paper_target"] = [check_number(value, "paper_target", 0, 255) for value in target]
    check_number(data["paper_margin"], "paper_margin", 0, 0.5)
    check_number(data["black_floor"], "black_floor", 0, 30)
    check_number(data["black_limit"], "black_limit", 0, 100)
    check_number(data["highlight_knee"], "highlight_knee", 0.5, 1)
    check_number(data["gain_limit"], "gain_limit", 1, 10)
    check_number(data["size_limit"], "size_limit", 256, 20000)
    check_number(data["avif_quality"], "avif_quality", 1, 100)
    if data["avif_chroma"] not in AVIF_CHROMA:
        raise ValueError(f"avif_chroma doit valoir {' ou '.join(AVIF_CHROMA)}.")
    check_number(data["avif_effort"], "avif_effort", 0, 9)
    if not isinstance(data["avif_effort"], int):
        raise ValueError("avif_effort doit être un entier de 0 à 9.")
    check_number(data["card_level"], "card_level", 30, 230)
    variants = data["variants"]
    if not isinstance(variants, dict) or set(variants) != {"douce", "forte"}:
        raise ValueError("variants doit définir « douce » et « forte ».")
    for name, strength in variants.items():
        check_number(strength, f"variants.{name}", 0, 1)
    return data


def check_calibration(calibration, where, oil, mode):
    """Check the `calibration` block of a settings file.

    For an oil painting, it replaces the white balance variant (the grey card gives the gains). For a
    watercolour or a sanguine, it gives the geometry and the size only: the paper keeps the colour correction.
    """
    if not isinstance(calibration, dict):
        raise ValueError(f"{where} : calibration doit être un dictionnaire ou null.")
    if oil and mode == "variante":
        raise ValueError(f"{where} : calibration remplace la variante. Mettez white_reference.mode à « aucune ».")
    check_keys(calibration, CALIBRATION_KEYS, f"{where} calibration")
    missing = [key for key in ("source", "disposition", "carte", "gains", "echelle_millimetres_par_pixel", "feuille") if key not in calibration]
    if missing:
        raise ValueError(f"{where} calibration : clés manquantes : {', '.join(missing)}.")
    if calibration["source"] != "feuille":
        raise ValueError(f"{where} calibration.source doit valoir « feuille ».")
    for key in ("disposition", "carte"):
        if not isinstance(calibration[key], str) or not calibration[key]:
            raise ValueError(f"{where} calibration.{key} doit être un nom.")
    gains = calibration["gains"]
    if not isinstance(gains, list) or len(gains) != 3:
        raise ValueError(f"{where} calibration.gains doit contenir trois gains.")
    for gain in gains:
        check_number(gain, f"{where} calibration.gains", 0.2, 8)
    colour = calibration.setdefault("couleur_carte", None)
    if colour is not None:
        if not isinstance(colour, list) or len(colour) != 3:
            raise ValueError(f"{where} calibration.couleur_carte doit contenir trois valeurs en lumière linéaire ou valoir null.")
        for value in colour:
            check_number(value, f"{where} calibration.couleur_carte", 0.0001, 4)
    check_number(calibration["echelle_millimetres_par_pixel"], f"{where} calibration.echelle_millimetres_par_pixel", 1e-6, 100)
    outline = calibration["feuille"]
    if (not isinstance(outline, list) or len(outline) != 4
            or any(not isinstance(point, list) or len(point) != 2 or not all(isinstance(value, (int, float)) for value in point) for point in outline)):
        raise ValueError(f"{where} calibration.feuille doit contenir les quatre coins de la feuille, en pixels de la source.")
    markers = calibration.setdefault("marqueurs", None)
    if markers is not None and (not isinstance(markers, list) or len(markers) < 3
                                or any(isinstance(value, bool) or not isinstance(value, int) for value in markers)):
        raise ValueError(f"{where} calibration.marqueurs doit lister au moins trois identifiants de marqueurs ou valoir null.")
    focal = calibration.setdefault("focale_pixels", None)
    if focal is not None:
        check_number(focal, f"{where} calibration.focale_pixels", 100, 100000)
    check_number(calibration.setdefault("bruit_pixels", 0.5), f"{where} calibration.bruit_pixels", 0.01, 50)
    check_number(calibration.setdefault("profondeur_millimetres", 0.0), f"{where} calibration.profondeur_millimetres", *DEPTH_RANGE)
    calibration.setdefault("exposition", False)
    if not isinstance(calibration["exposition"], bool):
        raise ValueError(f"{where} calibration.exposition doit valoir true ou false.")
    if calibration["exposition"] and not oil:
        raise ValueError(f"{where} calibration.exposition s’applique aux huiles : le papier suit la cible du catalogue.")
    size = calibration.setdefault("taille_mesuree_cm", None)
    if size is not None and (not isinstance(size, list) or len(size) != 2 or any(isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 for value in size)):
        raise ValueError(f"{where} calibration.taille_mesuree_cm doit contenir deux dimensions positives ou valoir null.")
    uncertainty = calibration.setdefault("incertitude_taille_pourcent", None)
    if uncertainty is not None:
        check_number(uncertainty, f"{where} calibration.incertitude_taille_pourcent", 0, 100)
    return calibration


def load_settings(path):
    where = str(path)
    settings = read_yaml(path)
    check_keys(settings, KEYS, where)
    missing = [key for key in KEYS if key not in settings and key not in OPTIONAL_KEYS]
    if missing:
        raise ValueError(f"{where} : clés manquantes : {', '.join(missing)}.")
    if "source_scope" in settings and settings["source_scope"] != "documents":
        raise ValueError(f"{where} : source_scope doit valoir « documents ».")
    if "source_url" in settings and (
        not isinstance(settings["source_url"], str) or not is_odoo_image_url(settings["source_url"])
    ):
        raise ValueError(f"{where} : source_url doit désigner une image du site Odoo.")
    for key in ("description", "title_english", "description_english"):
        if key in settings and (not isinstance(settings[key], str) or not settings[key].strip()):
            raise ValueError(f"{where} : {key} doit être un texte non vide.")
    if "detail" in settings and not (
        isinstance(settings["detail"], list) and len(settings["detail"]) == 2
        and all(isinstance(value, (int, float)) and 0 <= value <= 1 for value in settings["detail"])
    ):
        raise ValueError(f"{where} : detail doit être [x, y], en fractions de l'image, de 0 à 1.")
    if settings["technique"] not in TECHNIQUES:
        raise ValueError(f"{where} : technique inconnue. Valeurs possibles : {', '.join(TECHNIQUES)}.")
    if not path.stem or slug(path.stem) != path.stem or not settings["series"] or slug(settings["series"]) != settings["series"]:
        raise ValueError(f"{where} : la série et le nom du fichier doivent utiliser des identifiants ASCII séparés par des tirets.")
    if path.parent.name != settings["series"]:
        raise ValueError(f"{where} : le nom du dossier doit correspondre à la série.")
    if "order" in settings and (type(settings["order"]) is not int or settings["order"] < 1):
        raise ValueError(f"{where} : order doit être un entier positif.")
    if not isinstance(settings["valide"], bool):
        raise ValueError(f"{where} : valide doit valoir true ou false.")
    if not isinstance(settings.setdefault("withheld", False), bool):
        raise ValueError(f"{where} : withheld doit valoir true ou false.")
    if settings["withheld"] and settings["valide"]:
        raise ValueError(f"{where} : une œuvre retenue (withheld) ne peut pas être validée.")
    digest = settings["source_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"{where} : source_sha256 doit contenir 64 chiffres hexadécimaux. Lancez python scripts/proposer.py --mettre-a-jour.")
    oil = settings["technique"] == "huile"
    settings.setdefault("presentation", "image")
    if settings["presentation"] not in PRESENTATIONS or (oil and settings["presentation"] != "image"):
        raise ValueError(f"{where} : presentation doit valoir « papier » ou « image ». Une huile est toujours cadrée sur la toile (« image »).")
    size = settings.get("size_cm")
    settings["size_cm"] = size
    if size is not None and (not isinstance(size, list) or len(size) != 2 or any(isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 for value in size)):
        raise ValueError(f"{where} : size_cm doit contenir deux dimensions positives ou valoir null.")
    zone = settings.setdefault("painted_zone", None)
    if zone is not None:
        if not isinstance(zone, list) or len(zone) != 4 or not all(isinstance(value, (int, float)) for value in zone):
            raise ValueError(f"{where} : painted_zone doit contenir [gauche, haut, droite, bas] ou valoir null.")
        left, top, right, bottom = zone
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError(f"{where} : painted_zone doit contenir des fractions croissantes de 0 à 1.")
    reference = settings["white_reference"]
    if reference is None:
        reference = {"mode": "aucune"}
    if not isinstance(reference, dict):
        raise ValueError(f"{where} : white_reference doit être un dictionnaire ou null.")
    check_keys(reference, {"mode", "rectangle", "strength", "variante", "gains"}, f"{where} white_reference")
    mode = reference.get("mode")
    if mode not in WHITE_MODES:
        raise ValueError(f"{where} : white_reference.mode doit valoir {', '.join(WHITE_MODES)}.")
    if mode in ("papier", "zone") and oil:
        raise ValueError(f"{where} : le mode « {mode} » convient au papier. Pour une huile, utilisez « variante » ou « aucune ».")
    if mode == "variante" and not oil:
        raise ValueError(f"{where} : le mode « variante » convient aux huiles.")
    reference.setdefault("strength", 1)
    check_number(reference["strength"], f"{where} white_reference.strength", 0, 1)
    if mode == "zone":
        box = reference.get("rectangle")
        if not isinstance(box, list) or len(box) != 4 or not all(isinstance(value, int) and not isinstance(value, bool) for value in box) or box[2] <= 0 or box[3] <= 0 or min(box[:2]) < 0:
            raise ValueError(f"{where} : white_reference.rectangle doit contenir [gauche, haut, largeur, hauteur] en pixels entiers.")
    if mode == "variante":
        reference.setdefault("variante", "aucune")
        gains = reference.get("gains")
        if reference["variante"] not in VARIANTS:
            raise ValueError(f"{where} : white_reference.variante doit valoir {', '.join(VARIANTS)}.")
        if gains is not None and (not isinstance(gains, list) or len(gains) != 3 or any(not isinstance(value, (int, float)) or not 0.5 <= value <= 2 for value in gains)):
            raise ValueError(f"{where} : white_reference.gains doit contenir trois gains de 0,5 à 2.")
    settings["white_reference"] = reference
    calibration = settings.setdefault("calibration", None)
    if calibration is not None:
        settings["calibration"] = check_calibration(calibration, where, oil, mode)
    flat = settings.get("flat_field")
    if flat is not None:
        if not isinstance(flat, dict):
            raise ValueError(f"{where} : flat_field doit être un dictionnaire ou null.")
        check_keys(flat, {"strength", "degree", "region"}, f"{where} flat_field")
        region = flat.setdefault("region", None)
        if region is not None:
            if not isinstance(region, list) or len(region) != 4 or not all(isinstance(value, (int, float)) for value in region):
                raise ValueError(f"{where} : flat_field.region doit contenir [gauche, haut, droite, bas] ou valoir null.")
            if not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1):
                raise ValueError(f"{where} : flat_field.region doit contenir des fractions croissantes de 0 à 1.")
        flat.setdefault("degree", 2)
        flat.setdefault("strength", 1)
        check_number(flat["strength"], f"{where} flat_field.strength", 0, 1)
        if flat["degree"] not in (1, 2, 3):
            raise ValueError(f"{where} : flat_field.degree doit valoir 1, 2 ou 3.")
        if oil or mode == "aucune" and flat["strength"] > 0:
            raise ValueError(f"{where} : flat_field s’applique au papier avec un mode de balance « papier » ou « zone ».")
    settings["flat_field"] = flat
    black = check_number(settings["black_point"], f"{where} black_point", 0, 254)
    white = check_number(settings["white_point"], f"{where} white_point", 1, 255)
    if not black < white:
        raise ValueError(f"{where} : black_point doit être inférieur à white_point.")
    settings.setdefault("rotation", 0)
    if settings["rotation"] not in (0, 90, 180, 270):
        raise ValueError(f"{where} : rotation doit valoir 0, 90, 180 ou 270.")
    notes = settings.setdefault("notes", [])
    if not isinstance(notes, list):
        raise ValueError(f"{where} : notes doit être une liste de phrases.")
    return settings


def save_settings(path, settings):
    ordered = {key: settings[key] for key in KEYS if key in settings}
    with path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(ordered, stream, allow_unicode=True, sort_keys=False, width=100)


def oriented_size(size, width, height):
    """Return size_cm sorted as [width, height] to match the aspect ratio of an image."""
    if size is None or max(size) / min(size) < 1.05 or max(width, height) / min(width, height) < 1.05:
        return list(size) if size else None
    larger_first = (size[0] >= size[1]) == (width >= height)
    return list(size) if larger_first else [size[1], size[0]]


def output_path(settings_path, settings):
    return REPOSITORY / "images" / settings["series"] / f"{settings_path.stem}{WEB_SUFFIX}"


def scratch_path(settings_path, settings):
    return GENERATED / settings["series"] / f"{settings_path.stem}{WEB_SUFFIX}"


def find_web_image(path, *, suffixes=WEB_SUFFIXES):
    """Return a matching web image, or None when no file exists.

    Use the stem of `path`. Try the accepted suffixes in order and ignore their case.
    The default order gives AVIF priority over JPEG.
    """
    try:
        entries = list(path.parent.iterdir())
    except FileNotFoundError:
        return None
    for suffix in suffixes:
        for entry in entries:
            if entry.stem == path.stem and entry.suffix.lower() == suffix and entry.is_file():
                return entry
    return None


def load_heif(path):
    """Decode an HEIC or HEIF file and return it as a libvips image with its colour profile.

    The libvips of the pyvips wheel has no HEVC decoder, and HEVC is the codec of the HEIC files
    that an iPhone writes. pillow-heif brings its own decoder. The decoder applies the rotation
    that the file stores. A file with more than 8 bits per channel is reduced to 8 bits. The ICC
    profile of the file (an iPhone writes Display P3) stays attached, so that `to_srgb` converts it.
    A file that only declares its primaries in a colour information box without an ICC profile
    is read as sRGB.
    """
    picture = pillow_heif.open_heif(path, convert_hdr_to_8bit=True).to_pillow()
    image = pyvips.Image.new_from_array(np.ascontiguousarray(np.asarray(picture.convert("RGB"))), interpretation="srgb")
    profile = picture.info.get("icc_profile")
    if profile:
        image.set_type(pyvips.GValue.blob_type, "icc-profile-data", profile)
    focal = picture.getexif().get_ifd(EXIF_IFD).get(FOCAL_35MM_TAG)
    if isinstance(focal, int) and focal > 0:
        image.set_type(pyvips.GValue.gint_type, FOCAL_FIELD, focal)
    return image


def focal_length_35mm(image):
    """Return the focal length of the camera in millimetres, as for a 35 mm film, or None.

    The EXIF tag FocalLengthIn35mmFilm gives it. A HEIC image carries it in the field that
    `load_heif` sets. A JPEG or TIFF image carries it in the field that libvips reads from the EXIF block.
    """
    if image.get_typeof(FOCAL_FIELD):
        return int(image.get(FOCAL_FIELD)) or None
    name = "exif-ifd2-FocalLengthIn35mmFilm"
    if image.get_typeof(name):
        match = re.match(r"\s*(\d+)", str(image.get(name)))
        return int(match.group(1)) or None if match else None
    return None


def load_source(path):
    if path.suffix.lower() == ".avif":
        raise ValueError(f"Le format AVIF n’est pas accepté comme source : {path}")
    if path.suffix.lower() in HEIF_SUFFIXES:
        return load_heif(path)
    image = pyvips.Image.new_from_file(path, access="random", fail_on="error")
    if is_large_tiff(path):
        image = load_contiguous_tiff(path, image)
    return image.autorot()


BYTES_PER_SAMPLE = {"uchar": 1, "char": 1, "ushort": 2, "short": 2, "uint": 4, "int": 4, "float": 4,
                    "complex": 8, "double": 8, "dpcomplex": 16}


def is_interlaced_png(path):
    """Tell whether a PNG file is interlaced. The decoder then holds the whole image in memory."""
    with path.open("rb") as stream:
        header = stream.read(29)
    return len(header) == 29 and header[28] == 1


def estimated_decoded_bytes(path):
    """Estimate the memory that a decoder needs to read a source, in bytes.

    The decoded size is width times height times bands times the bytes of one sample
    (a 16-bit file costs twice an 8-bit file). A JPEG file streams through the decoder
    with shrink on load and costs nothing to estimate. A PNG file streams unless it is
    interlaced. A TIFF file with contiguous 8-bit RGB pixels is read from a file mapping.
    Any other TIFF file decodes one strip or one tile at a time, so the estimate is
    the decoded size of its largest strip or tile: a file that stores all rows in one
    strip costs its full decoded size. Any other format may decode as a whole.
    """
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg") or (suffix == ".png" and not is_interlaced_png(path)):
        return 0
    if suffix in HEIF_SUFFIXES:
        width, height = pillow_heif.open_heif(path).size
        return width * height * 3 * 2
    header = pyvips.Image.new_from_file(path)
    sample = BYTES_PER_SAMPLE.get(header.format, 4)
    decoded = header.width * header.height * header.bands * sample
    if suffix in {".tif", ".tiff"}:
        with tifffile.TiffFile(path) as source:
            page = source.pages[0]
            if (page.is_memmappable and page.photometric == tifffile.PHOTOMETRIC.RGB
                    and page.axes == "YXS" and page.samplesperpixel == 3 and page.dtype == np.uint8):
                return 0
            if page.is_tiled:
                return min(decoded, page.tilewidth * page.tilelength * (page.tiledepth or 1) * header.bands * sample)
            return min(decoded, page.imagewidth * page.rowsperstrip * header.bands * sample)
    return decoded


def is_large_tiff(path):
    return path.suffix.lower() in {".tif", ".tiff"} and path.stat().st_size > LARGE_TIFF


def load_contiguous_tiff(path, header):
    # Some scans store all rows in one strip. The TIFF decoder buffers that entire strip.
    # Read contiguous RGB samples from disk without decoding or copying the strip.
    with tifffile.TiffFile(path) as source:
        page = source.pages[0]
        if not (page.is_memmappable and page.photometric == tifffile.PHOTOMETRIC.RGB
                and page.axes == "YXS" and page.samplesperpixel == 3 and page.dtype == np.uint8):
            return header
        image = pyvips.Image.rawload(path, header.width, header.height, 3,
                                    offset=page.dataoffsets[0], interpretation="srgb")
    for metadata in ("icc-profile-data", "orientation"):
        metadata_type = header.get_typeof(metadata)
        if metadata_type:
            image.set_type(metadata_type, metadata, header.get(metadata))
    return image


def chromaticity_matrix(primaries, white=D65):
    """Return the matrix from linear RGB to XYZ for primaries and a white point given as xy."""
    columns = np.array([[x / y, 1.0, (1 - x - y) / y] for x, y in primaries]).T
    white_xyz = np.array([white[0] / white[1], 1.0, (1 - white[0] - white[1]) / white[1]])
    return columns * np.linalg.solve(columns, white_xyz)


SRGB_FROM_XYZ = np.linalg.inv(chromaticity_matrix(SRGB_PRIMARIES))


def to_srgb(image, depth=8):
    """Convert to sRGB, with 8 or 16 bits per channel.

    An embedded profile is converted with the relative colorimetric intent and black
    point compensation. The profiles of cameras and scanners are matrix profiles, for
    which the perceptual intent has no gamut mapping to offer. The relative intent keeps
    the white of the profile at the white of sRGB and the hues unchanged. The calibration
    measures colours with 16 bits, so that a second rounding does not add to the first.
    """
    if image.get_typeof("icc-profile-data"):
        image = image.icc_transform("srgb", embedded=True, intent="relative", black_point_compensation=True, depth=depth)
    else:
        image = image.colourspace("srgb")
    if image.hasalpha():
        image = image.flatten(background=[255, 255, 255])
    if depth == 16:
        return (image.cast("ushort") * 257).cast("ushort") if image.format == "uchar" else image.cast("ushort")
    return image.cast("uchar")


def source_size(path):
    """Return the width and the height of a source after its orientation, from the header only."""
    if path.suffix.lower() in HEIF_SUFFIXES:
        return tuple(pillow_heif.open_heif(path).size)
    header = pyvips.Image.new_from_file(path)
    width, height = header.width, header.height
    orientation = header.get("orientation") if header.get_typeof("orientation") else 1
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


def to_linear(image):
    """Convert to linear light with the primaries of sRGB, as a float32 image that is not clipped.

    A colour of a wide gamut (Display P3 on an iPhone) can leave the gamut of sRGB. It then has a
    negative channel or a channel above 1. This function keeps these values, so that a later gain
    acts on the true colour, and the final encoding clips once. An embedded profile is converted
    with the relative colorimetric intent and black point compensation, as in `to_srgb`.
    Without a profile, the values are sRGB.
    """
    if image.hasalpha():
        image = image.flatten(background=[255, 255, 255])
    if image.get_typeof("icc-profile-data"):
        xyz = image.icc_import(embedded=True, intent="relative", black_point_compensation=True, pcs="xyz")
        return xyz.recomb((SRGB_FROM_XYZ / 100).tolist()).cast("float")
    return image.colourspace("scrgb").cast("float")


def thumbnail(path, limit, decoded=None):
    """Return a thumbnail as 8-bit sRGB. A HEIC source that the caller already decoded is not decoded again."""
    if path.suffix.lower() in HEIF_SUFFIXES:
        return to_srgb((decoded if decoded is not None else load_heif(path)).thumbnail_image(limit, size="down", no_rotate=True))
    if is_large_tiff(path):
        return to_srgb(load_source(path).thumbnail_image(limit, size="down", no_rotate=True))
    return to_srgb(pyvips.Image.thumbnail(path, limit, size="down", fail_on="error"))


def rectangle(width, height):
    return [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]]


CORNER_MESSAGE = ("Indiquez les coins dans l’ordre haut gauche, haut droit, bas droit, bas gauche, "
                  "sens des aiguilles d’une montre, en suivant l’orientation de la source.")


def crop_corners(values, width, height):
    corners = np.asarray(values, dtype=np.float32)
    if corners.shape != (4, 2) or not np.isfinite(corners).all():
        raise ValueError("Indiquez quatre couples de coordonnées pour le cadrage.")
    if (corners < 0).any() or (corners > [width - 1, height - 1]).any():
        raise ValueError("Les coins du cadrage doivent être dans la source.")
    if not cv2.isContourConvex(corners) or cv2.contourArea(corners, oriented=True) < 1:
        raise ValueError(CORNER_MESSAGE)
    # A rotated list is convex and clockwise, so the area test cannot detect it. In the
    # right order, the top edge points to the right and the right edge points down, each
    # within 45 degrees of its axis. A picture tilted by more than 45 degrees needs the
    # rotation setting.
    top, right = corners[1] - corners[0], corners[2] - corners[1]
    if not (top[0] > abs(top[1]) and right[1] > abs(right[0])):
        raise ValueError(f"Les coins sont dans le mauvais ordre. {CORNER_MESSAGE}")
    return corners
