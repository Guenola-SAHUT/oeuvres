"""Make a sheet for visual review of the catalogue.

A watercolour or a sanguine shows the source and the correction. An oil painting shows
the source and three variants of the white balance, so that the artist can choose one.
"""

from PIL import Image, ImageDraw, ImageFont

from calibration import describe
from commun import REVIEW, catalogue_files, load_catalogue, np, pyvips, selection_parser, source_root, source_size, thumbnail
from generer import correct, prepare


CELL_WIDTH = 270
CELL_HEIGHT = 240
GAP = 8
BLOCK_GAP = 30
PADDING = 22
LABEL_HEIGHT = 84
BACKGROUND = "#eeeae3"
TEXT = "#2b2926"
VARIANT_LABELS = (("aucune", "Sans correction du blanc"), ("douce", "Douce"), ("forte", "Forte"))


def paper_probe(pixels, inset=0.03, size=0.025):
    """Return the mean colour of the paper at the corners of the image that show paper.

    A pixel is paper when its three channels are at least 200 and its channels differ by
    at most 30. A corner counts when at least 60 % of its pixels are paper: a painted
    corner is skipped, since it says nothing about the paper. The result is an array of
    one mean colour per counted corner (it can be empty).
    """
    height, width = pixels.shape[:2]
    patch = max(4, round(min(height, width) * size))
    colours = []
    for horizontal in (inset, 1 - inset):
        for vertical in (inset, 1 - inset):
            left, top = round(horizontal * width - patch / 2), round(vertical * height - patch / 2)
            block = pixels[top:top + patch, left:left + patch].reshape(-1, 3).astype(np.float32)
            paper = (block.min(axis=1) >= 200) & (block.max(axis=1) - block.min(axis=1) <= 30)
            if paper.mean() >= 0.6:
                colours.append(block[paper].mean(axis=0))
    return np.array(colours).reshape(-1, 3)


def fit_cell(pixels):
    image = Image.fromarray(np.ascontiguousarray(pixels))
    image.thumbnail((CELL_WIDTH, CELL_HEIGHT), Image.Resampling.LANCZOS)
    return image


def source_cell(prepared):
    """Return the source thumbnail. With a calibration, outline the sheet (orange) and the crop (green)."""
    pixels = thumbnail(prepared.source, 2 * CELL_WIDTH).numpy()
    calibration = prepared.settings["calibration"]
    if calibration:
        image = Image.fromarray(np.ascontiguousarray(pixels))
        factor = np.array([image.width, image.height]) / source_size(prepared.source)
        drawing = ImageDraw.Draw(image)
        for points, colour in ((calibration["feuille"], "#ff8c00"), (prepared.settings["crop"], "#00c800")):
            outline = [tuple(point) for point in (np.array(points, dtype=float) * factor).tolist()]
            drawing.line(outline + [outline[0]], fill=colour, width=2)
        pixels = np.array(image)
    return fit_cell(pixels)


def panels(path, root, catalogue):
    """Return the labelled panels of one work as (label, image, detail) and the title."""
    prepared = prepare(path, root, catalogue)
    settings = prepared.settings
    result = [("Source", source_cell(prepared), "")]
    if settings["calibration"] and settings["technique"] == "huile":
        pixels, report = correct(prepared, catalogue)
        detail = "\n".join(describe(settings["calibration"]))
        if settings["black_point"]:
            detail += f"\npoint noir {settings['black_point']}"
        if report["warnings"]:
            detail += " !"
            print(f"{path.stem}: " + " ".join(report["warnings"]))
        result.append(("Étalonnée avec la feuille", fit_cell(pixels), detail))
    elif settings["technique"] == "huile":
        chosen = settings["white_reference"].get("variante") if settings["white_reference"]["mode"] == "variante" else "aucune"
        for name, label in VARIANT_LABELS:
            pixels, report = correct(prepared, catalogue, variant=name)
            detail = "choisie" if name == chosen and not settings["white_reference"].get("gains") else ""
            if settings["black_point"]:
                detail = (detail + " " if detail else "") + f"point noir {settings['black_point']}"
            if report["warnings"]:
                detail = (detail + " ! " if detail else "! ") + "voir le terminal"
                print(f"{path.stem} ({name}): " + " ".join(report["warnings"]))
            result.append((label, fit_cell(pixels), detail))
        if settings["black_point"]:
            # Show the chosen variant without the black point, to judge what the black point removes.
            pixels, _ = correct(prepared, catalogue, variant=chosen, black_point=False)
            result.append(("Choisie, sans point noir", fit_cell(pixels), "point noir 0"))
    else:
        pixels, report = correct(prepared, catalogue)
        detail = ""
        if settings["white_reference"]["mode"] != "aucune":
            probe = paper_probe(pixels)
            if len(probe):
                detail = ("papier " + " ".join(f"{value:.0f}" for value in probe.mean(axis=0))
                          + f" (écart {np.ptp(probe, axis=0).max():.0f}, {len(probe)} coins)")
            else:
                detail = "papier non mesuré (coins peints)"
        if settings["calibration"]:
            detail += ("\n" if detail else "") + describe(settings["calibration"])[-1]
        if report["warnings"]:
            print(f"{path.stem}: " + " ".join(report["warnings"]))
            detail += " !"
        result.append(("Correction", fit_cell(pixels), detail))
    return settings["title"] + ("" if settings["valide"] else " (à valider)"), result, settings["technique"] == "huile"


