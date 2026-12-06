"""Render the protocol of the painter (calibration/LIRE-AVANT-LA-PHOTO.md) as a one-page PDF.

    uv run --locked python scripts/protocole.py

The Markdown file is the source. The renderer reads a small subset: one title (`#`), headings
(`##`), paragraphs, bullet items (`-`) and bold text (`**`). The command stops with a message when
the text does not fit on one A4 page, so the protocol stays on one sheet of paper.
"""

import argparse
import re

from commun import REPOSITORY
from dessin import BLACK, GREY, Page, text_width


SOURCE = REPOSITORY / "calibration" / "LIRE-AVANT-LA-PHOTO.md"
DESTINATION = SOURCE.with_suffix(".pdf")
PAGE = (210, 297)
MARGIN = 14
BODY_SIZE = 3.55
LEADING = 1.38
BULLET_INDENT = 4.5
POINTS = 25.4 / 72


REGULAR, BOLD, CODE = 0, 1, 2


def inline_words(text):
    """Split a text into (word, style) pairs. `**` toggles bold. A text between backticks is one code word.

    A word that follows a bold or code word without a space between them stays attached to it.
    """
    words, bold, spaced = [], False, True
    for part in re.split(r"(\*\*|`[^`]*`)", text):
        if part == "**" or not part:
            bold = not bold if part == "**" else bold
        elif part.startswith("`") and part.endswith("`") and len(part) > 1:
            if words and not spaced:
                words[-1] = (words[-1][0] + part[1:-1], words[-1][1])
            else:
                words.append((part[1:-1], CODE))
            spaced = False
        else:
            tokens = part.split()
            for index, token in enumerate(tokens):
                if index == 0 and words and not spaced and not part[0].isspace():
                    words[-1] = (words[-1][0] + token, words[-1][1])
                else:
                    words.append((token, BOLD if bold else REGULAR))
            spaced = part[-1].isspace()
    return words


def width_of(word, style, size):
    return text_width(word, size, style == BOLD, style == CODE)


def wrap(words, size, width):
    """Return the lines of a list of (word, style) pairs for a width, as lists of (word, style) pairs."""
    lines, line, used = [], [], 0.0
    space = text_width(" ", size)
    for word, style in words:
        length = width_of(word, style, size)
        if line and used + space + length > width:
            lines.append(line)
            line, used = [], 0.0
        used += (space if line else 0) + length
        line.append((word, style))
    return lines + [line] if line else lines


def draw_line(page, x, y, line, size):
    """Draw a line of (word, style) pairs. Consecutive words of one style share one text."""
    space = text_width(" ", size)
    cursor, run, run_style, run_x = x, [], None, x
    for word, style in line:
        if run and (style != run_style or style == CODE):
            page.text(run_x, y, " ".join(run), size, run_style == BOLD, BLACK, run_style == CODE)
            run, run_x = [], cursor
        if not run:
            run_x, run_style = cursor, style
        run.append(word)
        cursor += width_of(word, style, size) + space
    if run:
        page.text(run_x, y, " ".join(run), size, run_style == BOLD, BLACK, run_style == CODE)


def parse(text):
    """Return the title and the blocks: ('heading', text), ('paragraph', text) or ('bullet', text)."""
    title, blocks = None, []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("# "):
            title = line[2:]
        elif line.startswith("## "):
            blocks.append(("heading", line[3:]))
        elif line.startswith("- "):
            blocks.append(("bullet", line[2:]))
        elif line.startswith("  ") and blocks:
            blocks[-1] = (blocks[-1][0], blocks[-1][1] + " " + line.strip())
        elif line:
            blocks.append(("paragraph", line))
    if title is None:
        raise ValueError("Le protocole doit commencer par un titre « # ».")
    return title, blocks


def render(text):
    """Return the Page of the protocol. Raise a ValueError when the text overflows the page."""
    title, blocks = parse(text)
    page = Page(*PAGE, title)
    width = PAGE[0] - 2 * MARGIN
    y = MARGIN + 6
    page.text(MARGIN, y, title, 6.2, True)
    y += 3
    page.line(MARGIN, y, PAGE[0] - MARGIN, y, 0.4)
    y += BODY_SIZE * LEADING + 1.2
    for kind, content in blocks:
        words = inline_words(content)
        if kind == "heading":
            y += 2.2
            page.text(MARGIN, y, content, 4.3, True)
            y += BODY_SIZE * LEADING + 0.6
        elif kind == "paragraph":
            for line in wrap(words, BODY_SIZE, width):
                draw_line(page, MARGIN, y, line, BODY_SIZE)
                y += BODY_SIZE * LEADING
            y += 0.8
        else:
            lines = wrap(words, BODY_SIZE, width - BULLET_INDENT)
            page.text(MARGIN, y, "•", BODY_SIZE)
            for line in lines:
                draw_line(page, MARGIN + BULLET_INDENT, y, line, BODY_SIZE)
                y += BODY_SIZE * LEADING
            y += 0.9
    if y > PAGE[1] - MARGIN:
        raise ValueError(f"Le protocole dépasse une page de {y - (PAGE[1] - MARGIN):.0f} mm. Raccourcissez le texte.")
    page.text(MARGIN, PAGE[1] - MARGIN + 6, "Feuille de calibration : calibration/feuille-a4.pdf et calibration/feuille-bande.pdf.", 2.6, False, GREY)
    return page


def main():
    parser = argparse.ArgumentParser(description="Écrit le protocole de la photographe en PDF d’une page à partir du fichier Markdown.")
    parser.parse_args()
    try:
        page = render(SOURCE.read_text(encoding="utf-8"))
        DESTINATION.write_bytes(page.pdf())
        print(DESTINATION)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))


if __name__ == "__main__":
    main()
