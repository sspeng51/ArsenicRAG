# -*- coding: utf-8 -*-
"""Markdown 输出模块。

将结构化 Document 渲染为带清晰层级的 Markdown 文本,格式参考 sample 示例:
    # 标题
    ## 摘要
    (段落)
    ## 引言
    (段落)
    ## 方法
    ### 3.1 子章节
    (段落)
    ## 结论
    (段落)

文件头部附加可追溯的元信息(源文件、处理时间、字符统计)。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import List

from structurer import Document, Section


# 章节类型 -> 中文显示名(用于 ## 标题,仅当原文标题缺失时使用)
SECTION_TYPE_LABEL = {
    "abstract": "摘要",
    "keywords": "关键词",
    "introduction": "引言",
    "related_work": "相关工作",
    "methods": "方法",
    "results": "结果",
    "discussion": "讨论",
    "conclusion": "结论",
    "references": "参考文献",
    "acknowledgments": "致谢",
    "body": "正文",
}


class MarkdownWriter:
    """把 Document 写成 Markdown 字符串。"""

    def __init__(self, include_meta: bool = True):
        self.include_meta = include_meta

    def render(self, doc: Document) -> str:
        lines: List[str] = []

        # —— 元信息头 ——
        if self.include_meta:
            lines.append(f"<!-- 源文件: {doc.source_file} -->")
            lines.append(f"<!-- 处理时间: {datetime.now().isoformat(timespec='seconds')} -->")
            lines.append(f"<!-- 字符数: {doc.total_chars} -->")
            lines.append("")

        # —— 标题 ——
        if doc.title:
            lines.append(f"# {doc.title}")
            lines.append("")

        # —— 摘要 (输出 ## 摘要 标题) ——
        if doc.abstract:
            lines.append("## 摘要")
            lines.append("")
            lines.append(doc.abstract)
            lines.append("")

        # —— 关键词 (输出 ## 关键词 标题) ——
        if doc.keywords:
            lines.append("## 关键词")
            lines.append("")
            lines.append(doc.keywords)
            lines.append("")

        # —— 各章节 (输出 ## 章节标题 + 段落) ——
        for section in doc.sections:
            # 摘要/关键词已在上方输出,跳过避免重复
            if section.section_type in ("abstract", "keywords"):
                continue
            if not section.paragraphs:
                continue

            # 输出章节标题
            heading = self._get_section_heading(section)
            if heading:
                lines.append(f"## {heading}")
                lines.append("")

            # 输出段落(子标题 ### xxx 也作为段落输出)
            for para in section.paragraphs:
                text = para.text.strip()
                if not text:
                    continue
                lines.append(text)
                lines.append("")

        # 收尾去多余空行
        rendered = "\n".join(lines)
        rendered = re.sub(r"\n{3,}", "\n\n", rendered)
        return rendered.strip() + "\n"

    def _get_section_heading(self, section: Section) -> str:
        """获取章节显示标题。

        优先使用原始标题(剥离行首编号),缺失时用类型映射的中文名。
        """
        heading = section.heading.strip()
        if not heading:
            return SECTION_TYPE_LABEL.get(section.section_type, "")
        # 剥离行首编号(如 "1 引言" → "引言", "2. Methods" → "Methods",
        # "3、试验结果" → "试验结果")
        heading = re.sub(r"^\d+[\.\s、)]+\s*", "", heading)
        return heading
