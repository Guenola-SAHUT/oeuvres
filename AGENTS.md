# AGENTS.md

Catalogue of the artwork of Guénola SAHUT (guenola-sahut.fr), a French painter. Part of the [espace-de-travail](https://github.com/Guenola-SAHUT/espace-de-travail).

## Principle

Correct the photograph, never the painting. A correction removes what the camera added (colour cast, haze, perspective, background, paper or canvas margins). It does not make the painting "better": no added saturation, no stylistic grading. The artist validates every correction against the physical work.

## Sources

The original photographs and scans are in `~/Documents/Guénola SAHUT/Site Internet/` (4.4 GB, outside the repository). The scripts read this path from a local, ignored setting; they never write into it. The `sources-odoo` branch holds the public exports of the former site and their SHA-256 manifest in a single root commit. Keep these files outside `main`. The generator checks the fingerprint before caching an export.

## Layout

| Path | Contents |
| --- | --- |
| `scripts/` | Commands to propose settings, generate AVIF images, build a review sheet and find duplicates. Calibration: `feuille_calibration.py` (generates the sheets), `calibration.py` (detects the sheet and measures the grey card and the size), `dessin.py` (SVG and PDF drawing), `protocole.py` (PDF of the protocol) and `verifier_calibration.py` (synthetic test). |
| `calibration/` | Printable calibration sheets (SVG and PDF), their layout `disposition.yaml` (read by the generator and the detector) and the protocol of the painter `LIRE-AVANT-LA-PHOTO.md` with its PDF. |
| `catalogue/catalogue.yaml` | Settings shared by every work: paper target colour, paper margin, black floor, highlight roll-off, variant strengths, AVIF quality, chroma and effort. |
| `catalogue/<series>/<slug>.yaml` | Source path, source fingerprint, artwork details and correction settings for one work. |
| `images/<series>/<slug>.avif` | Reproducible web sources for the website (AVIF, settings in `catalogue/catalogue.yaml`). Only works with `valide: true`. Readers also accept `.jpg` and `.jpeg` during the transition. |
| `apercus/<series>/<slug>.avif` | Working versions for the test website. The `apercus` branch contains one root commit with these files. |
| `.local/configuration.toml` | Ignored local setting for the source root. |
| `pyproject.toml`, `uv.lock` | Python project and locked dependencies. |
| `~/.cache/guenola-sahut-scratch/revue/` | Local review sheet, duplicates report, proposal previews and all generated images (`images/`). |

## Rules

- Every correction is declarative (one settings file per work) and reproducible from the original. No manual retouching of exported files.
- Commit only the web sources (about 2500 px on the long side at most) and the settings, never the originals.
- A web source goes to `images/` only when the artist validated the correction and the settings file has `valide: true`. The generator writes every image to the scratch review folder. Use `mise run generer-apercus` to write local working versions to `apercus/` for the test website. The long side is at most 2560 pixels. Run `mise run publier-apercus` from a clean `main` that matches `origin/main`. The task generates only unvalidated works and replaces the single root commit on `origin/apercus`.
- The paper of watercolours and sanguines goes to the paper target of `catalogue/catalogue.yaml`, with or without a calibration sheet. With a sheet, the grey card only checks the paper and the sheet gives the size. An oil painting photographed with the calibration sheet takes the gains of its grey card (`calibration` in its settings), computed from the card colour after the levels. For any other oil painting, the artist chooses the white balance variant.
- The size that the calibration measures is exact in the plane of the sheet. A thick work needs a spacer under the sheet, or `calibration.profondeur_millimetres`.
- The calibration sheet gives geometry only. Never print a colour reference on it. The grey card gives the colour.
- Change the layout of a sheet only in `calibration/disposition.yaml`. Generate the sheets and the protocol again with `feuille_calibration.py` and `protocole.py`. Run `verifier_calibration.py` after a change of the detection or of the layout.
- The web sources are AVIF. A PDF file cannot embed AVIF: a print script converts to JPEG or PNG first.
- The pipeline reads JPEG, HEIC, HEIF, TIFF and PNG source files. It does not read AVIF or RAW sources.
- User-facing content is in French, with correct accents. Never use the em dash or the en dash (the long dashes).
- Commit directly on `main`. Messages follow Conventional Commits, in English. Do not mention AI tools or assistants, and add no `Co-Authored-By` or "Generated with" lines.
- Never commit the original photographs or scans (often 100 MB to 1 GB), and never commit anything from `Contacts/` or `Devis & Factures/` in the asset folder: they hold private client data.
- Do not use `/tmp`. Put scratch files in `~/.cache/guenola-sahut-scratch/`.
