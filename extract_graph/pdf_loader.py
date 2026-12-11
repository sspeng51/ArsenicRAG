"""
pdf_loader.py
=============
PDF 文本抽取 + 预处理。

职责：
1. 用 pypdf 从 PDF 抽取原始文本（按页拼接）
2. 预处理：去除多余空白/换行、合并跨页断句、去除页眉页脚噪声
3. 按段落（双换行）切分，返回干净的段落列表

输出：List[str]，每个元素是一个清洗后的段落，供 chunker 进一步切块。
"""
import re
from pathlib import Path
from typing import List

from pypdf import PdfReader

from event_models import EvidenceParagraph, stable_hash


# ---------------------------------------------------------------------------
# 单页文本清洗
# ---------------------------------------------------------------------------
def _clean_page_text(text: str) -> str:
    """清洗单页文本：规整空白、去除行尾多余连字符（跨行断词）。"""
    if not text:
        return ""
    # 1) 行尾连字符 + 换行：英文断词 "cop-\nper" -> "copper"（中文极少见但兼容）
    text = re.sub(r"-\n\s*", "", text)
    # 2) 单个换行（非段落分隔）合并为空格，避免句子被硬切
    #    判断：换行前后都不是空行，且不是句末标点
    text = re.sub(r"(?<=[^\n])\n(?=[^\n])", " ", text)
    # 3) 压缩连续空格
    text = re.sub(r"[ \t]+", " ", text)
    # 4) 去除行首尾空格
    text = text.strip()
    return text


def _merge_cross_page(text: str) -> str:
    """合并跨页断句：若上一页结尾不是句末标点，则与下一页开头连接处补空格。"""
    # 句末标点（中英文）
    sentence_end = "。！？；…\n.!?;:"
    # 这里处理的是页与页之间已经拼接成一个字符串的情况：
    # 把"标点\n\n"之外的位置，若末尾非句末标点，保证拼接处有空格分隔
    # 实际上 clean_page_text 已把单换行变空格，这里主要规整段落分隔符
    text = re.sub(r"\n{3,}", "\n\n", text)  # 多个空行压成段落分隔
    return text


