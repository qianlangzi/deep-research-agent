from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Reply = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Topic = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=100)
]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResearchRequest(Schema):
    question: Reply
    topic: Topic
    constraints: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    clarify: bool = False
    document_ids: list[str] = Field(default_factory=list, max_length=5)


class Clarification(Schema):
    answer: Reply


class Preference(Schema):
    topic: Topic
    note: Reply


class Dimension(Schema):
    title: Short
    query: Short


class Plan(Schema):
    dimensions: list[Dimension] = Field(min_length=1, max_length=4)
    clarification: Short | None = None


class Action(Schema):
    action: Literal["read", "search", "stop"]
    value: Annotated[str, StringConstraints(max_length=300)] = ""


class Passage(Schema):
    source: Literal["web", "document"]
    title: str
    locator: str
    text: str
    url: str | None = None
    retrieved_at: str
    snapshot_sha256: str


class SourceCandidate(Schema):
    title: str
    url: str
    snippet: str = ""


class SearchResult(Schema):
    results: list[SourceCandidate] = Field(default_factory=list, max_length=5)
    error: str | None = None


class ReadResult(Schema):
    passage: Passage | None = None
    error: str | None = None


class Quote(Schema):
    index: int = Field(ge=0)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=600)]


class Selection(Schema):
    quotes: list[Quote] = Field(default_factory=list, max_length=3)
    gaps: list[Short] = Field(default_factory=list, max_length=2)


class Evidence(Passage):
    id: str
    quote: str


class Claim(Schema):
    text: Short
    condition: Short
    sources: list[str] = Field(min_length=1, max_length=3)


class Assessment(Schema):
    claims: list[Claim] = Field(default_factory=list, max_length=3)
    gap: Short | None = None
    followup_query: Short | None = None


class Verdict(Schema):
    supported: list[int] = Field(default_factory=list, max_length=3)
    gap: Short | None = None


class EvidenceBatch(Schema):
    evidence: list[Evidence] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
