# -*- coding: utf-8 -*-
"""内容语义结构化模块。

输入: 清洗后的纯文本
输出: 结构化文档对象 (Document)，包含标题、元信息与有序的章节列表

核心逻辑:
    1. 识别论文常见章节标题(摘要/引言/方法/结果/结论/参考文献等)
    2. 按章节标题切分文本,建立 章节标题 -> 段落 -> 句子 的层级
    3. 标题前的内容视为论文标题 + 作者 + 摘要区域
    4. 过滤掉配置中 drop_sections 指定的非核心章节
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Tuple

from config import ProcessingConfig


# 章节标题识别模式(中英文)
# 键: 标准化章节类型 ; 值: 该类型对应的标题正则列表
SECTION_PATTERNS: Dict[str, List[re.Pattern]] = {
    "abstract": [
        re.compile(r"^\s*摘\s*要\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*abstract\s*[:：]?\s*$", re.IGNORECASE),
        # 注意: 不使用贪婪模式 ^\s*摘\s*要\b, 否则 "摘要：内容" 被当作标题,
        # 导致 "摘要：" 后的内容丢失。改由 _assign_pre_section_content 用正则提取。
        # Elsevier 首页 ABSTRACT 标题(字母间有空格)
        re.compile(r"^\s*A\s*B\s*S\s*T\s*R\s*A\s*C\s*T\s*[:：]?\s*$", re.IGNORECASE),
        # The Innovation 期刊使用 PUBLIC SUMMARY 代替 Abstract
        re.compile(r"^\s*public\s*summary\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "keywords": [
        # 注意: 不使用贪婪模式 ^\s*关\s*键\s*词\s*[:：], 同理避免内容丢失。
        re.compile(r"^\s*关\s*键\s*词\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*key\s*words?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*索引词\s*[:：]?\s*$", re.IGNORECASE),
        # Elsevier 首页 KEYWORDS 标题(字母间有空格)
        re.compile(r"^\s*K\s*E\s*Y\s*W\s*O\s*R\s*D\s*S?\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "article_info": [
        # Elsevier 首页 ARTICLE INFO 标题(字母间有空格),识别后由 drop_sections 丢弃
        re.compile(r"^\s*A\s*R\s*T\s*I\s*C\s*L\s*E\s+I\s*N\s*F\s*O\s*$", re.IGNORECASE),
    ],
    "introduction": [
        re.compile(r"^\s*1[\.\s、]\s*引\s*言\s*$", re.IGNORECASE),
        re.compile(r"^\s*引\s*言\s*$", re.IGNORECASE),
        re.compile(r"^\s*1[\.\s]\s*introduction\s*$", re.IGNORECASE),
        re.compile(r"^\s*introduction\s*$", re.IGNORECASE),
        re.compile(r"^\s*前\s*言\s*$"),
        # PDF提取粘连: "1.Introduction" (无空格)
        re.compile(r"^\s*\d*\.?\s*introduction\s*$", re.IGNORECASE),
    ],
    "related_work": [
        re.compile(r"^\s*相关工?\s*作\s*$"),
        re.compile(r"^\s*related\s*work(s)?\s*$", re.IGNORECASE),
        re.compile(r"^\s*文献综?\s*述\s*$"),
    ],
    "methods": [
        re.compile(r"^\s*(方\s*法|研究方法|实验方法|模型|方法学)\s*$"),
        re.compile(r"^\s*材\s*料\s*与\s*方\s*法\s*$"),
        re.compile(r"^\s*(method(s)?|methodology|materials?\s*and\s*methods?|model|approach)\s*$", re.IGNORECASE),
        re.compile(r"^\s*\d+[\.\s、]\s*(方\s*法|研究方法|实验方法|模型)\s*$"),
        # 实验过程/实验部分(Elsevier 常见: "Experimental procedure" / "Experimental")
        re.compile(r"^\s*experimental(\s+(procedure|methods?|section|part|setup))?\s*$", re.IGNORECASE),
        # 中文期刊: "1 实验" / "2 试验部分" / "1 试验原料、原理及流程" / "1 试验原料"
        re.compile(r"^\s*\d+[\.\s、]\s*实\s*验\s*$"),
        re.compile(r"^\s*\d+[\.\s、]\s*试\s*验\s*部\s*分\s*$"),
        re.compile(r"^\s*\d+[\.\s、]\s*试\s*验\s*原\s*料.*$"),
        # PDF提取粘连(无空格): "Methodsandmaterials" / "Materialsandmethods" / "Experimentalmethod"
        re.compile(r"^\s*\d*\.?\s*methods?andmaterials?\s*$", re.IGNORECASE),
        re.compile(r"^\s*\d*\.?\s*materials?andmethods?\s*$", re.IGNORECASE),
        re.compile(r"^\s*\d*\.?\s*experimental(?:procedure|methods?|section|part|setup)?\s*$", re.IGNORECASE),
    ],
    "results": [
        # 注意: 不使用孤立的 "结果" 或 "实验", 因为图表标签/表头常包含这些词
        re.compile(r"^\s*(实验结果|结果与分析|结果与讨论)\s*$"),
        re.compile(r"^\s*结\s*果\s*与\s*讨\s*论\s*$"),
        re.compile(r"^\s*(results?|experiments?|experimental\s*results?)\s*$", re.IGNORECASE),
        re.compile(r"^\s*\d+[\.\s、]\s*(实验结果|结果与分析|结果与讨论)\s*$"),
        # 结果与讨论组合标题(Elsevier 常见: "Results and discussion")
        re.compile(r"^\s*results?\s+and\s+discussion\s*$", re.IGNORECASE),
        # 中文期刊: "2 研究结果与讨论" / "2 工业试验结果与讨论" / "3 效果分析"
        re.compile(r"^\s*\d+[\.\s、]\s*研\s*究\s*结\s*果\s*与\s*讨\s*论\s*$"),
        re.compile(r"^\s*\d+[\.\s、]\s*.*结\s*果\s*与\s*讨\s*论\s*$"),
        re.compile(r"^\s*\d+[\.\s、]\s*效\s*果\s*分\s*析\s*$"),
        # PDF提取粘连(无空格): "Resultsanddiscussion"
        re.compile(r"^\s*\d*\.?\s*results?anddiscussion\s*$", re.IGNORECASE),
    ],
    "discussion": [
        re.compile(r"^\s*讨\s*论\s*$"),
        re.compile(r"^\s*discussion\s*$", re.IGNORECASE),
    ],
    "conclusion": [
        re.compile(r"^\s*(结\s*论|总\s*结|结\s*束\s*语)\s*$"),
        re.compile(r"^\s*(conclusion(s)?|summary|concluding\s*remarks?)\s*$", re.IGNORECASE),
        re.compile(r"^\s*\d+[\.\s、]\s*(结\s*论|总\s*结)\s*$"),
        # PDF提取粘连: "4.Conclusions"
        re.compile(r"^\s*\d*\.?\s*conclusions?\s*$", re.IGNORECASE),
    ],
    "references": [
        # PDF 提取粘连: 前面可能带 "[" (如 "[参考文献" / "[参考文献 ]")
        re.compile(r"^\s*\[?\s*参\s*考\s*文\s*献\s*\]?\s*[:：]?\s*$"),
        re.compile(r"^\s*references?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*bibliography\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*文\s*献\s*[:：]?\s*$"),
        # "参考文献(References):" / "参考文献( References ):" - 中英对照格式
        re.compile(r"^\s*参\s*考\s*文\s*献\s*[\(（]\s*References?\s*[\)）]\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "acknowledgments": [
        re.compile(r"^\s*致\s*谢\s*$"),
        # 兼容多种拼写: acknowledgments/acknowledgements/acknowledegements(拼写错误)
        re.compile(r"^\s*acknowl\w*ments?\s*$", re.IGNORECASE),
    ],
    # 论文中常见的非核心章节(应被drop_sections过滤)
    "author_contributions": [
        re.compile(r"^\s*作\s*者\s*贡\s*献\s*[:：]?\s*$"),
        re.compile(r"^\s*author\s*contributions?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*authors?\s*contributions?\s*[:：]?\s*$", re.IGNORECASE),
        # Elsevier: "Credit author statement" / "CRediT author statement"
        re.compile(r"^\s*cr?ed?it\s*author\s*statement\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*author\s*statement\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*作\s*者\s*声\s*明\s*[:：]?\s*$"),
    ],
    "data_availability": [
        re.compile(r"^\s*数\s*据\s*可\s*用\s*性\s*[:：]?\s*$"),
        re.compile(r"^\s*数\s*据\s*可\s*获\s*得\s*性\s*[:：]?\s*$"),
        re.compile(r"^\s*data\s*availability\s*(statement)?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*availability\s*of\s*data\s*and\s*materials?\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "conflict_of_interest": [
        re.compile(r"^\s*利\s*益\s*冲\s*突\s*[:：]?\s*$"),
        re.compile(r"^\s*conflict\s*of\s*interest\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*declaration\s*of\s*competing\s*interest\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*declaration\s*of\s*interests?\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "funding": [
        re.compile(r"^\s*基\s*金\s*资\s*助\s*[:：]?\s*$"),
        re.compile(r"^\s*funding\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*funding\s*(source|information|sources)\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*funding\s*information\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*acknowledg(e)?ments?\s*and\s*funding\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*资\s*金\s*来\s*源\s*[:：]?\s*$"),
        re.compile(r"^\s*财\s*务\s*支\s*持\s*[:：]?\s*$"),
    ],
    "supplementary": [
        re.compile(r"^\s*supplementary\s*(material|data|information)?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*supplemental\s*(material|data|information)?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*附\s*加\s*信\s*息\s*[:：]?\s*$"),
        re.compile(r"^\s*支\s*撑\s*材\s*料\s*[:：]?\s*$"),
        re.compile(r"^\s*支\s*持\s*材\s*料\s*[:：]?\s*$"),
    ],
    "highlights": [
        re.compile(r"^\s*highlights?\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "graphical_abstract": [
        re.compile(r"^\s*graphical\s*abstract\s*[:：]?\s*$", re.IGNORECASE),
    ],
    "appendix": [
        re.compile(r"^\s*附\s*录\s*[:：]?\s*$"),
        re.compile(r"^\s*appendix\s*[A-Z]?\s*[:：]?\s*$", re.IGNORECASE),
        re.compile(r"^\s*appendixes?\s*[:：]?\s*$", re.IGNORECASE),
    ],
}

# 用于识别"编号 + 标题"的通用章节行,例如 "2 Related Work" / "3.1 模型设计"
_NUMBERED_HEADING = re.compile(r"^\s*\d+(\.\d+)*[\.\s、)]+\s*\S.*$")
# 行首编号剥离用,例如 "1 引言" -> "引言", "3.1 模型" -> "模型"
# 也兼容中文期刊格式: "1造毓熔炼过程" -> "造毓熔炼过程" (数字直接跟中文,无分隔符)
# 也兼容全角句点: "1．1 砷的赋存状态" -> "砷的赋存状态"
_LEADING_NUMBER = re.compile(r"^\s*\d+(?:[.．]\d+)*(?:[.．\s、)]+\s*|(?=[\u4e00-\u9fa5]))")
# markdown 注释/说明行(以 # 开头但非正文)
_COMMENT_LINE = re.compile(r"^\s*#.*$")
# 期刊名/数据库前缀(PDF 提取时常与标题连在一起),需从标题行剥离
# 注意: PDF 连字(无空格)很常见,用 \s* 兼容
_JOURNAL_PREFIX_PATTERNS = [
    re.compile(r"^\s*Contents\s*lists?\s*available\s*at\s*Science\s*Direct\s*", re.IGNORECASE),
    re.compile(r"^\s*ScienceDirect\s*", re.IGNORECASE),
    re.compile(r"^\s*Physica\s*B\s*[:：]\s*Condensed\s*Matter\s*", re.IGNORECASE),
    re.compile(r"^\s*Talanta\b\s*", re.IGNORECASE),  # \b 兼容 "Talanta" 独立行和 "Talanta xxx"
    re.compile(r"^\s*Journal\s*of\s*Agro[\s⁃\-]*Environment\s*Science\s*", re.IGNORECASE),
    re.compile(r"^\s*J\.\s*\w+\s+et\s+al\.?\s*", re.IGNORECASE),  # "J. Wang et al." 页眉残余
    re.compile(r"^\s*P\s*h\s*y\s*s\s*i\s*c\s*a\s*B\s*[:：]\s*", re.IGNORECASE),  # 间隔字母页眉
    re.compile(r"^\s*Separation\s+and\s+Pur\w*cation\s+Technology\s*", re.IGNORECASE),
    re.compile(r"^\s*Environmental\s+Pollution\s*", re.IGNORECASE),
    # International Journal of ... (期刊名前缀,剥离后为空,跳过继续找标题)
    re.compile(r"^\s*International\s+Journal\s+of\s*", re.IGNORECASE),
    # Trans. Nonferrous Met. Soc. China 35(2025) 3134−3146 (期刊名+卷期页码,整行剥离)
    re.compile(r"^\s*Trans\.?\s*Nonferrous\s*Met\.?\s*Soc\.?\s*China\b.*", re.IGNORECASE),
    # EnvironmentalResearch197(2021)111098 (期刊名粘连+卷期页码)
    re.compile(r"^\s*Environmental\s*research\s*\d*\(\d+\)\s*\d*.*", re.IGNORECASE),
    # Environmental Research (独立行期刊名)
    re.compile(r"^\s*Environmental\s+research\s*$", re.IGNORECASE),
    # Hans 出版社页眉: "Metallurgical Engineering 冶金工程, 2018, 5(2), 55-61"
    # 特征: 英文期刊名+中文期刊名+年份+卷(期)+页码
    re.compile(r"^\s*[A-Z][a-zA-Z]+\s+Engineering\s+[\u4e00-\u9fff]+\s*,\s*\d{4}\s*,\s*\d+\s*\(\d+\)\s*,\s*\d+\s*-\s*\d+\s*", re.IGNORECASE),
    # Hans 出版信息行: "Published Online June 2018 in Hans. http://..."
    re.compile(r"^\s*Published\s+Online\s+\w+\s+\d{4}\s+in\s+Hans\b\s*", re.IGNORECASE),
    # 中文期刊"年,卷(期):页码"页眉: "2026,39(2):143-151" 或 "2026，39（2）：143-151"
    # 兼容全角标点; 不要求行尾匹配,允许行后还有期刊名等内容
    re.compile(r"^\s*\d{4}\s*[,，]\s*\d+\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+\s*-\s*\d+"),
    # Environmental Science & Technology 期刊页眉(含被切形式和全角&)
    # 如 "Environm ental Science＆ Technology M ay 2010"
    re.compile(r"^\s*Environm\s*ental\s*Science\s*[&＆]\s*Technology", re.IGNORECASE),
    # 中文期刊页眉: 期刊名双字重复(如"中中 国国 瓜瓜 菜菜")
    # 行中可能还含卷期信息,用 search 匹配; 限制行长度<=80避免误伤正文
    re.compile(r"([\u4e00-\u9fff])\1([\u4e00-\u9fff])\2([\u4e00-\u9fff])\3([\u4e00-\u9fff])\4"),
    # 中文期刊栏目页眉: "试验研究" 独立短行
    re.compile(r"^\s*试验研究\s*$"),
    # 中文期刊名带空格(如 "硅 酸 盐 通 报"): 期刊名每个字之间有1个空格,共4-8字
    re.compile(r"^\s*(?:[\u4e00-\u9fff]\s){3,7}[\u4e00-\u9fff]\s*$"),
    # 英文期刊名前缀(剥离后为论文标题): "Process Safety and Environmental Protection"
    re.compile(r"^\s*Process\s+Safety\s+and\s+Environmental\s+Protection\s*", re.IGNORECASE),
    # "Minerals Engineering" 期刊名前缀
    re.compile(r"^\s*Minerals\s+Engineering\s*", re.IGNORECASE),
    # "Separation and Purification Technology" 期刊名前缀
    re.compile(r"^\s*Separation\s+and\s+Pur\w*cation\s+Technology\s*", re.IGNORECASE),
    # "Sensors and Actuators B:" 期刊名前缀
    re.compile(r"^\s*Sensors\s+and\s+Actuators\s+B\s*:?\s*", re.IGNORECASE),
    # "Journal of Hazardous Materials" 期刊名前缀
    re.compile(r"^\s*Journal\s+of\s+Hazardous\s+Materials\s*", re.IGNORECASE),
    # "Food Chemistry" 期刊名前缀
    re.compile(r"^\s*Food\s+Chemistry\s*", re.IGNORECASE),
    # "Physics of Condensed Matter" 期刊名前缀(Physica B: Condensed Matter 变体)
    re.compile(r"^\s*Physics\s+of\s+Condensed\s+Matter\s*", re.IGNORECASE),
    # "Cement and Concrete Composites" 期刊名前缀
    re.compile(r"^\s*Cement\s+and\s+Concrete\s+Composites\s*", re.IGNORECASE),
    # "Surface Engineering" 期刊名前缀(粘连在中文标题前)
    re.compile(r"^\s*Surface\s+Engineer\w*\s*", re.IGNORECASE),
    # "ENGINEERING Oct. 2025" 类期刊页眉前缀(英文期刊名+月份年份)
    re.compile(r"^\s*ENGINEERING\s+\w+\.\s*\d{4}\s*", re.IGNORECASE),
    # 中文期刊页码前缀: "·2660·" 或 "·26·" (中圆点+数字+中圆点)
    re.compile(r"^\s*[·•・]\s*\d+\s*[·•・]\s*"),
    # 英文期刊全名前缀: "CHEMICAL INDUSTRY AND ENGINEERING PROGRESS" 等
    re.compile(r"^\s*CHEMICAL\s+INDUSTRY\s+AND\s+ENGINEERING\s+PROGRESS\s*", re.IGNORECASE),
    # 中文卷期信息前缀: "2017 年第 36 卷第 7 期" (年份+年第X卷第X期)
    re.compile(r"^\s*\d{4}\s*年\s*第\s*\d+\s*卷\s*第\s*\d+\s*期\s*"),
    # 英文期刊名+日期行(如 "JOURNAL OF FUNCTIONAL MATERIALS AND DEVICES Oct,. 2023")
    # 特征: 英文期刊全名(含JOURNAL/OF等)+月份缩写+年份
    # 月份与年份之间的标点可能是 ",." 或 ".," 或 "." 或 "," 或缺失
    re.compile(r"^\s*JOURNAL\s+OF\s+\w+(?:\s+\w+)*\s+\w+[.,]{0,3}\s*\d{4}\s*$", re.IGNORECASE),
    # 英文期刊缩写+中文期刊名(如 "Chin. J. Space Sci. 空间科学学报")
    # 特征: 英文缩写词(每个词后可能带点)+空格+中文期刊名(以学报/通报/研究/科学等结尾)
    # 兼容每个缩写词都带点的情况(如 Chin. J. Space Sci.)
    re.compile(r"^\s*(?:[A-Z][a-zA-Z]*\.?\s+)+[\u4e00-\u9fff]{2,10}(学报|通报|科学|研究|杂志|月报)\s*"),
    # 中文期刊名前缀(剥离后为论文标题): 常见期刊名独立行
    # 注意: 仅匹配独立期刊名行(行尾就是期刊名),避免误伤正文
    re.compile(r"^\s*(化工进展|功能材料与器件学报|空间科学学报|有色金属工程|中国稀土学报|"
               r"材料导报|硅酸盐学报|材料工程|材料研究学报|无机材料学报|"
               r"真空科学与技术学报|半导体技术|半导体光电|红外与毫米波学报|"
               r"电子学报|通信学报|物理学报|化学学报|中国环境科学|"
               r"环境科学|环境科学学报|农业环境科学学报|中国瓜菜)\s*$"),
    # 英文期刊栏目名前缀(剥离后为论文标题): 如 "QUANTUM INFORMATION & COMPUTING"
    # 特征: 全大写英文单词+&+全大写英文单词,独立行(允许&两侧有空格)
    # 兼容栏目名后跟标题的情况: "QUANTUM INFORMATION & COMPUTING A C-band..."
    # 用 \s* 而非 \s*$ 允许后跟标题内容(贪婪匹配只消费3+字母全大写词)
    re.compile(r"^\s*[A-Z]{3,}(\s+[A-Z]{3,})*\s*&\s*[A-Z]{3,}(\s+[A-Z]{3,})*\s*"),
    # 英文期刊栏目名前缀: 如 "ARTICLE INFO" / "REVIEW ARTICLE" 等(全大写,独立短行)
    re.compile(r"^\s*(ARTICLE\s+INFO|REVIEW\s+ARTICLE|RESEARCH\s+ARTICLE|"
               r"ORIGINAL\s+RESEARCH|SHORT\s+COMMUNICATION|LETTER\s+TO\s+EDITOR)\s*$"),
    # 英文期刊栏目名前缀: 全大写英文短词(如 "PHYSICS", "MATERIALS", "CHEMISTRY")
    # 特征: 全大写, 5-15字母, 独立行(无其他内容)
    re.compile(r"^\s*[A-Z]{5,15}\s*$"),
]

# 中文期刊名(用于检测页眉/运行标题中夹杂的期刊名)
_CHINESE_JOURNAL_NAMES = [
    "农业环境科学学报",
    "环境科学",
    "化学学报",
    "物理学报",
    "中国环境科学",
    "化工进展",
    "功能材料与器件学报",
    "空间科学学报",
    "真空科学与技术学报",
    "半导体技术",
    "材料导报",
    "硅酸盐学报",
]

# 运行标题特征: 行中同时包含作者名+标题+期刊名+页码信息(中文期刊页眉)
# 如 "洪鸿加，李国栋 种植及烹饪对稻米砷和镉生物可给性的影响 农业环境科学学报 （）："
_RUNNING_HEADER_MARKERS = [
    re.compile(r"[（(]\s*[)）]\s*[:：]?\s*$"),       # 页码占位 "（）："
    re.compile(r"\[J\]"),                               # 期刊文章标记
    re.compile(r"开放科学|OSID", re.IGNORECASE),        # 开放科学标志
    re.compile(r"农业环境科学学报|中国环境科学"),       # 中文期刊名
]

# 期刊碎片行: 提取时散落的期刊页眉残余(不是有效标题)
_JOURNAL_FRAGMENT_PATTERNS = [
    re.compile(r"^\s*\.\s*\[J\]\s*\.?\s*$"),            # ". [J]."
    re.compile(r"^\s*开放科学\s*$", re.IGNORECASE),
    re.compile(r"^\s*OSID\s*$", re.IGNORECASE),
    re.compile(r"^\s*Journal\s+of\s+\S+\s*-?\s*$", re.IGNORECASE),  # "Journal of Agro-"
    re.compile(r"^\s*Environment\s*Science\s*[（(]", re.IGNORECASE),  # "EnvironmentScience （）："
    re.compile(r"^\s*Contents\s*lists?\s*available", re.IGNORECASE),
    # 中文期刊卷期页眉: "第34卷第2期" 或 "湖南有色金属 第30卷第3期" 或 "工程科学学报，第 47 卷，第 8 期"
    # 注意: 用 search 逻辑(match改为在任意位置匹配), 但只对短行(<=80)生效
    re.compile(r"第\s*\d+\s*卷\s*[,，]?\s*第\s*\d+\s*期"),
    re.compile(r"Vol\.?\s*\d+.*No\.?\s*\d+", re.IGNORECASE),
    # 中文期刊总期数: "总第 期"
    re.compile(r"^\s*总\s*第\s*\d*\s*期"),
    # 英文期刊名连字(如 "HydrometallurgyofChina")
    re.compile(r"^\s*[A-Z][a-z]+of[A-Z][a-z]+", re.IGNORECASE),
    # 出版日期页眉: "2025年4月 April2025" 或 "年 月"(PDF提取可能丢失数字)
    re.compile(r"^\s*\d{4}\s*年\s*\d+\s*月", re.IGNORECASE),
    re.compile(r"^\s*年\s*月\s*$"),
    # 出版信息行: 年份+期号+期刊名 (如 "2026 6 HydrometallurgyofChina June2026")
    re.compile(r"^\s*\d{4}\s+\d+\s+[A-Z][a-zA-Z]+.*\d{4}", re.IGNORECASE),
    # DOI 行
    re.compile(r"^\s*doi\s*[:：]", re.IGNORECASE),
    # 引用格式行
    re.compile(r"^\s*引\s*用\s*格\s*式\s*[:：]", re.IGNORECASE),
    # 期刊名全大写(如 "MININGANDMETALLURGY", "ELECTROCHEMICAL")
    re.compile(r"^\s*[A-Z]{10,}\s*$"),
    # 期刊名全大写短词(如 "SCIENCE", "NATURE", 5-9字符)
    re.compile(r"^\s*[A-Z]{5,9}\s*$"),
    # 英文引用行: 含 [J] 期刊文章标记 (PDF提取可能出现 [JJ. 等变体)
    re.compile(r"^\s*\S.*\[J[\].J]"),
    # 英文引用格式行: 全大写姓+名, 逗号分隔多个作者 (如 "QU Wenkai, YANG Yingbao, ...")
    re.compile(r"^\s*[A-Z]{2,}\s+[A-Z][a-z]+,\s*[A-Z]{2,}\s+[A-Z][a-z]+,"),
    # 页码+英文期刊名+年月 (如 "24 HUNAN N0NFERR0US METALS 2014年6月")
    re.compile(r"^\s*\d+\s+[A-Z][A-Z\s0-9]{5,}\s+\d{4}\s*年"),
    # 期刊栏目名 (如 "冶 金 ·", "选 矿 ·")
    re.compile(r"^\s*[\u4e00-\u9fff]\s+[\u4e00-\u9fff]\s*[·•.]\s*$"),
    # 网址行 (如 "www.electrochemsci.org")
    re.compile(r"^\s*www\.", re.IGNORECASE),
    # 中文期刊页眉(数字丢失): "第 卷第 期" / "第卷第期" / "第 卷 第 期"
    # PDF 提取时卷号/期号数字可能丢失,仅保留"第""卷""第""期"骨架
    re.compile(r"^\s*第\s*\d*\s*卷\s*第\s*\d*\s*期?\s*$"),
    # 中文期刊页眉(数字丢失): "第 卷" 独立短行(仅有卷号无期号,数字丢失)
    re.compile(r"^\s*第\s*\d*\s*卷\s*$"),
    # DOI行(无冒号格式,如 "doi 10.3969/j.issn..." 或含特殊字符 "doi 10􀆰3969...")
    re.compile(r"^\s*doi\s+\d+", re.IGNORECASE),
    # 月份+年份页眉(如 "May, 2025" "April 2024")
    re.compile(r"^\s*(January|February|March|April|May|June|July|August|September|October|November|December)\s*,?\s*\d{4}\s*$", re.IGNORECASE),
    # 不完整期刊名片段(如 "Chinese Journal of" 后被截断)
    re.compile(r"^\s*Chinese\s+Journal\s+of\s*$", re.IGNORECASE),
    # 中文期刊页眉: 期刊名+卷期(如 "中国无机分析化学 Vol. 16,No. 7")
    re.compile(r"^\s*[\u4e00-\u9fff]+\s*Vol\.?\s*\d+", re.IGNORECASE),
    # 英文期刊名+页码范围(如 "Chinese Journal of Inorganic Analytical Chemistry 1196~1206")
    re.compile(r"^\s*[A-Z][a-zA-Z]+\s+Journal\s+of\s+\w+.*\d+\s*[~\-]\s*\d+", re.IGNORECASE),
    # 中文引用格式行(含作者+年份+标题+[J].期刊)
    re.compile(r"^\s*[\u4e00-\u9fff]{2,4}[，,]\s*[\u4e00-\u9fff]{2,4}.*\d{4}.*\[J\]"),
    # 英文引用格式行(含Author, Year. Title[J]. Journal)
    re.compile(r"^\s*[A-Z][a-z]+,\s*[A-Z][a-z]+.*\d{4}.*\[J\]"),
    # 中文引用格式行(被截断,无[J]但含作者+年份+标题前缀)
    # 如 "张吴,白浩男,宋丽丽,等 . 全自动石墨消解 - 甲烷反应模式..."
    re.compile(r"^\s*[\u4e00-\u9fff]{2,4}[，,]\s*[\u4e00-\u9fff]{2,4}[，,]\s*[\u4e00-\u9fff]{2,4}.*等\s*[\.．]"),
    # 英文引用格式行(被截断,含Author, Author. Year. Title开头)
    # 如 "Feng Yuan, Wang Juan, Zhang Qian. 2025. Distribution..."
    re.compile(r"^\s*[A-Z][a-z]+\s+[A-Z][a-z]+,\s*[A-Z][a-z]+\s+[A-Z][a-z]+.*\d{4}\s*[\.．]"),
    # 中文年月+英文期刊名页眉(如 "2025 年 5 月 GEOLOGY IN CHINA")
    re.compile(r"^\s*\d{4}\s*年\s*\d+\s*月\s+[A-Z]"),
    # 全大写英文期刊名(>=10字符,如 "MINING AND METALLURGY")
    re.compile(r"^\s*[A-Z]{2,}(\s+[A-Z]{2,})+\s*$"),
    # 全大写英文期刊名+年月(如 "MINING AND METALLURGY April 2024")
    re.compile(r"^\s*[A-Z]{2,}(\s+[A-Z]{2,})+\s+\w+\s+\d{4}\s*$"),
    # 英文引用行(首字母大写姓+名,逗号分隔,含et al.)
    # 如 "Zhang Wu,Bai Haonan,Song Lili,et al. Determination of..."
    re.compile(r"^\s*[A-Z][a-z]+\s+[A-Z][a-z]+,\s*[A-Z][a-z]+\s+[A-Z][a-z]+,.*et\s+al\.", re.IGNORECASE),
    # 英文引用行(3+个"姓 名,"开头,无et al.)
    # 如 "Zhang Wu,Bai Haonan,Song Lili,Deng Wei,..."
    re.compile(r"^\s*[A-Z][a-z]+\s+[A-Z][a-z]+,\s*[A-Z][a-z]+\s+[A-Z][a-z]+,\s*[A-Z][a-z]+\s+[A-Z][a-z]+,"),
]


def _strip_journal_prefix(line: str) -> str:
    """从行首剥离期刊名/数据库前缀,返回剩余文本。"""
    for pat in _JOURNAL_PREFIX_PATTERNS:
        # 双字重复期刊页眉模式(无^前缀)用 search 匹配行中任意位置,
        # 但限制行长度<=80避免误伤正文
        if pat.pattern.startswith("("):
            if len(line.strip()) <= 80:
                m = pat.search(line)
                if m:
                    # 移除匹配的双字重复片段,保留其余内容
                    line = (line[:m.start()] + " " + line[m.end():]).strip()
        else:
            m = pat.match(line)
            if m:
                line = line[m.end():].strip()
    return line


def _is_running_header(line: str) -> bool:
    """检测行是否为期刊运行标题/碎片行(不应作为标题)。

    包括:
      - 运行标题: 同时包含作者名+期刊名/页码标记的混合行
      - 期刊碎片: 提取时散落的页眉残余(如 ". [J].", "OSID", "Journal of Agro-")
    注意: 长行(>80字符)可能包含论文标题,不认为是运行标题
    """
    stripped = line.strip()
    # 引用格式行(含[J]标记)不应被当作running header(可能是被截断的引用行)
    # 但仍会被_journal_fragment_line识别(单独的[J]标记行)
    has_journal_marker = bool(re.search(r"\[J\]", stripped))
    # 长行(>80字符)可能包含论文标题,不认为是运行标题
    # 但仍可能是期刊碎片行(如含[J].等标记)
    if len(stripped) <= 80:
        # 期刊碎片行(用search以便匹配行中间的卷期信息)
        for pat in _JOURNAL_FRAGMENT_PATTERNS:
            if pat.search(line):
                return True
        # 运行标题: 必须同时包含中文人名(逗号分隔)和期刊标记
        # 但引用格式行(含[J])不应被当作running header
        if not has_journal_marker:
            has_chinese_names = bool(re.search(r"[\u4e00-\u9fa5]{2,4}[，,]\s*[\u4e00-\u9fa5]{2,4}", line))
            if has_chinese_names:
                for pat in _RUNNING_HEADER_MARKERS:
                    if pat.search(line):
                        return True
    else:
        # 长行: 只检查期刊碎片行(不检查运行标题,避免误伤含标题的行)
        for pat in _JOURNAL_FRAGMENT_PATTERNS:
            if pat.search(line):
                return True
    return False


def _is_institution_line(line: str) -> bool:
    """检测行是否为机构信息行(不应作为标题)。

    期刊名/页眉被剥离后,下一行常是机构信息行,特征:
      - 包含机构关键词(大学/学院/研究院/研究所/实验室等)
      - 短行(<=120字符)
      - 不包含句号等正文结束标点(机构行通常以逗号/空格结尾)
    兼容跨多行的机构信息(第一行以"("开头,后续行不以"("开头)
    兼容 (1.机构名) (2.机构名) 格式的多机构编号行
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return False
    # 必须包含机构关键词(优先于章节标题排除,因为机构行也可能以数字开头)
    if not re.search(r"大学|学院|研究院|研究所|实验室|工程公司|分公司|有限公司|股份|集团|重点实验|工程研究|工程中心|国家重点|教育部", stripped):
        return False
    # 不能包含中文句号等正文结束标点(机构行通常以逗号/空格/数字结尾)
    # 注意: 英文句号"."可能出现在数字编号后(如"1." "2."),需排除数字后的点号
    if re.search(r"[。！？!?]", stripped):
        return False
    # 英文句号检查: 排除数字后的点号(如"1." "2." "3.")
    # 仅当存在非数字后的英文句号时才认为是正文标点
    if re.search(r"(?<!\d)\.(?!\d)", stripped):
        # 但允许"等."等结尾(机构行可能以英文句号结尾)
        # 检查是否有明显的正文特征(如完整句子)
        # 简化: 如果行以"等."或"等 ."结尾,或行中句号后跟空格+大写字母,视为正文
        if not re.search(r"(?<!\d)\.\s+[A-Z]", stripped) and not stripped.endswith("等."):
            pass  # 不认为是正文
        else:
            return False
    # 必须包含中文字符(机构名通常是中文)
    if not re.search(r"[\u4e00-\u9fff]", stripped):
        return False
    return True