# ---------------------------------------------------------------------------
# 去噪：页眉页脚（出现频率高的短行）
# ---------------------------------------------------------------------------
def _strip_repeated_lines(pages: List[str]) -> str:
    """页眉/页脚通常每页都重复出现且较短。统计高频短行，从全文中剔除。"""
    line_counter: dict = {}
    for page in pages:
        for line in page.split("\n"):
            ln = line.strip()
            if 0 < len(ln) <= 30:  # 页眉页脚一般较短
                line_counter[ln] = line_counter.get(ln, 0) + 1

    # 在超过 1/3 的页面中重复出现的短行，视为页眉/页脚
    threshold = max(3, len(pages) // 3)
    noise_lines = {ln for ln, c in line_counter.items() if c >= threshold}
    if not noise_lines:
        return "\n\n".join(pages)

    cleaned = []
    for page in pages:
        kept = [ln for ln in page.split("\n") if ln.strip() not in noise_lines]
        cleaned.append("\n".join(kept))
    return "\n\n".join(cleaned)


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def load_pdf(pdf_path: str | Path) -> List[str]:
    """
    加载单个 PDF，返回清洗后的段落列表。

    参数
    ----
    pdf_path : PDF 文件路径

    返回
    ----
    List[str]：段落列表（已去噪、合并跨行断词），供 chunker 使用。
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 不存在：{pdf_path}")

    reader = PdfReader(str(pdf_path))
    if len(reader.pages) == 0:
        return []

    # 逐页抽取并清洗
    raw_pages = []
    for page in reader.pages:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        raw_pages.append(_clean_page_text(txt))

    # 去除页眉页脚噪声
    full_text = _strip_repeated_lines(raw_pages)
    # 规整段落分隔
    full_text = _merge_cross_page(full_text)

    # 按双换行（空行）切段落，并做最后清洗
    paragraphs = []
    for para in re.split(r"\n\s*\n", full_text):
        para = para.strip()
        para = re.sub(r"\s+", " ", para)  # 段内空白统一为单空格
        if len(para) >= 5:  # 丢弃过短的残片
            paragraphs.append(para)

    return paragraphs


def load_pdf_with_evidence(pdf_path: str | Path) -> List[EvidenceParagraph]:
    """加载 PDF，并保留页码、段落序号和页内字符范围。

    该接口服务于条件事件流水线；原 ``load_pdf`` 保持不变，以兼容既有
    三元组抽取流程。坐标基于清洗后的页面文本，可稳定回溯到同一版本文献。
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 不存在：{pdf_path}")
    reader = PdfReader(str(pdf_path))
    # 文献标识必须跨修订保持稳定；正文变化由独立内容指纹识别。
    document_id = stable_hash(str(pdf_path.resolve()).lower(), length=20)
    records: List[EvidenceParagraph] = []
    paragraph_index = 0
    for page_number, page in enumerate(reader.pages, start=1):
        try:
            page_text = _clean_page_text(page.extract_text() or "")
        except Exception:
            page_text = ""
        cursor = 0
        for raw_para, start, end in _split_evidence_blocks(page_text):
            para = re.sub(r"\s+", " ", raw_para).strip()
            if len(para) < 5:
                continue
            records.append(EvidenceParagraph(
                document_id=document_id,
                file_name=pdf_path.name,
                page_number=page_number,
                paragraph_index=paragraph_index,
                char_start=start,
                char_end=end,
                text=para,
            ))
            paragraph_index += 1
            cursor = end
    return records


def _split_evidence_blocks(text: str, max_chars: int = 1200):
    """把单页长文本按段落或句末切成可定位的证据块。"""
    cursor = 0
    for raw in re.split(r"\n\s*\n", text):
        block = raw.strip()
        if not block:
            continue
        block_start = text.find(block, cursor)
        if block_start < 0:
            block_start = cursor
        local = 0
        while local < len(block):
            end = min(len(block), local + max_chars)
            if end < len(block):
                lower = local + int(max_chars * 0.6)
                cut = max(
                    (block.rfind(mark, lower, end) for mark in "。！？；.!?;"),
                    default=-1,
                )
                if cut >= lower:
                    end = cut + 1
            piece = block[local:end].strip()
            if piece:
                leading = len(block[local:end]) - len(block[local:end].lstrip())
                start_abs = block_start + local + leading
                yield piece, start_abs, start_abs + len(piece)
            local = max(end, local + 1)
        cursor = block_start + len(block)


def load_all_pdfs(data_dir) -> dict:
    """
    扫描目录下所有 PDF，逐个加载。

    返回
    ----
    dict : { 文件名(stem) : 段落列表 } —— 只含成功加载的文件。
           另有同名 + "_FAILED" 的键记录加载失败的文件（值为错误信息）。
    """
    data_dir = Path(data_dir)
    pdf_files = sorted(data_dir.glob("*.pdf"))
    if not pdf_files:
        print(f"[警告] 目录 {data_dir} 下未找到任何 PDF 文件")
        return {}

    result = {}
    for pdf in pdf_files:
        try:
            paras = load_pdf(pdf)
            result[pdf.stem] = paras
            print(f"  [OK] {pdf.name}：{len(paras)} 段")
        except Exception as e:
            result[pdf.stem + "_FAILED"] = str(e)
            print(f"  [失败] {pdf.name}：{e}")
    return result


if __name__ == "__main__":
    # 快速测试：加载 data/ 下的 PDF
    from config import DATA_DIR
    print(f"扫描目录：{DATA_DIR}")
    docs = load_all_pdfs(DATA_DIR)
    for name, paras in docs.items():
        if not name.endswith("_FAILED"):
            print(f"\n--- {name}（共 {len(paras)} 段）---")
            for i, p in enumerate(paras[:3]):
                print(f"  [{i}] {p[:80]}...")
