"""由过程锚点驱动的证据窗口构建。"""
from __future__ import annotations

import re
from typing import Iterable, List, Sequence

from event_models import EvidenceParagraph, EvidenceWindow, stable_hash


ARSENIC_RE = re.compile(
    r"(?:(?<![A-Za-z])As(?!\s+(?i:shown|described|reported|mentioned|expected|a|an|the|for)\b)"
    r"(?:\s*\([IVXivx]+\)|[₂2][OS][₃₅35]|[ⅢⅤ])?(?![A-Za-z])|"
    r"砷|亚砷酸|砷酸|(?i:arsenic|arsenite|arsenate|arsenopyrite|scorodite|enargite|tennantite))",
)
PROCESS_RE = re.compile(
    r"(?:迁移|转化|富集|挥发|浸出|焙烧|氧化|还原|沉淀|吸附|解吸|固化|稳定化|"
    r"进入|释放|去除|迁出|迁入|transfer|transform|convert|enrich|volatili[sz]|"
    r"leach|roast|oxid|reduc|precipitat|adsor[bp]|desor[bp]|release|remov|"
    r"smelt|conver[st]|refin|extract|separat|partition|distribut|"
    r"immobili[sz]|stabili[sz]|solidif|vitrif|crystalli[sz]|dissolv|dissolut|"
    r"condens|sulfidi[sz]|sulphidi[sz]|distill|capture|retention|固结|熔炼|分配|结晶)",
    re.I,
)
CONDITION_RE = re.compile(
    r"(?:-?\d+(?:\.\d+)?\s*(?:°?C|℃|K|h|min|s|MPa|kPa|Pa)|pH\s*[<=>≈~]?\s*\d|"
    r"气氛|氧化性|还原性|惰性|空气|氮气|氧气|试剂|添加剂|固液比|温度|时间|压力|"
    r"atmosphere|air|nitrogen|oxygen|reagent|temperature|pressure|solid.?liquid)",
    re.I,
)
RESULT_RE = re.compile(
    r"(?:结果|产率|回收率|去除率|浸出率|含量|浓度|增加|降低|形成|生成|得到|"
    r"result|yield|recovery|removal|content|concentration|increase|decrease|form|produce)",
    re.I,
)


def _is_reference(paragraph: EvidenceParagraph) -> bool:
    return any(re.fullmatch(r"(?:\d+[.\s]*)?(?:references|bibliography|参考文献)",
                           title.strip(), re.I)
               for title in paragraph.section_path.split(" / "))


class EvidenceWindowBuilder:
    """围绕同时包含砷线索和过程线索的段落动态扩展上下文。"""

    def __init__(self, max_paragraphs: int = 5, max_chars: int = 5000):
        self.max_paragraphs = max(1, max_paragraphs)
        self.max_chars = max(500, max_chars)

    @staticmethod
    def _is_anchor(text: str) -> bool:
        return bool(ARSENIC_RE.search(text) and PROCESS_RE.search(text))

    @staticmethod
    def _complete(text: str) -> bool:
        return bool(ARSENIC_RE.search(text) and PROCESS_RE.search(text)
                    and CONDITION_RE.search(text) and RESULT_RE.search(text))

    def build(self, paragraphs: Sequence[EvidenceParagraph]) -> List[EvidenceWindow]:
        if not paragraphs:
            return []
        windows: List[EvidenceWindow] = []
        used_spans: set[tuple[int, int]] = set()
        covered_anchors: set[int] = set()
        # A process paragraph may refer to arsenic named in the preceding block.
        anchors = {i for i, p in enumerate(paragraphs) if not _is_reference(p) and self._is_anchor(p.text)}
        for i, p in enumerate(paragraphs):
            if not _is_reference(p) and PROCESS_RE.search(p.text) and not ARSENIC_RE.search(p.text):
                if i > 0 and ARSENIC_RE.search(paragraphs[i - 1].text):
                    anchors.add(i)
        for anchor in sorted(anchors):
            if anchor in covered_anchors:
                continue
            left = right = anchor
            combined = paragraphs[anchor].text
            while (right - left + 1) < self.max_paragraphs and len(combined) < self.max_chars:
                if self._complete(combined) and (right > left or self.max_paragraphs == 1):
                    break
                candidates = []
                if left > 0:
                    candidates.append((left - 1, "left"))
                if right + 1 < len(paragraphs):
                    candidates.append((right + 1, "right"))
                if not candidates:
                    break
                candidates = [(i, side) for i, side in candidates
                              if not _is_reference(paragraphs[i])
                              and len(combined) + 1 + len(paragraphs[i].text) <= self.max_chars]
                if not candidates:
                    break
                # 优先吸收含条件或结果线索的相邻段落。
                idx, side = max(
                    candidates,
                    key=lambda item: int(bool(CONDITION_RE.search(paragraphs[item[0]].text)))
                    + int(bool(RESULT_RE.search(paragraphs[item[0]].text)))
                    + 3 * int(not ARSENIC_RE.search(combined)
                              and bool(ARSENIC_RE.search(paragraphs[item[0]].text))),
                )
                if side == "left":
                    left = idx
                else:
                    right = idx
                combined = "\n".join(p.text for p in paragraphs[left:right + 1])
            span = (left, right)
            if span in used_spans:
                continue
            used_spans.add(span)
            covered_anchors.update(
                i for i in range(left, right + 1) if self._is_anchor(paragraphs[i].text)
            )
            selected = list(paragraphs[left:right + 1])
            text = "\n".join(p.text for p in selected)[:self.max_chars]
            first, last = selected[0], selected[-1]
            location_key = stable_hash(
                first.document_id, first.page_number, first.paragraph_index,
                last.page_number, last.paragraph_index,
            )
            windows.append(EvidenceWindow(
                window_id=stable_hash(location_key, text),
                location_key=location_key,
                document_id=first.document_id,
                file_name=first.file_name,
                text=text,
                paragraphs=selected,
                anchor_index=anchor,
                fingerprint=stable_hash(text, length=32),
            ))
        return windows

    def expand(
        self, window: EvidenceWindow, paragraphs: Sequence[EvidenceParagraph], extra: int = 1,
    ) -> EvidenceWindow:
        """围绕原证据窗口再扩展若干段，用于路径异常后的定向重抽取。"""
        by_index = {p.paragraph_index: i for i, p in enumerate(paragraphs)}
        first_idx = by_index.get(window.paragraphs[0].paragraph_index, 0)
        last_idx = by_index.get(window.paragraphs[-1].paragraph_index, first_idx)
        left = max(0, first_idx - max(1, extra))
        right = min(len(paragraphs) - 1, last_idx + max(1, extra))
        selected = list(paragraphs[left:right + 1])
        text = "\n".join(p.text for p in selected)[:self.max_chars * 2]
        first, last = selected[0], selected[-1]
        location_key = window.location_key
        return EvidenceWindow(
            window_id=stable_hash(location_key, text),
            location_key=location_key,
            document_id=window.document_id,
            file_name=window.file_name,
            text=text,
            paragraphs=selected,
            anchor_index=window.anchor_index,
            fingerprint=stable_hash(text, length=32),
        )


def window_texts(windows: Iterable[EvidenceWindow]) -> List[str]:
    return [w.text for w in windows]
