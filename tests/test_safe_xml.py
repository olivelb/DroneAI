"""Regression cases for XML read from GCP files and JPEG APP1 packets."""

import pytest

from shared import dji_metadata, gcp_import


def _jpeg(tmp_path, xml):
    packet = dji_metadata.XMP_APP1_HEADER + xml
    photo = tmp_path / "sample.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xe1" + (len(packet) + 2).to_bytes(2, "big") + packet + b"\xff\xd9")
    return photo


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
def test_xmp_rejects_document_types_in_the_declared_encoding(tmp_path, encoding):
    xml = '<!DOCTYPE xmpmeta><xmpmeta Test="1"/>'.encode(encoding)
    with pytest.raises(ValueError, match="Unsafe XMP|entity declarations"):
        dji_metadata._xmp_properties(_jpeg(tmp_path, xml))


def test_xmp_preserves_plain_unicode_and_ignores_malformed_xml(tmp_path):
    packet = '<xmpmeta City="Montréal &amp; Paris"/>'.encode("utf-16")
    assert dji_metadata._xmp_properties(_jpeg(tmp_path, packet)) == {"City": "Montréal & Paris"}
    assert dji_metadata._xmp_properties(_jpeg(tmp_path, b"<xmpmeta>")) == {}


@pytest.mark.parametrize("declaration", [
    "<!DOCTYPE markers>",
    '<!DOCTYPE markers SYSTEM "urn:example:local">',
    '<!DOCTYPE markers [<!ATTLIST markers name CDATA #IMPLIED>]>',
    '<!DOCTYPE markers [<!ENTITY sample "local">]>',
])
def test_parser_rejects_dtd_independently_of_text_prefilters(declaration):
    from shared.safe_xml import parse_xml

    with pytest.raises(ValueError, match="entity declarations"):
        parse_xml(declaration + "<markers/>")


def test_gcp_xml_preserves_normal_escaping_and_errors():
    assert gcp_import._safe_xml_root("<markers>A &amp; B</markers>").text == "A & B"
    with pytest.raises(ValueError, match="invalid XML"):
        gcp_import._safe_xml_root("<markers>")
