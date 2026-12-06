"""Draw a printable page as vector graphics, with one description and two output formats.

A page holds rectangles, lines and text, in millimetres. The origin is the top left corner
and the y axis points down. The page writes SVG text and a PDF file. The PDF file uses the
standard fonts Helvetica, Helvetica-Bold and Courier, so that it has no embedded font and no date,
and the same page always gives the same bytes.
"""

import unicodedata
from xml.sax.saxutils import escape


POINTS_PER_MILLIMETRE = 72 / 25.4
BLACK = "#000000"
GREY = "#555555"

# Advance widths of Helvetica and Helvetica-Bold for the ASCII characters from 32 to 126, in
# thousandths of the font size. They come from the Adobe font metrics of the standard fonts.
REGULAR_WIDTHS = (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
    "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
    "333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 "
    "556 556 333 500 278 556 500 722 500 500 500 334 260 334 584")
BOLD_WIDTHS = (
    "278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 333 333 584 584 584 611 "
    "975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 333 278 333 584 556 "
    "333 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 "
    "611 611 389 556 333 611 556 778 556 556 500 389 280 389 584")
WIDTHS = {False: [int(value) for value in REGULAR_WIDTHS.split()],
          True: [int(value) for value in BOLD_WIDTHS.split()]}
SPECIAL_WIDTHS = {"’": (222, 278), "‘": (222, 278), "×": (584, 584), "«": (556, 556), "»": (556, 556),
                  "œ": (944, 944), "Œ": (1000, 1000), "°": (400, 400), " ": (278, 278), "…": (1000, 1000),
                  "·": (278, 278), "•": (350, 350)}


def text_width(text, size, bold=False, mono=False):
    """Return the width of a text in the page units, for the font size given in the same units."""
    if mono:
        return 0.6 * size * len(text)
    total = 0
    for character in text:
        if character in SPECIAL_WIDTHS:
            total += SPECIAL_WIDTHS[character][bold]
            continue
        base = unicodedata.normalize("NFD", character)[0]
        code = ord(base)
        total += WIDTHS[bold][code - 32] if 32 <= code <= 126 else 556
    return total * size / 1000


def number(value):
    """Format a coordinate with at most three decimals and no trailing zeros."""
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def hex_to_grey(colour):
    """Return the level from 0 to 1 of a grey colour written as #rrggbb."""
    return int(colour[1:3], 16) / 255


