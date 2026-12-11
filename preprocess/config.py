# -*- coding: utf-8 -*-
"""处理规则与参数配置模块。

所有阈值与开关集中于此，便于用户按需调整内容筛选与压缩行为。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import List, Optional
import json
import os


@dataclass
class ProcessingConfig:
    """预处理流水线可配置参数。"""

    # —— 输入/输出 ——
    input_dir: str = "input"
    output_dir: str = "output"
    supported_extensions: tuple = (".pdf", ".docx", ".doc", ".txt", ".md")

    # —— 清洗阈值 ——
    min_line_length: int = 2            # 短于此长度的行视为噪声
    remove_page_numbers: bool = True    # 去除独立页码行
    remove_headers_footers: bool = True # 去除重复出现的页眉页脚
    header_footer_repeat_threshold: int = 3  # 重复出现次数阈值

    # —— 内容筛选 ——
    keep_sections: tuple = (
        "title", "abstract",
        "introduction", "methods", "results",
        "discussion", "conclusion",
        "acknowledgments", "related_work",
    )
    drop_sections: tuple = ("author_bio", "copyright", "appendix_metadata", "references", "article_info", "acknowledgments", "author_contributions", "data_availability", "conflict_of_interest", "funding", "supplementary", "highlights", "graphical_abstract", "appendix")
    keep_authors: bool = False          # 是否保留作者信息
    keep_references: bool = False       # 是否保留参考文献(默认去除以聚焦核心内容)
    min_paragraph_length: int = 30      # 段落最短有效长度

    # —— 冗余压缩 ——
    enable_compression: bool = False   # 默认关闭:压缩会归一化空白并破坏原段落结构
    duplicate_sentence_threshold: float = 0.92  # 句子相似度高于此值视为重复
    min_sentence_length: int = 8       # 短于此长度的句子不参与去重判定
    target_compression_ratio: float = 0.25  # 目标压缩率 (0.15~0.30)

    # —— 输出 ——
    output_format: str = "md"
    keep_source_extension_in_name: bool = True  # 输出文件名保留原扩展名,避免同名不同格式冲突且便于追溯

    # —— 性能 ——
    max_workers: int = 1                # 并发工作线程
    per_file_timeout: int = 30          # 单文件处理超时(秒)

    # —— 日志 ——
    log_file: str = "preprocess.log"
    error_report_file: str = "error_report.json"

    # —— 字形映射修复 ——
    # 字形映射配置文件(JSON): {"字符": "目标字母"}, 不存在则用内置默认映射
    # 文件中的映射会与内置映射合并(用户配置优先)
    glyph_map_file: str = "glyph_map.json"
    # 未映射牛旁字符报告文件(记录被删除的字符及其上下文,便于扩展映射表)
    glyph_report_file: str = "glyph_report.txt"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_file(cls, path: str) -> "ProcessingConfig":
        """从 JSON 文件加载配置。"""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(**data)

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)


DEFAULT_CONFIG = ProcessingConfig()
