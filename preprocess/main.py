# -*- coding: utf-8 -*-
"""论文文档预处理系统 - 命令行入口。

用法示例:
    python main.py --input ./input --output ./output
    python main.py -i ./input -o ./output --config config.json
    python main.py -i ./input -o ./output --no-compression
    python main.py --init-config config.json   # 生成示例配置
"""
from __future__ import annotations

import argparse
import sys

from config import ProcessingConfig
from logger import ProcessingLogger
from pipeline import Pipeline


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="paper-preprocess",
        description="论文文档预处理系统: 将 PDF/Word/TXT 论文结构化为 Markdown",
    )
    p.add_argument("-i", "--input", help="输入文件夹路径")
    p.add_argument("-o", "--output", help="输出文件夹路径")
    p.add_argument("-c", "--config", help="配置文件路径(JSON)")
    p.add_argument("--no-compression", action="store_true", help="禁用冗余压缩")
    p.add_argument("--keep-headers-footers", action="store_true", help="保留页眉页脚")
    p.add_argument("--keep-page-numbers", action="store_true", help="保留页码")
    p.add_argument("--keep-authors", action="store_true", help="保留作者信息(默认去除)")
    p.add_argument("--keep-references", action="store_true", help="保留参考文献(默认去除)")
    p.add_argument("--init-config", metavar="PATH", help="生成示例配置文件并退出")
    p.add_argument("--verbose", action="store_true", help="开启调试日志")
    return p


def main(argv=None) -> int:
    args = build_arg_parser().parse_args(argv)

    # 生成示例配置
    if args.init_config:
        ProcessingConfig().save(args.init_config)
        print(f"示例配置已写入: {args.init_config}")
        return 0

    # 加载配置
    if args.config:
        try:
            cfg = ProcessingConfig.from_file(args.config)
        except Exception as e:
            print(f"加载配置失败: {e}", file=sys.stderr)
            return 2
    else:
        cfg = ProcessingConfig()

    # 命令行覆盖
    if args.input:
        cfg.input_dir = args.input
    if args.output:
        cfg.output_dir = args.output
    if args.no_compression:
        cfg.enable_compression = False
    if args.keep_headers_footers:
        cfg.remove_headers_footers = False
    if args.keep_page_numbers:
        cfg.remove_page_numbers = False
    if args.keep_authors:
        cfg.keep_authors = True
    if args.keep_references:
        cfg.keep_references = True

    if not cfg.input_dir:
        print("错误: 必须指定 --input 输入文件夹", file=sys.stderr)
        return 2

    import logging
    level = logging.DEBUG if args.verbose else logging.INFO
    logger = ProcessingLogger(
        log_file=cfg.log_file,
        error_report_file=cfg.error_report_file,
        level=level,
    )

    pipeline = Pipeline(config=cfg, logger=logger)
    stats = pipeline.run()
    return 0 if stats.get("failed_files", 0) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
