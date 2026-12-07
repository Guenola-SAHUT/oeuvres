"""Give a web image its metadata: sRGB profile, EXIF copyright and XMP rights.

The encoder of libvips writes the three blocks that the image carries into the AVIF file. The
image must carry no other block, so that no other metadata stays in the file.
"""

import struct

import pyvips


OWNER = "Guénola SAHUT"
EXIF_TEXT = "Copyright Guenola SAHUT. All rights reserved." # EXIF ASCII fields cannot store the accented name.
EXIF_ARTIST = "Guenola SAHUT"
RIGHTS_TEXT = "Tous droits réservés"
XMP = f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about=""
 xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/"
 xmpRights:Marked="True">
<dc:creator><rdf:Seq><rdf:li>{OWNER}</rdf:li></rdf:Seq></dc:creator>
<dc:rights><rdf:Alt><rdf:li xml:lang="x-default">© {OWNER}. {RIGHTS_TEXT}.</rdf:li></rdf:Alt></dc:rights>
<xmpRights:UsageTerms><rdf:Alt><rdf:li xml:lang="x-default">{RIGHTS_TEXT}</rdf:li></rdf:Alt></xmpRights:UsageTerms>
</rdf:Description></rdf:RDF></x:xmpmeta>
<?xpacket end="w"?>""".encode("utf-8")


def exif():
    """Return the EXIF block (the header `Exif` and a little-endian TIFF structure) with the artist and the copyright."""
    entries = [(0x013B, EXIF_ARTIST), (0x8298, EXIF_TEXT)]
    offset = 8 + 2 + 12 * len(entries) + 4
    table, values = b"", b""
    for tag, text in entries:
        data = text.encode("ascii") + b"\x00"
        table += struct.pack("<HHII", tag, 2, len(data), offset + len(values))
        values += data + (b"\x00" if len(data) % 2 else b"")
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(entries)) + table + struct.pack("<I", 0) + values
    return b"Exif\x00\x00" + tiff


def with_metadata(image):
    """Return a copy of the image that carries the compact sRGB profile, the EXIF copyright and the XMP rights."""
    # The EXIF block of libvips always states a resolution. The conventional value of 72 pixels per inch replaces the default of 25.4.
    image = image.copy(xres=72 / 25.4, yres=72 / 25.4)
    for name in image.get_fields():
        if image.get_typeof(name) == pyvips.GValue.blob_type:
            image.remove(name)
    image.set_type(pyvips.GValue.blob_type, "icc-profile-data", pyvips.Image.profile_load("srgb"))
    image.set_type(pyvips.GValue.blob_type, "exif-data", exif())
    image.set_type(pyvips.GValue.blob_type, "xmp-data", XMP)
    return image
