"""Parse untrusted GCP and XMP documents without document type declarations."""

from __future__ import annotations

from xml.etree import ElementTree


class _NoDtdBuilder(ElementTree.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # Expat calls this after decoding and before processing the DTD subset.
        # Reject both internal declarations and external document identifiers.
        raise ValueError("XML document type and entity declarations are not allowed")


def parse_xml(document: str | bytes) -> ElementTree.Element:
    """Use a fresh parser per document, preserving ElementTree parse errors."""
    parser = ElementTree.XMLParser(target=_NoDtdBuilder())
    return ElementTree.fromstring(document, parser=parser)
