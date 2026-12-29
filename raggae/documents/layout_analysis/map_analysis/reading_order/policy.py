"""Geometric reading-order thresholds."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ReadingOrderPolicy(BaseModel):
    """Geometric reading-order thresholds, tie-break switch and direction."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )

    minimum_gap_ratio: float = Field(
        default=0.005,
        gt=0,
        lt=1,
        description="Minimum separating gap as a fraction of surface width or height.",
    )

    minimum_spanning_width_ratio: float = Field(
        default=0.7,
        gt=0,
        le=1,
        description="Region width fraction needed to prefer an adjacent horizontal band gap.",
    )

    max_partition_depth: int = Field(
        default=64,
        gt=0,
        description="Maximum recursive partition depth before a group remains unresolved.",
    )

    native_order_tiebreak: bool = Field(
        default=True,
        description="Order regions that geometry cannot separate by their native_order (in PDFs, tag order or drawing order) when at least two of them have distinct values. Those links have basis native_order.",
    )

    direction: Literal["ltr", "rtl"] = Field(
        default="ltr",
        description="Column order across separated regions: ltr reads left to right, rtl right to left for right-to-left scripts.",
    )


class PairwiseReadingOrderPolicy(BaseModel):
    """Pairwise reading-order limit, tie-break switch and direction."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )

    max_regions_per_surface: int = Field(
        default=500,
        gt=0,
        description="Most regions on one page or image compared pair by pair; a larger surface stays unresolved.",
    )

    native_order_tiebreak: bool = Field(
        default=True,
        description="Order pairs the pairwise rules leave unordered by their native_order (in PDFs, tag order or drawing order) when both regions have one. Those links have basis native_order.",
    )

    direction: Literal["ltr", "rtl"] = Field(
        default="ltr",
        description="Which of two side-by-side regions is read first: ltr the left one, rtl the right one for right-to-left scripts.",
    )


class LearnedReadingOrderPolicy(BaseModel):
    """Learned reading-order limit and direction."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )

    max_regions_per_surface: int = Field(
        default=510,
        gt=0,
        description="Most regions on one page or image sent to the model; a larger surface stays unresolved. LayoutReader reads at most 510 boxes.",
    )

    direction: Literal["ltr", "rtl"] = Field(
        default="ltr",
        description="Reading direction: rtl mirrors the boxes horizontally before ranking, since the models read left to right.",
    )
