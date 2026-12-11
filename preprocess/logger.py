# -*- coding: utf-8 -*-
"""日志与错误记录模块。

记录处理过程信息，并将处理失败的文件及原因汇总到 error_report.json。
"""
from __future__ import annotations

import logging
import json
import os
from datetime import datetime
from typing import List, Dict, Any


class ProcessingLogger:
    """统一日志与错误收集器。"""

    def __init__(self, log_file: str = "preprocess.log",
                 error_report_file: str = "error_report.json",
                 level: int = logging.INFO):
        self.log_file = log_file
        self.error_report_file = error_report_file
        self._errors: List[Dict[str, Any]] = []
        self._stats: Dict[str, Any] = {
            "total_files": 0,
            "success_files": 0,
            "failed_files": 0,
            "total_input_chars": 0,
            "total_output_chars": 0,
            "start_time": None,
            "end_time": None,
        }

        self.logger = logging.getLogger("paper_preprocess")
        self.logger.setLevel(level)
        # 避免重复添加 handler
        if not self.logger.handlers:
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
            )
            self.logger.addHandler(fh)
            sh = logging.StreamHandler()
            sh.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
            )
            self.logger.addHandler(sh)

    def start(self) -> None:
        self._stats["start_time"] = datetime.now().isoformat(timespec="seconds")
        self.logger.info("===== 论文预处理流水线启动 =====")

    def info(self, msg: str) -> None:
        self.logger.info(msg)

    def warning(self, msg: str) -> None:
        self.logger.warning(msg)

    def record_success(self, file_path: str, input_chars: int, output_chars: int) -> None:
        self._stats["success_files"] += 1
        self._stats["total_input_chars"] += input_chars
        self._stats["total_output_chars"] += output_chars
        self.logger.info(f"成功处理: {file_path} (清洗后 {input_chars} 字符 -> 输出 {output_chars} 字符)")

    def record_failure(self, file_path: str, reason: str, exception: str = "") -> None:
        self._stats["failed_files"] += 1
        entry = {
            "file": file_path,
            "reason": reason,
            "exception": exception,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        self._errors.append(entry)
        self.logger.error(f"处理失败: {file_path} | 原因: {reason} | 异常: {exception}")

    def increment_total(self) -> None:
        self._stats["total_files"] += 1

    def finish(self) -> None:
        self._stats["end_time"] = datetime.now().isoformat(timespec="seconds")
        self.logger.info("===== 流水线结束 =====")
        self._write_error_report()

    def _write_error_report(self) -> None:
        report = {
            "stats": self._stats,
            "errors": self._errors,
        }
        with open(self.error_report_file, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        self.logger.info(f"错误报告已写入: {self.error_report_file}")

    @property
    def stats(self) -> Dict[str, Any]:
        return self._stats
