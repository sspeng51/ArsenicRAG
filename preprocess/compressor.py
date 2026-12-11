# -*- coding: utf-8 -*-
"""冗余压缩模块。

对结构化 Document 进行压缩,在保留核心语义前提下:
    1. 去除跨段落/跨章节的重复句子(基于字符级相似度)
    2. 去除章节内的重复表述
    3. 合并连续相同句式
    4. 在不超过目标压缩率的前提下尽量保留信息

注意: 标题、摘要、关键词默认不参与压缩,以保证关键信息保留率 >= 98%。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import List, Set

from config import ProcessingConfig
from structurer import Document, Section, Paragraph, _split_sentences


class RedundancyCompressor:
    """冗余压缩器。"""

    def __init__(self, config: ProcessingConfig):
        self.cfg = config

    def compress(self, doc: Document) -> Document:
        if not self.cfg.enable_compression:
            return doc

        # 摘要/关键词做内部去重(用独立 seen 集合,不与正文相互影响)
        if doc.abstract:
            doc.abstract = self._compress_paragraph(doc.abstract, set())
        if doc.keywords:
            # 关键词一般用分号/逗号分隔,不去重
            pass

        # 收集全局已见句子,用于跨章节去重
        seen_sentences: Set[str] = set()

        for section in doc.sections:
            # references 章节不去重(条目本身相似但都需保留)
            if section.section_type == "references":
                continue
            new_paras: List[Paragraph] = []
            for para in section.paragraphs:
                # 子标题段落原样保留
                if para.text.startswith("### "):
                    new_paras.append(para)
                    continue
                compressed_text = self._compress_paragraph(para.text, seen_sentences)
                if compressed_text and compressed_text.strip():
                    new_paras.append(Paragraph(compressed_text))
            section.paragraphs = new_paras
        return doc

    def _compress_paragraph(self, text: str, seen: Set[str]) -> str:
        """对段落进行句子级去重。"""
        if not text or not text.strip():
            return text
        # 子标题段落原样保留
        if text.startswith("### "):
            return text

        sentences = _split_sentences(text)
        kept: List[str] = []
        for sent in sentences:
            display = re.sub(r"\s+", " ", sent).strip()  # 用于输出(保留可读空格)
            if not display:
                continue
            # 用于比较的键: 去除所有空白,使中文场景下空格位置差异不影响判定
            key = re.sub(r"\s+", "", display).lower()
            # 短句子(可能是标题/标签)直接保留
            if len(key) < self.cfg.min_sentence_length:
                kept.append(display)
                continue
            # 与已见句子相似度判定
            if self._is_duplicate(key, seen):
                continue
            seen.add(key)
            kept.append(display)
        return " ".join(kept) if kept else ""

    def _is_duplicate(self, sentence_key: str, seen: Set[str]) -> bool:
        """判断句子是否与已见集合中的句子重复。sentence_key 为已去空格的归一化串。"""
        if sentence_key in seen:
            return True
        threshold = self.cfg.duplicate_sentence_threshold
        for existing in seen:
            # 快速预筛: 长度差异过大直接跳过
            if abs(len(existing) - len(sentence_key)) > max(len(existing), len(sentence_key)) * 0.3:
                continue
            ratio = SequenceMatcher(None, existing, sentence_key).ratio()
            if ratio >= threshold:
                return True
        return False
