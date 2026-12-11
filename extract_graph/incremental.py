"""文献指纹、事件版本链及受影响证据窗口的增量更新规划。"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

from event_models import EvidenceWindow, MigrationEvent


def file_fingerprint(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class IncrementalPlan:
    document_id: str
    document_fingerprint: str
    changed_windows: List[EvidenceWindow] = field(default_factory=list)
    unchanged_location_keys: List[str] = field(default_factory=list)
    superseded_uids: List[str] = field(default_factory=list)
    previous_events: Dict[str, List[Dict]] = field(default_factory=dict)


class EventManifest:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data = {"schema_version": 1, "documents": {}}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("documents"), dict):
                    self.data = loaded
            except (OSError, json.JSONDecodeError):
                pass

    def plan(
        self, document_id: str, document_fingerprint: str,
        windows: Sequence[EvidenceWindow],
    ) -> IncrementalPlan:
        old_doc = self.data["documents"].get(document_id, {})
        old_windows = old_doc.get("windows", {})
        if old_doc.get("fingerprint") == document_fingerprint:
            return IncrementalPlan(
                document_id=document_id,
                document_fingerprint=document_fingerprint,
                unchanged_location_keys=[w.location_key for w in windows],
            )

        changed_positions = {
            i for i, window in enumerate(windows)
            if old_windows.get(window.location_key, {}).get("fingerprint") != window.fingerprint
        }
        # 路径由相邻事件构成；变化窗口的前后邻居也属于受影响子图。
        affected_positions = set(changed_positions)
        for pos in changed_positions:
            if pos > 0:
                affected_positions.add(pos - 1)
            if pos + 1 < len(windows):
                affected_positions.add(pos + 1)
        new_locations = {w.location_key for w in windows}
        removed_locations = set(old_windows) - new_locations
        if removed_locations:
            new_position = {w.location_key: i for i, w in enumerate(windows)}
            old_order = list(old_windows)
            for removed in removed_locations:
                old_pos = old_order.index(removed)
                for neighbor in old_order[max(0, old_pos - 1):old_pos + 2]:
                    if neighbor in new_position:
                        affected_positions.add(new_position[neighbor])
        affected_locations = {windows[i].location_key for i in affected_positions} | removed_locations

        superseded: List[str] = []
        previous_events: Dict[str, List[Dict]] = {}
        for location_key in affected_locations:
            old = old_windows.get(location_key, {})
            previous_events[location_key] = list(old.get("events", []))
            superseded.extend(x.get("uid", "") for x in old.get("events", []) if x.get("uid"))
        return IncrementalPlan(
            document_id=document_id,
            document_fingerprint=document_fingerprint,
            changed_windows=[windows[i] for i in sorted(affected_positions)],
            unchanged_location_keys=[
                w.location_key for i, w in enumerate(windows) if i not in affected_positions
            ],
            superseded_uids=sorted(set(superseded)),
            previous_events=previous_events,
        )

    @staticmethod
    def assign_versions(events: Iterable[MigrationEvent], plan: IncrementalPlan) -> None:
        for event in events:
            previous = plan.previous_events.get(event.location_key, [])
            same_id = [x for x in previous if x.get("event_id") == event.event_id]
            if same_id:
                latest = max(same_id, key=lambda x: int(x.get("version", 1)))
                event.version = int(latest.get("version", 1)) + 1
                event.supersedes = str(latest.get("uid", ""))

    def commit(
        self, plan: IncrementalPlan, windows: Sequence[EvidenceWindow],
        events: Sequence[MigrationEvent],
    ) -> None:
        old_doc = self.data["documents"].get(plan.document_id, {})
        old_windows = old_doc.get("windows", {})
        window_rows: Dict[str, Dict] = {}
        for window in windows:
            if window.location_key in plan.unchanged_location_keys and window.location_key in old_windows:
                window_rows[window.location_key] = old_windows[window.location_key]
                continue
            related = []
            for event in events:
                ref_window_ids = {
                    ref.window_id for refs in event.field_evidence.values() for ref in refs
                }
                if event.location_key == window.location_key or window.window_id in ref_window_ids:
                    related.append({
                        "uid": event.uid, "event_id": event.event_id,
                        "version": event.version, "content_hash": event.content_hash(),
                    })
            window_rows[window.location_key] = {
                "window_id": window.window_id, "fingerprint": window.fingerprint,
                "events": related,
            }
        self.data["documents"][plan.document_id] = {
            "fingerprint": plan.document_fingerprint, "windows": window_rows,
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.path)
