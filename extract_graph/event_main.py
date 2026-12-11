"""砷迁移转化条件事件知识图谱命令行入口。"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from tqdm.contrib.logging import logging_redirect_tqdm

import config
from event_extractor import EventExtractor
from event_pipeline import ArsenicEventPipeline
from graph_store import GraphStore
from markdown_loader import discover_documents


def main(argv=None):
    parser = argparse.ArgumentParser(description="从 Markdown/PDF 抽取砷迁移转化事件知识图谱")
    parser.add_argument("paths", nargs="*", type=Path, help="文献文件路径；默认扫描 data 目录")
    parser.add_argument("--format", choices=["md", "pdf"], default="md")
    parser.add_argument("--no-write", action="store_true", help="仅抽取，不写入 Neo4j")
    parser.add_argument("--repair-limit", type=int, default=8,
                        help="每篇最多修正的事件数，默认 8；0 仅校验；-1 不限")
    args = parser.parse_args(argv)
    if args.repair_limit < -1:
        parser.error("--repair-limit 必须为 -1 或非负整数")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    paths = args.paths or discover_documents(config.DATA_DIR, args.format)
    if not paths:
        parser.error("未找到输入文献，请提供 Markdown/PDF 文件路径")
    for path in paths:
        if not path.is_file() or path.suffix.lower() not in {".md", ".markdown", ".pdf"}:
            parser.error(f"文献不存在或格式不支持：{path}")
    extractor = EventExtractor()
    logging.info("模型=%s，生成设置=%s，文献=%d", config.GLM_MODEL, config.glm_generation_options(), len(paths))
    store = None if args.no_write else GraphStore()
    try:
        with logging_redirect_tqdm():
            stats = ArsenicEventPipeline(
                extractor, graph_store=store, show_progress=True,
                max_repair_tasks_per_document=None if args.repair_limit == -1 else args.repair_limit,
            ).run_documents(paths)
        summary = {key: value for key, value in stats.items() if key != "remaining_issues"}
        summary["remaining_issue_count"] = len(stats["remaining_issues"])
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if store:
            print(f"入库完成：本批涉及 {stats['nodes_in_batch']} 个去重实体、"
                  f"{stats['relationships_in_batch']} 条去重关系；"
                  f"实际新增 {stats['nodes_created']} 个节点、"
                  f"{stats['relationships_created']} 条关系。")
        else:
            print(f"未入库：预计涉及 {stats['nodes_in_batch']} 个去重实体、"
                  f"{stats['relationships_in_batch']} 条去重关系。")
        (config.PROGRESS_DIR / "event_last_run.json").write_text(
            json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        if store:
            store.close()
        extractor.client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