def _is_author_line(line: str) -> bool:
    """检测行是否为中文作者行(不应作为标题)。

    特征:
      - 2-4字中文姓名 + 空格 + 2-4字中文姓名(无逗号)
      - 短行(<=30字符)
      - 无句号等正文标点
      - 纯中文+空格,无英文/数字(排除含编号的作者行如"苏欣荣1")
    如 "陈先友 魏昶" "李兴彬 邓志敢"
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 30:
        return False
    # 含句号等正文标点不是作者行
    if re.search(r"[。！？.!?]", stripped):
        return False
    # 含数字不是作者行(如"苏欣荣1"应被其他逻辑处理)
    if re.search(r"\d", stripped):
        return False
    # 纯中文姓名+空格模式: 2-4字中文 + 空格 + 2-4字中文(可能多个)
    # 如 "陈先友 魏昶" "李兴彬 邓志敢"
    if re.match(r"^[\u4e00-\u9fff]{2,4}(\s+[\u4e00-\u9fff]{2,4})+\s*$", stripped):
        return True
    return False


def _is_chinese_affiliation_fragment(line: str) -> bool:
    """检测引言中残留的中文机构信息碎片行。

    中文论文PDF提取顺序混乱时,作者机构信息可能落入引言开头,特征:
      - 以数字编号开头: "2.中国电子科技集团..." / "1.清华大学..."
      - 以"("开头,内含数字编号: "(1.中国空间技术研究院..."
      - 含机构关键词: 研究所/研究院/实验室/重点实验室/大学/学院/集团等
      - 含地址+邮编: "北京 100094" / "河北石家庄 050000"
      - 短行(<=150字符),不含中文句号
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 150:
        return False
    # 必须包含中文字符
    if not re.search(r"[\u4e00-\u9fff]", stripped):
        return False
    # 不能包含中文句号等正文结束标点(机构行通常以逗号/数字/括号结尾)
    if re.search(r"[。！？]", stripped):
        return False
    # 必须包含机构关键词
    if not re.search(r"大学|学院|研究院|研究所|实验室|工程公司|分公司|有限公司|股份|集团|"
                     r"重点实验|工程研究|工程中心|国家重点|教育部|技术研究院|电子科技|"
                     r"联合实验室|创新联合", stripped):
        return False
    # 含地址+邮编特征(如"北京 100094" / "河北石家庄 050000")
    if re.search(r"[\u4e00-\u9fff]+\s*\d{6}", stripped):
        return True
    # 以数字编号开头的机构行: "2.中国电子科技集团..." / "1.清华大学..."
    if re.match(r"^\d+\s*[\.\、]?\s*[\u4e00-\u9fff]", stripped):
        return True
    # 以"("或"（"开头的机构行: "(1.中国空间技术研究院..."
    if re.match(r"^[（(]\s*\d+\s*[\.\、]?", stripped):
        return True
    # 含分号分隔的多机构: "...; 2.空间电源系统..."
    if re.search(r"[；;]\s*\d+\s*[\.\、]?\s*[\u4e00-\u9fff]", stripped):
        return True
    return False


def _is_journal_fragment_line(line: str) -> bool:
    """检测行是否为期刊名残余碎片行或期刊信息行(不应作为标题)。

    包括:
      - 期刊名残余碎片: 很短(<=30字符),以英文字母开头,以标点符号结尾(如"Chinese).")
      - 期刊信息行: 包含期刊名+卷期页码+DOI等(如"Chinese). Chinese Journal of Space Science, 2025, 45(6): 1580-1587. DOI:...")
    """
    stripped = line.strip()
    if not stripped:
        return False
    # 期刊信息行: 包含卷期页码模式(如"45(6): 1580-1587"或"2025, 45(6): 1580")
    if re.search(r"\d{4}\s*,?\s*\d+\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+", stripped):
        return True
    # 期刊信息行: 包含 DOI
    if re.search(r"DOI\s*[:：]", stripped, re.IGNORECASE):
        return True
    # 期刊信息行: 包含 CSTR 等标识符
    if re.search(r"CSTR\s*[:：]", stripped, re.IGNORECASE):
        return True
    # 期刊名残余碎片: 很短(<=30字符),以英文字母开头,以标点符号结尾
    if len(stripped) <= 30:
        if re.match(r"^[A-Za-z]", stripped) and re.search(r"[).,;：:]$", stripped):
            word_count = len(stripped.split())
            if word_count <= 2:
                return True
    return False


def _is_abstract_content_line(line: str) -> bool:
    """检测行是否为摘要内容行(不应作为标题)。

    PDF提取顺序混乱时,摘要内容可能出现在标题前。
    特征: 以"摘要:"、"摘 要:"、"Abstract:"等开头
    """
    stripped = line.strip()
    if not stripped:
        return False
    # 以"摘要:"、"摘 要:"、"Abstract:"等开头
    if re.match(r"^\s*摘\s*要\s*[:：]", stripped):
        return True
    if re.match(r"^\s*Abstract\s*[:：]", stripped, re.IGNORECASE):
        return True
    return False


def _is_sentence_fragment_line(line: str) -> bool:
    """检测行是否为句子碎片行(不应作为标题)。

    PDF提取顺序混乱时,摘要/正文的句子碎片可能出现在标题前。
    特征:
    1. 以句号结尾(标题通常不以句号结尾),且是短行(<=80字符)
    2. 行中间含句号分隔的短句(PDF合并换行导致),前段<=30字,整行<=80字符

    例外: 含作者列表的行(标题+作者粘连,如 "...处理效果钟倩云 ,曾敏 ,廖柏寒")
    不视为句子碎片,因为作者名后常带句号,会被误判。
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 80:
        return False
    # 例外1: 含作者列表(中文姓名+逗号分隔,>=2个姓名)不视为碎片
    # 如 "2种固化剂...处理效果钟倩云 ,曾敏 ,廖柏寒 ,胡立琼 ,雷鸣。"
    author_pattern = re.search(
        r"[\u4e00-\u9fff]{2,4}\s*[，,、]\s*[\u4e00-\u9fff]{1,4}\s*[，,、]\s*[\u4e00-\u9fff]{1,4}",
        stripped,
    )
    if author_pattern:
        return False
    # 例外2: 含数字编号作者(如 "...秦玉燕 1,陈壮美 1,吴凤 1")不视为碎片
    if re.search(r"[\u4e00-\u9fff]{2,4}\s+\d+\s*[，,]\s*[\u4e00-\u9fff]{2,4}\s+\d+", stripped):
        return False
    # 以句号结尾(中文句号或英文句号)
    if re.search(r"[。.]\s*$", stripped):
        return True
    # 行中间含中文句号: 检查句号前的内容是否为短句(<=30字)
    # 如 "响,因此成为当前研究的热点。 近年来,通过化学气相传输法("
    pos = stripped.find("。")
    if pos > 0 and pos <= 30:
        return True
    return False


@dataclass
class Paragraph:
    """段落,由若干句子组成。"""
    text: str

    @property
    def sentences(self) -> List[str]:
        return _split_sentences(self.text)


@dataclass
class Section:
    """文档章节。"""
    heading: str               # 原始标题文本
    section_type: str          # 标准化类型,如 "abstract"; 未识别为 "body"
    level: int                 # 层级 1=主章节,2=子章节
    paragraphs: List[Paragraph] = field(default_factory=list)

    def add_paragraph(self, text: str) -> None:
        text = text.strip()
        if text:
            self.paragraphs.append(Paragraph(text))

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.paragraphs)


@dataclass
class Document:
    """结构化文档。"""
    title: str = ""
    authors: str = ""
    abstract: str = ""
    keywords: str = ""
    sections: List[Section] = field(default_factory=list)
    source_file: str = ""

    @property
    def total_chars(self) -> int:
        return (
            len(self.title) + len(self.abstract) + len(self.keywords)
            + sum(len(p.text) for s in self.sections for p in s.paragraphs)
            + sum(len(s.heading) for s in self.sections)
        )


def _split_sentences(text: str) -> List[str]:
    """简单中英文句子切分。先归一化空白,再按中英文句末标点切分。"""
    import re
    # 归一化空白: 换行/制表符/连续空格 -> 单个空格
    text = re.sub(r"\s+", " ", text)
    # 中文句号/问号/叹号/分号；英文 . ! ? 后跟空格或行尾
    parts = re.split(r"(?<=[。！？；!?])\s*|(?<=[.!?])(?=\s|$)", text)
    return [p.strip() for p in parts if p and p.strip()]


def _classify_heading(line: str) -> Optional[str]:
    """判断一行是否为已知章节标题，返回标准化类型或 None。

    支持两种形式:
        1. 纯标题,如 "引言" / "Abstract"
        2. 带编号标题,如 "1 引言" / "2. Related Work" / "3、方法"
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 60:
        return None
    # 先原样匹配
    for sec_type, patterns in SECTION_PATTERNS.items():
        for pat in patterns:
            if pat.match(stripped):
                return sec_type
    # 剥离行首编号后再匹配
    de_numbered = _LEADING_NUMBER.sub("", stripped).strip()
    if de_numbered and de_numbered != stripped:
        for sec_type, patterns in SECTION_PATTERNS.items():
            for pat in patterns:
                if pat.match(de_numbered):
                    return sec_type
    return None


