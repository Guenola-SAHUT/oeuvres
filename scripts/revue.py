"""Make a sheet for visual review of the catalogue."""

from PIL import Image, ImageDraw, ImageFont

from commun import REVIEW, catalogue_files, load_settings, output_path, pyvips, selection_parser, source_path, source_root, thumbnail


CELL_WIDTH = 330
CELL_HEIGHT = 260
PAIR_GAP = 28
PADDING = 22


def place_image(sheet, path, left, top):
    scaled = thumbnail(path, CELL_WIDTH)
    image = Image.fromarray(scaled.numpy())
    image.thumbnail((CELL_WIDTH, CELL_HEIGHT), Image.Resampling.LANCZOS)
    sheet.paste(image, (left + (CELL_WIDTH - image.width) // 2, top + (CELL_HEIGHT - image.height) // 2))


def review(paths, root):
    if not paths:
        raise ValueError("Aucune œuvre dans le catalogue.")
    columns = min(2, len(paths))
    rows = (len(paths) + columns - 1) // columns
    pair_width = CELL_WIDTH * 2 + 12
    row_height = CELL_HEIGHT + 48
    width = PADDING * 2 + columns * pair_width + (columns - 1) * PAIR_GAP
    height = PADDING * 2 + rows * row_height + 36
    sheet = Image.new("RGB", (width, height), "#eeeae3")
    drawing = ImageDraw.Draw(sheet)
    title_font = ImageFont.truetype("DejaVuSans.ttf", size=20)
    label_font = ImageFont.truetype("DejaVuSans.ttf", size=16)
    for column in range(columns):
        left = PADDING + column * (pair_width + PAIR_GAP)
        drawing.text((left + CELL_WIDTH // 2, PADDING), "Source", fill="#2b2926", font=label_font, anchor="mt")
        drawing.text((left + pair_width - CELL_WIDTH // 2, PADDING), "Correction", fill="#2b2926", font=label_font, anchor="mt")
    for index, path in enumerate(paths):
        settings = load_settings(path)
        left = PADDING + (index % columns) * (pair_width + PAIR_GAP)
        top = PADDING + 36 + (index // columns) * row_height
        place_image(sheet, source_path(root, settings["source"]), left, top)
        place_image(sheet, output_path(path, settings), left + CELL_WIDTH + 12, top)
        drawing.text((left + pair_width // 2, top + CELL_HEIGHT + 9), settings["title"], fill="#2b2926", font=title_font, anchor="mt")
    REVIEW.mkdir(parents=True, exist_ok=True)
    destination = REVIEW / "avant-apres.jpg"
    sheet.save(destination, quality=91)
    return destination


def main():
    parser = selection_parser("Crée la planche de revue avant et après correction.")
    arguments = parser.parse_args()
    try:
        print(review(catalogue_files(arguments.settings), source_root()))
    except (OSError, ValueError, KeyError, TypeError, pyvips.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
