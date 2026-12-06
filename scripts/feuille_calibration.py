"""Generate the printable calibration sheets (SVG and PDF) from calibration/disposition.yaml.

The sheet is printed at home, so it is trusted for geometry only: black ink on white paper, no
colour. The colour reference is a grey card that the painter lays in the marked zone.

    uv run --locked python scripts/feuille_calibration.py

The command writes calibration/feuille-a4.{svg,pdf} (A4 portrait) and
calibration/feuille-bande.{svg,pdf} (an A4 landscape page with two strips and a cut line).
"""

import argparse

from calibration import load_layout
from commun import REPOSITORY, cv2, pyvips
from dessin import BLACK, GREY, Page, text_width


OUTPUT = REPOSITORY / "calibration"
BAND_PAGE = (297, 210)
MODULES = 6

# French text of each variant: (x, baseline y, size, bold, colour, text, maximum width), in millimetres
# of the sheet. The generator checks the width of each text with the metrics of Helvetica.
TEXTS = {
    "a4": [
        (46, 35, 7, True, BLACK, "Feuille de calibration", 120),
        (30, 52, 3.4, False, BLACK, "1. Imprimez cette page à 100 % (taille réelle), sans « ajuster à la page ».", 175),
        (30, 58, 3.4, False, BLACK, "2. Vérifiez avec une règle que le segment ci-dessous mesure bien 100 mm.", 175),
        (30, 64, 3.4, False, BLACK, "3. Posez la feuille à plat, au milieu d’un grand côté de l’œuvre, au niveau de sa face avant.", 175),
        (30, 70, 3.4, False, BLACK, "4. Œuvre épaisse : glissez sous la feuille une cale de même épaisseur (boîte, livres, carton plume).", 175),
        (30, 76, 3.4, False, BLACK, "5. Carte grise (ni la blanche ni la noire) dans le cadre, fixée avec un peu de pâte adhésive.", 175),
        (30, 82, 3.4, False, BLACK, "6. Ne cachez aucun carré noir. Ne pliez pas la feuille. Ne posez rien sur le rectangle blanc.", 175),
        (55, 106, 4, True, BLACK, "Ce segment doit mesurer 100 mm", 120),
        (38, 116, 5, True, BLACK, "Posez ici la carte grise", 130),
        (38, 231, 2.8, False, BLACK, "Carte Calibrite 109 × 63,5 mm : dans le coin, sur le pointillé.", 105),
        (38, 236, 2.8, False, BLACK, "Carte Caruba 130 × 100 mm : dans le cadre, sur le trait plein.", 105),
        (38, 241, 2.8, False, BLACK, "La carte doit être propre, plate et sans reflet.", 105),
        (148, 227.8, 2.4, False, GREY, "Zone blanche : ne rien poser", 50),
        (46, 267, 2.6, False, GREY, "Feuille A4 : marqueurs 0 à 3. Imprimer à 100 %.", 119),
    ],
    "bande": [
        (36, 52, 5, True, BLACK, "Feuille de calibration", 110),
        (36, 60, 2.9, False, BLACK, "1. Imprimez à 100 % (taille réelle), puis découpez la bande.", 108),
        (36, 65, 2.9, False, BLACK, "2. Vérifiez que le segment ci-dessus mesure bien 100 mm.", 108),
        (36, 70, 2.9, False, BLACK, "3. Posez la bande à plat, au niveau de la face avant de l’œuvre.", 108),
        (36, 75, 2.9, False, BLACK, "4. Œuvre épaisse : placez une cale de même épaisseur sous la bande.", 108),
        (36, 80, 2.9, False, BLACK, "5. Carte grise (ni blanche ni noire), fixée avec un peu de pâte.", 108),
        (36, 85, 2.9, False, BLACK, "6. Ne cachez aucun des quatre carrés noirs.", 108),
        (36, 90, 2.9, False, BLACK, "7. Ne posez rien sur le rectangle blanc, à droite du cadre.", 108),
        (36, 42, 4, True, BLACK, "Ce segment doit mesurer 100 mm", 110),
        (150, 15.5, 4, True, BLACK, "Posez ici la carte grise", 114),
        (150, 91.5, 2.6, False, BLACK, "Carte Calibrite : 109 × 63,5 mm.", 114),
        (36, 95, 2.4, False, GREY, "Bande : marqueurs 4 à 7.", 100),
    ],
}


def write_text(page, origin, entry):
    x, y, size, bold, colour, text, maximum = entry
    if text_width(text, size, bold) > maximum:
        raise ValueError(f"Le texte « {text} » est trop large ({text_width(text, size, bold):.0f} mm pour {maximum} mm).")
    page.text(origin[0] + x, origin[1] + y, text, size, bold, colour)


def draw_marker(page, dictionary, origin, marker):
    """Draw an ArUco marker as one filled shape. Its black border is part of the marker."""
    pattern = cv2.aruco.generateImageMarker(dictionary, marker["identifier"], MODULES)
    module = marker["size_mm"] / MODULES
    left, top = origin[0] + marker["position_mm"][0], origin[1] + marker["position_mm"][1]
    page.shape([(left + column * module, top + row * module, module, module)
                for row in range(MODULES) for column in range(MODULES) if pattern[row, column] == 0])


