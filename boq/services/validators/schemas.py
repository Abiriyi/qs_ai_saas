from pydantic import BaseModel, Field, ConfigDict
from typing import List


class BoQItemSchema(BaseModel):
    """
    Represents a single BoQ item returned by the AI.
    """

    model_config = ConfigDict(extra="forbid")

    item_no: str = Field(
        min_length=1,
        max_length=50,
    )

    description: str = Field(
        min_length=1,
    )

    unit: str = Field(
        min_length=1,
        max_length=20,
    )

    source_reference: str | None = Field(
        default=None,
        max_length=1000,
        description="Drawing number and page, or document/page reference supporting this item.",
    )

    quantity_calculation: str | None = Field(
        default=None,
        max_length=2000,
        description="Numeric arithmetic expression that produces the reported quantity.",
    )

    quantity: float = Field(gt=0)

    rate: float = Field(gt=0)

    confidence: float = Field(
        ge=0,
        le=1,
    )

class BoQSectionSchema(BaseModel):
    """
    Represents one BoQ section.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
    )

    items: List[BoQItemSchema] = Field(min_length=1)


class BoQClarificationSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    work_scope: str = Field(default="", max_length=2000)
    source_reference: str | None = Field(default=None, max_length=1000)
    source_evidence: str = Field(default="", max_length=8000)


class BoQSchema(BaseModel):
    """
    Root schema returned by the AI.
    """

    model_config = ConfigDict(extra="forbid")

    sections: List[BoQSectionSchema] = Field(min_length=1)

    # AI must surface gaps in the source documents instead of filling them
    # with assumed dimensions, counts, specifications, or quantities.
    clarifications: List[BoQClarificationSchema] = Field(default_factory=list)
