"""五步砷迁移转化条件事件知识图谱流水线。"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
from pathlib import Path
from typing import Dict, Iterable, List, Optional
from tqdm import tqdm

import config
from condition_normalizer import fuse_events, normalize_event
from event_extractor import EventExtractor
from event_models import EvidenceWindow, MigrationEvent, event_evidence_position
from evidence_window import EvidenceWindowBuilder
from graph_store import GraphStore
from incremental import EventManifest, file_fingerprint
from path_validator import PathValidator, validate_and_repair
from pdf_loader import load_pdf_with_evidence
from markdown_loader import load_markdown_with_evidence
from entity_graph import project_events


logger = logging.getLogger(__name__)


class ArsenicEventPipeline:
    """实现证据定位、条件事件、融合、路径修正和增量写入五步主线。"""

    def __init__(
        self, extractor: EventExtractor,
        graph_store: Optional[GraphStore] = None,
        manifest: Optional[EventManifest] = None,
        window_builder: Optional[EvidenceWindowBuilder] = None,
        validator: Optional[PathValidator] = None,
        fusion_threshold: float = 0.85,
        repair_rounds: int = 2,
        show_progress: bool = False,
        max_repair_tasks_per_document: int | None = 8,
    ):
        self.extractor = extractor
        self.graph_store = graph_store
        self.manifest = manifest or EventManifest(
            config.PROGRESS_DIR / "event_entity_manifest.json"
        )
        self.window_builder = window_builder or EvidenceWindowBuilder(
            max_paragraphs=config.EVENT_WINDOW_MAX_PARAGRAPHS,
            max_chars=config.EVENT_WINDOW_MAX_CHARS,
        )
        self.validator = validator or PathValidator()
        self.fusion_threshold = fusion_threshold
        self.repair_rounds = repair_rounds
        self.show_progress = show_progress
        self.max_repair_tasks_per_document = max_repair_tasks_per_document

    def run_pdfs(self, paths: Iterable[str | Path]) -> Dict:
        """兼容已有 PDF 调用方；新代码可使用 run_documents。"""
        return self.run_documents(paths)

    def run_documents(self, paths: Iterable[str | Path]) -> Dict:
        plans = []
        all_windows: Dict[str, EvidenceWindow] = {}
        paragraph_sets = {}
        document_windows = {}

        # S1：解析文献、保留页段字符坐标并生成过程证据窗口。
        for raw_path in paths:
            path = Path(raw_path)
            if path.suffix.lower() in {".md", ".markdown"}:
                paragraphs = load_markdown_with_evidence(path)
            elif path.suffix.lower() == ".pdf":
                paragraphs = load_pdf_with_evidence(path)
            else:
                raise ValueError(f"不支持的文献格式：{path.suffix}")
            if not paragraphs:
                continue
            windows = self.window_builder.build(paragraphs)
            document_id = paragraphs[0].document_id
            plan = self.manifest.plan(document_id, file_fingerprint(path), windows)
            plans.append(plan)
            paragraph_sets[document_id] = paragraphs
            document_windows[document_id] = windows
            for window in plan.changed_windows:
                all_windows[window.window_id] = window

        # S2：抽取带条件、方向、结果和字段级证据的事件。
        events: List[MigrationEvent] = []
        failed_windows = []
        pending_windows = [window for plan in plans for window in plan.changed_windows]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(self.extractor.extract, window): window for window in pending_windows}
            for future in tqdm(
                as_completed(futures), total=len(futures), desc="事件抽取", unit="窗口",
                disable=not self.show_progress, dynamic_ncols=True,
                bar_format="{desc}: {percentage:3.0f}%|{bar}| {n_fmt}/{total_fmt} [{elapsed} 已用 / {remaining} 预计剩余]",
            ):
                window = futures[future]
                try:
                    events.extend(future.result())
                except Exception as exc:
                    failed_windows.append(window.window_id)
                    logger.exception("证据窗口 %s 抽取失败：%s", window.window_id, exc)

        order = {window.window_id: i for i, window in enumerate(pending_windows)}
        events.sort(key=lambda event: (order.get(event.window_id, 10**9), event_evidence_position(event)))

        if failed_windows:
            # 不允许失败窗口被当成“无事件”提交，或使已有事件版本失效。
            raise RuntimeError(
                f"{len(failed_windows)} 个证据窗口抽取失败，本次未写入图库或更新进度；"
                "可直接重跑。窗口：" + ", ".join(failed_windows)
            )

        # S3：条件与术语归一化；条件不兼容的事件保留分支。
        normalized = [normalize_event(event) for event in events]
        fused = fuse_events(normalized, threshold=self.fusion_threshold)

        # 新版本沿用稳定event_id，并指向被替代版本。
        plan_by_doc = {p.document_id: p for p in plans}
        for document_id, grouped in _group_by_document(fused).items():
            plan = plan_by_doc.get(document_id)
            if plan:
                self.manifest.assign_versions(grouped, plan)

        # S4：按文献内原文顺序校验路径；异常时扩展证据窗口并定向重抽取。
        final_events: List[MigrationEvent] = []
        remaining_issues = []
        repair_tasks = []
        repair_groups = list(_group_by_document(fused).items())
        for document_number, (document_id, grouped) in enumerate(repair_groups, 1):
            grouped.sort(key=lambda e: (
                all_windows[e.window_id].anchor_index
                if e.window_id in all_windows else 10**9,
                event_evidence_position(e),
            ))
            plan = plan_by_doc.get(document_id)
            paragraphs = paragraph_sets.get(document_id, [])
            document_name = paragraphs[0].file_name if paragraphs else document_id
            short_name = document_name if len(document_name) <= 28 else document_name[:25] + "..."
            progress_label = f"文献 {document_number}/{len(repair_groups)} {short_name}"
            logger.info("文献 %d/%d %s：校验 %d 个事件", document_number, len(repair_groups), document_name, len(grouped))
            repair_windows = dict(all_windows)
            if plan:
                for event in grouped:
                    base = repair_windows.get(event.window_id)
                    if base is not None:
                        expanded = self.window_builder.expand(base, paragraphs)
                        repair_windows[event.window_id] = expanded
            repaired, issues, tasks = validate_and_repair(
                grouped, repair_windows, self.extractor,
                validator=self.validator, max_rounds=self.repair_rounds,
                show_progress=self.show_progress,
                progress_label=progress_label,
                max_tasks=self.max_repair_tasks_per_document,
            )
            logger.info("%s：完成 %d 个修正任务，保留 %d 条待核查提示",
                        progress_label, len(tasks), len(issues))
            final_events.extend(normalize_event(x) for x in repaired)
            remaining_issues.extend(issues)
            repair_tasks.extend(tasks)

        # S5：旧版本仅失效不删除；新事件及其角色、条件和证据在同一事务写入。
        superseded_uids = sorted({uid for p in plans for uid in p.superseded_uids})
        written = 0
        projected_nodes, projected_edges = project_events(final_events)
        write_stats = {"nodes_created": 0, "relationships_created": 0,
                       "nodes_in_batch": len(projected_nodes), "relationships_in_batch": len(projected_edges)}
        if self.graph_store:
            logger.info("正在写入 Neo4j：%d 个实体、%d 条关系", len(projected_nodes), len(projected_edges))
            self.graph_store.ensure_indexes()
            result = self.graph_store.write_events_atomic(
                final_events, superseded_uids=superseded_uids
            )
            if isinstance(result, dict):
                write_stats.update(result)
                written = result["events_written"]
            else:
                written = result  # 兼容注入的旧测试存储。

        if self.graph_store:
            for plan in plans:
                self.manifest.commit(
                    plan, document_windows.get(plan.document_id, []), final_events
                )
            self.manifest.save()
        return {
            "documents": len(plans),
            "changed_windows": sum(len(p.changed_windows) for p in plans),
            "unchanged_windows": sum(len(p.unchanged_location_keys) for p in plans),
            "events": len(final_events), "written": written,
            **write_stats,
            "superseded": len(superseded_uids),
            "repair_tasks": len(repair_tasks),
            "remaining_issues": [issue.__dict__ for issue in remaining_issues],
        }


def _group_by_document(events: Iterable[MigrationEvent]) -> Dict[str, List[MigrationEvent]]:
    grouped: Dict[str, List[MigrationEvent]] = defaultdict(list)
    for event in events:
        grouped[event.document_id].append(event)
    return grouped
