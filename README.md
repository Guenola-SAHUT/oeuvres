<h1 align="center"><a href="https://www.guenola-sahut.fr/">Guénola SAHUT</a> : œuvres</h1>

Catalogue of the artwork of [Guénola SAHUT](https://www.guenola-sahut.fr/), painter: metadata of each work (title, technique, series, size) and the reproducible correction of its photograph (crop, perspective, white balance, levels). A script reads the original photographs, which stay outside the repository, applies the settings and writes the web sources used by the website and the identity.

Status: prototype of the correction pipeline.

Part of the [espace-de-travail](https://github.com/Guenola-SAHUT/espace-de-travail) of Guénola SAHUT.

## Set up the catalogue

Install Python 3.12 or later and uv. Install the DejaVu Sans font for the review sheet. Open a shell at the repository root. Set the cache and temporary directory to a disk-backed location on this machine.

```sh
export UV_CACHE_DIR="$HOME/.cache/guenola-sahut-scratch/uv-cache"
export TMPDIR="$HOME/.cache/guenola-sahut-scratch"
mkdir -p "$TMPDIR"
uv sync --locked
```

Create `.local/configuration.toml` and set the root of the source photographs.

```toml
[sources]
root = "/path/to/Site Internet"
```

You can set `GUENOLA_SOURCES` to override this root. The `source` in each catalogue entry is a path relative to the root. The scripts open the source photographs for reading only.

## Propose and adjust a correction

```sh
uv run --locked python scripts/proposer.py \
  'Huile/Maroc/maroc place du marché150x80signature.jpg' \
  --technique huile --serie maroc --titre 'Place du marché'
```

This command creates `catalogue/maroc/place-du-marche.yaml` for a new entry. For an existing entry, edit its settings file. The proposed crop follows a four-sided contour when all four edges have enough contrast. Inspect the proposal before you use it. A contour inside the artwork can look like an edge. On paper, the proposal requires similar light, uniform areas near two opposite edges before it suggests a white reference. Oil paints can look neutral under a colour cast. Use a known neutral area for an oil painting.

| Field | Value |
| --- | --- |
| `source` | Path relative to the source root. |
| `title`, `technique`, `series` | Display title, one of `huile`, `aquarelle` or `sanguine`, and the ASCII identifier of the series. Use lowercase words separated by hyphens for the series and file name. |
| `size_cm` | Two dimensions in centimetres, in the order given in the source file name, or `null` if unknown. |
| `crop` | Four `[x, y]` corners in source pixels: top left, top right, bottom right, bottom left. Coordinates start at zero and follow the source orientation after the EXIF rotation or flip. The generator estimates the output proportions from the mean lengths of opposite sides. |
| `white_reference` | `null` preserves the white balance. Otherwise set `rectangle: [left, top, width, height]` in oriented source pixels. Set `strength` from 0 to 1. Use a neutral reference with detail in all three colour channels. The rectangle can be outside the crop. |
| `black_point`, `white_point` | Input levels on a scale from 0 to 255. Use 0 and 255 to preserve the levels. The generator applies the same level mapping to the three channels after white balance. |
| `rotation` | Optional clockwise rotation after the crop. Use `0`, `90`, `180` or `270`. Use the crop corners to straighten a tilted picture. |
| `notes` | Record the changes and any doubts to check against the work. |

## Generate and review the images

```sh
uv run --locked python scripts/generer.py
uv run --locked python scripts/revue.py
```

Both commands accept a list of catalogue files to select individual works. With no arguments they use the full catalogue. The generator writes one sRGB JPEG per work to `images/<series>/<slug>.jpg`. It limits the long side to 2500 pixels, uses a quality setting of 90 and writes only the copyright in XMP metadata. It converts embedded colour profiles to sRGB and uses the source colour interpretation for untagged files. Perspective correction reads the crop at a bounded size. For large uncompressed TIFF scans with contiguous 8-bit RGB pixels, the loader reads the pixel data from a file mapping. Other TIFF layouts use the libvips decoder. Memory use depends on the strip or tile size of the file.

The review sheet shows the source on the left and the generated image on the right, with the work title underneath. It is saved in `~/.cache/guenola-sahut-scratch/revue/avant-apres.jpg`. Check the signature, paper or canvas edges, and details in dark and light areas. The artist validates each correction against the physical work.

## Find duplicates

```sh
uv run --locked python scripts/doublons.py
```

The report is saved in `~/.cache/guenola-sahut-scratch/revue/doublons.md`. The script reads supported raster formats and lists images larger than 150 MB without decoding them. It groups images by perceptual hash and aspect ratio. It ranks candidates by pixel area and uses file names to identify likely screenshots and collages. Verify the proposed source visually. Large changes in crop can hide a duplicate and similar compositions can match by chance.

## About

Artwork, photographs of artwork and visual identity: all rights reserved to Guénola SAHUT. Code: [Alix ANNERAUD](https://alix.anneraud.fr/).
