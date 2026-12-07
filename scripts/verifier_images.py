"""Check web image lookup, AVIF encoding, metadata and byte determinism."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from commun import JPEG_SUFFIXES, SCRATCH, find_web_image, load_catalogue
from generer import encode_avif


def require(label, condition, detail=""):
    if not condition:
        raise AssertionError(f"{label}: {detail or 'check failed'}")
    print(f"ok {label}")


def check_web_image_lookup(series):
    avif = series / "oeuvre.avif"
    require("série absente", find_web_image(avif) is None)
    require("série absente, recherche JPEG", find_web_image(avif, suffixes=JPEG_SUFFIXES) is None)
    series.mkdir()
    jpeg = avif.with_suffix(".jpeg")
    jpeg.touch()
    require("extension .jpeg", find_web_image(avif) == jpeg)
    upper_jpeg = avif.with_suffix(".JPG")
    upper_jpeg.touch()
    require("extension .JPG", find_web_image(avif) == upper_jpeg)
    lower_jpeg = avif.with_suffix(".jpg")
    upper_jpeg.rename(lower_jpeg)
    avif.touch()
    require("priorité à AVIF", find_web_image(avif) == avif)
    require("ancien JPEG à côté de l’AVIF", find_web_image(avif, suffixes=JPEG_SUFFIXES) == lower_jpeg)


def check_avif(output):
    catalogue = load_catalogue()
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, (1500, 2000, 3), dtype=np.uint8)
    first = encode_avif(pixels, catalogue)
    second = encode_avif(pixels, catalogue)
    require("byte identity", first == second)
    output.write_bytes(first)
    metadata = subprocess.run(["exiftool", "-json", "-ImagePixelDepth", "-ChromaFormat", "-ICC_Profile:ProfileDescription", "-Artist", "-Copyright", "-Rights", str(output)],
                              check=True, capture_output=True, text=True)
    tags = json.loads(metadata.stdout)[0]
    require("8-bit depth", tags.get("ImagePixelDepth") == "8 8 8", str(tags.get("ImagePixelDepth")))
    require("4:4:4 chroma", tags.get("ChromaFormat") == "YUV 4:4:4", str(tags.get("ChromaFormat")))
    require("ICC profile", tags.get("ProfileDescription") == "sRGB", str(tags.get("ProfileDescription")))
    require("EXIF Artist", tags.get("Artist") == "Guenola SAHUT", str(tags.get("Artist")))
    require("EXIF Copyright", tags.get("Copyright") == "Copyright Guenola SAHUT. All rights reserved.", str(tags.get("Copyright")))
    require("XMP rights", "Tous droits réservés" in tags.get("Rights", ""), str(tags.get("Rights")))


def main():
    with TemporaryDirectory(dir=SCRATCH) as scratch:
        folder = Path(scratch)
        check_web_image_lookup(folder / "serie")
        check_avif(folder / "verifier-images.avif")
    print("Image checks passed.")


if __name__ == "__main__":
    main()
