"""Reports of the format conversion workers: image to PDF, Office to PDF, and document to HTML."""

from pydantic import BaseModel, ConfigDict, Field, model_validator
from enum import StrEnum
from typing import Literal, Self


# Image to PDF (PillowImageToPdfConverter).


class ImageToPdfOutcome(StrEnum):
    CHANGED = "changed"
    FAILED = "failed"


class ImageToPdfFinding(StrEnum):
    UNSUPPORTED_FORMAT = "normalization.image_to_pdf.unsupported_format"
    MULTIPLE_FRAMES = "normalization.image_to_pdf.multiple_frames"
    DECODE_FAILED = "normalization.image_to_pdf.decode_failed"
    ENCODE_FAILED = "normalization.image_to_pdf.encode_failed"


class ImageToPdfIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: ImageToPdfFinding
    message: str = Field(min_length=1, pattern=r"\S")


class ImageToPdfReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: ImageToPdfOutcome
    image_format: Literal["JPEG", "PNG", "TIFF"] | None = None
    dimensions: tuple[int, int] | None = None
    resolution_dpi: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    transparency_flattened: bool = False
    issues: tuple[ImageToPdfIssue, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.dimensions is not None and any(value <= 0 for value in self.dimensions):
            raise ValueError("image dimensions must be positive")
        if self.outcome is ImageToPdfOutcome.FAILED:
            if not self.issues:
                raise ValueError("a failed report requires an issue")
            if (
                any(
                    value is not None
                    for value in (
                        self.image_format,
                        self.dimensions,
                        self.resolution_dpi,
                    )
                )
                or self.transparency_flattened
            ):
                raise ValueError("a failed report must not claim conversion facts")
        elif self.issues or any(
            value is None
            for value in (
                self.image_format,
                self.dimensions,
                self.resolution_dpi,
            )
        ):
            raise ValueError("success requires format, dimensions, DPI, and no issues")
        return self


# Office document to PDF (LibreOfficeToPdfConverter).

OfficeSourceFormat = Literal["docx", "xlsx", "pptx"]


class OfficeToPdfOutcome(StrEnum):
    CHANGED = "changed"
    FAILED = "failed"


class OfficeToPdfFinding(StrEnum):
    DEPENDENCY_UNAVAILABLE = "normalization.office_to_pdf.dependency_unavailable"
    TIMEOUT = "normalization.office_to_pdf.timeout"
    CONVERSION_FAILED = "normalization.office_to_pdf.conversion_failed"
    INVALID_OUTPUT = "normalization.office_to_pdf.invalid_output"


class OfficeToPdfIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: OfficeToPdfFinding
    message: str = Field(min_length=1, pattern=r"\S")


class OfficeToPdfReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: OfficeToPdfOutcome
    source_format: OfficeSourceFormat
    output_size_bytes: int | None = Field(default=None, gt=0, strict=True)
    issues: tuple[OfficeToPdfIssue, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.outcome is OfficeToPdfOutcome.FAILED:
            if not self.issues or self.output_size_bytes is not None:
                raise ValueError("failure requires an issue and no output size")
        elif self.issues or self.output_size_bytes is None:
            raise ValueError("success requires an output size and no issues")
        return self


# Document to HTML (DocumentToHtmlConverter).

HtmlSourceFormat = Literal["docx", "odt", "rtf", "epub", "markdown"]


class DocumentToHtmlOutcome(StrEnum):
    CHANGED = "changed"
    FAILED = "failed"


class DocumentToHtmlFinding(StrEnum):
    DEPENDENCY_UNAVAILABLE = "normalization.document_to_html.dependency_unavailable"
    TIMEOUT = "normalization.document_to_html.timeout"
    CONVERSION_FAILED = "normalization.document_to_html.conversion_failed"
    INVALID_OUTPUT = "normalization.document_to_html.invalid_output"


class DocumentToHtmlIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: DocumentToHtmlFinding
    message: str = Field(min_length=1, pattern=r"\S")


class DocumentToHtmlReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: DocumentToHtmlOutcome
    source_format: HtmlSourceFormat
    output_size_bytes: int | None = Field(default=None, gt=0, strict=True)
    issues: tuple[DocumentToHtmlIssue, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.outcome is DocumentToHtmlOutcome.FAILED:
            if not self.issues or self.output_size_bytes is not None:
                raise ValueError("failure requires an issue and no output size")
        elif self.issues or self.output_size_bytes is None:
            raise ValueError("success requires an output size and no issues")
        return self
