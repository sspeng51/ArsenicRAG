# -*- coding: utf-8 -*-
"""文件扫描模块。

递归遍历输入文件夹，按扩展名筛选支持的论文文件，并保持相对路径结构
以便输出时复刻目录层级。
"""
from __future__ import annotations

import os
from typing import List, Tuple, Iterator
from dataclasses import dataclass


@dataclass
class ScannedFile:
    """单个被扫描到的文件描述。"""
    abs_path: str          # 绝对路径
    rel_path: str          # 相对输入根目录的路径（带扩展名）
    ext: str               # 小写扩展名，例如 ".pdf"

    @property
    def stem(self) -> str:
        """不含扩展名的文件名。"""
        return os.path.splitext(os.path.basename(self.rel_path))[0]


class FileScanner:
    """递归扫描输入文件夹。"""

    def __init__(self, supported_extensions: Tuple[str, ...]):
        self.supported = tuple(e.lower() for e in supported_extensions)

    def scan(self, input_dir: str) -> List[ScannedFile]:
        if not os.path.isdir(input_dir):
            raise FileNotFoundError(f"输入文件夹不存在: {input_dir}")

        results: List[ScannedFile] = []
        for root, _dirs, files in os.walk(input_dir):
            for name in files:
                ext = os.path.splitext(name)[1].lower()
                if ext not in self.supported:
                    continue
                abs_path = os.path.join(root, name)
                rel_path = os.path.relpath(abs_path, input_dir)
                results.append(ScannedFile(abs_path=abs_path, rel_path=rel_path, ext=ext))
        # 排序以保证可重现
        results.sort(key=lambda x: x.rel_path)
        return results

    @staticmethod
    def output_rel_path(scanned: ScannedFile, output_format: str = "md",
                        keep_source_extension: bool = False) -> str:
        """根据输入相对路径推导输出相对路径。"""
        if keep_source_extension:
            base = scanned.rel_path
        else:
            base = os.path.splitext(scanned.rel_path)[0]
        return f"{base}.{output_format}"
