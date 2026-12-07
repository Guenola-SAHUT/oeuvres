"""Check AVIF encoding, metadata and byte determinism."""

import json
import subprocess
from pathlib import Path

import numpy as np

from commun import load_catalogue, pyvips
from generer import encode_avif


OUTPUT = Path.home() / ".cache" / "guenola-sahut-scratch" / "verifier-images.avif"


def require(label, condition, detail=""):
    if not condition:
        raise AssertionError(f"{label}: {detail or 'check failed'}")
    print(f"ok {label}")


def main():
    catalogue = load_catalogue()
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, (1500, 2000, 3), dtype=np.uint8)
    first = encode_avif(pixels, catalogue)
    second = encode_avif(pixels, catalogue)
    require("byte identity", first == second)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(first)
    image = pyvips.Image.new_from_file(str(OUTPUT), access="sequential")
    metadata = subprocess.run(["exiftool", "-json", "-ImagePixelDepth", "-ChromaFormat", "-ICC_Profile:ProfileDescription", "-Artist", "-Copyright", "-Rights", str(OUTPUT)],
                              check=True, capture_output=True, text=True)
    tags = json.loads(metadata.stdout)[0]
    require("8-bit depth", tags.get("ImagePixelDepth") == "8 8 8", str(tags.get("ImagePixelDepth")))
    require("4:4:4 chroma", tags.get("ChromaFormat") == "YUV 4:4:4", str(tags.get("ChromaFormat")))
    require("ICC profile", tags.get("ProfileDescription") == "sRGB", str(tags.get("ProfileDescription")))
    require("EXIF Artist", tags.get("Artist") == "Guenola SAHUT", str(tags.get("Artist")))
    require("EXIF Copyright", tags.get("Copyright") == "Copyright Guenola SAHUT. All rights reserved.", str(tags.get("Copyright")))
    require("XMP rights", "Tous droits réservés" in tags.get("Rights", ""), str(tags.get("Rights")))
    OUTPUT.unlink(missing_ok=True)
    print("Image checks passed.")


if __name__ == "__main__":
    main()
