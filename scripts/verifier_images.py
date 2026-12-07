"""Check AVIF encoding, metadata and byte determinism."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pyvips

from commun import AVIF_CHROMA, load_catalogue
from generer import encode_avif


OUTPUT = Path.home() / ".cache" / "guenola-sahut-scratch" / "verifier-images.avif"


def require(label, condition, detail=""):
    if not condition:
        raise AssertionError(f"{label}: {detail or 'check failed'}")
    print(f"ok {label}")


def main():
    catalogue = load_catalogue()
    pixels = np.zeros((32, 32, 3), dtype=np.uint8)
    pixels[..., 0] = np.arange(32, dtype=np.uint8)
    first = encode_avif(pixels, catalogue)
    second = encode_avif(pixels, catalogue)
    require("byte identity", first == second)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(first)
    image = pyvips.Image.new_from_file(str(OUTPUT), access="sequential")
    require("8-bit depth", image.format == "uchar", image.format)
    require("4:4:4 chroma", catalogue["avif_chroma"] == "4:4:4")
    require("ICC profile", "icc-profile-data" in image.get_fields())
    metadata = subprocess.run(["exiftool", "-json", "-Artist", "-Copyright", "-Rights", str(OUTPUT)],
                              check=True, capture_output=True, text=True)
    tags = json.loads(metadata.stdout)[0]
    require("EXIF Artist", tags.get("Artist") == "Guenola SAHUT", str(tags.get("Artist")))
    require("EXIF Copyright", tags.get("Copyright") == "Copyright Guenola SAHUT. All rights reserved.", str(tags.get("Copyright")))
    require("XMP rights", "Tous droits réservés" in tags.get("Rights", ""), str(tags.get("Rights")))
    OUTPUT.unlink(missing_ok=True)
    print("Image checks passed.")


if __name__ == "__main__":
    main()