def _is_subheading(line: str) -> Tuple[bool, int]:
    """判断是否为子标题(编号型),返回 (是否, 层级)。

    例如 "3.1 模型设计" -> (True, 2); "2 方法" -> (True, 1)
    英文: "2.1. Reagents and standards" -> (True, 2); "3.4. Interferences" -> (True, 2)

    加严约束以避免数字开头的正文被误判:
      - 标题文本部分长度 <= 50 字符
      - 不含句号/问号/叹号(标题不会以句末标点结尾)
      - 编号后必须有分隔符(空格/顿号/右括号),避免 "96.38 wt%" 被误判
        (编号只取整数或小数,且后面紧跟分隔符而非单位)
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 80:
        return False, 0
    # —— PDF提取容错: 归一化编号中的异常字符 ——
    # 1. PDF提取时编号中的"."可能变成私用区字符(如U+1001B0),如"3􀆰2 还原焙烧"->"3.2 还原焙烧"
    # 2. PDF提取时编号数字可能丢失,只剩点和空格,如". 实验原料"->补回"1. 实验原料"
    normalized = stripped.replace("\U001001b0", ".")
    m_dot_only = re.match(r"^[.．]\s*([\u4e00-\u9fa5].*)$", normalized)
    if m_dot_only:
        normalized = "1. " + m_dot_only.group(1)
    stripped = normalized
    # 编号后允许: 点+空格 / 空格 / 顿号 / 右括号 作为分隔符
    # 编号本身为纯数字(可含小数点,兼容全角句点．),标题以中文或字母开头
    # 标题部分允许含空格(英文标题如 "Analytical methods"),用 .* 匹配
    # 英文标题允许: 编号 + 点 + 空格 + 大写字母开头 (如 "2.1. Reagents and standards")
    m = re.match(r"^(\d+(?:[.．]\d+)*)(?:[.．\s、)]+|\)+)\s*([\u4e00-\u9fa5A-Za-z].*?)$", stripped)
    if not m:
        # 中文期刊格式: 数字直接跟中文标题,无分隔符 (如 "1造毓熔炼过程...", "1.1砷的赋存状态...")
        # 仅匹配1位数字(可含小数点),避免误匹配页码(13)/年份(2020)/数据(65.14)
        # 章节编号很少超过9,2位以上数字+中文通常是数据行(如 "13地距离" 是页码13+正文)
        m = re.match(r"^(\d(?:[.．]\d+)?)([\u4e00-\u9fa5].*)$", stripped)
    if not m:
        return False, 0
    num = m.group(1)
    title = m.group(2)
    # 标题过短或过长都不算
    if len(title) < 1 or len(title) > 50:
        return False, 0
    # 含句末标点的不是标题(是正文片段)
    if re.search(r"[。！？.!?]$", title):
        return False, 0
    # 标题中间含句号/问号/叹号的不是标题(是正文片段,如 "冶炼炉渣中砷的稳定性有待提高。冶炼过程...")
    if re.search(r"[。！？]", title):
        return False, 0
    # 含逗号+长描述的(如 "96.38 wt%, which could be returned...")不是标题
    # 中文逗号后跟任何字符说明是句子/列表项,不是标题
    # ASCII 逗号后直接跟中文字符(无空格)也是正文/列表项(如 "偏置角的 ,从而造成太阳")
    if re.search(r",\s+\w{3,}", title) or re.search(r"，\S", title) \
       or re.search(r",[\u4e00-\u9fff]", title):
        return False, 0
    # 编号值过大(>30)不是章节号,是数据行(如年份"2020"或测量值"0.577")
    try:
        if float(num) > 30:
            return False, 0
    except ValueError:
        pass
    # 标题含数字的是数据行(如 "mg·kg 58.4%"),不是标题
    if re.search(r"\d", title):
        return False, 0
    # 标题含常见单位的是数据行(如 "mg·kg", "μm", "wt%")
    if re.search(r"\b(mg|kg|μm|um|nm|mm|cm|mL|μL|ppm|wt|dB|mol|kHz|MHz|GHz)\b", title) or "·" in title:
        return False, 0
    # —— 图表数据过滤 ——
    # 纯英文字母标题过短(1-2字符)的是图表标签(如 "h", "L", "b", "i", "ca")
    cn_chars_in_title = sum(1 for c in title if '\u4e00' <= c <= '\u9fff')
    if cn_chars_in_title == 0 and len(title.strip()) < 3:
        return False, 0
    # 多个空格分隔的短token是图表数据(如 "ca a ba b a a b a b c", "tu ir", "la ta")
    # 判断: 空格分隔的token中,大多数(>=60%)长度<=2,则视为图表数据
    tokens = title.split()
    if len(tokens) >= 2:
        short_tokens = sum(1 for t in tokens if len(t) <= 2)
        if short_tokens / len(tokens) >= 0.6:
            return False, 0
    # —— 英文子标题验证 ——
    # 纯英文标题: 必须以大写字母开头,且至少含2个字母
    # 避免误判正文句子(如 "3.5 g of sodium" -> "g of sodium" 不是标题)
    if cn_chars_in_title == 0:
        if not re.match(r"^[A-Z]", title):
            return False, 0
        # 纯英文标题不应含小写+逗号+空格+小写的描述模式(是正文)
        if re.search(r"[a-z],\s+[a-z]", title):
            return False, 0
    # —— 机构行过滤 ——
    # 编号开头的机构行(如 "5. School of Automation and Electrical Engineering,")
    # 不应被识别为章节标题,否则会把机构信息当作章节,导致摘要丢失
    if re.search(r"\b(School|University|Institute|College|Department|Faculty|Academy|Laboratory|Center|Centre)\b",
                 title, re.IGNORECASE):
        return False, 0
    level = num.count(".") + num.count("．") + 1
    return True, level


def _is_unnumbered_cn_heading(lines: List[str], j: int, stripped: str) -> bool:
    """检测无编号纯中文标题(双栏PDF提取后的独立短行)。

    适用场景: 老论文格式或PDF提取导致编号丢失,章节标题为纯中文短行。
    如 "含砷中间物料的来源"、"含砷物料的处理及利用现状"

    特征:
      - 短行(2-25字符)
      - 全中文(不含字母数字)
      - 不以句末标点结尾
      - 不含逗号/分号(正文片段常有)
      - 前后都有空行(独立成段)
      - 不是已知元信息(摘要/关键词/引言等,应由_classify_heading识别)
    """
    if not (2 <= len(stripped) <= 25):
        return False
    if not re.search(r"[\u4e00-\u9fff]", stripped):
        return False
    # 全中文,不含字母数字(避免误判数据行/英文标题)
    if re.search(r"[a-zA-Z0-9]", stripped):
        return False
    # 不以句末标点/分号结尾
    if re.search(r"[。！？.!?；;]$", stripped):
        return False
    # 不含逗号(正文片段常有逗号)
    if re.search(r"[，,]", stripped):
        return False
    # 不含未闭合的括号(基金信息碎片/机构行常有未闭合括号,如"高等学校重点实验室黔教技 (")
    if re.search(r"[\(（]", stripped) and not re.search(r"[\)）]", stripped):
        return False
    # 排除机构/基金信息行(含机构关键词但不是章节标题)
    if re.search(r"大学|学院|公司|研究院|研究所|实验室|中心|局|项目|基金|资助|课题", stripped):
        return False
    # 前后都有空行(独立成段,区分正文片段)
    prev_blank = j > 0 and not lines[j - 1].strip()
    next_blank = j < len(lines) - 1 and not lines[j + 1].strip()
    if not (prev_blank and next_blank):
        return False
    # 排除已知元信息行(这些应由_classify_heading识别)
    if re.search(r"摘要|关键词|abstract|keywords|引言|前言|序言|致谢|参考文献",
                 stripped, re.IGNORECASE):
        return False
    return True


# 双栏PDF提取时,章节标题可能与内容混在同一行
# 如 "1. Introduction natural mechanisms..." / "2.Materialsandmaterials Theacidic..."
# 这些模式匹配行首的标题(后跟空格+内容),用于分割处理
_MERGED_HEADING_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("introduction", re.compile(r"^(\d+[\.\s]\s*introduction)(?=\s+\S)", re.IGNORECASE)),
    ("methods", re.compile(r"^(\d+[\.\s]\s*materials?\s*and\s*methods?)(?=\s+\S)", re.IGNORECASE)),
    ("methods", re.compile(r"^(\d+[\.\s]\s*methods?\s*and\s*materials?)(?=\s+\S)", re.IGNORECASE)),
    ("methods", re.compile(r"^(\d+[\.\s]\s*materials?andmethods?)(?=\s+\S)", re.IGNORECASE)),
    ("methods", re.compile(r"^(\d+[\.\s]\s*methods?andmaterials?)(?=\s+\S)", re.IGNORECASE)),
    ("methods", re.compile(r"^(\d+[\.\s]\s*experimental)(?=\s+\S)", re.IGNORECASE)),
    ("results", re.compile(r"^(\d+[\.\s]\s*results?\s*and\s*discussion)(?=\s+\S)", re.IGNORECASE)),
    ("results", re.compile(r"^(\d+[\.\s]\s*results?anddiscussion)(?=\s+\S)", re.IGNORECASE)),
    ("conclusion", re.compile(r"^(\d+[\.\s]\s*conclusions?)(?=\s+\S)", re.IGNORECASE)),
    # 中文期刊: "1 引言砷是..." / "2 方法..." / "3 结果与讨论..."
    # 标题后直接跟中文内容(无空格分隔),用中文 lookahead
    ("introduction", re.compile(r"^(\d+[\.\s、]\s*引\s*言)(?=[\u4e00-\u9fff])")),
    ("introduction", re.compile(r"^(\d+[\.\s、]\s*前\s*言)(?=[\u4e00-\u9fff])")),
    ("methods", re.compile(r"^(\d+[\.\s、]\s*材\s*料\s*与\s*方\s*法)(?=[\u4e00-\u9fff])")),
    ("methods", re.compile(r"^(\d+[\.\s、]\s*方\s*法)(?=[\u4e00-\u9fff])")),
    ("methods", re.compile(r"^(\d+[\.\s、]\s*实\s*验)(?=[\u4e00-\u9fff])")),
    ("results", re.compile(r"^(\d+[\.\s、]\s*结\s*果\s*与\s*讨\s*论)(?=[\u4e00-\u9fff])")),
    ("results", re.compile(r"^(\d+[\.\s、]\s*结\s*果)(?=[\u4e00-\u9fff])")),
    ("conclusion", re.compile(r"^(\d+[\.\s、]\s*结\s*论)(?=[\u4e00-\u9fff])")),
    # 中文期刊: "参考文献"标题与第一条引用粘连 (如 "参考文献肖细元,陈同斌...")
    # PDF提取时标题后直接跟引用内容,无换行分隔
    ("references", re.compile(r"^(\[?\s*参\s*考\s*文\s*献\s*\]?\s*[:：]?)(?=[\u4e00-\u9fffA-Z])")),
    # 关键词标题+内容同行: "Key words： arsenic filter cake；leach；..." / "关键词: 砷;浸出;..."
    # [关键词] / [ Key words ] 方括号格式也匹配
    ("keywords", re.compile(r"^(?:\[\s*)?(关\s*键\s*词|Key\s*words?|索引词)\s*\]?\s*[:：]\s*", re.IGNORECASE)),
    # [关键词] 无冒号格式: "[关键词] 砷化镓晶片;含砷废水;..." / "[ Key words ] stabilization;..."
    ("keywords", re.compile(r"^\[\s*(关\s*键\s*词|Key\s*words?|索引词)\s*\]\s*", re.IGNORECASE)),
    # 关键词标题+内容同行,无冒号无方括号: "关键词砷化硼晶体生长化学气相传输热导率热管理材料"
    # 适用场景: PDF提取时"关键词"标题与内容之间无分隔符
    # 要求: "关键词"在行首,后跟中文内容(至少10字符),整行不超过100字符
    ("keywords", re.compile(r"^(关\s*键\s*词)(?=[\u4e00-\u9fff]{10,})")),
]


def _try_split_merged_heading(line: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """双栏PDF提取时,章节标题可能与内容混在同一行。

    如 "1. Introduction natural mechanisms like weathering..."
    返回: (heading, remaining_content, section_type) 或 (None, None, None)
    """
    stripped = line.strip()
    if not stripped:
        return None, None, None
    # 关键词模式可能较短(如 "关键词砷化硼晶体生长..."),不受25字符长度限制
    # 其他模式要求>=25字符以避免误匹配
    is_keywords_line = bool(re.match(r"^(关\s*键\s*词|Key\s*words?|索引词)", stripped, re.IGNORECASE))
    if not is_keywords_line and len(stripped) < 25:
        return None, None, None
    for sec_type, pat in _MERGED_HEADING_PATTERNS:
        m = pat.match(stripped)
        if m:
            heading = m.group(1).strip()
            # 剩余内容: 标题后的所有文本
            remaining = stripped[m.end():].strip()
            if remaining and len(remaining) > 10:
                return heading, remaining, sec_type
    return None, None, None


# 双栏PDF提取时,章节标题可能出现在内容行的末尾
# 如 "gold-loaded phases showed faster settling velocities References"
# 这些模式匹配行尾的标题关键词(前面有内容),用于分割处理
_TRAILING_HEADING_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("references", re.compile(r"^(.{15,}?)\s+(References?)\s*$", re.IGNORECASE)),
    ("acknowledgments", re.compile(r"^(.{15,}?)\s+(Acknowl\w*ments?)\s*$", re.IGNORECASE)),
    ("conclusion", re.compile(r"^(.{15,}?)\s+(Conclusions?)\s*$", re.IGNORECASE)),
    ("discussion", re.compile(r"^(.{15,}?)\s+(Discussions?)\s*$", re.IGNORECASE)),
]


def _try_split_trailing_heading(line: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """双栏PDF提取时,章节标题可能出现在内容行的末尾。

    如 "...faster settling velocities References"
    返回: (content, heading, section_type) 或 (None, None, None)
    """
    stripped = line.strip()
    if not stripped or len(stripped) < 25:
        return None, None, None
    for sec_type, pat in _TRAILING_HEADING_PATTERNS:
        m = pat.match(stripped)
        if m:
            content = m.group(1).strip()
            heading = m.group(2).strip()
            if content and len(content) > 10:
                return content, heading, sec_type
    return None, None, None


class DocumentStructurer:
    """将清洗后文本结构化为 Document。"""

    def __init__(self, config: ProcessingConfig):
        self.cfg = config

    # 双栏PDF提取时散落到正文中的元数据碎片行(不应作为正文内容)
    # 这些碎片特征明确,可安全过滤
    _METADATA_FRAGMENT_PATTERNS = [
        # 邮箱行(含 @xxx.xxx 模式,论文正文中不会出现邮箱)
        re.compile(r"@\w+\.\w+"),
        # 作者通讯碎片行: 以 "(X. Name" 开头的作者标注 (如 "(V. Vet´esi),")
        re.compile(r"^\s*\([A-Z]\.\s*[A-Z]"),
        # Available online 日期行(PDF提取粘连无空格: "Availableonline4April2021")
        re.compile(r"^\s*Available\s*online\s*\d", re.IGNORECASE),
        # Creative Commons 许可证 URL 行
        re.compile(r"creativecommons\.org", re.IGNORECASE),
        # 孤立的 "reserved." 碎片行(版权声明残余)
        re.compile(r"^\s*reserved\.?\s*$", re.IGNORECASE),
        # 孤立URL行: 以 "(http" 开头的许可证链接碎片
        re.compile(r"^\s*\(https?://"),
        # 孤立国家名行(作者机构残余,如 "Hungary.")
        re.compile(r"^\s*(Hungary|China|India|Bangladesh|Vietnam|Korea|Japan|Germany|France|USA|UK)\.?\s*$"),
    ]

    def _is_metadata_fragment(self, line: str) -> bool:
        """判断一行是否为双栏PDF提取时散落的元数据碎片(应过滤)。"""
        stripped = line.strip()
        if not stripped:
            return False
        for pat in self._METADATA_FRAGMENT_PATTERNS:
            if pat.search(stripped):
                return True
        return False

    def _is_meaningless_fragment(self, text: str) -> bool:
        """判断段落是否为无意义碎片(纯符号/纯数字等)。

        原则: 原封不动保留正文内容,只过滤明显的无意义碎片。
        作为 cleaner 行级过滤的兜底,仅过滤极短且无任何语义内容的段落。
        """
        stripped = text.strip()
        if not stripped:
            return True
        # 标题段落保留(以#开头,是原文编号子标题)
        if stripped.startswith("#"):
            return False
        # 长段落(>=10字符)保留(可能有语义内容)
        if len(stripped) >= 10:
            return False
        # 含中文字符的保留(中文内容)
        if re.search(r"[\u4e00-\u9fff]", stripped):
            return False
        # 含字母的保留(可能是化学式/缩写/数据等)
        if re.search(r"[A-Za-z]", stripped):
            return False
        # 含数字的保留(可能是数据值)
        if re.search(r"\d", stripped):
            return False
        # 纯符号/纯标点的短段落视为碎片
        return True

    def structure(self, text: str, source_file: str = "") -> Document:
        doc = Document(source_file=source_file)
        if not text:
            return doc

        lines = text.splitlines()
        # —— 1. 提取标题: 跳过空行/markdown注释/期刊页眉/运行标题,取第一个有效行 ——
        # 标题可能跨越多行(含空行间隔),收集续行作为标题补充
        idx = 0
        # 双栏PDF提取顺序混乱时,摘要内容可能出现在标题之前
        # 标题提取会跳过这些行,但需收集起来后续交给 _assign_pre_section_content 处理
        pre_title_skipped_lines: List[str] = []
        while idx < len(lines):
            ln = lines[idx].strip()
            if not ln or _COMMENT_LINE.match(ln):
                idx += 1
                continue
            break
        if idx < len(lines):
            candidate = lines[idx].strip()
            # 跳过 markdown 标题标记
            if candidate.startswith("#"):
                candidate = re.sub(r"^#+\s*", "", candidate).strip()
            # 剥离期刊名/数据库前缀(PDF 提取时常与标题粘连)
            candidate = _strip_journal_prefix(candidate)
            # 整行都是期刊名(剥离后为空)或是运行标题(含作者+期刊+页码)或是机构行或期刊碎片行
            # 或是摘要内容行/句子碎片行(PDF提取顺序混乱时,摘要可能在标题前)或是作者行
            # 则跳过,继续找标题
            while idx + 1 < len(lines) and (
                not candidate or _is_running_header(candidate)
                or _is_institution_line(candidate) or _is_journal_fragment_line(candidate)
                or _is_abstract_content_line(candidate) or _is_sentence_fragment_line(candidate)
                or _is_author_line(candidate)
            ):
                # 收集被跳过的摘要内容行和句子碎片行(可能是摘要内容)
                # 注意: 期刊碎片/机构行不收集,避免噪声进入摘要
                if candidate and (_is_abstract_content_line(candidate) or _is_sentence_fragment_line(candidate)):
                    pre_title_skipped_lines.append(candidate)
                idx += 1
                candidate = lines[idx].strip()
                if not candidate or _COMMENT_LINE.match(candidate):
                    candidate = ""
                    continue
                if candidate.startswith("#"):
                    candidate = re.sub(r"^#+\s*", "", candidate).strip()
                candidate = _strip_journal_prefix(candidate)
            if candidate and len(candidate) <= 200 and not _classify_heading(candidate):
                # 标题中混入作者信息处理(如 "化学沉淀法固化/稳定化除砷研究进展陈小凤 ,周新涛 ,罗中秋...")
                # 特征: 标题正文后紧跟中文姓名(2-4字)+逗号+中文姓名模式
                # 从右向左查找第一个作者模式,截断标题
                # 中文作者模式: 中文姓名(2-4字) + [,，、ꎬ] + 中文姓名(1-4字,允许被截断的1字名)
                author_match = re.search(
                    r"[\u4e00-\u9fff]{2,4}\s*[，,、ꎬ]\s*[\u4e00-\u9fff]{1,4}\s*[，,、ꎬ]?\s*[\u4e00-\u9fff]{0,4}",
                    candidate,
                )
                if author_match:
                    # 修复: 标题末尾与作者名粘连时(如 "...研究进展陈小凤"),
                    # 正则贪婪匹配会从"展陈小凤"开始,把"展"误归到姓名,
                    # 导致标题被截断为"...研究进"(缺"展")。
                    # 滑动策略: 当匹配起始位置前一个字符仍是中文(说明粘连)时,
                    # 向右滑动直到第一个中文片段长度<=3(常见姓名长度,4字姓名罕见)
                    # 这样会停在"陈小凤"(3字)而非"展陈小凤"(4字)
                    start = author_match.start()
                    while start > 0 and '\u4e00' <= candidate[start - 1] <= '\u9fff':
                        k = start
                        while k < len(candidate) and '\u4e00' <= candidate[k] <= '\u9fff':
                            k += 1
                        first_cn_len = k - start
                        if first_cn_len <= 3:
                            break  # 已是合理的姓名长度(2-3字)
                        start += 1
                    # 截断标题到作者名之前
                    title_part = candidate[:start].strip()
                    # 标题部分必须足够长(>=8字符)才认为是真标题
                    if len(title_part) >= 8:
                        candidate = title_part
                # 中文期刊: 标题末尾粘连作者名+数字编号(如 "...的影响秦玉燕 1，陈壮美 1，吴凤 1，")
                # 特征: 中文姓名(2-4字) + 空格 + 数字(可能带逗号如1,4) + 逗号 + 中文姓名(2-4字) + 空格 + 数字
                # 这种模式在正常标题中不会出现,可安全截断
                author_numbered_match = re.search(
                    r"[\u4e00-\u9fff]{2,4}\s+\d+(?:[,，]\s*\d+)*\s*[,，]\s*[\u4e00-\u9fff]{2,4}\s+\d+",
                    candidate,
                )
                if author_numbered_match:
                    # 修复: 标题末尾与作者名粘连时(如 "...的影响秦玉燕"),
                    # 贪婪正则会把"响秦玉燕"整体当作姓名(4字中文片段),
                    # 导致标题被截断为"...的影"(缺"响")。
                    # 滑动策略: 找到中文片段之后的空格位置,然后回退3字作为姓名(3字姓名更常见)
                    # 如"渣刘守庆 1,4"中,回退3字得到"刘守庆"作为姓名,"渣"留在标题中
                    start = author_numbered_match.start()
                    # 滑动到中文片段结束(前一个字符仍是中文说明粘连)
                    while start > 0 and '\u4e00' <= candidate[start - 1] <= '\u9fff':
                        k = start
                        while k < len(candidate) and '\u4e00' <= candidate[k] <= '\u9fff':
                            k += 1
                        first_cn_len = k - start
                        after_cn = k  # 中文片段之后的位置(应为空格+数字)
                        # 检查 after_cn 之后是否是空格+数字
                        is_space_digit = (after_cn < len(candidate)
                                          and candidate[after_cn] in ' \t'
                                          and after_cn + 1 < len(candidate)
                                          and candidate[after_cn + 1].isdigit())
                        if not is_space_digit:
                            # 中文片段之后不是空格+数字,滑动1字继续
                            start += 1
                            continue
                        # 中文片段之后是空格+数字,确定姓名长度
                        # 优先3字姓名(如"刘守庆"),其次2字姓名(如"秦玉")
                        if first_cn_len >= 3:
                            # 回退3字作为姓名
                            name_start = start + (first_cn_len - 3)
                        else:
                            # first_cn_len == 2,直接作为姓名
                            name_start = start
                        start = name_start
                        break
                    # 截断标题到作者名之前
                    title_part = candidate[:start].strip()
                    # 标题部分必须足够长(>=8字符)才认为是真标题
                    if len(title_part) >= 8:
                        candidate = title_part
                # 中文期刊: 标题末尾粘连作者名+数字编号(括号格式)
                # 如 "...基础研究彭竣1,2),孙伟1),韩海生1),徐龙华3),唐亚峰1,2),岳彤1),张荥斐4),"
                # 特征: 中文姓名(2-4字) + 数字(1-2位,可能带逗号如1,2) + 右括号/逗号, 重复2+次
                # 这种模式在正常标题中不会出现,可安全截断
                author_paren_match = re.search(
                    r"(?:[\u4e00-\u9fff]{2,4}\d+(?:,\d+)*[),，]+){2,}",
                    candidate,
                )
                if author_paren_match:
                    # 滑动策略: 标题末尾与作者名粘连时(如 "...研究彭竣"),
                    # 贪婪正则会把"研究彭竣"整体当作姓名(4字中文片段),
                    # 导致标题被截断为"...基础研"(缺"究")。
                    # 处理: 找到中文片段边界,若长度>=3,则尝试后2字作为姓名切分点
                    # (假设姓名是2字,如"彭竣"); 若保留后2字后紧跟数字则切分成功
                    start = author_paren_match.start()
                    while start > 0 and '\u4e00' <= candidate[start - 1] <= '\u9fff':
                        k = start
                        while k < len(candidate) and '\u4e00' <= candidate[k] <= '\u9fff':
                            k += 1
                        first_cn_len = k - start
                        if first_cn_len <= 2:
                            break  # 已是合理的姓名长度(2字)
                        # first_cn_len >= 3: 可能粘连,尝试后2字作为姓名切分点
                        # 如"究彭竣"(3字)中"彭竣"是姓名,"究"是标题末尾
                        # 如"研究彭竣"(4字)中"彭竣"是姓名,"研究"是标题末尾
                        new_start = start + (first_cn_len - 2)
                        if new_start < len(candidate) and candidate[new_start:new_start + 1].isdigit():
                            start = new_start
                            break
                        # 后2字不是姓名(后跟非数字),尝试后3字作为姓名(3字姓名如"韩海生")
                        if first_cn_len >= 4:
                            new_start = start + (first_cn_len - 3)
                            if new_start < len(candidate) and candidate[new_start:new_start + 1].isdigit():
                                start = new_start
                                break
                        # 都不行,滑动1字继续尝试
                        start += 1
                    # 截断标题到作者名之前
                    title_part = candidate[:start].strip()
                    # 标题部分必须足够长(>=8字符)才认为是真标题
                    if len(title_part) >= 8:
                        candidate = title_part
                # 英文标题中混入作者(如 "Title Andrzej Strugała a, Stanis aw Budzyn")
                # 特征: 标题后紧跟大写名+大写名+逗号
                en_author_match = re.search(
                    r"\s+[A-Z][a-z]+\s+[A-Z][a-z]+\s*[a-d,]",
                    candidate,
                )
                if en_author_match:
                    title_part = candidate[:en_author_match.start()].strip()
                    if len(title_part) >= 8:
                        candidate = title_part
                # 中文期刊: 标题前粘连多个中文姓名+等(无逗号分隔)
                # 如 "蔡晓琳伍敏李泽姣等砷还原菌对二元络合物..." (3个2字名+"等"+标题)
                # 检测: 行首2-4个连续2-3字中文片段(姓名)+必须跟"等",之后才是真标题
                # 注意: 必须有"等"作为分隔符,否则会误伤正常中文标题(如"砷化镓化学机械抛光...")
                cn_name_prefix = re.match(
                    r"^(?:[\u4e00-\u9fff]{2,3}){2,4}等[\u4e00-\u9fff]",
                    candidate,
                )
                if cn_name_prefix:
                    # 跳过开头的2-4个中文姓名片段+"等"
                    m = re.match(r"^((?:[\u4e00-\u9fff]{2,3}){2,4}等)([\u4e00-\u9fff].*)", candidate)
                    if m:
                        potential_title = m.group(2)
                        # 剥离后标题部分必须足够长(>=8字符)才认为是真标题
                        if len(potential_title) >= 8:
                            candidate = potential_title
                # 标题中混入作者信息(中文姓名+上标符号#†‡*§¶)
                # 如 "砷化镓太阳电池的电磁脉冲损伤效应* 黄泽康# 葛行军#† 张洋‡ 张鹏张泽海周扬吕家华"
                # 检测: 上标符号+空格+中文姓名模式,截断标题
                author_superscript_match = re.search(
                    r"[*#†‡§¶]\s+[\u4e00-\u9fff]{2,4}(?:[*#†‡§¶]|\s|$)",
                    candidate,
                )
                if author_superscript_match:
                    title_part = candidate[:author_superscript_match.start()].strip()
                    # 标题部分必须足够长(>=8字符)才认为是真标题
                    if len(title_part) >= 8:
                        # 剥离标题末尾的上标符号
                        title_part = re.sub(r"[\s]*[*#†‡§¶]+$", "", title_part).strip()
                        candidate = title_part
                # 标题末尾的上标符号剥离(如 "砷化镓太阳电池的电磁脉冲损伤效应*" -> 去掉*)
                # 常见上标符号: * # † ‡ § ¶(通讯作者/同等贡献标记)
                # ∗(U+2217 ASTERISK OPERATOR)是PDF中常见的上标星号变体
                candidate = re.sub(r"[\s]*[*#†‡§¶∗]+$", "", candidate).strip()
                # 标题末尾的单个孤立符号(如 "砷化镓太阳电池的电磁脉冲损伤效应*")
                candidate = re.sub(r"[\s]*[*#†‡§¶∗]$", "", candidate).strip()
                doc.title = candidate
                idx += 1
                # 尝试收集标题续行(标题可能跨越多行,行间可能有空行)
                title_extra: List[str] = []
                empty_count = 0
                org_skip_count = 0  # 跳过的机构行计数
                while idx < len(lines) and len(title_extra) < 4:
                    ln = lines[idx].strip()
                    if not ln:
                        # 允许跳过空行继续收集标题续行(最多跳过1个空行)
                        if empty_count < 1:
                            empty_count += 1
                            idx += 1
                            continue
                        break
                    empty_count = 0
                    # 遇到章节标题则停止
                    if _classify_heading(ln):
                        break
                    # 作者行特征: 含逗号分隔的人名
                    # 注意: 标题续行可能含逗号(如 "...soils, and related..."),
                    # 仅当行看起来像作者列表时才停止
                    if re.search(r"[,，ꎬ、]", ln):
                        # 中文人名: 2-4字+逗号+1-4字(允许被截断的1字名,如"郑")
                        # 扩展分隔符识别: 半角, 全角， U+4E2C(ꎬ) 以及顿号、
                        if re.search(r"[\u4e00-\u9fff]{2,4}\s*[，,ꎬ、]\s*[\u4e00-\u9fff]{1,4}", ln):
                            break
                        # 英文作者列表: 含2+个逗号
                        if ln.count(",") >= 2:
                            break
                        # 短行(<=60)且以"Firstname Lastname,"开头 (2个作者)
                        if len(ln) <= 60 and re.match(r"^[A-Z][a-z]+\s+[A-Z][a-z]+,", ln):
                            break
                        # 其他含逗号的行视为标题续行,继续收集
                    # 作者行特征: 中文字符后跟数字(机构编号,如 "屈文开1杨应宝1.2")
                    if re.search(r"[\u4e00-\u9fa5]\d", ln):
                        break
                    # 上标编号碎片: 短行(<=15字符),仅含字母+逗号+上标符号(⁎*†‡)+空格
                    # 如 "a,⁎ b b" "a,c a" (双栏散落的作者上标编号)
                    if len(ln) <= 15 and re.match(r"^[a-z],?[⁎*†‡a-z,\s]+$", ln) and not re.search(r"[。.]", ln):
                        break
                    # 机构行特征: 含机构关键词,或括号内含中文地址/机构名
                    # 注意: 化学式中的括号(如 "As(Ⅴ)" "Fe(III)" "Ca(OH)2")不是机构行
                    # 只有括号内含中文,或同时含机构关键词时才认为是机构行
                    has_org_keyword = re.search(r"University|Laboratory|Institute|College|Department|Academy|Ministry|Bureau", ln, re.IGNORECASE) or \
                        re.search(r"大学|学院|公司|研究院|研究所|实验室|厂|中心|有限责任公司|集团|股份", ln)
                    # 检查括号内是否含中文(机构名常含中文,如 "(1.吕梁学院...")
                    paren_has_chinese = re.search(r"[\(（][^)）]*[\u4e00-\u9fff][^()（）]*[\)）]", ln)
                    # 机构碎片行: 短行(<=15字符)的地名/邮编碎片(如 "辽宁大连" "116600ꎻ3.")
                    is_org_fragment = (
                        len(ln) <= 15 and (
                            re.match(r"^[\u4e00-\u9fff]{2,6}$", ln)  # 纯中文短行(地名)
                            or re.match(r"^\d{4,}", ln)  # 以数字开头(邮编等)
                        )
                    )
                    if has_org_keyword or paren_has_chinese or is_org_fragment:
                        # 允许跳过最多3行机构行/碎片行(双栏PDF提取顺序混乱时机构信息可能夹在标题中间)
                        if org_skip_count < 3:
                            org_skip_count += 1
                            idx += 1
                            continue
                        break
                    # 邮箱特征
                    if "@" in ln:
                        break
                    # 中文姓名特征: 短行,中文字符间含空格(如 "李 骥")
                    # PDF 提取常把姓名按姓+名拆分,标题续行不会出现此模式
                    if re.match(r"^[\u4e00-\u9fa5]{1,2}\s+[\u4e00-\u9fa5]{1,2}$", ln) and len(ln) <= 8:
                        break
                    # 中文作者行: 多个中文姓名+上标符号(#†‡*)+空格分隔
                    # 如 "黄泽康# 葛行军#† 张洋‡ 张鹏张泽海周扬吕家华"
                    # 如 "陈 枫 王玉仁" (姓名间有空格)
                    # 特征: 短行(<=60), 全中文+空格+上标符号, 无句号
                    if (len(ln) <= 60 and not re.search(r"[。.]", ln)
                            and re.search(r"[\u4e00-\u9fff]", ln)
                            and not re.search(r"[a-zA-Z]", ln)):
                        # 进一步确认: 行中主要是中文姓名+空格+上标符号
                        non_name_chars = re.sub(r"[\u4e00-\u9fff]|[\s#†‡*§¶]", "", ln)
                        if len(non_name_chars) <= 2:
                            # 检测: 中文片段(1-3字)之间必须有分隔符(空格/上标)
                            # 避免误判连续中文文本(如标题续行"冶炼含砷废水影响研究")为作者行
                            segments = re.split(r"[\s#†‡*§¶]+", ln)
                            cn_segments = [s for s in segments if s and re.match(r"^[\u4e00-\u9fff]{1,3}$", s)]
                            if len(cn_segments) >= 2:
                                break
                    # 中文作者行: 中文姓名+上标符号(无空格分隔)
                    # 如 "黄泽康#葛行军#†张洋‡" (姓名直接连着上标符号)
                    if (len(ln) <= 60 and not re.search(r"[。.]", ln)
                            and re.search(r"[\u4e00-\u9fff]{2,3}[#†‡*§¶]", ln)):
                        cn_names = re.findall(r"[\u4e00-\u9fff]{2,3}[*#†‡§¶]", ln)
                        if len(cn_names) >= 2:
                            break
                    # 运行标题/期刊页眉残余
                    if _is_running_header(ln):
                        break
                    # 期刊引用格式: "[J]." / "[J]," 开头,说明已到期刊信息区
                    if re.match(r"^\s*\[J\][.,，]", ln, re.IGNORECASE):
                        break
                    # 过长的行可能是正文
                    if len(ln) > 120:
                        break
                    title_extra.append(ln)
                    idx += 1
                if title_extra:
                    # 剥离标题续行末尾粘连的中文期刊名
                    # 如 "中砷的还原释放作用及其机制 安全与环境学报" -> "中砷的还原释放作用及其机制"
                    # 期刊名特征: 以"学报"/"通报"/"杂志"/"月报"结尾,前面是2-8个中文字符
                    cleaned_extra = []
                    for eln in title_extra:
                        stripped_journal = re.sub(
                            r"\s+[\u4e00-\u9fff]{2,8}(学报|通报|杂志|月报|研究|科学)$",
                            "",
                            eln,
                        )
                        cleaned_extra.append(stripped_journal)
                    doc.title = doc.title + " " + " ".join(cleaned_extra)

        # —— 2. 作者行: 标题后紧跟的一行,通常含逗号分隔的人名或机构 ——
        # 根据配置决定是否提取作者
        if self.cfg.keep_authors:
            while idx < len(lines):
                ln = lines[idx].strip()
                if not ln or _COMMENT_LINE.match(ln):
                    idx += 1
                    continue
                break
            if idx < len(lines):
                cand = lines[idx].strip()
                if cand and len(cand) <= 300 and not _classify_heading(cand):
                    # 启发式: 含逗号分隔,或为较短的中文名字行
                    if re.search(r"[,，]", cand) or (
                        len(cand) < 80 and re.search(r"[\u4e00-\u9fa5]{2,4}", cand)
                    ):
                        doc.authors = cand
                        idx += 1
        else:
            # 不保留作者: 跳过标题后紧跟的作者/机构行,
            # 持续跳过直到遇到摘要/关键词/章节标题或明显正文
            while idx < len(lines):
                ln = lines[idx].strip()
                if not ln or _COMMENT_LINE.match(ln):
                    idx += 1
                    continue
                # 遇到章节标题或摘要/关键词则停止跳过
                if _classify_heading(ln):
                    break
                # 遇到"摘要"开头(可能没有独立标题行,冒号可选)则停止
                # 注意: 冒号可选,兼容 "摘要：内容" 和 "摘 要 内容" 两种形式
                # 也兼容 "[摘要]" 方括号格式
                if re.match(r"^\s*\[?\s*摘\s*要\s*\]?\s*[:：]?\s*\S", ln):
                    break
                # 遇到"Abstract:"或"Abstract 内容"开头则停止
                if re.match(r"^\s*abstract\s*[:：]?\s*\S", ln, re.IGNORECASE):
                    break
                # 遇到"关键词"开头则停止
                if re.match(r"^\s*关\s*键\s*词\s*[:：]?\s*\S", ln):
                    break
                # 遇到明显正文(长行且含句号)则停止
                if len(ln) > 80 and re.search(r"[。.]", ln):
                    break
                # 中文摘要行特征: 长度>=40的中文行,且不是作者/机构行
                # (避免把中文摘要误判为作者/机构行跳过)
                # 注意: 作者行通常含上标符号+中文姓名,机构行含括号
                if (len(ln) >= 40 and re.search(r"[\u4e00-\u9fff]", ln)
                        and not re.search(r"[\(（].*(?:大学|学院|公司|研究院|研究所|实验室|中心|部|局)[\)）]", ln)
                        and not re.search(r"[\u4e00-\u9fff]{2,4}[*#†‡§¶]\s*[\u4e00-\u9fff]{2,4}", ln)):
                    # 进一步: 含中文句号或"中文逗号(+空格)+中文"的行,认为是正文
                    if re.search(r"[。.]|[\u4e00-\u9fff][,，]\s*[\u4e00-\u9fff]", ln):
                        break
                # 遇到"要 ]"或"要:"开头的行(摘字丢失的fallback)则停止
                # PDF提取时"摘要:"可能变成"要:"或"要 ]"(摘字丢失)
                if re.match(r"^\s*要\s*[\]】\)[:：]\s*\S", ln):
                    break
                # 遇到"[关键词"开头的行(关键词前有"[")则停止
                if re.match(r"^\s*\[\s*关\s*键\s*词", ln):
                    break
                # 启发式判断作者/机构行
                # 注意: 摘要内容可能含英文逗号(如化学式"G a A , 材料")或括号(如"(借助某些物理测试于段)"),
                # 不能仅凭逗号/括号判断。需结合行长度、姓名模式、机构关键词等综合判断。
                is_author_inst = False
                # 1. 以中文姓名+逗号开头(如"陶志超,周新涛,罗中秋,陈小凤,郝旭涛,陈卓")
                if re.match(r"^[\u4e00-\u9fff]{2,4}[，,]", ln):
                    is_author_inst = True
                # 2. 短行(<=30字符)+含中文+无句号: 可能是作者行(如"陈 枫 王玉仁"、"戴永年 *")
                elif len(ln) <= 30 and re.search(r"[\u4e00-\u9fff]", ln) and not re.search(r"[。.]", ln):
                    is_author_inst = True
                # 3. 含括号的短行(<=30字符): 可能是机构行(如"(真空冶金研究所 )")
                elif len(ln) <= 30 and re.search(r"[\(（].*[\)）]", ln):
                    is_author_inst = True
                # 4. 含机构关键词的行(不论长度)
                elif re.search(r"University|Laboratory|Institute|College|Department|Academy", ln, re.IGNORECASE) or \
                     re.search(r"大学|学院|公司|研究院|研究所|实验室|中心|局", ln):
                    is_author_inst = True
                if is_author_inst:
                    idx += 1
                    continue
                break

        # —— 3. 按章节切分剩余文本 ——
        # 收集段落直到遇到章节标题
        current_section: Optional[Section] = None
        buffer: List[str] = []
        # 用于把摘要/关键词单独存到 doc 顶层
        pre_section_buffer: List[str] = []

        def flush_buffer_to_section(sec: Optional[Section], buf: List[str]) -> None:
            if not buf:
                return
            para_text = "\n".join(b for b in buf if b).strip()
            if para_text:
                if sec is None:
                    pre_section_buffer.append(para_text)
                else:
                    sec.add_paragraph(para_text)

        for j in range(idx, len(lines)):
            line = lines[j]
            stripped = line.strip()
            if not stripped:
                # 段落分隔: 把当前 buffer 收尾
                flush_buffer_to_section(current_section, buffer)
                buffer = []
                continue

            sec_type = _classify_heading(stripped)
            is_sub, lvl = _is_subheading(stripped)
            # 如果_is_subheading识别成功,用归一化后的标题
            # (修复PDF提取导致的编号丢失/特殊字符,如". 实验原料"->"1. 实验原料")
            if is_sub:
                normalized = stripped.replace("\U001001b0", ".")
                m_dot_only = re.match(r"^[.．]\s*([\u4e00-\u9fa5].*)$", normalized)
                if m_dot_only:
                    normalized = "1. " + m_dot_only.group(1)
                stripped = normalized

            # 双栏PDF提取时,章节标题可能与内容混在同一行
            # 如 "1. Introduction natural mechanisms..." -> 分割为标题+内容
            split_heading: Optional[str] = None
            split_content: Optional[str] = None
            if sec_type is None:
                split_heading, split_content, split_sec_type = _try_split_merged_heading(stripped)
                if split_heading and split_sec_type:
                    # 分割成功: 将标题部分作为章节标题,内容部分暂存
                    sec_type = split_sec_type
                    stripped = split_heading
                    # 标记有额外内容需要加入新章节的buffer
                    split_extra = split_content
                else:
                    split_extra = None
            else:
                split_extra = None

            # 优先级 1: 带小数点的编号子标题(如 3.1 / 4.2)始终视为子标题,
            # 即便它同时匹配了某个章节类型,也归入当前章节,避免结构断裂
            if is_sub and lvl >= 2 and current_section is not None:
                flush_buffer_to_section(current_section, buffer)
                buffer = []
                current_section.add_paragraph(f"### {stripped}")
                continue

            # 优先级 2: 识别为已知章节类型,开新主章节
            # 注意: 若当前已在同类型章节中,不重复创建(避免图表标签"Results"等误判)
            # 例外: 带编号的 level 1 标题(如 "3 效果分析")即使类型相同也开新章节,
            #       因为不同编号的章节是独立的逻辑分段
            if sec_type and (current_section is None or current_section.section_type != sec_type
                             or (is_sub and lvl == 1)):
                # 遇到新章节,先把旧缓冲落盘
                if current_section is not None:
                    flush_buffer_to_section(current_section, buffer)
                    self._finalize_section(doc, current_section)
                else:
                    pre_section_buffer.extend(buffer)
                buffer = []
                current_section = Section(
                    heading=stripped,
                    section_type=sec_type,
                    level=1,
                )
                # 双栏分割: 标题后的内容作为新章节的第一段
                if split_extra:
                    buffer.append(split_extra)
                continue

            # 优先级 3: level 1 的编号标题但未识别为章节类型,开新主章节
            # (避免正文内容被缓冲到被drop的章节中导致丢失)
            if is_sub and lvl == 1:
                if current_section is not None:
                    flush_buffer_to_section(current_section, buffer)
                    self._finalize_section(doc, current_section)
                else:
                    pre_section_buffer.extend(buffer)
                buffer = []
                current_section = Section(
                    heading=stripped,
                    section_type="body",
                    level=1,
                )
                continue

            # 优先级 4: level 2+ 的编号子标题,归入当前章节
            if is_sub and current_section is not None:
                flush_buffer_to_section(current_section, buffer)
                buffer = []
                current_section.add_paragraph(f"### {stripped}")
                continue

            # 优先级 5: 双栏PDF提取时,章节标题可能出现在内容行的末尾
            # 如 "...faster settling velocities References" -> 内容归当前章节, References开新章节
            trailing_content, trailing_heading, trailing_sec_type = _try_split_trailing_heading(stripped)
            if trailing_heading and trailing_sec_type:
                # 先把内容部分加入当前章节buffer
                if current_section is not None:
                    buffer.append(trailing_content)
                    flush_buffer_to_section(current_section, buffer)
                    self._finalize_section(doc, current_section)
                else:
                    buffer.append(trailing_content)
                    pre_section_buffer.extend(buffer)
                buffer = []
                current_section = Section(
                    heading=trailing_heading,
                    section_type=trailing_sec_type,
                    level=1,
                )
                continue

            # 过滤双栏PDF提取时散落到正文中的元数据碎片行
            # (邮箱/作者通讯碎片/Availableonline/Creative Commons URL等)
            if self._is_metadata_fragment(stripped):
                continue

            # 优先级 6: 无编号纯中文标题(双栏PDF提取后的独立短行)
            # 如 "含砷中间物料的来源"、"含砷物料的处理及利用现状"
            # 特征: 短行+全中文+无标点+前后空行+非元信息
            if _is_unnumbered_cn_heading(lines, j, stripped):
                if current_section is not None:
                    flush_buffer_to_section(current_section, buffer)
                    self._finalize_section(doc, current_section)
                else:
                    pre_section_buffer.extend(buffer)
                buffer = []
                current_section = Section(
                    heading=stripped,
                    section_type="body",
                    level=1,
                )
                continue

            buffer.append(stripped)

        # 收尾
        flush_buffer_to_section(current_section, buffer)
        if current_section is not None:
            self._finalize_section(doc, current_section)

        # —— 4. 处理章节前的内容(摘要/关键词可能未带标题直接出现) ——
        # 双栏PDF提取顺序混乱时,摘要内容可能出现在标题之前,被标题提取逻辑跳过
        # 把收集的摘要内容行prepend到pre_section_buffer开头,交给 _assign_pre_section_content 处理
        if pre_title_skipped_lines:
            pre_section_buffer = pre_title_skipped_lines + pre_section_buffer
        if pre_section_buffer:
            self._assign_pre_section_content(doc, pre_section_buffer)

        return doc

    # ---------- 辅助 ----------
    def _finalize_section(self, doc: Document, section: Section) -> None:
        """根据配置决定是否保留该章节,并填充 doc 顶层字段。"""
        # 摘要提取到顶层(摘要默认保留)
        if section.section_type == "abstract":
            abstract_text = section.text
            # 清理摘要中的元信息/版权声明/关键词标签/下标碎片
            abstract_text = self._clean_abstract_metadata(abstract_text)
            abstract_text = self._clean_abstract_tail(abstract_text)
            abstract_text = self._clean_abstract_keyword_labels(abstract_text)
            doc.abstract = abstract_text
        # 关键词: 仅当不在 drop_sections 时才提取到顶层
        elif section.section_type == "keywords" and "keywords" not in self.cfg.drop_sections:
            kw_text = section.text
            # 关键词章节内容过长时,可能包含了引言内容
            # (PDF提取时"引言"标题丢失,导致引言内容被错误归入keywords section)
            # 检测并分离出引言内容,创建introduction section保留它
            if len(kw_text) > 200:
                kw_only, intro_text = self._split_keywords_from_intro(kw_text)
                if intro_text:
                    doc.keywords = kw_only
                    # 创建引言章节,保留引言内容
                    intro_section = Section(
                        heading="引言",
                        section_type="introduction",
                        level=1,
                    )
                    intro_section.add_paragraph(intro_text)
                    # 段落级碎片兜底过滤
                    intro_section.paragraphs = [
                        p for p in intro_section.paragraphs
                        if not self._is_meaningless_fragment(p.text)
                    ]
                    doc.sections.append(intro_section)
                    return  # 不再把原keywords section添加到doc.sections
            doc.keywords = kw_text
        # 参考文献由 keep_references 显式控制(默认去除)
        if section.section_type == "references" and not self.cfg.keep_references:
            return
        # 配置过滤
        if section.section_type in self.cfg.drop_sections:
            return
        # 段落级碎片兜底过滤: 过滤逃过cleaner行级过滤的短碎片
        # (流程图节点/表格表头/图表数据残留等)
        section.paragraphs = [
            p for p in section.paragraphs
            if not self._is_meaningless_fragment(p.text)
        ]
        # references 默认保留但标记
        doc.sections.append(section)

    def _split_keywords_from_intro(self, text: str) -> Tuple[str, str]:
        """从 keywords section 内容中分离关键词和引言内容。

        当 PDF 提取时"引言"标题丢失,引言内容会被错误归入 keywords section。
        关键词行通常是分号分隔的短词列表,不含句号。
        引言内容是完整的句子,通常含句号或较长。

        分离策略:
          1. 第一行以"关键词:"开头或有多个分号 → 关键词行
          2. 关键词行以分号结尾 → 下一行可能是关键词续行(短且不含句号)
          3. 关键词行不以分号结尾 → 关键词列表已完成,后续都是引言
          4. 非关键词行 → 引言内容

        返回: (关键词文本, 引言内容)
        """
        lines = text.splitlines()
        if not lines:
            return text, ""

        kw_lines: List[str] = []
        intro_lines: List[str] = []
        kw_complete = False  # 关键词列表是否已完成

        for i, ln in enumerate(lines):
            stripped = ln.strip()

            if not stripped:
                # 空行: 如果已有关键词行,后续是引言
                if kw_lines:
                    kw_complete = True
                intro_lines.append(ln)
                continue

            if not kw_complete:
                is_kw_label = bool(re.match(
                    r'^(关\s*键\s*词|Key\s*words?|索引词)', stripped, re.IGNORECASE))
                has_semicolon = ';' in stripped or '；' in stripped
                has_period = '。' in stripped

                # 关键词行: 以"关键词:"开头,或含分号且不含句号
                if is_kw_label or (has_semicolon and not has_period):
                    kw_lines.append(ln)
                    # 如果不以分号结尾,关键词列表可能已完成
                    if not stripped.rstrip().endswith((';', '；')):
                        kw_complete = True
                    continue
                # 关键词续行: 短(<15字符)且不含句号(前一行以分号结尾的情况)
                elif len(stripped) < 15 and not has_period and kw_lines:
                    prev_stripped = kw_lines[-1].strip()
                    if prev_stripped.endswith((';', '；')):
                        kw_lines.append(ln)
                        kw_complete = True
                        continue
                # 非关键词行,关键词列表已完成
                kw_complete = True
                intro_lines.append(ln)
            else:
                intro_lines.append(ln)

        kw_text = '\n'.join(kw_lines).strip()
        intro_text = '\n'.join(intro_lines).strip()

        # 只有当引言内容足够长时才分离
        if len(intro_text) < 50:
            return text, ""

        return kw_text, intro_text

    def _clean_abstract_metadata(self, text: str) -> str:
        """清理摘要中双栏PDF混合导致的元信息前缀/行。

        双栏Elsevier论文PDF提取时,article info(左栏)和abstract(右栏)内容混合。
        如 "Articlehistory: As-containing..." 应清理为 "As-containing..."

        同时清理摘要开头的元信息行:
          - 英文作者列表行(多个Firstname Lastname+数字编号)
          - 机构/地址碎片行
          - Cite as / Published online / Received 等元信息行
          - *Corresponding author 行
          - 基金信息行
          - 期刊页脚行(如 "CHIP | VOL 4 | WINTER 2025")
        """
        # 移除行首的元信息前缀(双栏混合导致的前缀)
        # 如 "Articlehistory: " / "Received22April2023 " / "Availableonline19August2023 "
        prefixes = [
            r"^\s*Article\s*history\s*[:：]?\s*",
            r"^\s*Received\s*\d+\s*\w+\s*\d{4}\s*",
            r"^\s*Revised\s*\d+\s*\w+\s*\d{4}\s*",
            r"^\s*Accepted\s*\d+\s*\w+\s*\d{4}\s*",
            r"^\s*Available\s*online\s*\d+\s*\w+\s*\d{4}\s*",
        ]
        lines = text.splitlines()
        cleaned_lines = []
        for ln in lines:
            for pat in prefixes:
                ln = re.sub(pat, "", ln, flags=re.IGNORECASE)
            cleaned_lines.append(ln)
        text = "\n".join(cleaned_lines).strip()

        # 清理摘要开头的元信息行(作者列表/机构/Cite as/Published online等)
        text = self._clean_abstract_leading_metadata(text)
        # 清理摘要中间嵌入的作者/机构信息(如PUBLIC SUMMARY后跟作者列表的情况)
        text = self._clean_abstract_embedded_metadata(text)
        return text

    def _clean_abstract_embedded_metadata(self, text: str) -> str:
        """清理摘要中间嵌入的作者/机构/元信息行。

        适用场景: 某些期刊(如The Innovation)的PUBLIC SUMMARY后跟作者列表和机构信息,
        再跟实际摘要正文。本方法在摘要文本中找到第一段作者/机构信息,
        截断保留其前的内容(通常是真正的摘要)。

        如:
          ◼ bullet point 1
          ◼ bullet point 2
          Jianchao Li, 1,5 Penghui Li, 2,5 ...  <- 作者列表(截断点)
          1 School of Materials Science...       <- 机构
          Electrochromism encompasses...         <- 实际摘要正文(被丢弃)
        截断后保留: ◼ bullet point 1 / ◼ bullet point 2
        """
        lines = text.splitlines()
        if len(lines) < 3:
            return text
        # 找第一段连续的元信息行(作者列表/机构/Received/Citation等)
        # 元信息行前面必须有非元信息内容(否则用_clean_abstract_leading_metadata处理)
        first_meta_idx = -1
        for i, ln in enumerate(lines):
            stripped = ln.strip()
            if not stripped:
                continue
            is_meta = (
                self._is_abstract_author_list_line(stripped)
                or self._is_abstract_affiliation_line(stripped)
                or self._is_abstract_metadata_info_line(stripped)
            )
            if is_meta and i > 0:
                # 确保前面有非空行(不是开头)
                has_content_before = any(lines[j].strip() for j in range(i))
                if has_content_before:
                    first_meta_idx = i
                    break
        if first_meta_idx > 0:
            # 截断: 保留元信息行之前的内容
            kept = "\n".join(lines[:first_meta_idx]).strip()
            if kept and len(kept) >= 30:
                return kept
        return text

    def _is_abstract_author_list_line(self, line: str) -> bool:
        """检测是否为英文作者列表行(多个作者名+数字编号+逗号分隔)。"""
        stripped = line.strip()
        if not stripped or len(stripped) > 250:
            return False
        # 含2+个 "Firstname Lastname" 模式(后跟数字编号/逗号/上标符号)
        # 如 "Zechen Guo1,2,3 , Daxiong Sun1,2,3, Peisheng Huang4,2,"
        author_matches = re.findall(
            r"[A-Z][a-z]+\s+[A-Z][a-z]+(?:\d+(?:[,，]\d+)*)?",
            stripped,
        )
        if len(author_matches) >= 2:
            return True
        # 末尾含 "&" 的作者列表行: "Youpeng Zhong1,2,3,5,* & Dapeng Yu1,2,3,5"
        if "&" in stripped:
            if len(re.findall(r"[A-Z][a-z]+\s+[A-Z][a-z]+", stripped)) >= 2:
                return True
        return False

    def _is_abstract_affiliation_line(self, line: str) -> bool:
        """检测是否为机构/地址碎片行(摘要开头的元信息)。"""
        stripped = line.strip()
        if not stripped or len(stripped) > 150:
            return False
        # 含机构关键词且不是完整句子
        if re.search(r"Science\s+and\s+Technology|University|Institute|Laboratory|"
                     r"College|School\s+of|Department|Academy|Ministry|Bureau|"
                     r"Faculty|Center|Hospital", stripped, re.IGNORECASE):
            # 排除完整句子(以句号结尾且长度>=80)
            if not (stripped.endswith(".") and len(stripped) >= 80):
                return True
        # 含地址特征(城市/国家+邮编)
        if re.search(r"China\s+\d{5,}|USA\s+\d{5,}|Beijing|Shanghai|Shenzhen|"
                     r"Krakow|Poland|Hungary|Germany|France|Japan|Korea",
                     stripped, re.IGNORECASE):
            if len(stripped) <= 100 and not stripped.endswith("."):
                return True
        # 以小写字母开头的机构续行(含机构/地址关键词)
        if re.match(r"^[a-z]", stripped) and len(stripped) <= 120:
            if re.search(r"Science|Technology|University|Institute|Laboratory|"
                         r"College|School|Department|Academy|China|Physics|"
                         r"Electronic|Engineering|Quantum|Faculty", stripped, re.IGNORECASE):
                return True
        return False

    def _is_abstract_metadata_info_line(self, line: str) -> bool:
        """检测是否为元信息行(Cite as/Published online/Received/基金/DOI等)。"""
        stripped = line.strip()
        if not stripped:
            return False
        # Cite as 行
        if re.match(r"^\s*Cite\s*as\s*[:：]", stripped, re.IGNORECASE):
            return True
        # Published online / Received / Accepted / Revised 行
        if re.match(r"^\s*(Published\s+online|Received|Accepted|Revised|"
                    r"Available\s+online)\s*[:：]", stripped, re.IGNORECASE):
            return True
        # 期刊页脚 "CHIP | VOL 4 | WINTER 2025"
        if re.match(r"^\s*[A-Z]+\s*\|\s*VOL\s*\d+\s*\|", stripped):
            return True
        if re.search(r"\bVOL\s*\d+\s*\|.*\b\d{4}\b", stripped):
            return True
        # *Corresponding author 行
        if re.match(r"^\s*\*?\s*Corresponding\s+author", stripped, re.IGNORECASE):
            return True
        # 基金信息行
        if re.match(r"^\s*(Foundation\s+items|Project\s+supported|Funding|Grants?|"
                    r"Fund\s+project)\s*[:：]", stripped, re.IGNORECASE):
            return True
        # DOI 行
        if re.match(r"^\s*DOI\s*[:：]?\s*10\.", stripped, re.IGNORECASE):
            return True
        # 期刊引用格式行: 含"Chip 4, 100146 (2025)"等卷号+页码
        if re.search(r"\w+\s+\d+,\s*\d+\s*\(\d{4}\)\s*\.?\s*$", stripped):
            return True
        return False

    def _clean_abstract_leading_metadata(self, text: str) -> str:
        """清理摘要开头的元信息行(作者列表/机构/Cite as/Published online等)。

        英文期刊PDF提取时,摘要区域前常有作者列表/机构信息/Cite as/Published online
        等混入摘要。本方法识别并移除这些前置元信息,保留实际摘要内容。
        """
        lines = text.splitlines()
        if len(lines) < 2:
            return text

        # 找到第一个"实际摘要行"的位置
        # 实际摘要行特征:
        #   - 不是作者列表行(多个英文作者名+数字编号)
        #   - 不是机构/地址行
        #   - 不是 Cite as / Published online / Received 等元信息行
        #   - 不是 *Corresponding author 行
        #   - 不是基金信息行
        #   - 不是元信息续行(前一行是Cite as等元信息,本行以小写开头)
        first_abstract_idx = -1
        prev_was_metadata = False
        prev_metadata_no_period = False

        for i, ln in enumerate(lines):
            stripped = ln.strip()
            if not stripped:
                continue

            # 检测元信息行
            is_metadata = (
                self._is_abstract_author_list_line(stripped)
                or self._is_abstract_affiliation_line(stripped)
                or self._is_abstract_metadata_info_line(stripped)
            )

            # 检测元信息续行(前一行是元信息且未以句号结尾,当前行以小写开头)
            # 如 "Cite as: Guo, Z. et al. A C-band cryogenic gallium arsenide..."
            # 续行 "quantum applications. Chip 4, 100146 (2025)."
            is_continuation = (
                prev_was_metadata and prev_metadata_no_period
                and re.match(r"^[a-z]", stripped)
                and len(stripped) <= 150
            )

            if is_metadata or is_continuation:
                prev_was_metadata = True
                prev_metadata_no_period = not re.search(r"[.。](?:\s|$)", stripped)
                continue
            else:
                first_abstract_idx = i
                break

        if first_abstract_idx > 0:
            return "\n".join(lines[first_abstract_idx:]).strip()
        return text

    def _strip_highlights_prefix(self, text: str) -> str:
        """移除段落开头的Highlights(bullet列表)。

        期刊论文的Highlights通常以"•"开头,如:
        "• A Cu In NP s/CF electrode was prepared
         by a combined process of electrodepo-
         sition and H2 annealing.
         • High-mobile As(III) was electrochemi-
         cally converted to be less-toxic As(0)."

        本方法识别开头的bullet列表(>=2个"•"开头行),移除整个Highlights块,
        保留后面的摘要正文。
        """
        lines = text.splitlines()
        if not lines:
            return text

        bullet_count = 0
        last_bullet_end = -1  # 最后一个bullet续行的索引
        in_bullet = False

        for i, ln in enumerate(lines):
            stripped = ln.strip()
            if not stripped:
                # 空行: bullet块结束
                if in_bullet and bullet_count >= 2:
                    break
                continue
            # bullet行: 以"•"或"·"开头
            if stripped.startswith("•") or stripped.startswith("·") or stripped.startswith("▪"):
                bullet_count += 1
                in_bullet = True
                last_bullet_end = i
                continue
            # bullet续行: 在bullet块内,以小写字母开头或短行(非新段落)
            if in_bullet:
                if (re.match(r"^[a-z]", stripped) and len(stripped) <= 120) or len(stripped) <= 80:
                    last_bullet_end = i
                    continue
                else:
                    # 非bullet续行: bullet块已结束
                    break
            else:
                # 还没进入bullet块,且不是bullet行,停止
                break

        # 至少有2个bullet才认为是Highlights
        if bullet_count >= 2 and last_bullet_end >= 0:
            return "\n".join(lines[last_bullet_end + 1:]).strip()
        return text

    def _clean_abstract_tail(self, text: str) -> str:
        """清理摘要末尾的版权声明和元信息残留。

        双栏PDF提取时,版权声明可能混入摘要末尾,如:
        "2023TheKoreanSocietyofIndustrialandEngineeringChemistry.PublishedbyElsevierB.V.Allrights"
        "© 2023 Elsevier B.V. All rights reserved."
        "PublishedbyElsevierB.V.Allrightsreserved."

        同时处理期刊引用信息残留:
        "炼部分 ), 2026(1): 1-8. DOI: 10.20237/j.issn.1007-7545.2026.01.001."
        """
        # 版权声明截断标记(在摘要文本中搜索,匹配则截断)
        tail_markers = [
            # "2023TheKoreanSociety..." / "2024 Elsevier..." 等年份开头的版权声明
            r"\n\s*\d{4}\s*The\s*Korean\s*Society",
            r"\n\s*\d{4}\s*Elsevier",
            r"\n\s*©\s*\d{4}",
            # "PublishedbyElsevier" / "Published by Elsevier"
            r"\n\s*Published\s*by\s*Elsevier",
            r"\n\s*Published\s*by\s*\d{4}",
            # "Allrightsreserved" / "All rights reserved"
            r"\n\s*All\s*rights\s*reserved",
            # 同行内的版权声明(无换行前缀,直接跟在摘要正文后)
            r"\d{4}\s*The\s*Korean\s*Society\s+of\s+Industrial",
            r"Published\s*by\s*Elsevier\s*B\.?\s*V\.?",
            r"All\s*rights\s*reserved",
            # 期刊ISSN行: "1226-086X/2023TheKoreanSociety..."
            r"\d{4}-\d{4}[A-Z/]\d{4}\s*The\s*Korean\s*Society",
            # DOI 行(独立行或同行): "DOI: 10.xxx/yyy" / "doi: 10.xxx"
            r"\n\s*DOI\s*[:：]\s*10\.",
            r"DOI\s*[:：]\s*10\.\S+",
            # 期刊引用格式: "炼部分 ), 2026(1): 1-8." / "Metallurgy, 2026(1): 1-8."
            # 特征: 中文/英文期刊名残留 + "), " + 年份(期号): 页码
            r"\n\s*[\u4e00-\u9fffA-Za-z]+\s*\)\s*,\s*\d{4}\s*[（(]\s*\d+\s*[)）]\s*[:：]",
            r"[\u4e00-\u9fffA-Za-z]+\s*\)\s*,\s*\d{4}\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+\s*-\s*\d+",
            # 通用年份+期号+页码格式: "2026(1): 1-8" (独立行或同行)
            r"\n\s*\d{4}\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+\s*-\s*\d+",
            # 期刊名+年份+期号残留: "有色金属(冶炼部分), 2026(1):"
            r"\n\s*[\u4e00-\u9fff]+\s*[（(]\s*[\u4e00-\u9fff]+\s*[)）]\s*,\s*\d{4}",
            # 期刊页脚: "CHIP | VOL 4 | WINTER 2025" (英文期刊栏目名+卷号+季节年份)
            r"\n\s*[A-Z]+\s*\|\s*VOL\s*\d+\s*\|",
            # 期刊引用: "Chip 4, 100146 (2025)" 含卷号+页码+年份
            r"\n\s*\w+\s+\d+,\s*\d+\s*\(\d{4}\)",
            # Cite as: 行(摘要末尾的引用信息)
            r"\n\s*Cite\s*as\s*[:：]",
            # Published online: 行(摘要末尾的出版信息)
            r"\n\s*Published\s+online\s*[:：]",
            # *Corresponding author 行(摘要末尾的通讯作者信息)
            r"\n\s*\*?\s*Corresponding\s+author",
            # * Project supported by 行(摘要末尾的基金信息)
            r"\n\s*\*\s*Project\s+supported\s+by",
            r"\n\s*\*\s*Foundation\s+items",
            # 作者简介行(英文期刊)
            r"\n\s*About\s+the\s+(first|corresponding)\s+author",
            r"\n\s*Author\s+biograph",
            r"\n\s*Biography[s]?\s*[:：]",
            # 中文期刊元信息行: 收稿日期/修订日期/录用日期/在线出版日期
            # 如 "Received: 2026-02-05 Revised: 2026-03-06"
            # 如 "录用日期:2026-03-16 在线出版日期:2026-03-27"
            r"\n\s*Received\s*[:：]\s*\d{4}",
            r"\n\s*Revised\s*[:：]\s*\d{4}",
            r"\n\s*Accepted\s*[:：]\s*\d{4}",
            r"\n\s*Available\s+online\s*[:：]\s*\d{4}",
            r"\n\s*收稿日期\s*[:：]",
            r"\n\s*修订日期\s*[:：]",
            r"\n\s*录用日期\s*[:：]",
            r"\n\s*在线出版日期\s*[:：]",
            r"\n\s*出版日期\s*[:：]",
            r"\n\s*文章编号\s*[:：]",
        ]
        for marker in tail_markers:
            m = re.search(marker, text, re.IGNORECASE)
            if m:
                text = text[:m.start()].strip()
        # 学位论文目录检测(单独检测,需 MULTILINE 模式确保 $ 匹配行尾
        # 点线目录行: "1.1 研究背景 ................... 1"
        # 特征: 标题文字(可含空格/中文/英文/数字/点) + 连续点号(>=5个) + 数字页码
        m_toc = re.search(
            r"\n[^\n]*\.{5,}[^\n]*\d+\s*$",
            text,
            re.MULTILINE,
        )
        if m_toc:
            text = text[:m_toc.start()].strip()
        # 独立目录标题行检测
        m_toc_title = re.search(r"\n\s*目\s*录\s*$", text, re.MULTILINE)
        if m_toc_title:
            text = text[:m_toc_title.start()].strip()
        m_toc_title2 = re.search(r"\n\s*CONTENTS\s*$", text, re.MULTILINE | re.IGNORECASE)
        if m_toc_title2:
            text = text[:m_toc_title2.start()].strip()
        return text.strip()

    def _clean_abstract_keyword_labels(self, text: str) -> str:
        """移除摘要中散落的双栏关键词标签行和化学公式下标碎片。

        双栏Elsevier论文PDF提取时,article info的关键词标签(如"Soil type",
        "Mineral nutrition", "Health risk assessment")会散落在摘要文本中。
        这些标签特征: 短行(<=30字符), 无句末标点, 1-3个单词, 不含动词。

        同时处理化学公式下标碎片(如 "2 3", "2 2" 来自SbO₂³, H₂O₂),
        这些是纯数字/空格组成的短行,不是有效文本。
        """
        lines = text.splitlines()
        if len(lines) < 3:
            return text
        cleaned_lines = []
        for i, ln in enumerate(lines):
            stripped = ln.strip()
            # 空行保留
            if not stripped:
                cleaned_lines.append(ln)
                continue
            # 过滤纯数字/空格短行(化学公式下标碎片,如 "2 3", "2 2", "3 4")
            if len(stripped) <= 5 and re.match(r"^[\d\s]+$", stripped):
                continue
            # 长行保留(正常摘要文本)
            if len(stripped) > 35:
                cleaned_lines.append(ln)
                continue
            # 含句末标点的行保留(是完整句子)
            if re.search(r"[.!?。！？]$", stripped):
                cleaned_lines.append(ln)
                continue
            # 含数字的行保留(可能是数据/浓度值)
            if re.search(r"\d", stripped):
                cleaned_lines.append(ln)
                continue
            # 含中文的行保留
            if re.search(r"[\u4e00-\u9fff]", stripped):
                cleaned_lines.append(ln)
                continue
            # 短英文行(<=35字符): 检查是否为关键词标签
            # 关键词标签特征: 1-3个单词, 无动词, 无介词短语
            words = stripped.split()
            if len(words) <= 3:
                # 检查前后行是否为长行(如果是,说明此行是插入的关键词标签)
                prev_is_long = i > 0 and len(lines[i-1].strip()) > 35
                next_is_long = i < len(lines) - 1 and len(lines[i+1].strip()) > 35
                # 最后一行(或后跟空行)的短英文行: 也视为关键词标签碎片
                # 如英文摘要末尾的 "characteristic leaching" (图表标签残留)
                is_last_or_trailing = (i >= len(lines) - 1
                                       or all(not lines[j].strip() for j in range(i+1, len(lines))))
                if prev_is_long or next_is_long or is_last_or_trailing:
                    # 跳过此关键词标签行
                    continue
            cleaned_lines.append(ln)
        return "\n".join(cleaned_lines).strip()

    def _clean_abstract_english_residue(self, text: str) -> str:
        """清理中文摘要中混入的英文标题/作者/机构等非摘要内容。

        中文期刊PDF常含中英对照,英文标题/作者/机构/英文摘要可能夹在
        中文摘要与中文关键词之间,被中文摘要正则一并捕获。
        本方法按行扫描,移除这些英文非摘要内容,保留中文摘要正文。

        判定规则:
          - 含中文的行保留(中文摘要正文)
          - 纯英文行: 判断是否为英文标题/作者/机构,是则过滤,否则保留
          - 连续多行纯英文(>=3行,总长度>=200字符)视为英文摘要,整体过滤
        """
        lines = text.splitlines()
        if len(lines) < 2:
            return text

        # 第一遍: 标记每行类型(cn=含中文, en=纯英文, empty=空行, other=其他)
        line_types = []
        for ln in lines:
            stripped = ln.strip()
            if not stripped:
                line_types.append("empty")
            elif re.search(r"[\u4e00-\u9fff]", stripped):
                line_types.append("cn")
            else:
                line_types.append("en")

        # 第二遍: 识别连续纯英文段(英文摘要)
        # 连续>=3行纯英文(允许中间有1个空行),且总字符数>=200,视为英文摘要
        en_abstract_ranges = []  # [(start, end), ...]
        i = 0
        while i < len(lines):
            if line_types[i] == "en":
                j = i
                en_chars = 0
                en_count = 0
                last_en = i
                while j < len(lines):
                    if line_types[j] == "en":
                        en_count += 1
                        en_chars += len(lines[j].strip())
                        last_en = j
                        j += 1
                    elif line_types[j] == "empty":
                        # 允许中间有1个空行
                        if j + 1 < len(lines) and line_types[j + 1] == "en":
                            j += 1
                        else:
                            break
                    else:
                        break
                if en_count >= 3 and en_chars >= 200:
                    en_abstract_ranges.append((i, last_en + 1))
                i = last_en + 1
            else:
                i += 1

        # 标记需要过滤的行索引(英文摘要段)
        filter_indices = set()
        for start, end in en_abstract_ranges:
            for k in range(start, end):
                if line_types[k] == "en" or line_types[k] == "empty":
                    filter_indices.add(k)

        # 第三遍: 逐行过滤
        cleaned_lines = []
        for idx, ln in enumerate(lines):
            if idx in filter_indices:
                continue
            stripped = ln.strip()
            if not stripped:
                cleaned_lines.append(ln)
                continue
            # 含中文的行保留
            if re.search(r"[\u4e00-\u9fff]", stripped):
                cleaned_lines.append(ln)
                continue
            # 纯英文行: 判断是否为非摘要内容
            # 1. 英文作者列表: 含2+逗号,或以"Firstname Lastname,"开头
            if stripped.count(",") >= 2:
                continue
            if re.match(r"^[A-Z][a-z]+\s+[A-Z][a-z]+\s*,", stripped):
                continue
            # 2. 英文作者列表(全大写姓+名,如 "BIAN De-jun, REN Qing-kai")
            if re.match(r"^\s*[A-Z]{3,}\s+[A-Z][a-z]+", stripped):
                continue
            # 3. 英文机构行(含机构关键词)
            if re.search(r"University|Institute|Laboratory|College|Department|Academy|"
                         r"Ministry|Bureau|School\s+of|Co\.,?\s*Ltd|Technology|Engineering", stripped, re.IGNORECASE):
                continue
            # 4. 英文机构行(带括号编号,如 "(1.School of Water Conservancy...")
            if re.match(r"^\s*[\(（]\s*\d+\.", stripped):
                continue
            # 5. 英文标题特征: 多个单词首字母大写(>=3个),长度>=30
            # 如 "Process Design Scheme of Treatment of Non-ferrous Metal"
            words = stripped.split()
            if len(words) >= 4:
                cap_words = sum(1 for w in words if w and w[0].isupper())
                if cap_words >= 3 and len(stripped) >= 30:
                    continue
            # 6. 粘连的英文标题(无空格,多个大小写边界,长度>=20)
            if (len(stripped) >= 20 and " " not in stripped
                    and not re.search(r"\d", stripped)):
                boundaries = sum(1 for i in range(1, len(stripped))
                                 if (stripped[i-1].islower() and stripped[i].isupper())
                                 or (stripped[i-1].isupper() and stripped[i].islower()))
                if boundaries >= 3:
                    continue
            # 其他英文行保留(可能是化学式、数据等)
            cleaned_lines.append(ln)
        # 清理首尾空行
        result = "\n".join(cleaned_lines).strip()
        # 清理中间多余空行(连续2+空行 -> 1个空行)
        result = re.sub(r"\n{3,}", "\n\n", result)
        return result

    def _clean_abstract_chinese_metadata(self, text: str, doc_title: str = "") -> str:
        """清理中文摘要中夹带的元信息行(双栏PDF散落问题)。

        双栏PDF提取时,期刊名/作者列表/机构信息/论文标题对照行
        可能散落在中文摘要中间,需按行过滤。

        判定规则:
          - 中文期刊名独立行(如"功能材料与器件学报")
          - 中文作者列表行(中文姓名+数字编号模式,至少2个作者)
          - 机构信息行(含"有限公司/大学/学院/研究院"等机构关键词)
          - 论文标题对照行(与doc.title高度相似)
          - 机构续行(以";"/数字/"("/")"开头的短行)
        """
        lines = text.splitlines()
        if len(lines) < 2:
            return text
        # 标题归一化(去除空格/标点)用于相似度比较
        title_norm = re.sub(r"[\s\-－—.,，。.、:：;；()（）]", "", doc_title) if doc_title else ""
        title_len = len(title_norm)

        cleaned_lines = []
        for ln in lines:
            stripped = ln.strip()
            if not stripped:
                cleaned_lines.append(ln)
                continue
            # 1. 中文期刊名独立行(短行,在期刊名列表中或以学报/通报/杂志/月报结尾)
            if len(stripped) <= 30 and re.search(r"[\u4e00-\u9fff]", stripped):
                if stripped in _CHINESE_JOURNAL_NAMES:
                    continue
                if re.match(r"^[\u4e00-\u9fff]{2,12}(学报|通报|杂志|月报)$", stripped):
                    continue
            # 2. 中文作者列表行(中文姓名+数字编号,至少2个作者)
            # 如 "王华敏1 ,刘新阳2 ,张洪2 ,万艳芬1 ,赵鹤云1 ,杨鹏1"
            # 特征: 含2+个 "中文姓名+数字" 模式
            # 注意: 数字必须是1-2位整数(作者编号),且后面不跟小数点(排除测量值如29.61%)
            #       且不含动词/工艺参数词(避免误伤正文/摘要)
            if (re.search(r"[\u4e00-\u9fff]", stripped)
                    and not re.search(r"基于|采用|提出|研制|设计|分析|探讨|开发|"
                                      r"通过|进行|利用|使用|实现|建立|方法|结果|表明|"
                                      r"实验|模型|系统|装置|工艺|技术|性能|效果|影响|"
                                      r"含量|浓度|温度|时间|质量|体积|面积|长度|"
                                      r"效率|转换|电流|电压|功率|波长|厚度|速率|"
                                      r"强度|密度|压力|流量|样品|原料|反应|生成|"
                                      r"测试|测量|表征|计算|优化|提升|增加|降低|"
                                      r"变化|机制|结构|形态|尺寸|晶体|薄膜|电极|"
                                      r"器件|电池|参数|变量", stripped)):
                author_count = len(re.findall(
                    r"[\u4e00-\u9fff]{2,4}\s*\d{1,2}(?!\.\d)", stripped))
                if author_count >= 2 and len(stripped) <= 120:
                    continue
            # 2b. 纯中文姓名+空格分隔的作者列表行(无数字编号)
            # 如 "周丽华 张占飞 钱 勇 吴 敏" / "王 波 孙利杰 王训春"
            # 特征: 仅含中文姓名+空格(允许少量逗号),至少2个姓名,行长<=60字符
            # 注意: PDF提取可能把单姓名的字分开(如"王 波"),所以允许1字开头
            if (len(stripped) <= 60
                    and re.match(r"^[\u4e00-\u9fff]{1,4}[\s,，、]+[\u4e00-\u9fff]", stripped)
                    and re.search(r"[\u4e00-\u9fff]", stripped)):
                # 移除空格/逗号后应基本是纯中文
                cn_only = re.sub(r"[\s,，、]", "", stripped)
                # 中文姓名长度应在 4-20 之间(2-10个姓名,每个2字)
                if (4 <= len(cn_only) <= 24
                        and not re.search(r"[^\u4e00-\u9fff]", cn_only)
                        # 排除含动词/工艺参数词的句子(避免误伤正文/摘要)
                        and not re.search(r"基于|采用|提出|研制|设计|研究|分析|探讨|开发|"
                                          r"通过|进行|利用|使用|实现|建立|方法|结果|表明|"
                                          r"实验|模型|系统|装置|工艺|技术|性能|效果|影响|"
                                          r"温度|添加量|浸出|焙烧|效率|转换|电流|电压|功率|"
                                          r"波长|厚度|速率|强度|密度|压力|流量|配比|比例|"
                                          r"含量|浓度|时间|质量|体积|面积|长度|样品|原料|"
                                          r"试剂|溶液|反应|生成|产物|沉积|溶解|吸收|光谱|"
                                          r"衍射|数据|曲线|测试|测量|表征|计算|模拟|对比|"
                                          r"验证|优化|提升|增加|降低|变化|机制|机理|规律|"
                                          r"特征|性质|结构|组成|形态|尺寸|粒径|晶体|薄膜|"
                                          r"电极|器件|电池|纳米|微米|系数|因子|参数|变量", stripped)):
                    continue
            # 2c. 中文姓名(含空格)+数字编号的作者列表行
            # 如 "娟 2 , 常 军 1 , 王子阳 1" (PDF提取把姓名的字分开)
            # 特征: 含2+个 "中文(可含空格)+数字" 模式,行长<=80字符
            # 注意: 数字必须是1-2位整数(作者编号),且后面不跟小数点(排除测量值如29.61%)
            if (len(stripped) <= 80
                    and re.search(r"[\u4e00-\u9fff]\s*\d{1,2}(?!\.\d)", stripped)
                    and not re.search(r"基于|采用|提出|研制|设计|分析|探讨|开发|"
                                      r"通过|进行|利用|使用|实现|建立|方法|结果|表明|"
                                      r"实验|模型|系统|装置|工艺|技术|性能|效果|影响|"
                                      r"含量|浓度|温度|时间|质量|体积|面积|长度|"
                                      r"增加|减少|升高|降低|变化|测定|检测|计算|"
                                      r"效率|转换|电流|电压|功率|波长|厚度|速率|"
                                      r"强度|密度|压力|流量|配比|比例|样品|原料|"
                                      r"反应|生成|产物|沉积|溶解|吸收|光谱|衍射|"
                                      r"数据|曲线|测试|测量|表征|计算|模拟|对比|"
                                      r"验证|优化|提升|机制|机理|规律|特征|性质|"
                                      r"结构|组成|形态|尺寸|粒径|晶体|薄膜|电极|"
                                      r"器件|电池|纳米|微米|系数|因子|参数|变量", stripped)):
                # 统计 "中文(含空格)+1-2位整数(非小数)" 模式数量
                author_count = len(re.findall(
                    r"[\u4e00-\u9fff][\u4e00-\u9fff\s]{0,5}\d{1,2}(?!\.\d)", stripped))
                if author_count >= 2:
                    continue
            # 3. 机构信息行(含机构关键词,短行)
            if (len(stripped) <= 100
                    and re.search(r"[\u4e00-\u9fff]", stripped)
                    and re.search(r"有限公司|股份|集团|大学|学院|研究院|研究所|实验室|工程公司|分公司|厂|中心|局|部|省|市|县|区", stripped)):
                # 但要求行中其他特征也符合机构行(行首/行尾特征)
                # 避免误伤正文中提到机构的句子
                if (re.match(r"^[;；\d（(]", stripped)
                        or re.search(r"[)）；；]$", stripped)
                        or re.search(r"Co\.,?\s*Ltd|University|Institute", stripped, re.IGNORECASE)):
                    continue
                # 3b. 独立机构信息行: 含明确机构关键词+地址/邮编,且不含动词
                # 如 "上海空间电源研究所空间电源全国重点实验室 上海 200245"
                # 如 "铜仁学院大数据学院贵州铜仁"
                # 区别于正文提及: 正文提及通常含动词/虚词,行长较长
                # 注意: "研究"/"实验"不能作为动词判断词,因机构名常含"研究所/研究院/实验室"
                if (len(stripped) <= 80
                        and re.search(r"研究所|研究院|学院|大学|重点实验室|股份|集团", stripped)
                        and not re.search(r"基于|采用|提出|研制|设计|分析|探讨|开发|"
                                          r"通过|进行|利用|使用|实现|建立|方法|结果|表明|"
                                          r"模型|系统|装置|工艺|技术|性能|效果|影响|"
                                          r"自主|联合|合作|工作|从事|主要|方向|"
                                          r"了|的|是|在|等|将|被|把|让|使|与|和|及|或", stripped)):
                    # 含地址特征(省份/城市/邮编) 或 行首是机构关键词
                    if (re.search(r"\d{6}|北京|上海|天津|重庆|河北|山西|辽宁|吉林|黑龙江|"
                                  r"江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|广东|"
                                  r"海南|四川|贵州|云南|陕西|甘肃|青海|台湾|内蒙|新疆|"
                                  r"西藏|宁夏|广西|香港|澳门|南京|武汉|西安|成都|广州|"
                                  r"深圳|杭州|苏州|长沙|济南|合肥|郑州|沈阳|长春|哈尔滨|"
                                  r"昆明|贵阳|兰州|太原|福州|南昌|海口|石家庄|呼和浩特|"
                                  r"乌鲁木齐|拉萨|银川|南宁|哈尔滨|铜仁|烟台|深圳", stripped)
                            or re.match(r"^(?:[\u4e00-\u9fff]{2,6}(?:研究所|研究院|学院|大学|"
                                        r"重点实验室|股份|集团))", stripped)):
                        continue
            # 4. 论文标题对照行(与doc.title高度相似,>=80%字符匹配)
            if title_len >= 8 and re.search(r"[\u4e00-\u9fff]", stripped):
                ln_norm = re.sub(r"[\s\-－—.,，。.、:：;；()（）]", "", stripped)
                if ln_norm and len(ln_norm) >= 8:
                    # 计算与标题的最长公共子序列比例
                    # 简化: 检查 ln_norm 是否是 title_norm 的子串,或反过来
                    if ln_norm in title_norm or title_norm in ln_norm:
                        continue
                    # 或计算共同字符比例
                    common = sum(1 for c in ln_norm if c in title_norm)
                    if common / len(ln_norm) >= 0.85 and abs(len(ln_norm) - title_len) <= 10:
                        continue
            # 5. 短行(<=30字符)且以";"或","开头的机构续行
            if (len(stripped) <= 50
                    and re.match(r"^[;；,，]", stripped)
                    and re.search(r"[\u4e00-\u9fff]", stripped)):
                continue
            cleaned_lines.append(ln)
        return "\n".join(cleaned_lines).strip()

    def _clean_en_abstract_chinese_residue(self, text: str) -> str:
        """清理英文摘要中夹带的短中文行(基金信息/通讯作者/机构等)。

        双栏PDF提取时,中文基金信息/通讯作者等短行可能夹在英文摘要中间,
        导致英文摘要被截断。本方法移除这些短中文行,保留英文摘要正文。

        判定规则:
          - 纯英文行保留(英文摘要正文)
          - 含中文的短行(<=50字符): 判断是否为基金/作者/机构信息,是则过滤
          - 含中文的长行保留(可能是中文摘要,不应在英文摘要中)
        """
        lines = text.splitlines()
        if len(lines) < 2:
            return text
        cleaned_lines = []
        for ln in lines:
            stripped = ln.strip()
            if not stripped:
                cleaned_lines.append(ln)
                continue
            # 纯英文行保留
            if not re.search(r"[\u4e00-\u9fff]", stripped):
                cleaned_lines.append(ln)
                continue
            # 含中文的行: 判断是否为基金/作者/机构等非摘要内容
            # 基金信息: 含"基金/专项/资助/项目"等关键词
            if re.search(r"基金|专项|资助|项目|课题|编号|资助", stripped):
                continue
            # 通讯作者/作者信息: 含"作者/通讯/通信"等
            if re.search(r"通讯作者|通信作者|作者简介|第一作者", stripped):
                continue
            # 机构信息: 含中文机构关键词
            if re.search(r"大学|学院|公司|研究院|研究所|实验室|厂|中心|部|局", stripped):
                continue
            # 带编号的机构行: 含"(1." "(2." 等
            if re.match(r"^\s*[\(（]\s*\d+\.", stripped):
                continue
            # 其他含中文的短行(<=30字符)可能是元信息碎片,过滤
            if len(stripped) <= 30:
                continue
            # 长中文行保留(可能是中文摘要,不应出现在英文摘要中,但保留以防误删)
            cleaned_lines.append(ln)
        return "\n".join(cleaned_lines).strip()

    def _assign_pre_section_content(self, doc: Document, buffer: List[str]) -> None:
        """章节标题出现前的内容,尝试识别摘要/关键词,并过滤元信息。"""
        # 注意: buffer的每个元素是一个段落(由cleaner的空行分隔)
        # 必须用\n\n连接以保留段落边界,否则后续按\n\n分段会把多个段落合并成一个
        full = "\n\n".join(buffer).strip()
        if not full:
            return

        # 判断文档语言(通过标题和内容)
        # 双语论文(如 Hans 出版社)可能标题是英文,但正文是中文,需综合判断
        is_chinese_doc = bool(re.search(r"[\u4e00-\u9fff]", doc.title or ""))
        if not is_chinese_doc and full:
            # 标题是英文,但全文含大量中文(>100字符),视为中文文档
            chinese_count = len(re.findall(r"[\u4e00-\u9fff]", full))
            if chinese_count > 100:
                is_chinese_doc = True

        # 提取摘要: 优先中文摘要, 无则用英文摘要
        # (可能已有英文摘要被 _finalize_section 设置, 若为中文文档则用中文摘要替换)
        # 注意: 冒号可选, 兼容 "摘要：内容" 和 "摘 要 内容" 两种形式
        # 终止符包括: 关键词/中图分类号/文献标识码/Abstract/英文引用/DOI/章节标题
        # 注意: 英文引用模式使用 [^\n]* 限制单行匹配, 避免 .* 跨行匹配到化学式(如 NaOH)
        # 期刊引用碎片(如 "炼部分 ), 2026(1): 1-8.") 不作为终止符,
        # 改由 _clean_abstract_tail 后处理清理(双栏PDF提取时碎片可能出现在摘要中间)
        # 英文引用终止符: 匹配含 "et al" 或 "[J]" 的行(作者列表+期刊文章标记)
        # 兼容 "LI Tianyu, HUANG Lingyun, et al" (空格分隔) 和 "LiTianyu et al" (驼峰) 两种格式
        m_cn = re.search(
            r"\[?\s*摘\s*要\s*\]?\s*[:：]?\s*(.*?)(?=\n\s*(?:"
            r"\[?\s*关\s*键\s*词|key\s*words?|中图分类号|CLC\s*num|文献标识码|"
            r"Abstract\s*[:：]?|ABSTRACT|"
            r"目\s*录|CONTENTS|"
            r"[^\n]*\bet\s+al\b|"
            r"[^\n]*\[J[\].J]]|"
            r"DOI\s*[:：]|"
            r"\d+[\.\s、]\s*(?:引\s*言|introduction|前\s*言|方\s*法|method|"
            r"材\s*料\s*与\s*方\s*法|结\s*果|result|结\s*论|conclusion)"
            r")|$)",
            full, re.IGNORECASE | re.DOTALL,
        )
        if m_cn and m_cn.group(1).strip():
            # 中文文档或尚无摘要时,使用中文摘要
            if is_chinese_doc or not doc.abstract:
                cn_abstract = m_cn.group(1).strip()
                # 清理摘要末尾的版权声明残留
                cn_abstract = self._clean_abstract_tail(cn_abstract)
                # 清理化学公式下标碎片(如 "2 3" 来自SbO₂³)和散落的关键词标签
                cn_abstract = self._clean_abstract_keyword_labels(cn_abstract)
                # 清理中文摘要中混入的英文标题/作者/机构等非摘要内容
                # (中文期刊PDF常含中英对照,英文内容夹在中文摘要与关键词之间)
                if is_chinese_doc:
                    cn_abstract = self._clean_abstract_english_residue(cn_abstract)
                    # 清理中文摘要中夹带的元信息行(期刊名/作者列表/机构信息/论文标题对照)
                    # (双栏PDF提取时,这些内容可能散落在摘要中间)
                    cn_abstract = self._clean_abstract_chinese_metadata(cn_abstract, doc.title)
                doc.abstract = cn_abstract
            full = (full[:m_cn.start()] + "\n" + full[m_cn.end():]).strip()
        elif is_chinese_doc and not doc.abstract:
            # PDF提取时"摘"字丢失导致变成"要:"或"要 ]"的fallback
            # 适用场景: 中文期刊PDF的"摘要:"/"[摘要]"被错误提取为"要:"/"要 ]"(摘字丢失)
            # 为避免误匹配,仅当文档已有"关键词"或正文(章节标题)时才启用
            # 且要求"要"后紧跟较长的中文内容(>=40字符),排除普通"要"用法
            # 支持格式: "要:" "要：" "要 ]" "要）" (摘字丢失+标点残留)
            # 终止符允许"[关键词]"格式(关键词前有"["或"【")
            m_yao = re.search(
                r"(?<![\u4e00-\u9fff])要\s*[\]】\)[:：]\s*(.*?)(?=\n\s*(?:"
                r"\[?\s*关\s*键\s*词|key\s*words?|中图分类号|CLC\s*num|文献标识码|"
                r"Abstract\s*[:：]?|ABSTRACT|"
                r"目\s*录|CONTENTS|"
                r"[^\n]*\bet\s+al\b|"
                r"[^\n]*\[J[\].J]]|"
                r"DOI\s*[:：]|"
                r"\d+[\.\s、]\s*(?:引\s*言|introduction|前\s*言|方\s*法|method|"
                r"材\s*料\s*与\s*方\s*法|结\s*果|result|结\s*论|conclusion)"
                r")|$)",
                full, re.IGNORECASE | re.DOTALL,
            )
            if m_yao and m_yao.group(1).strip() and len(m_yao.group(1).strip()) >= 40:
                cn_abstract = m_yao.group(1).strip()
                cn_abstract = self._clean_abstract_tail(cn_abstract)
                cn_abstract = self._clean_abstract_keyword_labels(cn_abstract)
                cn_abstract = self._clean_abstract_english_residue(cn_abstract)
                cn_abstract = self._clean_abstract_chinese_metadata(cn_abstract, doc.title)
                doc.abstract = cn_abstract
                full = (full[:m_yao.start()] + "\n" + full[m_yao.end():]).strip()
        if is_chinese_doc and not doc.abstract:
            # 中文文档fallback: 无"摘要"标记时,从"关键词"前逐行扫描收集中文摘要
            # 适用场景: 中文期刊PDF的中文摘要直接以正文开头,无"摘要:"标签
            # 如 "标题\n作者\n(收稿日期)\n(机构)\n[空行]\n中文摘要内容...\n关键词: ..."
            # 注意: cleaner处理后中文摘要可能被分成多个单行段落(每行<100字符),
            #       所以不能用按空行分段的方式,需要逐行扫描+合并
            # 注意: 即使已有英文摘要(英文abstract section设置),也优先用中文摘要替换
            m_kw_pos = re.search(r"关\s*键\s*词\s*[:：]?\s", full)
            if m_kw_pos:
                pre_kw_lines = full[:m_kw_pos.start()].splitlines()
                # 元信息行模式(从后往前遇到这些行就停止收集)
                meta_stop_pattern = re.compile(
                    r"^[\(（]\s*(?:\d{4}\s*年|Received|收稿|修订)"  # (收稿日期)/(Received...)
                    r"|^[\(（][^)）]*\s*(?:大学|学院|公司|研究院|研究所|实验室|中心|部|局)"  # (机构)
                    r"|^(?:收稿日期|修订稿|收到修改稿|修订稿收到|作者简介|"
                    r"中图分类号|文献标识码|文章编号|基金项目|资助课题|通信作者|通讯作者)"
                    r"|^[\(（]\s*\d{4}\s*年\s*\d+\s*月"  # (2025 年4 月...)
                )
                # 作者行模式: 中文姓名+上标符号(如 "黄泽康# 葛行军#† 张洋‡")
                # 兼容逗号分隔: "陶志超 ,周新涛 ,罗中秋 ,陈小凤 ,郝旭涛 ,陈卓"
                author_pattern = re.compile(
                    r"^[\u4e00-\u9fff]{2,4}[*#†‡§¶\s,，、]+[\u4e00-\u9fff]{2,4}"
                )
                # 标题行模式: 与doc.title匹配
                title_text = (doc.title or "").strip()
                abstract_lines = []
                # 从后往前逐行扫描
                for ln in reversed(pre_kw_lines):
                    stripped = ln.strip()
                    if not stripped:
                        # 空行: 跳过,继续往前找
                        continue
                    # 遇到元信息行(收稿/机构等),停止收集
                    if meta_stop_pattern.match(stripped):
                        break
                    # 遇到作者行(中文姓名+上标符号),停止收集
                    if author_pattern.match(stripped) and len(stripped) <= 80:
                        break
                    # 遇到标题行,停止收集
                    if title_text and (stripped == title_text
                                       or stripped.startswith(title_text)
                                       or title_text.startswith(stripped)):
                        break
                    # 必须含中文(排除纯英文/纯数字行)
                    if not re.search(r"[\u4e00-\u9fff]", stripped):
                        # 纯英文行可能是摘要的一部分(如英文术语),但保守起见停止收集
                        # 如果已经收集了摘要行,继续往前找;否则跳过
                        if abstract_lines:
                            continue
                        else:
                            continue
                    # 把这一行插入到摘要开头
                    abstract_lines.insert(0, ln)
                if abstract_lines:
                    cn_abstract = "\n".join(abstract_lines).strip()
                    # 清理摘要末尾版权声明和关键词标签
                    cn_abstract = self._clean_abstract_tail(cn_abstract)
                    cn_abstract = self._clean_abstract_keyword_labels(cn_abstract)
                    if cn_abstract and len(cn_abstract) >= 50:
                        doc.abstract = cn_abstract
                        # 从full中移除该摘要内容
                        full = full.replace(cn_abstract, "", 1).strip()
            elif doc.keywords:
                # 关键词已被 _try_split_merged_heading 提取(merged heading格式),
                # pre_section_buffer里没有"关键词"标记,但doc.keywords已有内容
                # 此时pre_section_buffer里的中文内容就是摘要
                # 适用场景: "关键词砷化硼晶体生长..." 被分割后,前面的中文摘要内容无标题
                pre_kw_lines = full.splitlines()
                meta_stop_pattern = re.compile(
                    r"^[\(（]\s*(?:\d{4}\s*年|Received|收稿|修订)"
                    r"|^[\(（][^)）]*\s*(?:大学|学院|公司|研究院|研究所|实验室|中心|部|局)"
                    r"|^(?:收稿日期|修订稿|收到修改稿|修订稿收到|作者简介|"
                    r"中图分类号|文献标识码|文章编号|基金项目|资助课题|通信作者|通讯作者)"
                    r"|^[\(（]\s*\d{4}\s*年\s*\d+\s*月"
                )
                author_pattern = re.compile(
                    r"^[\u4e00-\u9fff]{2,4}[*#†‡§¶\s,，、]+[\u4e00-\u9fff]{2,4}"
                )
                title_text = (doc.title or "").strip()
                abstract_lines = []
                for ln in reversed(pre_kw_lines):
                    stripped = ln.strip()
                    if not stripped:
                        continue
                    if meta_stop_pattern.match(stripped):
                        break
                    if author_pattern.match(stripped) and len(stripped) <= 80:
                        break
                    if title_text and (stripped == title_text
                                       or stripped.startswith(title_text)
                                       or title_text.startswith(stripped)):
                        break
                    if not re.search(r"[\u4e00-\u9fff]", stripped):
                        if abstract_lines:
                            continue
                        else:
                            continue
                    abstract_lines.insert(0, ln)
                if abstract_lines:
                    cn_abstract = "\n".join(abstract_lines).strip()
                    cn_abstract = self._clean_abstract_tail(cn_abstract)
                    cn_abstract = self._clean_abstract_keyword_labels(cn_abstract)
                    if is_chinese_doc:
                        cn_abstract = self._clean_abstract_english_residue(cn_abstract)
                        cn_abstract = self._clean_abstract_chinese_metadata(cn_abstract, doc.title)
                    if cn_abstract and len(cn_abstract) >= 50:
                        doc.abstract = cn_abstract
                        full = full.replace(cn_abstract, "", 1).strip()
            # 如果fallback没找到中文摘要,继续尝试英文摘要
        if is_chinese_doc and not doc.abstract:
            # 中文文档最后fallback: 无"摘要"/"关键词"标记时,检测"本文"开头的段落作为摘要
            # 适用场景: 老论文格式,摘要直接以正文形式出现,无标题标记
            # 如 "本文应用半导体物理化学方法...等作了评述。最后还讨论了..."
            # 注意: 双栏PDF提取后每行被空行分隔,需先合并空行再定位"本文"
            # 策略: 确认存在"本文",从full开头取窗口(摘要可能在"本文"之前开始,
            #       如"我国所有炼锡厂...本文研究了..."),
            #       在窗口内找最后一个中文句号"。"或英文句号在行尾".\n"截断
            #       (老论文可能用英文"."代替中文"。")
            full_merged = re.sub(r"\n\s*\n", "\n", full)  # 合并空行
            m_benwen = re.search(r"本文", full_merged)
            if m_benwen:
                # 从full_merged开头开始(已跳过标题/作者/机构)
                # 摘要可能在"本文"之前开始(如"我国所有炼锡厂...本文研究了...")
                chunk = full_merged[:800]
                # 找最后一个中文句号"。"
                last_period_cn = chunk.rfind("。")
                # 找最后一个英文句号在行尾".\n"(老论文可能用"."代替"。")
                last_period_en = -1
                for m_pe in re.finditer(r"\.\s*\n", chunk):
                    last_period_en = m_pe.start()
                last_period = max(last_period_cn, last_period_en)
                if last_period >= 100:
                    cn_abstract = chunk[:last_period + 1].strip()
                    cn_abstract = self._clean_abstract_tail(cn_abstract)
                    if cn_abstract and len(cn_abstract) >= 50:
                        doc.abstract = cn_abstract
                        full = full.replace(cn_abstract, "", 1).strip()
        if not doc.abstract:
            # 无中文摘要, 找英文摘要(冒号可选, 兼容 "Abstract 内容" 和 "Abstract: 内容")
            # 也兼容 Elsevier 间隔字母标题 "A B S T R A C T"
            m_en = re.search(
                r"(?:abstract|a\s*b\s*s\s*t\s*r\s*a\s*c\s*t)\s*[:：]?\s*(.*?)(?=\n\s*(?:关\s*键\s*词|key\s*words?|中图分类号|CLC\s*num|文献标识码)|$)",
                full, re.IGNORECASE | re.DOTALL,
            )
            if m_en and m_en.group(1).strip():
                abstract_text = m_en.group(1).strip()
                # 对于双栏PDF提取的内容,摘要可能混合了article info内容
                # 限制摘要长度,避免提取过多内容(正常摘要 <= 3000字符)
                if len(abstract_text) > 3000:
                    # 尝试在第一个章节标题标记处截断(如 "1." "2." 等编号开头)
                    # 或在 "Keywords" / "©" / 版权声明处截断
                    for marker in [r"\n\s*1[\.\s]\s*[A-Z]", r"\n\s*key\s*words?\s*[:：]",
                                   r"\n\s*©\s*\d", r"\n\s*\d{4}\s*Elsevier",
                                   r"\n\s*1\s+Introduction",
                                   r"\n\s*\d{4}\s*The\s*Korean\s*Society",
                                   r"\n\s*Published\s*by\s*Elsevier",
                                   r"\n\s*All\s*rights\s*reserved"]:
                        m_cut = re.search(marker, abstract_text, re.IGNORECASE)
                        if m_cut:
                            abstract_text = abstract_text[:m_cut.start()].strip()
                            break
                    # 如果仍然过长,取前2000字符
                    if len(abstract_text) > 3000:
                        abstract_text = abstract_text[:2000].strip()
                # 后处理: 清理双栏PDF混合导致的元信息前缀
                # 如 "Articlehistory: As-containing..." -> "As-containing..."
                abstract_text = self._clean_abstract_metadata(abstract_text)
                # 清理摘要末尾的版权声明残留
                abstract_text = self._clean_abstract_tail(abstract_text)
                # 移除散落的双栏关键词标签行
                abstract_text = self._clean_abstract_keyword_labels(abstract_text)
                doc.abstract = abstract_text
                full = (full[:m_en.start()] + "\n" + full[m_en.end():]).strip()
            else:
                # 无摘要标记的英文论文: 标题后、第一个章节标题前的长段落作为摘要
                # 先按行过滤元信息(Received/Accepted/Published/邮箱/机构等),再提取摘要
                if not is_chinese_doc:
                    filtered_lines = []
                    prev_was_filtered = False
                    for ln in full.splitlines():
                        stripped_ln = ln.strip()
                        if not stripped_ln:
                            filtered_lines.append("")
                            prev_was_filtered = False
                            continue
                        # 过滤元信息行
                        if re.match(r"^\s*(Received|Accepted|Published|Available\s+online|Revised)\s*[:：]", stripped_ln, re.IGNORECASE):
                            # 跳过元信息行,并插入空行作为段落分隔(避免后续段落粘连)
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        if re.match(r"^\s*E-?mail\s*[:：]", stripped_ln, re.IGNORECASE):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        if re.search(r"@\w+\.\w+", stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤英文作者列表行(多作者+数字编号+逗号分隔)
                        # 如 "Zechen Guo1,2,3 , Daxiong Sun1,2,3, Peisheng Huang4,2, ..."
                        if self._is_abstract_author_list_line(stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤机构/地址碎片行
                        if self._is_abstract_affiliation_line(stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤Cite as / *Corresponding author / 期刊页脚等元信息行
                        if self._is_abstract_metadata_info_line(stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤机构行(含University/Institute等关键词)
                        if re.search(r"University|Institute|Laboratory|College|Department|Academy", stripped_ln, re.IGNORECASE):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤英文作者行: "Andrzej Strugała a" / "Stanis aw Budzyn"
                        # 特征: 大写名+大写名+末尾字母/标点, 长度短(<=40)
                        if (len(stripped_ln) <= 40
                                and re.match(r"^[A-Z][a-z]+\s+[A-Z][a-z]+\s*[a-d,]?\s*$", stripped_ln)):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤作者机构行: "a Faculty of Energy and Fuels, AGH University"
                        if re.match(r"^[a-d]\s+(Faculty|Department|Institute|College|School|Center)", stripped_ln, re.IGNORECASE):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤机构+地址行: "AGH University of Science and Technology, Krakow, Poland"
                        if (re.match(r"^[A-Z][a-zA-Z]+\s+(University|Institute|College|School|Society|Academy)\s+of\s+", stripped_ln)
                                and len(stripped_ln) <= 80):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤"ARTICLE INFO"/"ABSTRACT"/"KEYWORDS"等独立标题行(字母间空格)
                        if re.match(r"^[A-Z](\s[A-Z])+\s*[:：]?\s*$", stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤"*E-mails:" 行(通讯作者邮箱)
                        if re.match(r"^\*?\s*E-?mails?\s*[:：]", stripped_ln, re.IGNORECASE):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        # 过滤数字编号开头的机构行: "1Shenzhen Institute..." / "3Guangdong Provincial..."
                        if re.match(r"^\d+[A-Z][a-z]+\s+(Institute|University|School|Academy|Laboratory|College)", stripped_ln):
                            if not prev_was_filtered:
                                filtered_lines.append("")
                            prev_was_filtered = True
                            continue
                        filtered_lines.append(ln)
                        prev_was_filtered = False
                    filtered_full = "\n".join(filtered_lines).strip()
                    # 按空行分割段落,取第一个长段落(>=100字符)作为摘要
                    # 注意: 双栏PDF提取后每行都被空行分隔,需先合并相邻短段落
                    raw_paragraphs = re.split(r"\n\s*\n", filtered_full)
                    paragraphs: List[str] = []
                    current = ""
                    for rp in raw_paragraphs:
                        rp = rp.strip()
                        if not rp:
                            if current:
                                paragraphs.append(current)
                                current = ""
                            continue
                        # 遇到章节标题(数字编号开头或全大写标题)则停止合并
                        if re.match(r"^\d+[\.\s、]", rp) or re.match(r"^[A-Z]{3,}(\s+[A-Z]+)*\s*$", rp):
                            if current:
                                paragraphs.append(current)
                                current = ""
                            paragraphs.append(rp)
                            continue
                        if not current:
                            current = rp
                        else:
                            # 当前段落不以句号结尾,或下一段落以小写/括号开头(承接前文),则合并
                            if not re.search(r"[.!?]\s*$", current) or re.match(r"^[a-z(]", rp):
                                current = current + "\n" + rp
                            else:
                                paragraphs.append(current)
                                current = rp
                    if current:
                        paragraphs.append(current)
                    for para_idx, para in enumerate(paragraphs):
                        para = para.strip()
                        if len(para) < 100:
                            continue
                        # 跳过含中文的段落(英文论文的中文摘要)
                        if re.search(r"[\u4e00-\u9fff]", para):
                            continue
                        # 移除段落开头的Highlights(bullet列表)
                        # 期刊论文的Highlights通常以"•"开头,如:
                        # "• A Cu In NP s/CF electrode was prepared..."
                        para = self._strip_highlights_prefix(para)
                        if not para or len(para) < 100:
                            continue
                        # 合并后续段落: 若当前段落不以句号结尾,且下一段落不以章节标题/数字编号开头,
                        # 则认为是同一摘要的被分行片段(cleaner按PDF行插入了空行)
                        # 注意: 仅当下一片段以小写字母开头(承接前文)时合并
                        merged_paras = [para]
                        intro_to_restore = ""
                        while not re.search(r"[.!?]\s*$", para) and para_idx + 1 < len(paragraphs):
                            next_para = paragraphs[para_idx + 1].strip()
                            if not next_para:
                                break
                            # 遇到章节标题(数字编号开头或全大写标题)则停止合并
                            if re.match(r"^\d+[\.\s、]", next_para):
                                break
                            if re.match(r"^[A-Z]{3,}(\s+[A-Z]+)*\s*$", next_para):
                                break
                            # 下一片段以小写字母开头(承接前文),合并
                            if re.match(r"^[a-z]", next_para):
                                # 检查下一片段是否含引用标记(引言特征)
                                # 支持两种引用格式:
                                #   1. [N] 数字引用 (如 [1] [1,2])
                                #   2. (Author et al., Year) / (Author, Year) 作者年份引用
                                # 若含引用,则该片段可能混合了摘要剩余部分与引言内容
                                # 在第一个引用所在句子之前切分: 摘要部分合并,引言部分归还full
                                cite_m = re.search(r"\[\d+", next_para)
                                if not cite_m:
                                    # 检测作者年份引用: (Author et al., YYYY) / (Author, YYYY)
                                    # 注意: 摘要中也可能出现(Cai et al., 2022)等引用,但较少见
                                    # 仅当段落较长(>=200字符,可能是引言段落)时才视为引言特征
                                    if len(next_para) >= 200:
                                        cite_m = re.search(
                                            r"\([A-Z][a-z]+\s+et\s+al\.?,?\s*\d{4}",
                                            next_para,
                                        )
                                if cite_m:
                                    text_before = next_para[:cite_m.start()]
                                    bounds = list(re.finditer(r"[.!?]\s+(?=[A-Z])", text_before))
                                    if bounds:
                                        last_b = bounds[-1]
                                        abstract_part = next_para[:last_b.end()].strip()
                                        intro_part = next_para[last_b.end():].strip()
                                        # abstract_part是摘要剩余部分(承接前文),即使较短也应合并
                                        # intro_part是引言内容,需足够长才视为引言段落
                                        if len(abstract_part) >= 10 and len(intro_part) >= 50:
                                            para = para + "\n" + abstract_part
                                            merged_paras.append(next_para)
                                            intro_to_restore = intro_part
                                            break
                                para = para + "\n" + next_para
                                merged_paras.append(next_para)
                                para_idx += 1
                            else:
                                break
                        # 清理摘要开头残留的元信息行(兜底)
                        para = self._clean_abstract_leading_metadata(para)
                        # 清理摘要末尾版权声明和关键词标签
                        para = self._clean_abstract_tail(para)
                        para = self._clean_abstract_keyword_labels(para)
                        # 再次验证长度(清理后可能变短)
                        if len(para) < 50:
                            continue
                        doc.abstract = para
                        # 从full中移除合并的所有段落(用原始段落文本逐个移除,避免\n与\n\n不匹配)
                        for orig_para in merged_paras:
                            full = full.replace(orig_para, "", 1).strip()
                        # 若切分出了引言内容,归还到full开头(作为引言的一部分)
                        if intro_to_restore:
                            full = intro_to_restore + "\n\n" + full
                        break

        # 提取/移除关键词: 优先中文关键词
        # (即使 keywords 在 drop_sections 中,也要从引言内容中移除关键词行)
        # 注意: 冒号可选,兼容 "关键词：内容" 和 "关键词 内容" 两种形式
        m_kw_cn = re.search(r"关\s*键\s*词\s*[:：]?\s*([^\n]*)", full)
        if m_kw_cn and m_kw_cn.group(1).strip():
            if "keywords" not in self.cfg.drop_sections and (is_chinese_doc or not doc.keywords):
                kw_text = m_kw_cn.group(1).strip()
                # 清理关键词末尾的元信息(中图分类号/文献标识码/文章编号等)
                # 中文期刊格式: "关键词: xxx; yyy; zzz中图分类号:X75 文献标识码:A 文章编号:..."
                # 或简化格式: "...还原焙烧分类号 X505" (无"中图"前缀,仅"分类号")
                # 这些元信息常与关键词粘连在同一行,需分割清理
                kw_text = re.split(
                    r"\s*中图分类号|\s*文献标识码|\s*文章编号|\s*分类号|\s*CLC\s*num|\s*收稿日期",
                    kw_text, maxsplit=1, flags=re.IGNORECASE,
                )[0].strip()
                doc.keywords = kw_text
            full = (full[:m_kw_cn.start()] + "\n" + full[m_kw_cn.end():]).strip()
        else:
            m_kw_en = re.search(r"key\s*words?\s*[:：]?\s*([^\n]*)", full, re.IGNORECASE)
            if m_kw_en and m_kw_en.group(1).strip():
                if "keywords" not in self.cfg.drop_sections and not doc.keywords:
                    kw_text = m_kw_en.group(1).strip()
                    # 同样清理英文关键词末尾的元信息
                    kw_text = re.split(
                        r"\s*中图分类号|\s*文献标识码|\s*文章编号|\s*分类号|\s*CLC\s*num|\s*收稿日期",
                        kw_text, maxsplit=1, flags=re.IGNORECASE,
                    )[0].strip()
                    doc.keywords = kw_text
                full = (full[:m_kw_en.start()] + "\n" + full[m_kw_en.end():]).strip()

        # 剩余内容过滤元信息行后作为引言
        remaining_lines = []
        prev_was_doi = False
        in_bullet_block = False  # 跟踪Highlights bullet块状态
        for ln in full.splitlines():
            stripped_ln = ln.strip()
            if not stripped_ln:
                remaining_lines.append("")  # 保留段落分隔
                prev_was_doi = False
                continue
            # 过滤元信息行(中图分类号/CLC/文献标识码/文章编号/分类号)
            if re.match(r"^\s*(中图分类号|CLC\s*num|文献标识码|文章编号|分类号)", stripped_ln, re.IGNORECASE):
                continue
            # 过滤 Elsevier 间隔字母标题(如 "A R T I C L E I N F O", "A B S T R A C T")
            if re.match(r"^\s*A\s*R\s*T\s*I\s*C\s*L\s*E\s+I\s*N\s*F\s*O\s*$", stripped_ln, re.IGNORECASE):
                continue
            if re.match(r"^\s*A\s*B\s*S\s*T\s*R\s*A\s*C\s*T\s*$", stripped_ln, re.IGNORECASE):
                continue
            # 双栏PDF提取时 ARTICLE INFO 和 ABSTRACT 可能在同一行
            if re.match(r"^\s*A\s*R\s*T\s*I\s*C\s*L\s*E\s+I\s*N\s*F\s*O\s+A\s*B\s*S\s*T\s*R\s*A\s*C\s*T\s*$", stripped_ln, re.IGNORECASE):
                continue
            # 过滤DOI行(可能独立"DOI"一行,下一行才是链接)
            if re.match(r"^\s*DOI\s*$", stripped_ln, re.IGNORECASE):
                prev_was_doi = True
                continue
            if prev_was_doi and re.match(r"^\s*[:：]?10\.", stripped_ln):
                prev_was_doi = False
                continue
            prev_was_doi = False
            # 过滤孤立的中图分类号/文献标识码代码行(如 "TF803.25 A")
            if re.match(r"^\s*[A-Z]+\d+\.\d+\s+[A-Z]\s*$", stripped_ln):
                continue
            # 过滤纯分隔符残留行(如 "; ; ; ;")
            if re.match(r"^\s*[;；,\s]+$", stripped_ln):
                continue
            # 过滤邮箱行
            if re.match(r"^\s*E-?mail\s*[:：]", stripped_ln, re.IGNORECASE):
                continue
            # 过滤"第一作者/通信作者/通讯作者"说明行
            # 兼容"信作者"(PDF提取时"通讯作者"丢失"通讯"两字的碎片)
            if re.match(r"^\s*(第一作者|通信作者|通讯作者|信作者)", stripped_ln):
                continue
            # 过滤版权声明行(如 "2023TheKoreanSociety..." / "© 2023 Elsevier..." / "PublishedbyElsevier")
            if re.search(r"Published\s*by\s*Elsevier|All\s*rights\s*reserved", stripped_ln, re.IGNORECASE):
                continue
            if re.match(r"^\s*\d{4}\s*The\s*Korean\s*Society", stripped_ln, re.IGNORECASE):
                continue
            # 过滤ISSN+版权行(如 "1226-086X/2023TheKoreanSociety...")
            if re.match(r"^\s*\d{4}-\d{4}[A-Z/]", stripped_ln):
                continue
            # 过滤"reserved."独立行(双栏PDF提取"All rights reserved."的碎片)
            if re.match(r"^\s*reserved\.?\s*$", stripped_ln, re.IGNORECASE):
                continue
            # 过滤KEY WORDS行(英文关键词标签,可能未被关键词提取捕获)
            if re.match(r"^\s*KEY\s*WORDS?\s*[:：]?", stripped_ln, re.IGNORECASE):
                continue
            # 过滤英文引用行(含 "et al." 或 "[J]" 期刊文章标记)
            # 如 "LI Tianyu, HUANG Lingyun, GAO Wencheng, et al. Leaching Behavior..."
            if re.search(r"\bet\s+al\b", stripped_ln) and re.search(r"[A-Z][a-z]+", stripped_ln):
                continue
            if re.search(r"\[J[\].J]]", stripped_ln):
                continue
            # 过滤英文引用格式行: 全大写姓+名, 逗号分隔多个作者
            # 如 "QU Wenkai, YANG Yingbao, ZHANG San, LI Si"
            if re.match(r"^\s*[A-Z]{2,}\s+[A-Z][a-z]+,\s*[A-Z]{2,}\s+[A-Z][a-z]+,", stripped_ln):
                continue
            # 过滤期刊引用格式行: 含年份+期号+页码 (如 "..., 2026(1): 1-8.")
            if re.search(r"\d{4}\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+\s*-\s*\d+", stripped_ln):
                continue
            # 过滤英文作者行: 全大写姓+首字母大写名, 无逗号, 含2+个作者
            # 如 "GAO Jian !REN Xingyun 1" / "ZHOU Huaicheng JIANG Liang" / "YU Bingjun 2 QIAN Linmao?"
            if len(re.findall(r"[A-Z]{2,}\s+[A-Z][a-z]+", stripped_ln)) >= 2 and len(stripped_ln) <= 80:
                continue
            # 过滤单个英文作者行: 全大写姓(4+字母)+首字母大写名, 短行, 可能含上标符号/数字
            # 如 "ZHANG Honglin ?" / "QIAN Linmao 2"
            if len(stripped_ln) <= 40 and \
               re.match(r"^[A-Z]{2,}\s+[A-Z][a-z]+\s*[?!\d\s]*$", stripped_ln):
                continue
            # 过滤英文标题对照行: 中文文档中,关键词后的英文短行(标题,非完整句子)
            # 如 "Research on Tribochemical Mechanism in Chemical Mechanical" / "Polishing of GaAs"
            # 特征: 全英文, 首字母大写词, 不含句号/分号(不是完整句子), 短行(<=80)
            if is_chinese_doc and len(stripped_ln) <= 80 and \
               re.match(r"^[A-Z][a-z]+(\s+[A-Za-z]+)+$", stripped_ln) and \
               not re.search(r"[。.;；]", stripped_ln):
                continue
            # 过滤作者列表行(英文论文PDF提取顺序混乱时,作者列表可能落入引言)
            # 如 "Jiacheng Li a, Jiao Shen b, Xuelian Zheng a, Tian C. Zhang c, Yuan Wang a,*, Shaojun Yuan a,*"
            if self._is_abstract_author_list_line(stripped_ln):
                continue
            # 过滤机构/地址行(摘要开头的元信息,可能落入引言)
            # 如 "a Low-Carbon Technology & Chemical Reaction Engineering Lab, ..."
            if self._is_abstract_affiliation_line(stripped_ln):
                continue
            # 过滤中文机构行(中文论文PDF提取顺序混乱时,机构信息可能落入引言)
            # 如 "2.中国电子科技集团第十三研究所集成电路国家重点实验室 ,河北石家庄 050000)"
            # 如 "(1.中国空间技术研究院 ,北京 100094;2.空间电源系统技术创新联合实验室,北京 100094)"
            if _is_chinese_affiliation_fragment(stripped_ln):
                continue
            # 过滤元信息行(Cite as/Published online/Received/基金/DOI等)
            if self._is_abstract_metadata_info_line(stripped_ln):
                continue
            # 过滤Highlights bullet行(以•/·/▪开头的列表项)
            # 如 "• A Cu In NP s/CF electrode was prepared..."
            # 同时过滤bullet续行(以小写字母开头的短行),使用状态跟踪
            is_bullet = bool(re.match(r"^\s*[•·▪]\s*", stripped_ln))
            if is_bullet:
                in_bullet_block = True
                continue
            if in_bullet_block:
                # 检查是否应该退出bullet块
                # 长行(>80字符)认为是正文,退出
                if len(stripped_ln) > 80:
                    in_bullet_block = False
                # 以大写字母开头且以句号结尾(完整句子),退出
                elif re.match(r"^[A-Z]", stripped_ln) and re.search(r"[.!?]$", stripped_ln):
                    in_bullet_block = False
                # 否则,认为是bullet续行,过滤
                else:
                    continue
            remaining_lines.append(ln)

        remaining = "\n".join(remaining_lines).strip()

        # 对中文文档: 提取并保留英文摘要(如果有)
        # 原则: 原封不动保留正文内容,英文摘要是正文的一部分,不应过滤
        if is_chinese_doc and doc.abstract:
            # 注意: 终结符用 [\u4e00-\u9fff]{4,} 而非单个中文字符,
            # 避免被中间夹带的短中文行(如基金信息"本科研业务专项(桂农科...)")截断
            # 加入章节标题终止符: 避免英文摘要跨越章节边界(如 "1 引言" / "1 Introduction")
            m_en = re.search(
                r"(?:^|\n)\s*(?:abstract|a\s*b\s*s\s*t\s*r\s*a\s*c\s*t)\s*[:：]?\s*"
                r"(.*?)(?=\n\s*(?:key\s*words?|关\s*键\s*词|中图分类号|CLC\s*num|"
                r"文献标识码|[\u4e00-\u9fff]{4,}|"
                r"\d+[\.\s、]\s*(?:引\s*言|introduction|前\s*言|方\s*法|method|"
                r"材\s*料\s*与\s*方\s*法|结\s*果|result|结\s*论|conclusion))|$)",
                remaining, re.IGNORECASE | re.DOTALL,
            )
            if m_en and m_en.group(1).strip():
                en_abstract = m_en.group(1).strip()
                # 清理英文摘要(元信息前缀/版权声明/关键词标签)
                en_abstract = self._clean_abstract_metadata(en_abstract)
                en_abstract = self._clean_abstract_tail(en_abstract)
                en_abstract = self._clean_abstract_keyword_labels(en_abstract)
                # 清理英文摘要中夹带的短中文行(如基金信息/通讯作者等)
                en_abstract = self._clean_en_abstract_chinese_residue(en_abstract)
                if en_abstract:
                    # 合并英文摘要的多行为单一段落(空行替换为换行)
                    # 双栏PDF提取时英文摘要被分成多行,行间有空行,需合并
                    en_abstract = re.sub(r"\n\s*\n", "\n", en_abstract).strip()
                    # 追加到中文摘要后面
                    doc.abstract = doc.abstract + "\n\n" + en_abstract
                # 从 remaining 中移除英文摘要(避免重复输出)
                remaining = (remaining[:m_en.start()] + "\n" + remaining[m_en.end():]).strip()

        # 对中文文档: 过滤英文标题/作者/机构等非正文内容
        # 原则: 原封不动保留正文内容,但英文标题/作者/机构不是正文,应过滤
        # 注意: 英文摘要已在上方提取,此处不会误删
        if is_chinese_doc:
            filtered_lines = []
            for ln in remaining.splitlines():
                stripped_ln = ln.strip()
                if not stripped_ln:
                    filtered_lines.append("")
                    continue
                # 含中文的行: 过滤明显的元信息,保留正文内容
                if re.search(r"[\u4e00-\u9fff]", stripped_ln):
                    # 过滤基金信息行(如 "本科研业务专项(桂农科2026YT013)")
                    if re.search(r"基金|专项|资助|项目", stripped_ln) and len(stripped_ln) <= 80:
                        continue
                    # 过滤期刊页眉(如 "中国瓜菜 第 39 卷")
                    if re.search(r"第\s*\d+\s*卷", stripped_ln) and len(stripped_ln) <= 40:
                        continue
                    # 过滤期刊运行标题(如 "第 5期 边德军 ,等" / "第 2 期 秦,玉等燕:硒,等砷:...")
                    if re.match(r"^\s*第\s*\d+\s*期\s+[\u4e00-\u9fff]", stripped_ln) and len(stripped_ln) <= 80:
                        continue
                    # 过滤期刊页眉(论文标题+页码,如 "有色金属冶炼含砷铁酸性废水处理工艺设计方案 153")
                    # 特征: 中文长标题(>=10字符) + 末尾数字,短行
                    if (len(stripped_ln) <= 60
                            and re.match(r"^[\u4e00-\u9fff]{10,}\s+\d+\s*$", stripped_ln)):
                        continue
                    # 过滤收稿/录用日期行
                    if re.match(r"^\s*(收稿|录用|发布)\s*日期", stripped_ln):
                        continue
                    # 过滤通讯作者行
                    if re.match(r"^\s*[（(]?\s*\*?\s*通讯作者", stripped_ln) and len(stripped_ln) <= 40:
                        continue
                    # 过滤文章引用格式行
                    if re.match(r"^\s*文章引用", stripped_ln):
                        continue
                    filtered_lines.append(ln)
                    continue
                # 纯英文行: 过滤明显的非正文内容
                # ABSTRACT 标题行/内容行(英文摘要已被提取,此处过滤残余)
                if re.match(r"^\s*A\s*B\s*S\s*T\s*R\s*A\s*C\s*T\s*[:：]?", stripped_ln, re.IGNORECASE):
                    continue
                # KEY WORDS / KEYWORDS 行
                if re.match(r"^\s*KEY\s*WORDS?\s*[:：]?", stripped_ln, re.IGNORECASE):
                    continue
                # 英文作者列表行(全大写姓+名,逗号分隔,如 "PENG Jun1,2)，SUN Wei1)")
                if re.match(r"^\s*[A-Z]{3,}\s+[A-Z][a-z]+\d", stripped_ln):
                    continue
                # 英文作者列表行(粘连形式,如 "ZhangQinxi1 ZhangXuedong1")
                if re.match(r"^\s*[A-Z][a-z]+[A-Z][a-z]+\d", stripped_ln):
                    continue
                # 粘连的英文标题(不含空格/数字,含多个大小写边界,长度>=20)
                # 如 "ExperimentalStudyonLeachingofSP-MOCSolidified"
                # 特征: 多个驼峰单词粘连,无空格分隔,是PDF提取时的英文标题
                if (len(stripped_ln) >= 20 and " " not in stripped_ln
                        and not re.search(r"\d", stripped_ln)
                        and not re.search(r"[\u4e00-\u9fff]", stripped_ln)):
                    # 统计大小写边界数量(小写→大写 或 大写→小写)
                    boundaries = sum(1 for i in range(1, len(stripped_ln))
                                     if (stripped_ln[i-1].islower() and stripped_ln[i].isupper())
                                     or (stripped_ln[i-1].isupper() and stripped_ln[i].islower()))
                    if boundaries >= 3:
                        continue
                # 含空格的英文标题对照行(中文文档中,引言前的英文短行,非完整句子)
                # 如 "Interactive effects of selenium and arsenic on..." (首字母大写)
                # 或 "alkali slag in antimony smelting" (全小写,英文标题对照)
                # 或 "330 GH z GaAs m onolithic integrated sub-harm onic m ixer" (含数字,双栏PDF字符被空格分隔)
                # 特征: 纯英文(允许含数字),无标点(句号/分号/逗号),无括号(避免化学式),长度>=20,首字母大小写或数字均可
                if (len(stripped_ln) >= 20
                        and not re.search(r"[.。;；,，!?！？()（）]", stripped_ln)
                        and not re.search(r"[\u4e00-\u9fff]", stripped_ln)
                        and stripped_ln.count(" ") >= 3
                        and re.match(r"^[A-Za-z0-9]", stripped_ln)):
                    continue
                # 收稿/修订/接受日期行(英文,如 "Received date:2016-09-19,revised date:2016-12-13")
                # 特征: 行首"Received/Accepted/Published/Revised"+可选"date"+冒号
                if re.match(r"^\s*(Received|Accepted|Published|Available\s+online|Revised)\s*(date)?\s*[:：]", stripped_ln, re.IGNORECASE):
                    continue
                # 基金信息续行(如 "of china(ZYGX2015J017),International Cooperation Program of China(2014DFA11110)")
                # 特征: 含基金编号(括号内大写字母+数字) 或 含"of China"基金关键词, 短行(<=120)
                # 注意: 限制行长度避免误伤正文中提到基金的长段
                if (len(stripped_ln) <= 120
                        and not re.search(r"[\u4e00-\u9fff]", stripped_ln)
                        and (re.search(r"\([A-Z]{2,}\d{3,}\)", stripped_ln)
                             or re.search(r"Foundation\s+of\s+China|Cooperation\s+Program\s+of\s+China|National\s+Natural\s+Science\s+Foundation", stripped_ln, re.IGNORECASE))):
                    continue
                # 英文关键词对照行(分号分隔的英文短语,如 "migration and transformation; matte smelting; ...")
                # 特征: 含2+个分号分隔的英文短语,无句号,无中文
                if (not re.search(r"[.。]", stripped_ln)
                        and not re.search(r"[\u4e00-\u9fff]", stripped_ln)
                        and stripped_ln.count(";") >= 2
                        and re.match(r"^[A-Za-z]", stripped_ln)):
                    continue
                # 英文机构行(含机构关键词)
                # 扩展关键词: 加入 Ministry/Bureau/Agriculture/Rural/Extension/Center/County
                if re.search(r"University|Institute|Laboratory|College|Department|Academy|School\s+of|Co\.,?\s*Ltd|Ministry|Bureau|Agriculture|Rural|Extension|Center|County", stripped_ln, re.IGNORECASE):
                    continue
                # 保留其他英文行(可能是化学式、数据、正文片段等)
                filtered_lines.append(ln)
            remaining = "\n".join(filtered_lines).strip()

        # 注: 不再按段落过滤纯英文段落——英文摘要是正文的一部分,不应过滤
        # 元信息(页眉页脚/DOI/邮箱/版权声明等)已由 cleaner 和上方 remaining_lines 过滤处理

        if remaining:
            intro = Section(heading="引言", section_type="introduction", level=1)
            for para in re.split(r"\n\s*\n", remaining):
                if para.strip():
                    intro.add_paragraph(para.strip())
            # 避免与后续真正的 introduction 章节重复,仅当尚无 introduction 时加入
            if not any(s.section_type == "introduction" for s in doc.sections):
                doc.sections.insert(0, intro)
