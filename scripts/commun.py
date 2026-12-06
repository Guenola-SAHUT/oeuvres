"""Read catalogue settings and prepare bounded image data."""

import argparse
import os
import re
import tomllib
import unicodedata
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parents[1]
SCRATCH = Path.home() / ".cache" / "guenola-sahut-scratch"
REVIEW = SCRATCH / "revue"
SCRATCH.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(SCRATCH)
os.environ.setdefault("VIPS_DISC_THRESHOLD", "32m")
os.environ.setdefault("VIPS_CONCURRENCY", "2")

import cv2
import numpy as np
import pyvips
import tifffile
import yaml


pyvips.cache_set_max(0)
cv2.setNumThreads(1)
LARGE_TIFF = 150_000_000
TECHNIQUES = ("huile", "aquarelle", "sanguine")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".gif", ".avif", ".heic", ".jp2"}
COPYRIGHT = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" rdf:about="">
<dc:rights><rdf:Alt><rdf:li xml:lang="x-default">© Guénola SAHUT</rdf:li></rdf:Alt></dc:rights>
</rdf:Description></rdf:RDF></x:xmpmeta>""".encode("utf-8")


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
    path = (root / path).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Source invalide : {relative}")
    return path


def catalogue_files(arguments):
    if arguments:
        return [Path(argument) for argument in arguments]
    return sorted((REPOSITORY / "catalogue").glob("*/*.yaml"))


def selection_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("settings", nargs="*", metavar="YAML", help="Fichiers YAML. Par défaut, tout le catalogue.")
    return parser


def load_settings(path):
    try:
        settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"Fichier YAML invalide : {path}\n{error}") from error
    if not isinstance(settings, dict):
        raise ValueError(f"Le fichier doit contenir les réglages d’une œuvre : {path}")
    if settings["technique"] not in TECHNIQUES:
        raise ValueError("Technique inconnue.")
    if not path.stem or slug(path.stem) != path.stem or not settings["series"] or slug(settings["series"]) != settings["series"]:
        raise ValueError("La série et le nom du fichier doivent utiliser des identifiants ASCII séparés par des tirets.")
    if path.parent.name != settings["series"]:
        raise ValueError("Le nom du dossier doit correspondre à la série.")
    return settings


def output_path(settings_path, settings):
    return REPOSITORY / "images" / settings["series"] / f"{settings_path.stem}.jpg"


def load_source(path):
    image = pyvips.Image.new_from_file(path, access="random", fail_on="error")
    if is_large_tiff(path):
        image = load_contiguous_tiff(path, image)
    return image.autorot()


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


def to_srgb(image):
    if image.get_typeof("icc-profile-data"):
        image = image.icc_transform("srgb", embedded=True)
    else:
        image = image.colourspace("srgb")
    if image.hasalpha():
        image = image.flatten(background=[255, 255, 255])
    return image.cast("uchar")


def thumbnail(path, limit):
    if is_large_tiff(path):
        return to_srgb(load_source(path).thumbnail_image(limit, size="down", no_rotate=True))
    return to_srgb(pyvips.Image.thumbnail(path, limit, size="down", fail_on="error"))


def rectangle(width, height):
    return [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]]


def crop_corners(values, width, height):
    corners = np.asarray(values, dtype=np.float32)
    if corners.shape != (4, 2) or not np.isfinite(corners).all():
        raise ValueError("Indiquez quatre couples de coordonnées pour le cadrage.")
    if (corners < 0).any() or (corners > [width - 1, height - 1]).any():
        raise ValueError("Les coins du cadrage doivent être dans la source.")
    if not cv2.isContourConvex(corners) or cv2.contourArea(corners, oriented=True) < 1:
        raise ValueError("Indiquez les coins dans l’ordre haut gauche, haut droit, bas droit, bas gauche.")
    return corners
