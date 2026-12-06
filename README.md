<h1 align="center"><a href="https://www.guenola-sahut.fr/">Guénola SAHUT</a> : œuvres</h1>

Catalogue of the artwork of [Guénola SAHUT](https://www.guenola-sahut.fr/), painter: metadata of each work (title, technique, series, size) and the reproducible correction of its photograph (crop, perspective, paper colour, lighting, white balance, levels). A script reads the original photographs, which stay outside the repository, applies the settings and writes the web sources used by the website and the identity.

Status: prototype of the correction pipeline. No correction is validated yet.

Part of the [espace-de-travail](https://github.com/Guenola-SAHUT/espace-de-travail) of Guénola SAHUT.

## Set up the catalogue

Install Python 3.12 or later and uv. Install the DejaVu Sans font for the review sheet. Open a shell at the repository root. Set the cache directory to a disk-backed location on this machine. The scripts set `TMPDIR` to `~/.cache/guenola-sahut-scratch/temporaire` for the temporary files of libvips.

```sh
export UV_CACHE_DIR="$HOME/.cache/guenola-sahut-scratch/uv-cache"
uv sync --locked
```

Create `.local/configuration.toml` and set the root of the source photographs.

```toml
[sources]
root = "/path/to/Site Internet"
```

You can set `GUENOLA_SOURCES` to override this root. The `source` in each catalogue entry is a path relative to the root. The scripts open the source photographs for reading only.

## What the correction does

The correction removes what the camera or the light added. It does not change the painting: no added saturation, no stylistic grade. The steps run in this order.

1. **Geometry.** The generator crops the photograph to the `crop` quadrilateral and straightens it. It resamples once. For a large source it first averages whole pixels by an integer factor (a box reduction, without interpolation). If the remaining ratio of source pixels to output pixels is more than 1, a Gaussian blur (sigma of 0.5 times the square root of the squared ratio minus one) removes the detail that the warp cannot represent, and then one bicubic warp writes the output. A crop that is a rectangle within one output pixel skips the warp and uses the axis-aligned resize.
2. **Haze.** `black_point` removes a veil of light that is the same in the three channels. It acts in linear light. The black point maps to the `black_floor` level of the catalogue settings. Below the black point, a linear toe maps the range from 0 to the black point onto the range from 0 to `black_floor`. No value is cut to zero and the order of the tones does not change. The toe compresses the shadows below the black point, so use a black point only for a real veil.
3. **Colour, for watercolours and sanguines.** The generator estimates the paper, then maps it to the paper target colour of `catalogue/catalogue.yaml` with one gain per channel in linear light. A smooth roll-off compresses the highlights that the gain pushes above white. The review sheet warns when more than 0.5 % of the pixels exceed white. Pixels that the photograph already clipped to white take the chroma of the paper colour, since they carry no colour. This blend keeps the luminance of the pixel and never lowers a channel, so a ramp of neutral greys stays in order. The roll-off acts on the highest channel of a pixel and scales the other channels by the same ratio, so it does not change the hue. The generator warns when the gain exceeds `gain_limit`, which means an underexposed photograph.
4. **Lighting, for watercolours and sanguines.** The generator estimates the paper on the whole straightened sheet, before the crop to the output window, so that the estimate does not depend on the window. The paper pixels lie in the border, close to the local maximum of the luminance, below the clipping level and above 70 % of the paper level of the border. Their ratios of red to green and of blue to green stay within 6 % (logarithmic) of the median ratios. The ratio test removes the pale strokes of a sanguine or a wash, which are as bright as the paper but have another colour. `flat_field` fits a polynomial surface to the luminance of the paper pixels only. The paper has one colour for the whole sheet: the median colour of the paper pixels at the reference lighting. The correction removes the variation of the luminance surface across the sheet. A multiplicative gain keeps the contrast of a stroke relative to the paper around it, so that pale strokes stay visible. The correction does not remove a colour cast that varies across the sheet (for example paper that is bluer on one side). The generator warns when the surface varies by more than 15 % across the sheet. If the paper covers fewer than three sides of the border, the generator makes no correction and says so. If most of the border is clipped to white, or the paper pixels cover less than 10 % of the border and at least 25 % of it is clipped, the generator applies a uniform gain that scales the luminance of the paper to that of the paper target. It does not correct the lighting and it warns.
5. **Colour, for oil paintings.** An oil painting has no paper to measure. The white balance has three variants, which the review sheet shows side by side: `aucune` (unchanged), `douce` (half of the estimated correction) and `forte` (the whole estimated correction). The estimate is the geometric mean of two estimators: a white patch on the brightest near-neutral pixels and the shades of grey estimate with a norm of 6. The gain stays within a factor of 1.4. The artist chooses the variant.
6. **Presentation, for watercolours and sanguines.** See the `presentation` field below.
7. **Encoding.** sRGB JPEG, quality 90, 4:4:4 chroma, with a compact sRGB profile, an EXIF copyright and XMP rights. No other metadata stays. When the pipeline is the identity and the source is a small untagged sRGB JPEG, the generator copies the file without encoding it again and writes the same metadata.

The conversion from an embedded colour profile to sRGB uses the relative colorimetric intent with black point compensation. The profiles of cameras and scanners are matrix profiles. The perceptual intent has no gamut mapping to offer for them, and the relative intent keeps the hues.

Limits:

- The estimate of the light for an oil painting can mistake a painted colour for a colour cast. For a nearly monochrome subject (for example an orange hull) it is wrong. The artist compares the variants with the physical work.
- A paper that the photograph clipped to white keeps no information about its lighting.
- A sheet with paper on one side only (a narrow bottom strip) gives no reliable surface. Use the `zone` mode with a rectangle, and accept that an uneven lighting stays.

## Propose and adjust a correction

```sh
uv run --locked python scripts/proposer.py \
  'Huile/Maroc/maroc place du marché150x80signature.jpg' \
  --technique huile --serie maroc --titre 'Place du marché'
```

This command creates `catalogue/maroc/place-du-marche.yaml` for a new entry and a preview in `~/.cache/guenola-sahut-scratch/revue/proposition/<slug>.jpg`. The preview shows the proposed crop in green, the white reference rectangle in red and the painted zone in blue. For a watercolour or a sanguine, a second panel shows the straightened sheet with the lighting gain (violet for a gain of 0.8 to yellow for 1.4) and the paper pixels that the estimate uses in red tint.

The proposer suggests a crop only when the outside of the contour is a plain, near-neutral background that is clearly different from the inside, and the four edges have contrast. Otherwise it keeps the full frame. A contour inside the artwork fails this test. Inspect the preview before you use the proposal.

To refresh an existing entry, run `uv run --locked python scripts/proposer.py --mettre-a-jour catalogue/<series>/<slug>.yaml`. The command recomputes `source_sha256`. It recomputes `painted_zone` for watercolours and sanguines in paper mode only, and `black_point` for oil paintings only. It keeps every other field. The proposer suggests a black point only when a uniform veil exists. It cuts the sheet into 6 by 6 tiles and takes the mean of the darkest 2 % of the pixels of each tile. A veil exists when at least one sixth of the tiles are near-neutral (channels within 12 levels) and have dark levels within 8 levels of the darkest near-neutral tile. The black point is then the median of these levels, at most `black_limit` of the catalogue settings, and at least 5. In every other case the proposal is 0: a dark painted colour is not haze. Set a black point by hand for a work that needs one.

| Field | Value |
| --- | --- |
| `source` | Path relative to the source root. |
| `source_sha256` | Fingerprint of the source. The generator stops when the source has another fingerprint. A file of at most 200 MB is hashed completely. For a larger file the fingerprint is the SHA-256 of the first 8 MB, the last 8 MB and the file size in bytes (eight bytes, big endian). |
| `title`, `technique`, `series` | Display title, one of `huile`, `aquarelle` or `sanguine`, and the ASCII identifier of the series. Use lowercase words separated by hyphens for the series and file name. |
| `size_cm` | Two dimensions in centimetres, as `[width, height]` of the image, or `null` if unknown. The generator stops when the order does not match the orientation of the image. |
| `valide` | `false` until the artist validates the correction against the physical work. The generator writes to `images/` only when this value is `true`. |
| `presentation` | `papier` or `image`. For a watercolour or a sanguine, `papier` keeps the paper and trims it to a uniform margin around the painted zone. The margin is `paper_margin` of the catalogue settings, as a fraction of the long side of the painted zone. It is the same for all works, and the paper edges inside it stay. A sheet that has less paper than the margin on one side keeps what it has, and the generator warns that the margin is not uniform. `image` crops to the painted zone. An oil painting always uses `image` and is cropped to the canvas. Change this line for one work, or change the default in the proposer for the whole catalogue. |
| `crop` | Four `[x, y]` corners in source pixels: top left, top right, bottom right, bottom left, clockwise. Coordinates start at zero and follow the source orientation after the EXIF rotation or flip. For `papier`, the corners are the outline of the sheet. The generator rejects a list in another order and says so. The generator estimates the output proportions from the mean lengths of opposite sides. |
| `painted_zone` | `null` or `[left, top, right, bottom]` as fractions of the sheet inside `crop`. The proposer computes it from the difference with the paper surface. A coarse mask at a size of 300 pixels finds the painted area. A second mask keeps strong thin strokes, such as a pencil signature in the margin. A pencil line that is both thinner than one pixel at a size of 1000 pixels and pale (a difference of less than 0.2 in linear light from the paper) is not found. |
| `white_reference` | `mode` is `aucune` (no change), `papier` (watercolours and sanguines: the paper is estimated from the border), `zone` (watercolours and sanguines: the paper colour is the median of `rectangle: [left, top, width, height]` in oriented source pixels) or `variante` (oil paintings: `variante: aucune`, `douce` or `forte`, or three explicit linear `gains`). `strength` from 0 to 1 blends the correction with the identity. |
| `flat_field` | `null` or `strength` from 0 to 1 (0 keeps the lighting), `degree` of the surface (1, 2 or 3) and an optional `region: [left, top, right, bottom]` as fractions of the whole sheet inside `crop`, which replaces the border as the place of the paper pixels. |
| `black_point`, `white_point` | Input levels on a scale from 0 to 255. Use 0 and 255 to preserve the levels. |
| `rotation` | Optional clockwise rotation after the crop. Use `0`, `90`, `180` or `270`. Use the crop corners to straighten a tilted picture. |
| `notes` | Record the changes and any doubts to check against the work. |

The generator checks the keys of every settings file and stops with a message that names the unknown key and the closest valid key.

## Generate and review the images

```sh
uv run --locked python scripts/generer.py
uv run --locked python scripts/revue.py
```

Both commands accept a list of catalogue files to select individual works. With no arguments they use the full catalogue. The generator writes every image to `~/.cache/guenola-sahut-scratch/revue/images/<series>/<slug>.jpg` for review. It writes `images/<series>/<slug>.jpg` only for a work with `valide: true`. It limits the long side to 2500 pixels.

The review sheet is `~/.cache/guenola-sahut-scratch/revue/avant-apres.jpg`. A watercolour or a sanguine shows the source and the correction, with the mean paper colour at the corners that show paper and the spread between them. A corner counts when at least 60 % of its pixels are paper (all channels at least 200, channels within 30 levels of each other). The sheet states the number of counted corners, or that the corners are painted. An oil painting shows the source and the three variants of the white balance, and marks the chosen one. When the work has a black point, each variant uses it, and a fifth cell shows the chosen variant without the black point. A `!` flags a warning, which the command prints in the terminal. Check the signature, the paper or canvas edges and the dark and light areas. The artist validates each correction against the physical work.

## Find duplicates

```sh
uv run --locked python scripts/doublons.py
```

The report is saved in `~/.cache/guenola-sahut-scratch/revue/doublons.md`. The script reads supported raster formats. It hashes a large uncompressed TIFF through a file mapping, without decoding it. It skips a file only when its estimated decoded size is above 1.5 GB. The estimate counts the bytes of each sample, the full image for an interlaced PNG file and the largest strip or tile for a compressed TIFF file. A corrupt file goes to the list of unreadable files and does not stop the report. It groups images by perceptual hash and aspect ratio. It ranks candidates by pixel area. Two files have the same definition when their pixel areas differ by at most 2 %. Among files of the same definition it prefers a lossless file (TIFF, PNG) to a JPEG file. It uses file names to identify likely screenshots and collages. Verify the proposed source visually. Large changes in crop can hide a duplicate and similar compositions can match by chance.

## About

Artwork, photographs of artwork and visual identity: all rights reserved to Guénola SAHUT. Code: [Alix ANNERAUD](https://alix.anneraud.fr/).
