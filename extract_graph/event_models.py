"""砷迁移转化条件事件及其证据、校验、修正数据结构。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Dict, List, Optional


EVENT_FIELDS = (
    "source_carrier",
    "input_species",
    "process",
    "conditions",
    "destination_carrier",
    "output_species",
    "result",
    "stage",
)


def stable_hash(*parts: Any, length: int = 24) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


@dataclass(frozen=True)
class EvidenceParagraph:
    document_id: str
    file_name: str
    page_number: int
    paragraph_index: int
    char_start: int
    char_end: int
    text: str
    section_path: str = ""


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    document_id: str
    file_name: str
    page_start: int
    page_end: int
    paragraph_start: int
    paragraph_end: int
    char_start: int
    char_end: int
    quote: str
    window_id: str
    section_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EvidenceWindow:
    window_id: str
    location_key: str
    document_id: str
    file_name: str
    text: str
    paragraphs: List[EvidenceParagraph]
    anchor_index: int
    fingerprint: str

    def locate_quote(self, quote: str) -> Optional[EvidenceRef]:
        quote = (quote or "").strip()
        if not quote:
            return None
        for para in self.paragraphs:
            offset = para.text.find(quote)
            end = offset + len(quote)
            if offset < 0:
                # Match whitespace variation only; retain exact source text and offsets.
                parts = quote.split()
                match = re.search(r"\s+".join(re.escape(part) for part in parts), para.text) if parts else None
                if match:
                    offset, end = match.span()
            if offset >= 0:
                source_quote = para.text[offset:end]
                return EvidenceRef(
                    evidence_id=stable_hash(self.window_id, para.page_number,
                                            para.paragraph_index, offset, source_quote),
                    document_id=self.document_id,
                    file_name=self.file_name,
                    page_start=para.page_number,
                    page_end=para.page_number,
                    paragraph_start=para.paragraph_index,
                    paragraph_end=para.paragraph_index,
                    char_start=para.char_start + offset,
                    char_end=para.char_start + end,
                    quote=source_quote,
                    window_id=self.window_id,
                    section_path=para.section_path,
                )
        return None


@dataclass
class MigrationEvent:
    event_id: str
    document_id: str
    window_id: str
    location_key: str
    source_document_ids: List[str] = field(default_factory=list)
    source_carrier: str = ""
    input_species: str = ""
    process: str = ""
    conditions: Dict[str, Any] = field(default_factory=dict)
    destination_carrier: str = ""
    output_species: str = ""
    result: str = ""
    stage: str = ""
    field_evidence: Dict[str, List[EvidenceRef]] = field(default_factory=dict)
    confidence: float = 0.0
    branch_key: str = ""
    version: int = 1
    status: str = "active"
    supersedes: str = ""
    repair_count: int = 0
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def __post_init__(self) -> None:
        if not self.source_document_ids:
            self.source_document_ids = [self.document_id]

    @property
    def uid(self) -> str:
        return f"{self.event_id}:v{self.version}"

    def core_signature(self) -> tuple:
        return (
            self.source_carrier,
            self.input_species,
            self.process,
            self.destination_carrier,
            self.output_species,
        )

    def content_hash(self) -> str:
        return stable_hash(
            self.core_signature(), self.conditions, self.result, self.stage, length=32
        )

    def to_dict(self) -> Dict[str, Any]:
        row = asdict(self)
        row["uid"] = self.uid
        row["content_hash"] = self.content_hash()
        return row


def event_evidence_position(event: MigrationEvent) -> tuple[int, int, int]:
    """返回事件最早字段证据的位置，用于恢复同一窗口内的原文顺序。"""
    refs = [ref for values in event.field_evidence.values() for ref in values]
    if not refs:
        return (10**9, 10**9, 10**9)
    return min((ref.page_start, ref.paragraph_start, ref.char_start) for ref in refs)


@dataclass(frozen=True)
class PathIssue:
    code: str
    message: str
    fields: tuple[str, ...]
    severity: str
    previous_event_id: str
    current_event_id: str


@dataclass
class RepairTask:
    task_id: str
    event_id: str
    window_id: str
    fields: List[str]
    issue_codes: List[str]
    reason: str
    neighbor_summary: str
    attempt: int = 1
