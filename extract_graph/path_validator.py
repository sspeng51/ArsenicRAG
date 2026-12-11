"""砷迁移转化路径连续性校验及校验结果驱动的字段修正。"""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from tqdm import tqdm
import logging

from collections import defaultdict
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

from condition_normalizer import normalize_carrier, normalize_species, stage_rank
from event_models import (
    EVENT_FIELDS, EvidenceWindow, MigrationEvent, PathIssue, RepairTask, stable_hash,
)


def _compatible_text(left: str, right: str, normalizer) -> bool | None:
    a, b = normalizer(left), normalizer(right)
    if not a or not b:
        return None
    return a == b or a in b or b in a


class PathValidator:
    def __init__(self, require_evidence: bool = True, assume_continuous_path: bool = False,
                 repair_missing_fields: bool = False):
        self.require_evidence = require_evidence
        self.assume_continuous_path = assume_continuous_path
        self.repair_missing_fields = repair_missing_fields

    def validate_event(self, event: MigrationEvent) -> List[PathIssue]:
        issues: List[PathIssue] = []
        for field in ("source_carrier", "process", "destination_carrier"):
            if not getattr(event, field):
                issues.append(PathIssue(
                    code="missing_core_field", message=f"事件缺少{field}", fields=(field,),
                    severity="warning", previous_event_id="", current_event_id=event.event_id,
                ))
        if self.require_evidence:
            for field in ("source_carrier", "process", "destination_carrier", "result"):
                if getattr(event, field) and not event.field_evidence.get(field):
                    issues.append(PathIssue(
                        code="missing_field_evidence", message=f"字段{field}缺少可定位原文证据",
                        fields=(field,), severity="warning", previous_event_id="",
                        current_event_id=event.event_id,
                    ))
        return issues

    def validate_pair(self, previous: MigrationEvent, current: MigrationEvent) -> List[PathIssue]:
        issues: List[PathIssue] = []
        carrier_ok = _compatible_text(
            previous.destination_carrier, current.source_carrier, normalize_carrier
        )
        if carrier_ok is False:
            issues.append(PathIssue(
                code="carrier_jump",
                message="前一事件去向载体与后一事件来源载体不衔接",
                fields=("source_carrier",), severity="error",
                previous_event_id=previous.event_id, current_event_id=current.event_id,
            ))
        species_ok = _compatible_text(
            previous.output_species, current.input_species, normalize_species
        )
        if species_ok is False:
            issues.append(PathIssue(
                code="species_break",
                message="前一事件输出砷形态与后一事件输入砷形态不衔接",
                fields=("input_species",), severity="error",
                previous_event_id=previous.event_id, current_event_id=current.event_id,
            ))
        prev_rank, curr_rank = stage_rank(previous.stage), stage_rank(current.stage)
        if prev_rank is not None and curr_rank is not None and curr_rank < prev_rank:
            issues.append(PathIssue(
                code="stage_reversal", message="工艺阶段顺序发生逆转",
                fields=("stage",), severity="error",
                previous_event_id=previous.event_id, current_event_id=current.event_id,
            ))
        return issues

    def validate_path(self, events: Sequence[MigrationEvent]) -> List[PathIssue]:
        issues: List[PathIssue] = []
        for event in events:
            issues.extend(self.validate_event(event))
        # Narrative order alone does not establish a continuous experimental path.
        if self.assume_continuous_path:
            for previous, current in zip(events, events[1:]):
                if previous.document_id == current.document_id:
                    issues.extend(self.validate_pair(previous, current))
        return issues

    def build_tasks(self, issues: Iterable[PathIssue], events: Mapping[str, MigrationEvent]) -> List[RepairTask]:
        grouped: Dict[str, List[PathIssue]] = defaultdict(list)
        for issue in issues:
            if issue.code == "missing_core_field" and not self.repair_missing_fields:
                continue
            grouped[issue.current_event_id].append(issue)
        tasks: List[RepairTask] = []
        for event_id, event_issues in grouped.items():
            event = events.get(event_id)
            if event is None:
                continue
            fields = sorted({field for issue in event_issues for field in issue.fields})
            previous_ids = sorted({i.previous_event_id for i in event_issues if i.previous_event_id})
            summaries = []
            for prev_id in previous_ids:
                prev = events.get(prev_id)
                if prev:
                    summaries.append(
                        f"{prev.event_id}: {prev.source_carrier}->{prev.destination_carrier}, "
                        f"{prev.input_species}->{prev.output_species}, stage={prev.stage}"
                    )
            tasks.append(RepairTask(
                task_id=stable_hash(event_id, fields, [i.code for i in event_issues]),
                event_id=event_id, window_id=event.window_id, fields=fields,
                issue_codes=sorted({i.code for i in event_issues}),
                reason="；".join(i.message for i in event_issues),
                neighbor_summary="\n".join(summaries),
            ))
        return tasks


