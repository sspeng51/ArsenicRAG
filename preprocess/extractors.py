# -*- coding: utf-8 -*-
"""多格式文本提取引擎。

按文件扩展名分发到对应的提取器，统一返回按页分隔的文本（每页一个字符串），
便于后续清洗模块基于页面位置识别页眉页脚。

支持的格式:
    - PDF  : pdfplumber 提取，支持双栏排版检测与混合布局
    - Word : python-docx，.doc 暂不支持(提示用户转换)
    - TXT/MD: 直接读取，作为单页
"""
from __future__ import annotations

import re
from typing import List, Optional, Protocol, Tuple


class ExtractionError(Exception):
    """文本提取异常。"""


class BaseExtractor(Protocol):
    """提取器协议。"""

    def extract(self, file_path: str) -> List[str]:
        """返回按页分隔的文本列表。"""
        ...


# ----------------------------- PDF -----------------------------
class PDFExtractor:
    """基于 pdfplumber 的 PDF 提取器，支持双栏排版检测与按列提取。

    采用混合提取策略:
      - 单栏页面: 直接用 pdfplumber 默认 extract_text()
      - 双栏页面: 顶部区(标题/摘要/关键词)用 extract_text()，
        正文区用 crop 分为左/右栏各自 extract_text()，避免左右栏交错。
    """

    # 双栏检测参数
    # y_tolerance=4: 关键修复! 默认值3会把化学式下标(size约为正文62-75%,
    # top比正文低3.36点)聚类到另一行,导致 As2O3→"As O"、Fe2O3→"Fe O"。
    # y_tolerance=4 既能保留下标数字,又不会把相邻行错误合并。
    _ROW_Y_TOLERANCE = 4         # y 坐标聚类容差(点)
    _MIN_RIGHT_LINES = 8         # 至少这么多右栏行才判定为双栏
    _RIGHT_START_RATIO = 0.42    # 右栏行起始 x > 页宽此比例
    _FULL_WIDTH_RATIO = 0.65     # 行宽 > 页宽此比例视为通栏行
    _MIN_LINE_WIDTH_RATIO = 0.20 # 行宽 < 页宽此比例的行不参与判定(过滤碎片)
    _HEADER_SKIP = 60            # 跳过页眉区域(y < 此值)
    _X_CONSISTENCY_TOL = 25      # 右栏 x_min 与中位数的容差(点)

    # 元信息行模式: 在双栏提取时预先过滤,避免元信息行夹杂在正文中间
    # 导致左右栏续接位置错位(元信息行被 cleaner 删除后产生空行断裂)
    _METADATA_LINE_PATTERNS = [
        re.compile(r"(收)\1?(稿)\2?(日)\3?(期)\4?", re.IGNORECASE),
        re.compile(r"作\s*者\s*简\s*介", re.IGNORECASE),
        re.compile(r"基\s*金\s*项\s*目", re.IGNORECASE),
        re.compile(r"中\s*图\s*分\s*类\s*号", re.IGNORECASE),
        re.compile(r"文\s*献\s*标\s*识\s*码", re.IGNORECASE),
        re.compile(r"文\s*章\s*编\s*号", re.IGNORECASE),
        re.compile(r"^\s*[-—‐]\s*\d+\s*[-—‐]\s*$"),  # 页码 ‐ 16 ‐
        re.compile(r"Corresponding\s*author", re.IGNORECASE),
        re.compile(r"E-?mail\s*[:：]", re.IGNORECASE),
        re.compile(r"^\s*[&©]\s*\d{4}\s*Elsevier", re.IGNORECASE),
    ]

    def extract(self, file_path: str) -> List[str]:
        try:
            import pdfplumber
        except ImportError as e:
            raise ExtractionError("缺少 pdfplumber 依赖，请运行: pip install pdfplumber") from e

        pages: List[str] = []
        try:
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    text = self._extract_page(page)
                    pages.append(text)
        except Exception as e:
            raise ExtractionError(f"PDF 提取失败: {e}") from e

        if not any(p.strip() for p in pages):
            raise ExtractionError("PDF 提取文本为空(可能为扫描件)")
        return pages

    def _extract_page(self, page) -> str:
        """提取单页文本，自动处理双栏排版与混合布局。

        策略:
          1. 检测双栏(基于中心间隙)。
          2. 单栏: 直接 extract_text()。
          3. 双栏: 对整个页面(跳过页眉)应用双栏提取。
             通栏行(标题/摘要/表格)自动识别为 full,
             双栏行按左/右栏分别提取,避免左右栏交错。
          表格区域字符过滤。
        """
        chars = page.chars
        if not chars or len(chars) < 50:
            # 字符数过少(可能是扫描件),回退到默认提取
            return self._chars_to_text(chars) if chars else (page.extract_text() or "")

        table_bboxes = self._find_table_bboxes(page)

        is_two_col, divider, body_start_y = self._detect_two_column(page, chars)
        if not is_two_col:
            # 单栏: 过滤表格字符后提取
            if table_bboxes:
                filtered = [c for c in chars if not self._char_in_any_bbox(c, table_bboxes)]
                if len(filtered) >= 50:
                    return self._chars_to_text(filtered) or ""
            # 无表格或过滤后字符不足,用 _chars_to_text 提取(保留下标)
            return self._chars_to_text(chars) or ""

        # 双栏: 对整个页面(跳过页眉)应用双栏提取
        # 通栏行(标题/摘要)自动识别为 full, 双栏行按左/右分离
        page_chars = [c for c in chars if c["top"] >= self._HEADER_SKIP
                      and not (table_bboxes and self._char_in_any_bbox(c, table_bboxes))]
        if page_chars:
            text = self._extract_two_column_body(page_chars, divider, page.width)
            if text.strip():
                return text.strip()

        # 双栏提取失败,回退到 _chars_to_text(保留下标)
        return self._chars_to_text(chars) or ""

    def _extract_two_column_body(self, body_chars: List[dict], divider: float, w: float) -> str:
        """提取双栏正文区,自动处理通栏行(表格/作者简介等)。

        智谱知识库切块原则: 双栏按"先左栏后右栏"顺序重组,保持语义完整。
        核心策略:
          1. 逐行检测x间隙,按间隙分割成子段(分离左右栏内容)
          2. 对每行的子段分类: full/left/right
          3. 同一行的子段如果有full,全部合并为full(避免碎片分割zone)
          4. 将连续的 col 行归为一个"双栏区", full 行独立
          5. 双栏区内: 先输出左栏全部段落, 再输出右栏全部段落
        """
        lines = self._cluster_chars_to_lines(body_chars)
        if not lines:
            return ""

        # —— 1. 逐行处理: 按x间隙分割子段,分类,合并 ——
        entries: List[Tuple[float, str, str]] = []
        for lc in lines:
            if len(lc) < 2:
                continue
            y = lc[0]["top"]

            # 按x间隙分割子段
            sorted_c = sorted(lc, key=lambda c: c["x0"])
            segments: List[List[dict]] = [[sorted_c[0]]]
            for k in range(1, len(sorted_c)):
                gap = sorted_c[k]["x0"] - sorted_c[k - 1]["x1"]
                if gap > self._COL_GAP_THRESHOLD:
                    segments.append([sorted_c[k]])
                else:
                    segments[-1].append(sorted_c[k])

            # 对每个子段分类: 按子段中心x判断所属栏,按子段宽度判断是否通栏
            # 重要: 使用子段中心x而非x_min进行分类,避免divider偏右导致右栏正文被误判为left
            # (当右栏正文起始x略小于divider时,x_min判定会失误;中心x更稳定)
            # 用0.48而非0.5,兼容居中标题宽度略小于半页宽的情况
            full_width_threshold = w * 0.48
            seg_classified: List[Tuple[str, str]] = []  # (text, type)
            for seg in segments:
                seg_xmin = min(c["x0"] for c in seg)
                seg_xmax = max(c["x1"] for c in seg)
                seg_width = seg_xmax - seg_xmin
                seg_center = (seg_xmin + seg_xmax) / 2
                text = self._chars_to_text(seg).strip()
                if not text:
                    continue
                # 子段级碎片过滤: 上标标记/纯符号等(用模式匹配,不检查长度
                # 避免误删"As"/"P"等短单词;合并后碎片可能逃过entry级检查)
                if any(pat.search(text) for pat in self._FRAGMENT_PATTERNS):
                    continue
                # 通栏行: 子段宽度>0.5页宽(表格/公式/标题等)
                if seg_width > full_width_threshold:
                    seg_classified.append((text, "full"))
                # 用子段中心x判断所属栏(比x_min更稳定,对divider精度不敏感)
                elif seg_center < divider:
                    seg_classified.append((text, "left"))
                else:
                    seg_classified.append((text, "right"))

            if not seg_classified:
                continue

            # 同行合并: 有full则只保留full子段(丢弃left/right碎片,避免Article Info
            # 关键词混入摘要); 否则同类型子段合并(left合并/right合并)
            if any(t == "full" for _, t in seg_classified):
                full_text = " ".join(text for text, t in seg_classified if t == "full")
                if full_text and not self._is_metadata_line(full_text) and not self._is_fragment(full_text):
                    entries.append((y, full_text, "full"))
            else:
                left_text = " ".join(text for text, t in seg_classified if t == "left")
                right_text = " ".join(text for text, t in seg_classified if t == "right")
                if left_text and not self._is_metadata_line(left_text) and not self._is_fragment(left_text):
                    entries.append((y, left_text, "left"))
                if right_text and not self._is_metadata_line(right_text) and not self._is_fragment(right_text):
                    entries.append((y, right_text, "right"))

        # —— 2. 计算全局行间距中位数(用于full行间段落检测) ——
        all_gaps = [entries[i][0] - entries[i - 1][0]
                    for i in range(1, len(entries))
                    if 0 < entries[i][0] - entries[i - 1][0] < 50]
        global_median_gap = sorted(all_gaps)[len(all_gaps) // 2] if all_gaps else 12.0
        global_para_gap = max(global_median_gap * 1.8, 18.0)

        def _col_para_gap(items: List[Tuple[float, str, str]]) -> float:
            """按列内y间隙计算段落阈值(左右栏交错时同栏间隙约为2倍行距)。"""
            if len(items) < 2:
                return global_para_gap
            col_gaps = [items[k][0] - items[k - 1][0]
                        for k in range(1, len(items))
                        if 0 < items[k][0] - items[k - 1][0] < 60]
            if not col_gaps:
                return global_para_gap
            col_median = sorted(col_gaps)[len(col_gaps) // 2]
            return max(col_median * 1.8, 20.0)

        # —— 3. 按区段组合输出: 每个zone内先左栏全部,再右栏全部 ——
        parts: List[str] = []
        i = 0
        n = len(entries)
        while i < n:
            if entries[i][2] == "full":
                parts.append(entries[i][1])
                i += 1
            else:
                zone = []
                while i < n and entries[i][2] in ("left", "right"):
                    zone.append(entries[i])
                    i += 1
                left_items = [e for e in zone if e[2] == "left"]
                right_items = [e for e in zone if e[2] == "right"]

                # 过滤ARTICLE INFO关键词碎片: zone只有一侧且文本都很短(<30字符)
                # (智谱原则: 噪音最小化,去除无语义碎片)
                if left_items and not right_items:
                    if all(len(e[1]) < 30 for e in left_items):
                        continue
                if right_items and not left_items:
                    if all(len(e[1]) < 30 for e in right_items):
                        continue

                # 按列单独计算段落阈值,避免左右栏交错导致段落碎片化
                left_paras = self._lines_to_paragraphs(
                    [(e[0], e[1]) for e in left_items], _col_para_gap(left_items)
                )
                right_paras = self._lines_to_paragraphs(
                    [(e[0], e[1]) for e in right_items], _col_para_gap(right_items)
                )
                # 先左栏全部,再右栏全部(智谱原则: 先左栏后右栏顺序重组)
                parts.extend(left_paras)
                parts.extend(right_paras)

        return "\n\n".join(parts)

    def _lines_to_paragraphs(self, line_entries: List[Tuple[float, str]], para_gap: float) -> List[str]:
        """将 (y, text) 行列表按 y 间隙切分为段落。

        y 间隙超过 para_gap 视为段落边界; 否则同一段落, 行间用 \\n 连接。
        """
        if not line_entries:
            return []
        paragraphs: List[str] = []
        current: List[str] = [line_entries[0][1]]
        for k in range(1, len(line_entries)):
            y_gap = line_entries[k][0] - line_entries[k - 1][0]
            if y_gap > para_gap:
                paragraphs.append("\n".join(current))
                current = [line_entries[k][1]]
            else:
                current.append(line_entries[k][1])
        if current:
            paragraphs.append("\n".join(current))
        return paragraphs

    @classmethod
    def _is_metadata_line(cls, text: str) -> bool:
        """判断一行是否为元信息(收稿日期/作者简介/页码等),在双栏提取时预先过滤。"""
        for pat in cls._METADATA_LINE_PATTERNS:
            if pat.search(text):
                return True
        return False

    # 碎片行模式: 只含特殊符号/变音标记/上标标记,无实际语义
    _FRAGMENT_PATTERNS = [
        re.compile(r"^[\s´`¨˝˘ˇ¯ˆ˙˚°~\-\|/\\\(\)\[\]\{\}<>,;:\.\*\+=#@\$&%§]+$"),  # 纯符号
        re.compile(r"^[a-z]\s*[´`]\s*[a-z]?\s*[´`]?", re.IGNORECASE),  # 上标标记 a´ b´
        # 含变音标记的字母组合(作者上标标记): ´ a, ´ ´ b, ´ b ´ a 等
        re.compile(r"^(?=.*[´`¨˝˘ˇ¯ˆ˙˚°])[\s´`¨˝˘ˇ¯ˆ˙˚°a-z]*$", re.IGNORECASE),
        re.compile(r"^(CC\s+BY|This\s+is\s+an\s+open\s+access)", re.IGNORECASE),  # 版权声明
        re.compile(r"^Available\s+online", re.IGNORECASE),  # 元数据碎片
        re.compile(r"^https?://", re.IGNORECASE),  # URL
        re.compile(r"^©"),  # 版权符号
        re.compile(r"^Published\s+by\s+Elsevier", re.IGNORECASE),  # 出版商信息
    ]

    @classmethod
    def _is_fragment(cls, text: str) -> bool:
        """判断一行是否为无语义碎片(纯符号/上标标记/版权声明等)。

        智谱原则: 噪音最小化,去除无意义碎片。
        """
        stripped = text.strip()
        if len(stripped) <= 3:
            return True
        for pat in cls._FRAGMENT_PATTERNS:
            if pat.search(stripped):
                return True
        return False

    @staticmethod
    def _chars_to_text(chars: List[dict]) -> str:
        """用 pdfplumber 工具从字符列表提取文本(按 y/x 排序成行)。

        优化点:
          1. (cid:xxx) 字符处理: PDF 字体映射失败的占位符(通常是下标数字/特殊符号)。
             保留这些字符参与排版,extract_text 后替换为 "?" 占位,保留化学式结构
             (如 H(cid:123)SO4 → "H?SO4" 而非 "H SO",避免单词被切开)。
          2. x_tolerance=1: 降低默认间距阈值(默认3),使紧密排列的英文单词也能正确分离。
          3. 后处理: 去除 x_tolerance=1 在中文字符间插入的多余空格,保留中英文之间的空格。
          4. 纯英文行单词分割: 中文 PDF 英文摘要中英文字符可能粘连(无空格),
             使用大小写边界和常见词缀启发式分割。
        """
        # 保留所有有效字符(含 (cid:xxx) 占位符,用于保持化学式排版结构)
        filtered_chars = [c for c in chars if c.get("text", "")]
        if not filtered_chars:
            return ""

        try:
            from pdfplumber.utils import extract_text as _et
            # y_tolerance=4: 关键修复! 默认值3会把化学式下标(size约为正文62-75%,
            # top比正文低3.09点)聚类到另一行,导致 AsH3→"As H"、Fe2O3→"Fe O"。
            # y_tolerance=4 既能保留下标数字,又不会把相邻行错误合并。
            text = _et(filtered_chars, x_tolerance=1, y_tolerance=4) or ""
        except Exception:
            # 回退: 手动按 (top, x0) 排序拼接
            sorted_chars = sorted(filtered_chars, key=lambda c: (round(c["top"], 0), c["x0"]))
            lines: List[List[dict]] = []
            cur = [sorted_chars[0]]
            cur_top = sorted_chars[0]["top"]
            for c in sorted_chars[1:]:
                if abs(c["top"] - cur_top) <= 4:  # 与 y_tolerance=4 保持一致
                    cur.append(c)
                else:
                    lines.append(cur)
                    cur = [c]
                    cur_top = c["top"]
            if cur:
                lines.append(cur)
            text = "\n".join("".join(c.get("text", "") for c in ln) for ln in lines)
        # 替换 (cid:xxx) 占位符为 "?" (保留化学式结构,如 H2SO4 → H?SO4 而非 H SO)
        # 注意: 不直接删除,避免字母间产生多余空格
        text = re.sub(r"\(cid:\d+\)", "?", text)
        # 去除中文字符间的多余空格(lookahead 不消耗字符,连续多个空格可一次处理)
        # 保留中英文之间的空格(如 "As 浓度" 保留)
        text = re.sub(r"([\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", r"\1", text)
        # 纯英文行单词分割: 中文 PDF 英文摘要中英文字符可能粘连
        # 在小写→大写边界插入空格(如 "Todetermine" → "To determine")
        # 在连续大写后跟小写时插入空格(如 "MOCcuring" → "MOC curing")
        text = PDFExtractor._split_english_words(text)
        return text

    @staticmethod
    def _split_english_words(text: str) -> str:
        """对纯英文行(不含中文字符)进行单词分割。

        中文 PDF 英文摘要中英文字符可能完全粘连(无空格),导致单词无法识别。
        采用多层次策略:
          1. 仅对不含中文字符的行处理
          2. 保护化学式和缩写(含数字的字母组合如 AsH3/Fe2O3, 以及 rGO/GO 等)
          3. 在小写→大写边界插入空格: "Todetermine" → "To determine"
          4. 在连续大写(>=2)后跟小写时分割: "MOCcuring" → "MOC curing"
          5. 常见英文虚词后跟大写字母开头的单词时分割: "ofThe" → "of The"
          6. 词典分割: 仅对超长粘连串(>=20字符无空格)使用内置词典分割
             (此类串多为英文摘要整段丢失空格,误伤风险低)

        注意: 不使用基于词典的最大前向匹配于常规文本(曾尝试过,但误伤率过高,
        会把 concentration/monitored/operating 等完整单词错误切开)。
        pdfplumber 默认提取的英文单词本身是带空格的,无需词典分割。
        """
        # 已知化学缩写(小写字母+大写字母组合,无数字但不应被切开)
        _CHEM_ABBREVS = {"rGO", "rGOs", "GO", "MOC", "SP-MOC"}
        # 内置英文高频词词典(仅用于超长粘连串的分割)
        _COMMON_WORDS = {
            "the", "and", "of", "in", "to", "for", "with", "by", "from", "on", "at",
            "as", "an", "a", "is", "are", "was", "were", "be", "been", "that", "this",
            "these", "those", "it", "its", "or", "but", "not", "no", "so", "if", "than",
            "when", "where", "while", "study", "we", "investigated", "responses",
            "antioxidant", "system", "in", "vegetables", "selenium", "arsenic", "stress",
            "reveal", "physiological", "mechanisms", "underlying", "their", "interaction",
            "soil", "pot", "experiment", "conducted", "using", "choysum", "pak", "choi",
            "as", "test", "materials", "activity", "superoxide", "dismutase", "SOD",
            "POD", "decreased", "significantly", "whereas", "CAT", "GST", "APX",
            "increased", "results", "showed", "that", "compared", "control", "treatment",
            "content", "plant", "plants", "growth", "root", "shoot", "leaf", "leaves",
            "concentration", "exposure", "induced", "oxidative", "damage", "malondialdehyde",
            "MDA", "hydrogen", "peroxide", "H2O2", "level", "levels", "higher", "lower",
            "respectively", "found", "between", "addition", "combined", "single",
            "However", "results", "suggest", "could", "affect", "may", "through",
            "which", "would", "can", "have", "has", "had", "do", "does", "did",
            "more", "most", "less", "least", "high", "low", "significant", "highly",
            "also", "further", "well", "such", "very", "too", "only", "then", "now",
            "there", "here", "thus", "therefore", "however", "moreover", "furthermore",
            "addition", "contrast", "comparison", "while", "although", "though", "despite",
            "Brassica", "vegetable", "vegetables", "white", "brown", "rice", "samples",
            "market", "purchased", "local", "store", "supermarket", "Slovenian",
            "arsenic", "speciation", "elemental", "composition", "total", "extracted",
            "extract", "extraction", "method", "methods", "analytical", "analysis",
            "HPLC", "ICP", "MS", "spectrometry", "chromatography", "detection", "limit",
            "calibration", "curve", "standard", "standards", "solution", "solutions",
            "reagent", "reagents", "grade", "purity", "Milli", "water", "deionized",
            "distilled", "ultrapure", "purchased", "obtained", "supplied", "Sigma",
            "Aldrich", "Merck", "Fluka", " Fisher", "Scientific",
            "determined", "using", "according", "procedure", "described", "previous",
            "study", "studies", "reported", "shown", "demonstrated", "observed",
            "measured", "calculated", "expressed", "given", "shown", "presented",
            "Table", "Figure", "Fig", "shown", "presented", "summarized", "listed",
            "respectively", "compared", "control", "treated", "untreated", "blank",
            "replicate", "replicates", "triplicate", "duplicate", "average", "mean",
            "standard", "deviation", "SD", "SE", "error", "bar", "bars",
            "statistical", "significance", "ANOVA", "Tukey", "test", "p", "value",
            "probability", "correlation", "regression", "linear", "nonlinear",
            "respectively", "significantly", "different", "differences", "P", "0.05",
            "using", "performed", "carried", "conducted", "applied", "used", "employed",
            "software", "package", "program", "R", "Python", "MATLAB", "SPSS",
            "respectively", "expressed", "basis", "dry", "weight", "fresh", "wet",
            "sample", "samples", "homogenized", "ground", "powder", "lyophilized",
            "frozen", "liquid", "nitrogen", "stored", "freezer", "until", "use",
            "mL", "L", "g", "mg", "kg", "μg", "μM", "mM", "M", "ppm", "ppb",
            "minutes", "hours", "days", "weeks", "months", "years", "time", "period",
            "temperature", "pressure", "humidity", "light", "dark", "condition",
            "greenhouse", "field", "laboratory", "incubator", "chamber",
            "The", "This", "These", "Those", "That", "Our", "We", "They", "It",
            "In", "On", "At", "By", "For", "With", "From", "To", "As", "An",
            "After", "Before", "During", "While", "Although", "Because", "Since",
            "However", "Therefore", "Moreover", "Furthermore", "Thus", "Hence",
            "Our", "results", "findings", "observations", "data", "study", "work",
            "research", "present", "current", "previous", "recent", "new", "novel",
            "showed", "demonstrated", "indicated", "revealed", "suggested", "found",
            "observed", "reported", "noted", "described", "discussed", "analyzed",
            "investigated", "examined", "evaluated", "assessed", "determined",
            "measured", "calculated", "estimated", "compared", "considered",
        }
        lines = text.split("\n")
        result_lines = []
        for line in lines:
            # 仅处理不含中文字符的行
            if not re.search(r"[\u4e00-\u9fff]", line):
                # 仅处理含长连续英文字符串(>=8字符无空格)的行
                if re.search(r"[A-Za-z]{8,}", line):
                    # 保护 pH 不被分割
                    line = line.replace("pH", "\x00PH\x00")
                    # 保护化学式和缩写(用占位符替换):
                    # - 含数字的字母组合: AsH3, Fe2O3, H2O, CO2, SnO2, ZnO 等
                    # - 已知化学缩写: rGO, GO, MOC 等
                    placeholders: List[str] = []

                    def _stash(m):
                        placeholders.append(m.group(0))
                        return f"\x00C{len(placeholders)-1}\x00"

                    # 含数字的化学式(如 AsH3, Fe2O3, H2O, CO2, GaAs 中的数字)
                    line = re.sub(r"[A-Za-z]+\d+[A-Za-z\d]*", _stash, line)
                    # 已知化学缩写(整词匹配)
                    for abbr in _CHEM_ABBREVS:
                        line = re.sub(rf"\b{re.escape(abbr)}\b", _stash, line)
                    # 保护常见化学式(无数字但易被大小写边界切开,如 CaO/FeO/CuO/ZnO/NaCl)
                    _COMMON_CHEM = {
                        "CaO", "CaCO3", "CaSO4", "CaCl2", "CaOH", "CaAs",
                        "FeO", "Fe2O3", "FeCl3", "FeSO4", "FeAs",
                        "CuO", "Cu2O", "CuSO4", "CuCl", "CuCl2",
                        "ZnO", "ZnS", "ZnSO4", "ZnCl2",
                        "NaCl", "NaOH", "Na2O", "Na2S", "Na2SO4",
                        "KCl", "KOH", "K2O", "KMnO4",
                        "MgO", "MgCl2", "MgSO4",
                        "AlO", "Al2O3", "AlCl3",
                        "SiO", "SiO2",
                        "MnO", "MnO2", "MnCl2",
                        "PbO", "PbS", "PbCl2",
                        "AsO", "As2O3", "As2O5", "AsH3", "As2S3",
                        "SnO", "SnO2", "SnS", "SnS2", "SnCl2",
                        "BiO", "Bi2O3", "BiCl3",
                        "SbO", "Sb2O3", "Sb2S3",
                        "GaAs", "GaO", "Ga2O3",
                        "InO", "In2O3",
                        "TiO", "TiO2",
                        "HgO", "HgS",
                        "AuCl", "AuCl3",
                        "AgCl", "Ag2O",
                        "NiO", "NiCl2",
                        "CoO", "CoCl2",
                        "CrO", "Cr2O3",
                        "MoO", "MoO2", "MoO3",
                        "WO", "WO2", "WO3",
                        "BaO", "BaSO4", "BaCl2",
                        "SrO", "SrSO4",
                        "LiCl", "Li2O",
                        "HCl", "H2SO4", "HNO3", "H3PO4", "H2O", "H2O2", "H2S", "H2CO3",
                        "CO", "CO2",
                        "NO", "NO2", "N2O", "N2O5",
                        "SO", "SO2", "SO3",
                        "PO", "P2O5", "PCl3", "PCl5",
                        "NH3", "NH4Cl", "NH4OH",
                        "FeAsO4", "NaHCO3", "Na2CO3", "Na2HAsO4",
                        "KH2PO4", "NaBH4", "KMnO4",
                    }
                    for chem in _COMMON_CHEM:
                        line = re.sub(rf"\b{re.escape(chem)}\b", _stash, line)

                    # 小写→大写边界: "Todetermine" → "To determine"
                    line = re.sub(r"([a-z])([A-Z])", r"\1 \2", line)
                    # 连续大写(>=2)后跟小写: "MOCcuring" → "MOC curing"
                    line = re.sub(r"([A-Z]{2,})([a-z])", r"\1 \2", line)
                    # 常见英文虚词后跟大写字母开头的单词时分割
                    # 重要: 不能使用 re.IGNORECASE, 否则 [A-Z] 会匹配小写字母,
                    # 导致 "acidic" 被误分割为 "a cidic"、"arsenic" → "a rsenic" 等
                    line = re.sub(
                        r"\b(the|and|of|in|to|for|with|by|from|on|at|as|an|a|is|are|was|were|be|been|that|this|these|those|it|its|or|but|not|no|so|if|than|when|where|while)([A-Z][a-z])",
                        r"\1 \2", line,
                    )

                    # —— 超长粘连串的词典分割 ——
                    # 仅对 >=20 字符的无空格英文串处理,避免误伤常规文本
                    # 这些串通常是英文摘要整段丢失空格的产物
                    def _split_long_run(m):
                        run = m.group(0)
                        if len(run) < 20:
                            return run
                        # 用最大前向匹配(优先长词)分割
                        # 收集匹配的词和未匹配的字符块
                        tokens: List[str] = []  # (text, is_word)
                        i = 0
                        n = len(run)
                        while i < n:
                            # 从最长(min(12,剩余))到最短(2)尝试匹配词典
                            matched = False
                            max_len = min(12, n - i)
                            for length in range(max_len, 1, -1):
                                word = run[i:i+length]
                                if word.lower() in _COMMON_WORDS:
                                    tokens.append(word)
                                    i += length
                                    matched = True
                                    break
                            if not matched:
                                # 未匹配词典,作为未匹配块累积连续未匹配字符
                                j = i
                                while j < n:
                                    # 检查从j开始的子串是否匹配词典
                                    found = False
                                    for length in range(min(12, n - j), 1, -1):
                                        if run[j:j+length].lower() in _COMMON_WORDS:
                                            found = True
                                            break
                                    if found:
                                        break
                                    j += 1
                                if j > i:
                                    tokens.append(run[i:j])
                                    i = j
                        # 用空格连接所有token
                        return " ".join(tokens)

                    # 仅对纯字母且长度>=20的连续串应用词典分割
                    line = re.sub(r"[A-Za-z]{20,}", _split_long_run, line)

                    # 恢复化学式占位符
                    for idx, val in enumerate(placeholders):
                        line = line.replace(f"\x00C{idx}\x00", val)
                    # 恢复 pH
                    line = line.replace("\x00PH\x00", "pH")
            result_lines.append(line)
        return "\n".join(result_lines)

    def _find_table_bboxes(self, page) -> List[Tuple[float, float, float, float]]:
        """检测页面中的表格区域，返回边界框列表 [(x0, top, x1, bottom), ...]。

        使用默认线条策略检测有框表格。无框表格由 cleaner 的文本特征过滤处理。
        文本策略会误判整页正文为表格，不使用。
        """
        try:
            tables = page.find_tables()
            return [t.bbox for t in tables if t.bbox]
        except Exception:
            return []

    @staticmethod
    def _char_in_any_bbox(char, bboxes) -> bool:
        """判断字符中心是否落在任一边界框内。"""
        cx = (char["x0"] + char["x1"]) / 2
        cy = (char["top"] + char["bottom"]) / 2
        for x0, top, x1, bottom in bboxes:
            if x0 <= cx <= x1 and top <= cy <= bottom:
                return True
        return False

    def _detect_two_column(self, page, chars) -> Tuple[bool, float, float]:
        """检测双栏排版(基于行中心间隙 + 行x坐标分布)。

        策略:
          1. 主检测: 将字符按 y 聚类成行,检查页面中心是否有间隙。
             适用于左右栏 y 坐标对齐的 PDF。
          2. 补充检测: 基于行的 x_min 分布。若大量行起始位置集中在
             页面左侧(左栏)同时有大量行起始位置在页面中部偏右(右栏),
             判定为双栏。适用于左右栏 y 坐标偏移的 PDF(如 Elsevier 首页)。
          3. divider 取间隙/列分界的中点。

        返回: (是否双栏, 栏分界线x, 正文起始y)
        """
        w = page.width
        lines = self._cluster_chars_to_lines(chars)
        if len(lines) < 8:
            return False, w / 2, 0.0

        min_line_width = w * self._MIN_LINE_WIDTH_RATIO
        center = w / 2

        # —— 主检测: 同一行内在中心位置有间隙 ——
        gap_lines: List[Tuple[float, float, float]] = []

        for line_chars in lines:
            if len(line_chars) < 3:
                continue
            x_min = min(c["x0"] for c in line_chars)
            x_max = max(c["x1"] for c in line_chars)
            line_width = x_max - x_min
            y = line_chars[0]["top"]

            if y < self._HEADER_SKIP:
                continue
            if line_width < min_line_width:
                continue

            sorted_c = sorted(line_chars, key=lambda c: c["x0"])
            for i in range(1, len(sorted_c)):
                prev_x1 = sorted_c[i - 1]["x1"]
                curr_x0 = sorted_c[i]["x0"]
                # 间隙≥8pt且间隙中点在页面中心附近(容差10%页宽,兼容非对称双栏)
                if curr_x0 - prev_x1 >= 8 and abs((prev_x1 + curr_x0) / 2 - center) < w * 0.1:
                    gap_lines.append((y, prev_x1, curr_x0))
                    break

        if len(gap_lines) >= self._MIN_RIGHT_LINES:
            # 主检测成功
            left_xmaxs = sorted(gl[1] for gl in gap_lines)
            right_xmins = sorted(gl[2] for gl in gap_lines)
            left_edge = left_xmaxs[len(left_xmaxs) // 2]
            right_edge = right_xmins[len(right_xmins) // 2]
            divider = (left_edge + right_edge) / 2 if right_edge > left_edge else center
            gap_lines.sort(key=lambda gl: gl[0])
            body_start_y = gap_lines[0][0]
            return True, divider, body_start_y

        # —— 补充检测: 基于行 x_min 分布(左右栏 y 坐标偏移的情况) ——
        # 收集所有有效行的 (y, x_min, x_max, line_chars)
        valid_lines: List[Tuple[float, float, float, List[dict]]] = []
        for line_chars in lines:
            if len(line_chars) < 2:
                continue
            x_min = min(c["x0"] for c in line_chars)
            x_max = max(c["x1"] for c in line_chars)
            line_width = x_max - x_min
            y = line_chars[0]["top"]
            if y < self._HEADER_SKIP:
                continue
            if line_width < w * 0.10:  # 更宽松的宽度阈值,捕捉短行
                continue
            valid_lines.append((y, x_min, x_max, line_chars))

        if len(valid_lines) < 10:
            return False, w / 2, 0.0

        # 统计 x_min 分布: 左栏行(x_min < 0.15w) vs 右栏行(0.25w < x_min < 0.55w)
        # 右栏范围放宽到0.55w,兼容非对称双栏(右栏起始>0.5w)
        left_col_count = sum(1 for _, x_min, _, _ in valid_lines if x_min < w * 0.15)
        right_col_starts = [x_min for _, x_min, _, _ in valid_lines if w * 0.25 < x_min < w * 0.55]

        if left_col_count >= 5 and len(right_col_starts) >= 5:
            # 双栏布局(左右栏 y 坐标偏移)
            # 优先使用间隙位置计算divider(更准确)
            # 收集有间隙的行(不使用min_line_width过滤,捕捉短行间隙)
            gap_left_xmaxs: List[float] = []
            gap_right_xmins: List[float] = []
            for line_chars in lines:
                if len(line_chars) < 3:
                    continue
                y = line_chars[0]["top"]
                if y < self._HEADER_SKIP:
                    continue
                sorted_c = sorted(line_chars, key=lambda c: c["x0"])
                for k in range(1, len(sorted_c)):
                    prev_x1 = sorted_c[k - 1]["x1"]
                    curr_x0 = sorted_c[k]["x0"]
                    if curr_x0 - prev_x1 >= 8 and abs((prev_x1 + curr_x0) / 2 - center) < w * 0.1:
                        gap_left_xmaxs.append(prev_x1)
                        gap_right_xmins.append(curr_x0)
                        break

            if gap_left_xmaxs and gap_right_xmins:
                # 用间隙位置的中位数计算divider
                left_end = sorted(gap_left_xmaxs)[len(gap_left_xmaxs) // 2]
                right_start = sorted(gap_right_xmins)[len(gap_right_xmins) // 2]
                divider = (left_end + right_start) / 2
            else:
                # 无间隙行,用x_min分布计算(回退方案)
                right_start = sorted(right_col_starts)[len(right_col_starts) // 2]
                left_x_maxs = sorted(
                    x_max for _, x_min, x_max, _ in valid_lines
                    if x_min < w * 0.15 and (x_max - x_min) < w * 0.6
                )
                if left_x_maxs:
                    left_end = left_x_maxs[len(left_x_maxs) // 2]
                    divider = (left_end + right_start) / 2
                else:
                    divider = right_start / 2
            # body_start_y: 第一个左栏或右栏行的 y
            body_start_y = min(y for y, x_min, _, _ in valid_lines
                               if x_min < w * 0.15 or w * 0.25 < x_min < w * 0.5)
            return True, divider, body_start_y

        return False, w / 2, 0.0

    # 行内 x 间隙阈值: 超过此值认为是栏间分隔,需要分割
    _COL_GAP_THRESHOLD = 10

    def _cluster_chars_to_lines(self, chars, split_by_gap: bool = False) -> List[List[dict]]:
        """按 y 坐标聚类字符成行。

        Args:
            split_by_gap: 是否按行内 x 间隙(>12pt)分割跨栏行。
                双栏检测时设为False(需要原始行来检测间隙),
                双栏提取时设为True(分离左右栏内容)。

        下标/上标处理: 化学式下标(如 Ca(OH)2 中的"2")的 size 约为正文 70%,
        top 比正文低 2-5 点。如果用固定 y_tolerance=4 会把下标聚类到另一行,
        导致化学式断裂(如 "Ca(OH)2" → "Ca(OH) \\n 2")。
        解决方案: 检测字符 size,若明显小于当前行主 size(下标/上标),
        放宽 y_tolerance 到 6,既可合并下标又不会合并相邻正文行(行距通常>=6)。
        """
        if not chars:
            return []
        sorted_chars = sorted(chars, key=lambda c: c["top"])
        lines: List[List[dict]] = []
        current_line = [sorted_chars[0]]
        current_min_top = sorted_chars[0]["top"]
        # 当前行主 size(取最大值,正文 size 比下标大)
        current_size = sorted_chars[0].get("size", 0)

        for c in sorted_chars[1:]:
            c_top = c["top"]
            c_size = c.get("size", 0)
            # 下标/上标检测: size 明显小于当前行主 size(<=85%)
            # 化学式下标 size 通常为正文的 55-75%
            is_subscript = c_size < current_size * 0.85 and current_size > 0
            # 普通字符: y_tolerance=4
            # 下标/上标: 放宽到 6 (允许下标 top 比正文低 5-6 点)
            y_tol = 6 if is_subscript else self._ROW_Y_TOLERANCE
            # 用 min_top 判断: 字符 top 不能比当前行最低 top 低太多
            if c_top - current_min_top <= y_tol:
                current_line.append(c)
                if c_top < current_min_top:
                    current_min_top = c_top
                if c_size > current_size:
                    current_size = c_size
            else:
                lines.append(current_line)
                current_line = [c]
                current_min_top = c_top
                current_size = c_size
        if current_line:
            lines.append(current_line)

        if not split_by_gap:
            return lines

        # 按行内 x 间隙分割(处理左右栏被聚类到同一行的情况)
        split_lines: List[List[dict]] = []
        for line in lines:
            if len(line) < 2:
                split_lines.append(line)
                continue
            sorted_c = sorted(line, key=lambda c: c["x0"])
            segments: List[List[dict]] = [[sorted_c[0]]]
            for k in range(1, len(sorted_c)):
                gap = sorted_c[k]["x0"] - sorted_c[k - 1]["x1"]
                if gap > self._COL_GAP_THRESHOLD:
                    segments.append([sorted_c[k]])
                else:
                    segments[-1].append(sorted_c[k])
            if len(segments) > 1:
                split_lines.extend(segments)
            else:
                split_lines.append(line)
        return split_lines


# ----------------------------- Word -----------------------------
class DocxExtractor:
    """基于 python-docx 的 Word 提取器。"""

    def extract(self, file_path: str) -> List[str]:
        try:
            from docx import Document
        except ImportError as e:
            raise ExtractionError("缺少 python-docx 依赖，请运行: pip install python-docx") from e

        try:
            doc = Document(file_path)
        except Exception as e:
            raise ExtractionError(f"Word 文件打开失败: {e}") from e

        # 按分页符切分；若无分页符则整体作为一页
        current_page: List[str] = []
        pages: List[str] = []

        for para in doc.paragraphs:
            text = para.text.rstrip("\n")
            if "\f" in text:
                parts = text.split("\f")
                for i, part in enumerate(parts):
                    if i > 0:
                        pages.append("\n".join(current_page))
                        current_page = []
                    if part:
                        current_page.append(part)
            else:
                current_page.append(text)

        if current_page:
            pages.append("\n".join(current_page))

        if not pages:
            pages = [""]
        if not any(p.strip() for p in pages):
            raise ExtractionError("Word 文档文本为空")
        return pages


# ----------------------------- TXT / MD -----------------------------
class TextExtractor:
    """纯文本/Markdown 提取器，统一编码为 UTF-8。"""

    ENCODINGS = ("utf-8", "utf-8-sig", "gbk", "gb18030", "latin-1")

    def extract(self, file_path: str) -> List[str]:
        last_err: Optional[Exception] = None
        for enc in self.ENCODINGS:
            try:
                with open(file_path, "r", encoding=enc) as f:
                    return [f.read()]
            except UnicodeDecodeError as e:
                last_err = e
                continue
        raise ExtractionError(f"无法解码文本文件: {last_err}")


# ----------------------------- 工厂 -----------------------------
class ExtractorFactory:
    """按扩展名返回对应提取器实例。"""

    def __init__(self):
        self._pdf = PDFExtractor()
        self._docx = DocxExtractor()
        self._txt = TextExtractor()

    def get_extractor(self, ext: str) -> BaseExtractor:
        ext = ext.lower()
        if ext == ".pdf":
            return self._pdf
        if ext in (".docx",):
            return self._docx
        if ext in (".txt", ".md"):
            return self._txt
        if ext == ".doc":
            raise ExtractionError(
                ".doc(旧版二进制格式)暂不支持，请先转换为 .docx 或 PDF"
            )
        raise ExtractionError(f"不支持的文件扩展名: {ext}")