def block_size(count):
    return count * CELL_WIDTH + (count - 1) * GAP, CELL_HEIGHT + LABEL_HEIGHT


def draw_block(sheet, drawing, fonts, left, top, title, cells):
    title_font, label_font = fonts
    for index, (label, image, detail) in enumerate(cells):
        x = left + index * (CELL_WIDTH + GAP)
        sheet.paste(image, (x + (CELL_WIDTH - image.width) // 2, top + (CELL_HEIGHT - image.height) // 2))
        drawing.text((x + CELL_WIDTH // 2, top + 3), label, fill="#ffffff", font=label_font, anchor="mt", stroke_width=2, stroke_fill="#000000")
        for number, line in enumerate(detail.split("\n") if detail else []):
            drawing.text((x + CELL_WIDTH // 2, top + CELL_HEIGHT + 2 + 15 * number), line, fill=TEXT, font=label_font, anchor="mt")
    width, _ = block_size(len(cells))
    rows = max([detail.count("\n") + 1 for _, _, detail in cells if detail] or [1])
    drawing.text((left + width // 2, top + CELL_HEIGHT + 7 + 15 * rows), title, fill=TEXT, font=title_font, anchor="mt")


def review(paths, root, catalogue):
    if not paths:
        raise ValueError("Aucune œuvre dans le catalogue.")
    sections = {"Aquarelles et sanguines : source, puis correction du papier": [],
                "Huiles : source, puis étalonnage avec la feuille, ou trois variantes de balance des blancs (l’artiste choisit)": []}
    keys = list(sections)
    for path in paths:
        title, cells, oil = panels(path, root, catalogue)
        sections[keys[1] if oil else keys[0]].append((title, cells))
    title_font = ImageFont.truetype("DejaVuSans.ttf", size=17)
    label_font = ImageFont.truetype("DejaVuSans.ttf", size=13)
    heading_font = ImageFont.truetype("DejaVuSans-Bold.ttf", size=20)
    per_row = {keys[0]: 4, keys[1]: 2}
    cell_counts = {key: max(len(cells) for _, cells in sections[key]) for key in keys if sections[key]}
    width = max(PADDING * 2 + per_row[key] * block_size(cell_counts[key])[0] + (per_row[key] - 1) * BLOCK_GAP
                for key in cell_counts)
    row_height = CELL_HEIGHT + LABEL_HEIGHT + 14
    height = PADDING * 2 + sum(36 + ((len(sections[key]) + per_row[key] - 1) // per_row[key]) * row_height for key in keys if sections[key])
    sheet = Image.new("RGB", (width, height), BACKGROUND)
    drawing = ImageDraw.Draw(sheet)
    top = PADDING
    for key in keys:
        if not sections[key]:
            continue
        drawing.text((PADDING, top), key, fill=TEXT, font=heading_font)
        top += 36
        for index, (title, cells) in enumerate(sections[key]):
            column, row = index % per_row[key], index // per_row[key]
            left = PADDING + column * (block_size(cell_counts[key])[0] + BLOCK_GAP)
            draw_block(sheet, drawing, (title_font, label_font), left, top + row * row_height, title, cells)
        top += ((len(sections[key]) + per_row[key] - 1) // per_row[key]) * row_height
    REVIEW.mkdir(parents=True, exist_ok=True)
    destination = REVIEW / "avant-apres.jpg"
    sheet.save(destination, quality=91)
    return destination


def main():
    parser = selection_parser("Crée la planche de revue avant et après correction.")
    arguments = parser.parse_args()
    try:
        print(review(catalogue_files(arguments.settings), source_root(), load_catalogue()))
    except (OSError, ValueError, KeyError, TypeError, pyvips.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