def apply_repairs(event: MigrationEvent, repairs: Mapping[str, dict]) -> bool:
    """仅修改任务允许且具有新证据的字段，返回是否发生变化。"""
    changed = False
    for field, patch in repairs.items():
        if field not in EVENT_FIELDS or not isinstance(patch, dict):
            continue
        evidence = [ref for ref in patch.get("evidence", []) if ref is not None]
        if not hasattr(event, field) or not evidence:
            continue
        value = patch.get("value")
        expected = dict if field == "conditions" else str
        if not isinstance(value, expected):
            logging.getLogger(__name__).warning(
                "忽略类型错误的字段修正：event=%s field=%s expected=%s actual=%s；保留原值",
                event.event_id, field, expected.__name__, type(value).__name__,
            )
            continue
        if getattr(event, field) != value or event.field_evidence.get(field) != evidence:
            setattr(event, field, value)
            event.field_evidence[field] = evidence
            changed = True
    if changed:
        event.repair_count += 1
    return changed


def validate_and_repair(
    events: List[MigrationEvent], windows: Mapping[str, EvidenceWindow], extractor,
    validator: PathValidator | None = None, max_rounds: int = 2,
    show_progress: bool = False,
    progress_label: str = "",
    max_tasks: int | None = None,
) -> Tuple[List[MigrationEvent], List[PathIssue], List[RepairTask]]:
    """执行路径校验，并把异常字段反馈给抽取器进行有限轮次修正。"""
    validator = validator or PathValidator()
    all_tasks: List[RepairTask] = []
    event_map = {e.event_id: e for e in events}
    issues = validator.validate_path(events)
    attempted_fields = set()
    for attempt in range(1, max_rounds + 1):
        tasks = []
        for task in validator.build_tasks(issues, event_map):
            task.fields = [field for field in task.fields
                           if (task.event_id, field) not in attempted_fields]
            if task.fields and task.window_id in windows:
                task.task_id = stable_hash(task.event_id, task.fields, task.issue_codes)
                tasks.append(task)
        if not tasks:
            break
        if max_tasks is not None:
            available = max(0, max_tasks - len(all_tasks))
            if len(tasks) > available:
                logging.getLogger(__name__).warning(
                    "%s：修正预算剩余 %d 个事件，另 %d 个保留待核查，不额外请求模型",
                    progress_label, available, len(tasks) - available,
                )
            tasks = tasks[:available]
        if not tasks:
            break
        attempted_fields.update((task.event_id, field) for task in tasks for field in task.fields)
        changed = False
        def request_repair(task):
            event = event_map[task.event_id]
            window = windows.get(task.window_id)
            if window is None:
                return {}
            return extractor.reextract_fields(
                window, event, task.fields, neighbor_summary=task.neighbor_summary
            )

        # 本轮任务已固定；全部请求结束后按原顺序应用，避免线程读到半更新事件。
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(request_repair, task): index for index, task in enumerate(tasks)}
            repairs_by_task = [None] * len(tasks)
            for future in tqdm(
                as_completed(futures), total=len(futures),
                desc=f"{progress_label} 字段修正（第 {attempt} 轮）".strip(), unit="任务",
                disable=not show_progress, dynamic_ncols=True,
                bar_format="{desc}: {percentage:3.0f}%|{bar}| {n_fmt}/{total_fmt} [{elapsed} 已用 / {remaining} 预计剩余]",
            ):
                index = futures[future]
                try:
                    repairs_by_task[index] = future.result()
                except Exception as exc:
                    repairs_by_task[index] = {}
                    logging.getLogger(__name__).warning(
                        "%s：事件 %s 修正失败，保留原值及待核查提示：%s",
                        progress_label, tasks[index].event_id, exc,
                    )
        for task, repairs in zip(tasks, repairs_by_task):
            task.attempt = attempt
            all_tasks.append(task)
            event = event_map[task.event_id]
            window = windows.get(event.window_id)
            if window is None:
                continue
            changed = apply_repairs(event, repairs) or changed
        issues = validator.validate_path(events)
        if not changed:
            break
    return events, issues, all_tasks