class Page:
    """A page of rectangles, filled shapes, lines and text."""

    def __init__(self, width, height, title=""):
        self.width, self.height, self.title = width, height, title
        self.items = []

    def rectangle(self, left, top, width, height, stroke=None, line_width=0.3, fill=None, dash=None):
        self.items.append(("rectangle", left, top, width, height, stroke, line_width, fill, dash))

    def shape(self, rectangles, fill=BLACK):
        """Draw the union of rectangles, given as (left, top, width, height), as one filled shape.

        One shape avoids the thin seams that viewers show between rectangles that touch.
        """
        self.items.append(("shape", list(rectangles), fill))

    def line(self, x1, y1, x2, y2, line_width=0.3, colour=BLACK, dash=None):
        self.items.append(("line", x1, y1, x2, y2, line_width, colour, dash))

    def text(self, x, y, text, size, bold=False, colour=BLACK, mono=False):
        """Draw a text with its baseline at y and its left edge at x. The size is the font size.

        The font is Helvetica, Helvetica-Bold or, with `mono`, Courier.
        """
        self.items.append(("text", x, y, text, size, bold, colour, mono))

    def svg(self):
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{number(self.width)}mm" height="{number(self.height)}mm" '
                 f'viewBox="0 0 {number(self.width)} {number(self.height)}">']
        if self.title:
            parts.append(f"<title>{escape(self.title)}</title>")
        parts.append(f'<rect x="0" y="0" width="{number(self.width)}" height="{number(self.height)}" fill="#ffffff"/>')
        for item in self.items:
            kind = item[0]
            if kind == "rectangle":
                _, left, top, width, height, stroke, line_width, fill, dash = item
                attributes = f'x="{number(left)}" y="{number(top)}" width="{number(width)}" height="{number(height)}"'
                attributes += f' fill="{fill or "none"}"'
                if stroke:
                    attributes += f' stroke="{stroke}" stroke-width="{number(line_width)}"'
                    if dash:
                        attributes += f' stroke-dasharray="{" ".join(number(value) for value in dash)}"'
                parts.append(f"<rect {attributes}/>")
            elif kind == "shape":
                _, rectangles, fill = item
                path = " ".join(f"M{number(left)} {number(top)}h{number(width)}v{number(height)}h{number(-width)}z"
                                for left, top, width, height in rectangles)
                parts.append(f'<path d="{path}" fill="{fill}" shape-rendering="crispEdges"/>')
            elif kind == "line":
                _, x1, y1, x2, y2, line_width, colour, dash = item
                attributes = f'x1="{number(x1)}" y1="{number(y1)}" x2="{number(x2)}" y2="{number(y2)}" stroke="{colour}" stroke-width="{number(line_width)}"'
                if dash:
                    attributes += f' stroke-dasharray="{" ".join(number(value) for value in dash)}"'
                parts.append(f"<line {attributes}/>")
            else:
                _, x, y, text, size, bold, colour, mono = item
                weight = ' font-weight="bold"' if bold else ""
                family = "Courier New, Courier, monospace" if mono else "Helvetica, Arial, sans-serif"
                parts.append(f'<text x="{number(x)}" y="{number(y)}" font-family="{family}" '
                             f'font-size="{number(size)}"{weight} fill="{colour}">{escape(text)}</text>')
        parts.append("</svg>")
        return "\n".join(parts) + "\n"

    def content_stream(self):
        """Return the PDF drawing operators of the page. The y axis of PDF points up."""
        def point(value):
            return number(value * POINTS_PER_MILLIMETRE)

        def flip(y):
            return point(self.height - y)

        def dash_operator(dash):
            if not dash:
                return "[] 0 d"
            return "[" + " ".join(point(value) for value in dash) + "] 0 d"

        commands = []
        for item in self.items:
            kind = item[0]
            if kind == "rectangle":
                _, left, top, width, height, stroke, line_width, fill, dash = item
                commands.append("q")
                if fill:
                    commands.append(f"{number(hex_to_grey(fill))} g")
                if stroke:
                    commands.append(f"{number(hex_to_grey(stroke))} G {point(line_width)} w {dash_operator(dash)}")
                commands.append(f"{point(left)} {flip(top + height)} {point(width)} {point(height)} re")
                commands.append({(True, True): "B", (True, False): "f", (False, True): "S"}.get((bool(fill), bool(stroke)), "n"))
                commands.append("Q")
            elif kind == "shape":
                _, rectangles, fill = item
                commands.append(f"q {number(hex_to_grey(fill))} g")
                commands.extend(f"{point(left)} {flip(top + height)} {point(width)} {point(height)} re"
                                for left, top, width, height in rectangles)
                commands.append("f Q")
            elif kind == "line":
                _, x1, y1, x2, y2, line_width, colour, dash = item
                commands.append(f"q {number(hex_to_grey(colour))} G {point(line_width)} w {dash_operator(dash)} "
                                f"{point(x1)} {flip(y1)} m {point(x2)} {flip(y2)} l S Q")
            else:
                _, x, y, text, size, bold, colour, mono = item
                font = "F3" if mono else "F2" if bold else "F1"
                data = text.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
                commands.append(f"q {number(hex_to_grey(colour))} g BT /{font} {point(size)} Tf {point(x)} {flip(y)} Td ("
                                + data.decode("latin-1") + ") Tj ET Q")
        return "\n".join(commands).encode("latin-1")

    def pdf(self):
        """Return the page as a PDF file. The file has no date and no identifier."""
        stream = self.content_stream()
        width, height = number(self.width * POINTS_PER_MILLIMETRE), number(self.height * POINTS_PER_MILLIMETRE)
        fonts = "/Font << /F1 5 0 R /F2 6 0 R /F3 7 0 R >>"
        objects = [
            # PrintScaling None asks the viewer to print at 100 %. The calibration sheet must keep its size on paper.
            b"<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Contents 4 0 R /Resources << {fonts} >> >>".encode(),
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>",
        ]
        title = self.title.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        objects.append(b"<< /Title (" + title + b") >>")
        output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for index, body in enumerate(objects, start=1):
            offsets.append(len(output))
            output += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
        start = len(output)
        output += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
        for offset in offsets:
            output += f"{offset:010d} 00000 n \n".encode()
        output += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 8 0 R >>\nstartxref\n{start}\n%%EOF\n").encode()
        return bytes(output)
