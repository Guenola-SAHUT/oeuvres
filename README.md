<h1 align="center"><a href="https://www.guenola-sahut.fr/">Guénola SAHUT</a> : œuvres</h1>

Catalogue of the artwork of [Guénola SAHUT](https://www.guenola-sahut.fr/), painter: metadata of each work (title, technique, series, size) and the reproducible correction of its photograph (crop, perspective, paper colour, lighting, white balance, levels). A script reads the original photographs, which stay outside the repository, applies the settings and writes the web sources used by the website and the identity.

Status: prototype of the correction pipeline. No correction is validated yet.

Part of the [espace-de-travail](https://github.com/Guenola-SAHUT/espace-de-travail) of Guénola SAHUT.

## Set up the catalogue

Install [mise](https://mise.jdx.dev/) and the DejaVu Sans font for the review sheet. Open a shell at the repository root. `mise.toml` pins Python 3.13 (the same minor version as `.python-version`; `pyproject.toml` requires 3.12 or later) and uv, and it sets the cache directory of uv to a disk-backed location. The scripts set `TMPDIR` to `~/.cache/guenola-sahut-scratch/temporaire` for the temporary files of libvips.

```sh
mise install
mise run install
```

`mise run install` runs `uv sync --locked`. These tasks run the commands of this document with `uv run --locked`. A task passes its arguments after `--`, for example `mise run proposer -- --help`.

| Task | Command |
| --- | --- |
| `mise run proposer` | `scripts/proposer.py` |
| `mise run generer` | `scripts/generer.py` |
| `mise run generer-apercus` | `scripts/generer.py --apercu` |
| `mise run publier-apercus` | `scripts/publier_apercus.py` |
| `mise run revue` | `scripts/revue.py` |
| `mise run doublons` | `scripts/doublons.py` |
| `mise run planches-doublons` | `scripts/planches_doublons.py` |
| `mise run verifier-sources-odoo` | `scripts/verifier_sources_odoo.py` |
| `mise run verifier-doublons` | `scripts/verifier_doublons.py` |
| `mise run verifier-calibration` | `scripts/verifier_calibration.py` |

Without mise, install Python 3.12 or later and uv, set `UV_CACHE_DIR` to a disk-backed location (for example `export UV_CACHE_DIR="$HOME/.cache/guenola-sahut-scratch/uv-cache"`) and run `uv sync --locked`.

Create `.local/configuration.toml` and set the root of the source photographs.

```toml
[sources]
root = "/path/to/Site Internet"
```

You can set `GUENOLA_SOURCES` to override this root. The `source` in each catalogue entry is a path relative to the root. The scripts open the source photographs for reading only. With `source_scope: documents`, the path starts at the parent of the configured root.

Some works use a public Odoo export until the artist supplies an original. The `sources-odoo` branch contains one root commit with the exports at their catalogue paths under `Archives Odoo/`. Its `manifest.json` maps each path to the original URL and its SHA-256 fingerprint. The branch contains public exports only.

The generator uses a local copy or a cached copy if its SHA-256 matches the catalogue. When it needs to download a file, it tries the `sources-odoo` branch first, then the recorded `source_url`. It retries temporary network failures and checks the SHA-256 before it writes a download to the scratch cache. Run `mise run verifier-sources-odoo` to check the provisional sources. Keep paths stable when updating the branch. Update the manifest and the catalogue together if a source changes. Keep the existing exports when adding an entry.

## What the correction does

The correction removes what the camera or the light added. It does not change the painting: no added saturation, no stylistic grade. The steps run in this order.

1. **Geometry.** The generator crops the photograph to the `crop` quadrilateral and straightens it. It resamples once. For a large source it first averages whole pixels by an integer factor (a box reduction, without interpolation). If the remaining ratio of source pixels to output pixels is more than 1, a Gaussian blur (sigma of 0.5 times the square root of the squared ratio minus one) removes the detail that the warp cannot represent, and then one bicubic warp writes the output. A crop that is a rectangle within one output pixel skips the warp and uses the axis-aligned resize.
2. **Haze.** `black_point` removes a veil of light that is the same in the three channels. It acts in linear light. The black point maps to the `black_floor` level of the catalogue settings. Below the black point, a linear toe maps the range from 0 to the black point onto the range from 0 to `black_floor`. No value is cut to zero and the order of the tones does not change. The toe compresses the shadows below the black point, so use a black point only for a real veil.
3. **Colour, for watercolours and sanguines.** The generator estimates the paper, then maps it to the paper target colour of `catalogue/catalogue.yaml` with one gain per channel in linear light. A smooth roll-off compresses the highlights that the gain pushes above white. The review sheet warns when more than 0.5 % of the pixels exceed white. Pixels that the photograph already clipped to white take the chroma of the paper colour, since they carry no colour. This blend keeps the luminance of the pixel and never lowers a channel, so a ramp of neutral greys stays in order. The roll-off acts on the highest channel of a pixel and scales the other channels by the same ratio, so it does not change the hue. The generator warns when the gain exceeds `gain_limit`, which means an underexposed photograph.
4. **Lighting, for watercolours and sanguines.** The generator estimates the paper on the whole straightened sheet, before the crop to the output window, so that the estimate does not depend on the window. The paper pixels lie in the border, close to the local maximum of the luminance, below the clipping level and above 70 % of the paper level of the border. Their ratios of red to green and of blue to green stay within 6 % (logarithmic) of the median ratios. The ratio test removes the pale strokes of a sanguine or a wash, which are as bright as the paper but have another colour. `flat_field` fits a polynomial surface to the luminance of the paper pixels only. The paper has one colour for the whole sheet: the median colour of the paper pixels at the reference lighting. The correction removes the variation of the luminance surface across the sheet. A multiplicative gain keeps the contrast of a stroke relative to the paper around it, so that pale strokes stay visible. The correction does not remove a colour cast that varies across the sheet (for example paper that is bluer on one side). The generator warns when the surface varies by more than 15 % across the sheet. If the paper covers fewer than three sides of the border, the generator makes no correction and says so. If most of the border is clipped to white, or the paper pixels cover less than 10 % of the border and at least 25 % of it is clipped, the generator applies a uniform gain that scales the luminance of the paper to that of the paper target. It does not correct the lighting and it warns.
5. **Colour, for oil paintings.** An oil painting has no paper to measure. A photograph with a calibration sheet and a grey card gives exact gains: see [Calibration sheet and grey card](#calibration-sheet-and-grey-card). For such a work, the generator reads the crop in linear light as float values that the conversion to sRGB does not clip, applies the black point, the gains and the roll-off, and encodes to 8-bit sRGB once at the end. A saturated colour of a wide gamut (Display P3) is not clipped before the gains. A work without a calibration keeps the 8-bit path, and its output does not change. Without a sheet, the white balance has three variants, which the review sheet shows side by side: `aucune` (unchanged), `douce` (half of the estimated correction) and `forte` (the whole estimated correction). The estimate is the geometric mean of two estimators: a white patch on the brightest near-neutral pixels and the shades of grey estimate with a norm of 6. The gain stays within a factor of 1.4. The artist chooses the variant.
6. **Presentation, for watercolours and sanguines.** See the `presentation` field below.
7. **Encoding.** AVIF, see [Format of the web images](#format-of-the-web-images). The generator encodes every output, including a work that no correction changes.

The conversion from an embedded colour profile to sRGB uses the relative colorimetric intent with black point compensation. The profiles of cameras and scanners are matrix profiles. The perceptual intent has no gamut mapping to offer for them, and the relative intent keeps the hues.

Limits:

- The estimate of the light for an oil painting can mistake a painted colour for a colour cast. For a nearly monochrome subject (for example an orange hull) it is wrong. The artist compares the variants with the physical work.
- A paper that the photograph clipped to white keeps no information about its lighting.
- A sheet with paper on one side only (a narrow bottom strip) gives no reliable surface. Use the `zone` mode with a rectangle, and accept that an uneven lighting stays.

## Calibration sheet and grey card

A photograph of an oil painting has no neutral reference. The painter therefore photographs each work with a printed calibration sheet and a grey card next to it, in the same plane and in the same light. The pipeline then corrects the colour of an oil painting exactly and measures the real size of every work. A watercolour or a sanguine uses the sheet for the size and for the position of the sheet only: the paper target of the catalogue stays its colour correction, and the grey card only checks that correction. The protocol of the painter is `calibration/LIRE-AVANT-LA-PHOTO.md` (French, one page, with a printable PDF).

The sheet is trusted for geometry only: black ink on white paper, no colour patch. A home printer gives no neutral grey, and office paper has optical brighteners. The colour reference is a purchased grey card that lies in a marked zone of the sheet.

### Print the sheets

```sh
uv run --locked python scripts/feuille_calibration.py
uv run --locked python scripts/protocole.py
```

| File | Contents |
| --- | --- |
| `calibration/disposition.yaml` | The layout of both sheets (identifiers and positions of the markers, rulers, zone of the grey card, supported cards). The generator and the detector read this one file. Print the sheets again after a change. |
| `calibration/feuille-a4.svg`, `calibration/feuille-a4.pdf` | A4 portrait. Four ArUco markers (dictionary 4x4_50, identifiers 0 to 3, 30 mm) with a white quiet zone, a ruler with millimetre ticks on the top and left edges, a segment labelled "Ce segment doit mesurer 100 mm" to check the print scale, and the zone "Posez ici la carte grise". The frame is 134 x 104 mm: it holds the Caruba Charte de Gris (130 x 100 mm). A dashed outline in the top left corner of the frame marks the place of the Calibrite ColorChecker Gray Balance Mini (109 x 63.5 mm). |
| `calibration/feuille-bande.svg`, `calibration/feuille-bande.pdf` | A4 landscape page with two strips of 297 x 105 mm and a cut line, for small works. The page is 210 mm high, so two strips fit, not three. The markers have identifiers 4 to 7 (20 mm). The frame is 114 x 68 mm and holds the Calibrite card. The Caruba card does not fit. |
| `calibration/LIRE-AVANT-LA-PHOTO.md`, `calibration/LIRE-AVANT-LA-PHOTO.pdf` | The protocol of the painter. `scripts/protocole.py` renders the PDF from the Markdown file and stops when the text does not fit on one page. |

Print at 100 % (no "fit to page"). Measure the 100 mm segment with a ruler. A different length means that the printer scaled the page. The pipeline cannot detect the print scale: the comparison with the size in the file name is the safety net. Every PDF file asks the viewer not to scale the page when it prints (`/ViewerPreferences << /PrintScaling /None >>` in the catalogue of the PDF).

### Photograph and process

The pipeline reads JPEG, HEIC and HEIF (the iPhone format), TIFF and PNG. It does not read RAW files. libvips has no HEVC decoder in the pyvips wheel, so `pillow-heif` decodes HEIC and HEIF files. The embedded ICC profile (Display P3 on an iPhone) is converted to sRGB. A file that declares its primaries without an ICC profile is read as sRGB. The EXIF tag `FocalLengthIn35mmFilm` (26 mm on the main lens of the iPhone 11) gives the focal length: a photograph without it loses some precision (see the position model below).

```sh
uv run --locked python scripts/proposer.py \
  'Huile/Maroc/Originaux/Huile - Place du marché 150x80.heic' \
  --technique huile --serie maroc --titre 'Place du marché'
```

The proposer detects the sheet by itself in a photograph of any technique. These options change this:

| Option | Effect |
| --- | --- |
| `--feuille` | Stop with an error when the photograph shows no sheet. |
| `--sans-feuille` | Ignore the sheet. Use this for an old photograph that has none. |
| `--carte NOM` | Name the grey card when the detector names it wrong. The command line accepts the names of `calibration/disposition.yaml` only (`calibrite-gray-balance-mini` or `caruba-charte-de-gris`). |
| `--exposition` | Also set the exposure of an oil painting: the grey card reaches the level `card_level` of `catalogue/catalogue.yaml` (118, an 18 % grey). The command stops if the card fails the level check below. For a watercolour or sanguine with a calibration sheet, it warns and ignores the option. |
| `--profondeur MILLIMETRES` | Distance from the sheet to the front face of the work. Positive when the front face is nearer to the camera than the sheet. It corrects the measured size (see Size below). |

`--mettre-a-jour` measures the sheet again for an entry that has a `calibration`. Run it after a change of the source or of `crop`. If the camera position is known, it keeps `profondeur_millimetres` unless `--profondeur` gives another value.

### What the detection does

1. **Markers.** The detector looks for the markers of the layout on copies of the photograph of 1600, 3200 and 6400 pixels on the long side (never larger than the photograph). It keeps the largest copy that shows as many markers as the others, because its corners are more precise. It maps the corners to the positions of the layout. It drops a marker whose corners lie more than 1.5 mm from their expected position in the plane of the sheet, and warns above 0.8 mm (a folded or curled sheet). It needs at least 3 markers. With fewer, it stops and says how many it found. A marker that appears twice, or markers of two sheets, make a copy unusable (two strips in the photograph). The detector stops with an error only when no copy is free of this problem. When another copy is free of it, the detector continues and warns.
2. **Position model.** The detector first fits a homography (8 unknowns) and uses it to drop a marker. When the photograph has the EXIF focal length, it then solves the pose of the camera (6 unknowns) with `cv2.solvePnP` (planar solver, then a least squares refinement). The focal length in pixels is the value of `FocalLengthIn35mmFilm` times the diagonal of the image in pixels divided by 43.267 mm, the diagonal of a 35 mm film frame. The optical centre is the centre of the image. The pose replaces the homography when its residual stays within the larger of 0.8 mm and 1.5 times the residual of the homography plus 0.2 mm. Otherwise (a cropped photograph, an ultra wide lens, a distorted image) the detector keeps the homography and warns. A photograph without a focal length keeps the homography and warns. The pose stays precise far from the sheet, where the homography does not: in a simulation with a corner noise of 0.5 pixel and a work of 150 x 80 cm next to one A4 sheet, the width has an error of about 0.2 % (one standard deviation) with the pose and about 1.2 % with the homography (4 markers), and about 0.3 % with the pose and about 3.8 % with the homography when a marker is hidden. A focal length that is wrong by 10 % changes the size by less than 1 %. The settings store `focale_pixels` only when the pose model was used. A focal length below 20 mm (equivalent) gives a warning: use the 1x lens.
3. **Scale.** The scale is the number of source pixels per millimetre at the centre of the sheet. The settings store its inverse, `echelle_millimetres_par_pixel`. The position model, not this number, gives the size of the work, since the scale changes across a tilted photograph.
4. **Grey card.** The detector rectifies the zone from the source photograph (at most 4 pixels per millimetre, 16 bits). It does not assume a card size or a position. It finds the flat areas of the zone, ignores the areas that are at least 75 % as bright as the blank paper of the sheet, and keeps the largest one. The flatness test allows more relative variation at low light levels. The allowance uses a fixed noise floor and a term that grows with the square root of the signal in linear light. It names the card from the size of that area (within 8 % of a card of `calibration/disposition.yaml`). An unknown size stops the command unless `--carte` names a supported card. It measures the colour inside the area, 2 mm away from its edge, without the clipped pixels and the reflections. The estimate is the mean between the 25th and the 75th percentile of each channel. It warns when the card has an uneven light (a spread above 5 %), a reflection (above 2 % of the pixels), two levels of brightness (a shadow), a size that does not match a card (partly hidden), or a strong colour cast. If the detector finds no usable card, it distinguishes a large dark area with too much variation from a zone as bright as the paper. **Card level:** the detector divides the level of the card by the level of the blank paper of the sheet. A grey card of 18 % on office paper gives about 0.2. It warns outside 0.12 to 0.35 (the black card of a set of three, or a card in shadow), and with `--exposition` it stops.
5. **Gains.** The gains are in linear light and make the card neutral with its own luminance (`gain = luminance / colour`). With `--exposition`, they also scale the card to the level `card_level`. The settings store the colour of the card in linear light (`couleur_carte`). For an oil painting, the generator computes the gains from this colour after the black point and the white point, because the levels act on the card as on every pixel. The stored `gains` are the values at proposal time, without a black point, and serve as a record. The proposer suggests no black point for an oil painting that has a calibration.
6. **Residual cast.** One gain makes the card neutral. The tone curve of a phone is not a gain, so that the lighter and the darker tones can keep a cast. After the gains, the detector measures the neutrality of the blank white paper of the sheet and of the black border of the markers, as the deviation of each channel from a neutral colour of the same luminance. This neutrality check warns when the paper deviates by more than 6 % (a blue up to +10 % is accepted, since the paper has optical brighteners) and when the ink deviates by more than 15 %. It checks the sheet after the card gains. Deep Fusion cannot be disabled on an iPhone and is acceptable. The Night mode (yellow moon icon) must be off.
7. **Size.** The detector maps the four corners of `crop` to a plane parallel to the sheet and measures the sides in millimetres. It warns when opposite sides differ by more than 3 % or an angle is more than 2.5 degrees away from a right angle: the sheet is then not in the plane of the work. **Depth:** the front face of a thick canvas is nearer to the camera than a sheet that touches the wall, and the size is then too large by d / (D - d), with d the distance between the planes and D the distance of the camera (+2.7 % for a stretcher of 4 cm at 1.5 m, +4.6 % for a stretcher of 2 cm at 0.45 m). The protocol asks the painter to put a spacer of the same thickness under the sheet. As an alternative, `calibration.profondeur_millimetres` gives d, and the pose model moves the measuring plane by d. If the camera position is unknown, the proposer warns and stores a depth of zero. **Uncertainty:** the detector simulates the measure (300 draws with a fixed seed): it adds noise to the corners of the markers that it used (the residual of the fit, at least 0.3 pixel), draws a focal length (3 % of uncertainty) and an optical centre (15 pixels), fits the position again and measures `crop`. The spread of the sizes, combined with a floor of 0.5 % for the lens distortion, is the uncertainty (one standard deviation, stored as `incertitude_taille_pourcent`). When twice the uncertainty is above 3 %, the detector stores no size and says why (for example 3 markers, no focal length and a work five times larger than the sheet). The comparison with the size in the file name warns when the difference exceeds 3 % or twice the uncertainty. The size in the file name stays in `size_cm`. The generator measures the size again on every run, from the corners of the sheet (`feuille`), `marqueurs`, `focale_pixels`, `bruit_pixels`, `profondeur_millimetres` and the current `crop`, so that a change of `crop` never leaves an old size. `calibration.taille_mesuree_cm` records the size at proposal time. Place the sheet beside the middle of a long side of a large work, not at a corner.
8. **Crop.** The crop must not contain the sheet. The proposer paints the sheet with the colour of the wall before it searches for the contour of the work. The generator stops when more than 1 % of the crop is inside `calibration.feuille`. When the proposer finds no contour, it keeps the full frame and writes a note: set `crop` to the four corners of the work by hand.
9. **Watercolours and sanguines.** The sheet is detected in the photograph of every technique. It is hidden from the contour search and from the paper estimate (the proposer makes no paper estimate when the crop contains the sheet). It gives the size and the position of the sheet. The paper target of the catalogue stays the colour correction (a deliberate normalisation). The grey card only checks it: the generator and the proposer warn when the paper, corrected with the card gains, is more than 8 % below neutral in blue (warm), more than 10 % above neutral in blue, or more than 6 % from neutral in red or green. The blue limit above neutral matches the §6 sheet-paper limit. These limits flag ivory paper (250, 246, 232, about -12.3 % blue) and cream paper (238, 226, 198, about -26.3 % blue). They accept the catalogue target (246, 244, 240, about -3.8 % blue) and slightly blue paper (242, 244, 247, about +3.0 % blue). This chroma check compares the work paper with neutral after the card gains. It is separate from the §6 neutrality check, which measures white sheet paper after the card gains. A larger difference can indicate tinted paper or different light on the card and the work. The measured size is the size of the crop, which is the sheet of paper for the presentation `papier`. The sheet must lie in the plane of the paper.

### Limits

- One gain is exact at the grey level of the card. A phone applies a tone curve and local tone mapping. Darker and lighter tones can keep a slight colour cast. The detector measures this cast on the sheet and warns, but it does not correct it. A chart with several grey levels would correct it (see below).
- The size is exact only when the measuring plane is the plane of the front face of the work. Use a spacer under the sheet, or set `profondeur_millimetres` (the pose model needs the focal length). For a framed work, the sheet lies at the level of the front of the frame, and the measured size is the visible area.
- The lens distortion is not corrected. The 1x lens of the iPhone 11 distorts little. The 0.5x lens distorts a lot. The uncertainty of the size includes a floor of 0.5 % for it.
- A recropped or resized photograph can lose its focal length. A photograph that a messaging application recompressed often has no EXIF data. Send the photograph in full size.
- The detector warns about a card that it does not know, but it still uses the grey area that it finds.

### Add a ColorChecker chart later

The layout keeps each reference of a sheet under `references`, with a `type`. Only `grey_card` exists. A chart needs these changes:

1. Add a reference of type `patches` to `calibration/disposition.yaml` (the shape is in the comment at the end of the file), with the position and the sRGB reference value of each patch.
2. Draw its zone in `draw_reference` of `scripts/feuille_calibration.py`.
3. Measure the patches in `measure_reference` of `scripts/calibration.py`. Both functions refuse an unknown type with a clear message.
4. Replace the three gains by one curve for each channel in `correct` of `scripts/generer.py`. The patches give several grey levels, which cancels the residual cast of the tone curve.

### Check the pipeline without a real photograph

```sh
uv run --locked python scripts/verifier_calibration.py
```

The script renders the printed sheet (from the SVG file) next to an existing catalogue image, with a grey card, in a known perspective and under a known colour cast, with sensor noise, a reflection on the card and JPEG compression. The photographs carry the EXIF focal length (26 mm), except the strip. The script writes the images to `~/.cache/guenola-sahut-scratch/calibration/`. It checks four photographs (A4 with each card, strip without focal length, Display P3 profile, JPEG and HEIC) and these special scenes:

- a front face 30 mm in front of the sheet, with and without `profondeur_millimetres`, and without a focal length;
- a work of 150 x 80 cm next to one A4 sheet, with 4 and 3 markers, with and without a focal length;
- a black card or a grey card in shadow (warning, and stop with `--exposition`);
- a watercolour with the sheet in the frame, on a tinted paper and on a white paper (sheet hidden from the crop, size measured, paper target kept, card cross-check);
- a tone curve that one gain cannot cancel (the neutrality warning fires when the curve is strong);
- a colour outside the gamut of sRGB, and a focal length that does not agree with the markers.

It also checks the errors (card missing, two markers visible, no sheet, size that differs by more than 3 %). The tolerances are 1 % for the scale and the size, and 2 % for the gains and for the colours of the work after the correction. The command exits with a non-zero status when a check fails. `--scenario NAME` runs one scenario or one special scene.

## Propose and adjust a correction

```sh
uv run --locked python scripts/proposer.py \
  'Huile/Maroc/maroc place du marché150x80signature.jpg' \
  --technique huile --serie maroc --titre 'Place du marché'
```

This command creates `catalogue/maroc/place-du-marche.yaml` for a new entry and a preview in `~/.cache/guenola-sahut-scratch/revue/proposition/<slug>.jpg`. The preview shows the proposed crop in green, the white reference rectangle in red and the painted zone in blue. For a watercolour or a sanguine, a second panel shows the straightened sheet with the lighting gain (violet for a gain of 0.8 to yellow for 1.4) and the paper pixels that the estimate uses in red tint.

The proposer suggests a crop only when the outside of the contour is a plain, near-neutral background that is clearly different from the inside, and the four edges have contrast. Otherwise it keeps the full frame. A contour inside the artwork fails this test. Inspect the preview before you use the proposal.

To refresh an existing entry, run `uv run --locked python scripts/proposer.py --mettre-a-jour catalogue/<series>/<slug>.yaml`. The command recomputes `source_sha256`. It recomputes `painted_zone` for watercolours and sanguines in paper mode only, and `black_point` for oil paintings without a calibration only. It keeps every other field. The proposer suggests a black point only when a uniform veil exists, and never for an oil painting with a calibration (the grey card gives the colour, and a black point would shift the card). It cuts the sheet into 6 by 6 tiles and takes the mean of the darkest 2 % of the pixels of each tile. A veil exists when at least one sixth of the tiles are near-neutral (channels within 12 levels) and have dark levels within 8 levels of the darkest near-neutral tile. The black point is then the median of these levels, at most `black_limit` of the catalogue settings, and at least 5. In every other case the proposal is 0: a dark painted colour is not haze. Set a black point by hand for a work that needs one.

| Field | Value |
| --- | --- |
| `source` | Path relative to the source root. |
| `source_sha256` | Fingerprint of the source. The generator stops when the source has another fingerprint. A file of at most 200 MB is hashed completely. For a larger file the fingerprint is the SHA-256 of the first 8 MB, the last 8 MB and the file size in bytes (eight bytes, big endian). |
| `title`, `technique`, `series` | Display title, one of `huile`, `aquarelle` or `sanguine`, and the ASCII identifier of the series. Use lowercase words separated by hyphens for the series and file name. |
| `description` | Optional. French text alternative of the image for a blind visitor, one sentence of 60 to 160 characters. It does not repeat the title or the technique. |
| `title_english`, `description_english` | Optional. English translation of `title` and `description`, for the English pages of the website. A name of a person or a place stays in French. |
| `detail` | Optional. Centre of the close-up that the website shows under the whole work, as `[x, y]` fractions of the image, from the top left corner. Choose a place where the brushwork is visible. The website shows no close-up when the image is less than 1613 pixels wide. |
| `size_cm` | Two dimensions in centimetres, as `[width, height]` of the image, or `null` if unknown. The generator stops when the order does not match the orientation of the image. With a `calibration`, the generator measures the current `crop` again and warns when `size_cm` differs from the result by more than 3 % or twice the uncertainty. |
| `order` | Optional position in the former gallery, starting at 1. |
| `valide` | `false` until the artist validates the correction against the physical work. The generator writes to `images/` only when this value is `true`. |
| `withheld` | Optional. `true` keeps the work off every website, including the test website: for example, the image shows the name and the address of a client. The generator writes only the review image. A withheld work cannot have `valide: true`. |
| `presentation` | `papier` or `image`. For a watercolour or a sanguine, `papier` keeps the paper and trims it to a uniform margin around the painted zone. The margin is `paper_margin` of the catalogue settings, as a fraction of the long side of the painted zone. It is the same for all works, and the paper edges inside it stay. A sheet that has less paper than the margin on one side keeps what it has, and the generator warns that the margin is not uniform. `image` crops to the painted zone. An oil painting always uses `image` and is cropped to the canvas. Change this line for one work, or change the default in the proposer for the whole catalogue. |
| `crop` | Four `[x, y]` corners in source pixels: top left, top right, bottom right, bottom left, clockwise. Coordinates start at zero and follow the source orientation after the EXIF rotation or flip. For `papier`, the corners are the outline of the sheet. The generator rejects a list in another order and says so. The generator estimates the output proportions from the mean lengths of opposite sides. |
| `painted_zone` | `null` or `[left, top, right, bottom]` as fractions of the sheet inside `crop`. The proposer computes it from the difference with the paper surface. A coarse mask at a size of 300 pixels finds the painted area. A second mask keeps strong thin strokes, such as a pencil signature in the margin. A pencil line that is both thinner than one pixel at a size of 1000 pixels and pale (a difference of less than 0.2 in linear light from the paper) is not found. |
| `white_reference` | `mode` is `aucune` (no change), `papier` (watercolours and sanguines: the paper is estimated from the border), `zone` (watercolours and sanguines: the paper colour is the median of `rectangle: [left, top, width, height]` in oriented source pixels) or `variante` (oil paintings: `variante: aucune`, `douce` or `forte`, or three explicit linear `gains`). `strength` from 0 to 1 blends the correction with the identity. |
| `calibration` | Absent or `null` without a calibration sheet. The proposer writes it for every technique: `source: feuille`, `disposition` (`a4` or `bande`), `carte` (the grey card: `calibrite-gray-balance-mini`, `caruba-charte-de-gris`), `gains` (three gains in linear light at proposal time, a record), `couleur_carte` (the colour of the card in linear light, from which the generator computes the gains of an oil painting), `exposition` (`true` when the gains also set the exposure, oil paintings only), `echelle_millimetres_par_pixel` (millimetres per source pixel at the centre of the sheet), `feuille` (the four corners of the sheet in source pixels), `marqueurs` (the identifiers that the fit used), `focale_pixels` (the focal length in pixels, or `null` when the pose model was not used), `bruit_pixels` (the noise of the marker corners in pixels, one standard deviation), `profondeur_millimetres` (optional, 0 by default: the front face of the work is that many millimetres nearer to the camera than the sheet, see Size above), `taille_mesuree_cm` (the size of the work in the measuring plane at proposal time, or `null` when the measure is too uncertain) and `incertitude_taille_pourcent` (one standard deviation, in percent). For an oil painting, the gains replace the white balance variant: set `white_reference` to `mode: aucune`. The generator stops when `white_reference.mode` is `variante`. For a watercolour or a sanguine, keep `white_reference` as it is: the calibration gives the size and a cross-check only. |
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

Both commands accept a list of catalogue files to select individual works. With no arguments they use the full catalogue. The generator writes every image to `~/.cache/guenola-sahut-scratch/revue/images/<series>/<slug>.avif` for review. It writes `images/<series>/<slug>.avif` only for a work with `valide: true`. It limits the long side to 2500 pixels. Generating all 101 working versions took 2 minutes and 28 seconds on the catalogue workstation, with the provisional sources already cached.

Run `mise run generer-apercus` to export local working versions to `apercus/<series>/<slug>.avif` for the test website. The generator uses the same AVIF settings and metadata as for validated images. It caps the long side of working versions at 2560 pixels and removes the local working version when it generates a validated image.

Run `mise run publier-apercus` after a catalogue change to regenerate and publish all working versions. The task requires a clean `main` at the commit published on `origin/main`. It generates only the unvalidated works in an empty scratch directory. After generation succeeds, it force-pushes a single root commit to `origin/apercus`. The push checks that the remote branch still points to the commit it read before generation. Commit the catalogue settings and validated images on `main`.

To deploy the updated test website immediately, run the deployment workflow in the website repository. GitHub CLI needs an account with permission to run that workflow.

```sh
gh workflow run deploy-website.yml --repo Guenola-SAHUT/website --ref main
```

The daily website build also picks up the new catalogue and working versions.

The review sheet is `~/.cache/guenola-sahut-scratch/revue/avant-apres.jpg`. A watercolour or a sanguine shows the source and the correction, with the mean paper colour at the corners that show paper and the spread between them. A corner counts when at least 60 % of its pixels are paper (all channels at least 200, channels within 30 levels of each other). The sheet states the number of counted corners, or that the corners are painted. An oil painting with a `calibration` shows the source (with the outline of the sheet in orange and the crop in green) and the correction by the grey card, with the card name, the gains, the measured size with its uncertainty and the scale. A watercolour or a sanguine with a `calibration` also shows the outline of the sheet and its measured size. Any other oil painting shows the source and the three variants of the white balance, and marks the chosen one. When the work has a black point, each variant uses it, and a fifth cell shows the chosen variant without the black point. A `!` flags a warning, which the command prints in the terminal. Check the signature, the paper or canvas edges and the dark and light areas. The artist validates each correction against the physical work.

### Format of the web images

The web sources are AVIF files (AV1 compression). These settings are in `catalogue/catalogue.yaml`:

| Setting | Value | Meaning |
| --- | --- | --- |
| `avif_quality` | 85 | Quality from 1 to 100. |
| `avif_chroma` | `"4:4:4"` | Chroma sampling. `"4:4:4"` keeps the colour at full resolution. `"4:2:0"` halves it. |
| `avif_effort` | 3 | Encoder effort from 0 (fastest) to 9 (slowest). |

The image is 8 bits per channel in sRGB. The file carries the compact sRGB ICC profile, the EXIF copyright and artist, and the XMP rights. The file keeps no camera, location or descriptive metadata. Libvips adds technical EXIF fields for orientation, dimensions, resolution and colour space.

Reasons for the format:

- **Size.** On the 15 catalogued works, AVIF at quality 85 is 29 % smaller than JPEG at quality 90 with 4:4:4 chroma (12.3 MB instead of 17.4 MB). The decoded pixels stay close to the former JPEG web images (a peak signal-to-noise ratio from 34.6 to 47.1 dB, mean 41.0 dB). The artist still needs to check the visual result.
- **Reader.** sharp, which Astro uses for the images of the website, reads AVIF.
- **JPEG XL.** The libvips of the pipeline and the prebuilt sharp of Astro do not read or write JPEG XL.

The effort has little effect on the size and a large effect on the time. For `place-du-marche` at 2500 pixels on the long side, effort 3 takes about 2 seconds, effort 4 about 11 seconds, effort 6 about 27 seconds and effort 9 about 86 seconds. The files are within 1.2 % of the same size. Two runs write byte-identical files when `VIPS_CONCURRENCY` is 2.

A reader of `images/` accepts `.avif`, `.jpg` and `.jpeg`, regardless of the case of the suffix. It prefers AVIF to JPEG (`find_web_image` in `scripts/commun.py`). The generator writes `.avif` only. After it writes a validated work, remove any old JPEG file with `git rm`. The review sheet and the duplicate sheets stay JPEG files, because they are for viewing only.

**Print.** A PDF file cannot embed an AVIF image. A script that builds a PDF file (for example the scripts of the identity repository) must first convert the AVIF file to JPEG or PNG. With pyvips: `pyvips.Image.new_from_file("image.avif").write_to_file("image.png")`. PNG keeps the decoded pixels without a second loss. JPEG adds a second lossy step.

## Find duplicates

```sh
uv run --locked python scripts/doublons.py
uv run --locked python scripts/planches_doublons.py
```

The Markdown report is saved in `~/.cache/guenola-sahut-scratch/revue/doublons.md`. The review page and JPEG contact sheets are saved in `~/.cache/guenola-sahut-scratch/revue/doublons/`. Open `index.html` in a browser. The page stores choices in that browser. The **Exporter** button downloads `doublons.yaml`.

The decision file is `catalogue/doublons.yaml`. Each item records the sorted `members` paths that identify the group. A duplicate decision gives the kept path and all discarded paths. A distinct decision sets `distincts: true`. Group numbers are for display only. The report lists decisions that match no current group as stale. A group that gains a member has a different member set and needs review again.

```yaml
groups:
  - number: 1
    kept: "Huile/Maroc/Originaux/Place du marché.tif"
    discarded:
      - "Huile/Maroc/Place du marché.jpg"
  - number: 2
    distincts: true
```

Copy the exported file to `catalogue/doublons.yaml` and commit it after the artist reviews the choices. Both duplicate commands skip groups only when their member paths match a saved decision. The file records paths relative to the source root.

The scripts read the source formats of the pipeline: JPEG, HEIC, HEIF, TIFF and PNG. They skip other formats, such as WebP, without a message. They hash a large uncompressed TIFF through a file mapping, without decoding it. They skip a file only when its estimated decoded size is above 1.5 GB. The estimate counts the bytes of each sample, the full image for an interlaced PNG file and the largest strip or tile for a compressed TIFF file. A corrupt file goes to the list of unreadable files and does not stop the report. The scripts group images by perceptual hash and aspect ratio. They rank candidates by pixel area. Two files have the same definition when their pixel areas differ by at most 2 %. Among files of the same definition they prefer a lossless file (TIFF, PNG) to a JPEG file. They use file names to identify likely screenshots and collages. Verify the proposed source visually. Large changes in crop can hide a duplicate and similar compositions can match by chance.

## About

Artwork, photographs of artwork and visual identity: all rights reserved to Guénola SAHUT. Code: [Alix ANNERAUD](https://alix.anneraud.fr/).
