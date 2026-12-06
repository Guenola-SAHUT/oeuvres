"""Write the metadata of a web image: sRGB profile, EXIF copyright and XMP rights.

The functions edit the marker segments of a JPEG file and leave the compressed image
data unchanged. This lets the generator add the metadata to an image that it did not
encode again.
"""

import struct

import numpy as np
import pyvips


OWNER = "Guénola SAHUT"
EXIF_TEXT = "Copyright Guenola SAHUT. All rights reserved."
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
XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
REMOVED_MARKERS = {0xE1, 0xE2, 0xED, 0xFE}  # EXIF and XMP, ICC and multi-picture, Photoshop, comment


def segment(marker, payload):
    if len(payload) + 2 > 0xFFFF:
        raise ValueError("Segment JPEG trop long.")
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def srgb_profile():
    """Return the compact sRGB profile of libvips as a segment payload."""
    pixel = pyvips.Image.new_from_array(np.zeros((1, 1, 3), dtype=np.uint8), interpretation="srgb")
    data = pixel.jpegsave_buffer(profile="srgb", strip=True)
    position = 2
    while position < len(data):
        marker = data[position + 1]
        length = struct.unpack(">H", data[position + 2:position + 4])[0]
        if marker == 0xE2:
            return data[position + 4:position + 2 + length]
        position += 2 + length
    raise ValueError("Profil sRGB introuvable.")


def exif():
    entries = [(0x013B, EXIF_ARTIST), (0x8298, EXIF_TEXT)]
    offset = 8 + 2 + 12 * len(entries) + 4
    table, values = b"", b""
    for tag, text in entries:
        data = text.encode("ascii") + b"\x00"
        table += struct.pack("<HHII", tag, 2, len(data), offset + len(values))
        values += data + (b"\x00" if len(data) % 2 else b"")
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(entries)) + table + struct.pack("<I", 0) + values
    return segment(0xE1, b"Exif\x00\x00" + tiff)


def metadata_segments():
    return [segment(0xE2, srgb_profile()), exif(), segment(0xE1, XMP_HEADER + XMP)]


def write_metadata(data):
    """Return a JPEG file with the metadata of the catalogue and no other metadata."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("Le fichier n’est pas un JPEG.")
    output = [b"\xff\xd8"]
    position, inserted = 2, False
    while position < len(data):
        if data[position] != 0xFF:
            raise ValueError("Structure JPEG invalide.")
        marker = data[position + 1]
        if marker == 0xDA:
            break
        length = struct.unpack(">H", data[position + 2:position + 4])[0]
        if marker not in REMOVED_MARKERS:
            output.append(data[position:position + 2 + length])
            if marker == 0xE0 and not inserted:
                output.extend(metadata_segments())
                inserted = True
        position += 2 + length
    if not inserted:
        output[1:1] = metadata_segments()
    output.append(data[position:])
    return b"".join(output)