def draw_ruler(page, origin, ruler):
    """Draw a ruler with a tick every millimetre and a number every centimetre."""
    start = (origin[0] + ruler["start_mm"][0], origin[1] + ruler["start_mm"][1])
    direction, side = ruler["direction"], ruler["side"]
    length = ruler["length_mm"]
    page.line(*start, start[0] + length * direction[0], start[1] + length * direction[1], 0.3)
    for millimetre in range(length + 1):
        tick = 6 if millimetre % 10 == 0 else 4 if millimetre % 5 == 0 else 2
        x, y = start[0] + millimetre * direction[0], start[1] + millimetre * direction[1]
        page.line(x, y, x + tick * side[0], y + tick * side[1], 0.35 if millimetre % 10 == 0 else 0.2)
        if millimetre % 10:
            continue
        label = f"{millimetre // 10} cm" if millimetre == 0 else str(millimetre // 10)
        size = 2.4
        if side[1]:
            page.text(x - (text_width(label, size) / 2 if millimetre else 0), y + 9, label, size)
        else:
            page.text(x + 7.2, y + size / 3, label, size)


def draw_print_check(page, origin, check):
    """Draw a segment of exactly 100 mm with a tick every centimetre. The painter measures it with a ruler."""
    x, y = origin[0] + check["start_mm"][0], origin[1] + check["start_mm"][1]
    length = check["length_mm"]
    page.line(x, y, x + length, y, 0.5)
    for millimetre in range(0, length + 1, 10):
        height = 4 if millimetre in (0, length) else 2
        page.line(x + millimetre, y - height, x + millimetre, y + height, 0.5 if height == 4 else 0.3)


def draw_reference(page, origin, name, reference):
    """Draw the frame of the grey card, the outlines of the supported cards and the blank paper."""
    if reference["type"] != "grey_card":
        raise ValueError(f"La référence « {name} » est de type « {reference['type']} », que le générateur ne dessine pas encore.")
    left, top, width, height = reference["zone_mm"]
    page.rectangle(origin[0] + left, origin[1] + top, width, height, BLACK, 0.8)
    outlines = reference["outlines"]
    for index, (card, rectangle) in enumerate(sorted(outlines.items(), key=lambda item: -item[1][2] * item[1][3])):
        corner_left, corner_top, corner_width, corner_height = rectangle
        # The largest card has a solid outline. The others have a dashed outline.
        page.rectangle(origin[0] + corner_left, origin[1] + corner_top, corner_width, corner_height,
                       BLACK, 0.3, None, None if index == 0 or len(outlines) == 1 else (2, 1.2))
    paper = reference["paper_mm"]
    page.rectangle(origin[0] + paper[0] - 1, origin[1] + paper[1] - 1, paper[2] + 2, paper[3] + 2, GREY, 0.2, None, (1.5, 1))


def draw_variant(page, dictionary, name, variant, origin):
    for marker in variant["markers"]:
        draw_marker(page, dictionary, origin, marker)
    for ruler in variant["rulers"]:
        draw_ruler(page, origin, ruler)
    draw_print_check(page, origin, variant["print_check"])
    for reference_name, reference in variant["references"].items():
        draw_reference(page, origin, reference_name, reference)
    for entry in TEXTS[name]:
        write_text(page, origin, entry)


def build_page(name, layout=None):
    """Return the printable Page of a variant (the A4 sheet, or the landscape page of two strips)."""
    layout = layout or load_layout()
    variant = layout["variants"][name]
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout["dictionary"]))
    width, height = variant["sheet_mm"]
    if name == "bande":
        page = Page(*BAND_PAGE, "Feuille de calibration : bandes")
        for index in range(BAND_PAGE[1] // height):
            draw_variant(page, dictionary, name, variant, (0, index * height))
        page.line(6, height, BAND_PAGE[0] - 6, height, 0.25, GREY, (3, 2))
        page.text(130, height - 1.5, "Découper ici", 2.4, False, GREY)
    else:
        page = Page(width, height, "Feuille de calibration : A4")
        draw_variant(page, dictionary, name, variant, (0, 0))
    return page


def main():
    parser = argparse.ArgumentParser(description="Écrit les feuilles de calibration imprimables (SVG et PDF) dans calibration/.")
    parser.parse_args()
    try:
        layout = load_layout()
        OUTPUT.mkdir(exist_ok=True)
        for name in layout["variants"]:
            page = build_page(name, layout)
            svg, pdf = OUTPUT / f"feuille-{name}.svg", OUTPUT / f"feuille-{name}.pdf"
            svg.write_text(page.svg(), encoding="utf-8")
            pdf.write_bytes(page.pdf())
            print(svg)
            print(pdf)
    except (OSError, ValueError, KeyError, pyvips.Error) as error:
        raise SystemExit(str(error))


if __name__ == "__main__":
    main()
