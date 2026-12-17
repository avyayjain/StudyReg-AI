"""Engine-independent document parser protocol."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from studyreg.providers.document_parser.schemas import (
    DocumentExtractionResult,
    ExtractionConfiguration,
    ParserCapabilities,
)


@runtime_checkable
class DocumentParserProvider(Protocol):
    """Parser contract: source PDF path and config in, normalized result out."""

    @property
    def provider_name(self) -> str: ...

    @property
    def provider_version(self) -> str: ...

    @property
    def capabilities(self) -> ParserCapabilities: ...

    def extract(
        self,
        source_path: Path,
        extraction_configuration: ExtractionConfiguration,
    ) -> DocumentExtractionResult: ...
