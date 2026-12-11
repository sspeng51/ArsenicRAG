# -*- coding: utf-8 -*-
"""主流程编排器。

将扫描 -> 提取 -> 清洗 -> 结构化 -> 压缩 -> 输出 串联为完整流水线,
并对接日志与错误处理。
"""
from __future__ import annotations

import os
import time
from typing import Optional

from config import ProcessingConfig
from logger import ProcessingLogger
from file_scanner import FileScanner, ScannedFile
from extractors import ExtractorFactory, ExtractionError
from cleaner import TextCleaner
from structurer import DocumentStructurer
from compressor import RedundancyCompressor
from markdown_writer import MarkdownWriter


class Pipeline:
    """论文预处理流水线。"""

    def __init__(self, config: Optional[ProcessingConfig] = None,
                 logger: Optional[ProcessingLogger] = None):
        self.cfg = config or ProcessingConfig()
        self.logger = logger or ProcessingLogger(
            log_file=self.cfg.log_file,
            error_report_file=self.cfg.error_report_file,
        )
        self.scanner = FileScanner(self.cfg.supported_extensions)
        self.extractor_factory = ExtractorFactory()
        self.cleaner = TextCleaner(self.cfg)
        self.structurer = DocumentStructurer(self.cfg)
        self.compressor = RedundancyCompressor(self.cfg)
        self.writer = MarkdownWriter(include_meta=True)

    def run(self, input_dir: Optional[str] = None,
            output_dir: Optional[str] = None) -> dict:
        """执行完整流水线,返回统计信息。"""
        input_dir = input_dir or self.cfg.input_dir
        output_dir = output_dir or self.cfg.output_dir

        self.logger.start()
        self.logger.info(f"输入目录: {input_dir}")
        self.logger.info(f"输出目录: {output_dir}")

        # 1. 扫描
        try:
            files = self.scanner.scan(input_dir)
        except Exception as e:
            self.logger.record_failure(input_dir, "扫描输入目录失败", str(e))
            self.logger.finish()
            return self.logger.stats

        self.logger.info(f"共发现 {len(files)} 个待处理文件")

        # 2. 逐文件处理
        for sf in files:
            self.logger.increment_total()
            self._process_one(sf, input_dir, output_dir)

        # 3. 汇总
        self._print_summary()
        # 4. 生成字形映射报告
        self._write_glyph_report()
        self.logger.finish()
        return self.logger.stats

    def _process_one(self, sf: ScannedFile, input_dir: str, output_dir: str) -> None:
        t0 = time.time()
        try:
            # 超时保护(简单基于墙钟,单线程内不做硬中断)
            # 提取
            extractor = self.extractor_factory.get_extractor(sf.ext)
            pages = extractor.extract(sf.abs_path)
            raw_chars = sum(len(p) for p in pages)

            # 清洗
            cleaned = self.cleaner.clean(pages)
            cleaned_chars = len(cleaned)

            # 结构化
            doc = self.structurer.structure(cleaned, source_file=sf.rel_path)

            # 压缩
            doc = self.compressor.compress(doc)

            # 渲染
            md_text = self.writer.render(doc)

            # 写出,保持目录结构
            out_rel = FileScanner.output_rel_path(
                sf, self.cfg.output_format,
                self.cfg.keep_source_extension_in_name
            )
            out_abs = os.path.join(output_dir, out_rel)
            os.makedirs(os.path.dirname(out_abs), exist_ok=True)
            with open(out_abs, "w", encoding="utf-8") as f:
                f.write(md_text)

            elapsed = time.time() - t0
            # 用清洗后字符数作为压缩基准,更真实反映冗余压缩效果
            self.logger.record_success(sf.rel_path, cleaned_chars, len(md_text))
            self.logger.info(
                f"  原始 {raw_chars} 字符 -> 清洗后 {cleaned_chars} 字符 -> 输出 {len(md_text)} 字符"
            )
            if elapsed > self.cfg.per_file_timeout:
                self.logger.warning(
                    f"文件处理耗时 {elapsed:.1f}s 超过阈值 {self.cfg.per_file_timeout}s: {sf.rel_path}"
                )

        except ExtractionError as e:
            self.logger.record_failure(sf.rel_path, "文本提取失败", str(e))
        except Exception as e:
            self.logger.record_failure(sf.rel_path, "处理异常", repr(e))

    def _print_summary(self) -> None:
        s = self.logger.stats
        total = s["total_files"] or 1
        in_chars = s["total_input_chars"]
        out_chars = s["total_output_chars"]
        ratio = (1 - out_chars / in_chars) * 100 if in_chars else 0
        self.logger.info(
            f"汇总: 共 {total} 个文件 | 成功 {s['success_files']} | 失败 {s['failed_files']}"
        )
        self.logger.info(
            f"冗余压缩率: {ratio:.1f}% (清洗后 {in_chars} 字符 -> 输出 {out_chars} 字符)"
        )

    def _write_glyph_report(self) -> None:
        """生成未映射牛旁字符报告,辅助扩展字形映射表。"""
        path = self.cfg.glyph_report_file
        try:
            count = self.cleaner.write_glyph_report(path)
            if count > 0:
                self.logger.info(
                    f"字形映射报告已写入: {path} (发现 {count} 种未映射牛旁字符)"
                )
        except Exception as e:
            self.logger.warning(f"生成字形映射报告失败: {e}")
