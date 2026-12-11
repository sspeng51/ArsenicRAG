"""读取 UTF-8 Markdown，保留原始字符坐标和标题层级。"""
from pathlib import Path
import re

from event_models import EvidenceParagraph, stable_hash
from pdf_loader import _split_evidence_blocks


def load_markdown_with_evidence(path: str | Path) -> list[EvidenceParagraph]:
    path = Path(path)
    # 保留 CRLF 和 BOM，使字符范围可直接切片原文件解码后的文本。
    text = path.read_bytes().decode("utf-8")
    document_id = stable_hash(str(path.resolve()).lower(), length=20)
    records = []
    headings = []
    start = None
    offset = 0
    fence = None

    def flush(end):
        nonlocal start
        if start is None:
            return
        for piece, left, right in _split_evidence_blocks(text[start:end]):
            records.append(EvidenceParagraph(
                document_id=document_id, file_name=path.name,
                page_number=1, paragraph_index=len(records),
                char_start=start + left, char_end=start + right, text=piece,
                section_path=" / ".join(title for _, title in headings),
            ))
        start = None

    for line in text.splitlines(keepends=True):
        stripped = line.strip().lstrip("\ufeff")
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not stripped[len(marker[1]):].strip():
                fence = None
        elif marker:
            flush(offset)
            fence = marker[1]
        elif re.fullmatch(r"!\[[^\]]*\]\(.*\)", stripped):
            flush(offset)
        else:
            heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", stripped)
            if heading:
                flush(offset)
                level = len(heading[1])
                headings = [(depth, title) for depth, title in headings if depth < level]
                headings.append((level, heading[2]))
            elif not stripped:
                flush(offset)
            else:
                if start is None:
                    start = offset + (1 if line.startswith("\ufeff") else 0)
        offset += len(line)
    flush(len(text))
    return records


def load_markdown(path: str | Path) -> list[str]:
    return [paragraph.text for paragraph in load_markdown_with_evidence(path)]


def discover_documents(directory: str | Path, file_format: str = "md") -> list[Path]:
    suffixes = {".md", ".markdown"} if file_format == "md" else {".pdf"}
    return sorted(path for path in Path(directory).iterdir()
                  if path.is_file() and path.suffix.lower() in suffixes)
