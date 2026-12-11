# -*- coding: utf-8 -*-
"""格式清洗模块。

输入: 按页分隔的原始文本列表 (List[str])
输出: 单一清洗后文本字符串

主要工作:
    1. 去除独立页码行
    2. 去除跨页重复出现的页眉/页脚(顶部 N 行、底部 N 行)
    3. 规整空白: 合并多余空行、去除行首尾空白
    4. 过滤过短的噪声行
    5. 统一编码字符(全角空格、零宽字符等)
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from typing import Dict, List

from config import ProcessingConfig


# 独立页码行: 仅含数字或 "第 X 页 / Page X" 等模式
# 注意: 中文期刊常用 ‐(U+2010) 连字符包裹页码,如 "‐ 16‐"
_PAGE_NUMBER_PATTERNS = [
    re.compile(r"^\s*\d+\s*$"),
    re.compile(r"^\s*[-—‐]\s*\d+\s*[-—‐]\s*$"),
    re.compile(r"^\s*第\s*\d+\s*页\s*$", re.IGNORECASE),
    re.compile(r"^\s*page\s*\d+\s*(of\s*\d+)?\s*$", re.IGNORECASE),
    re.compile(r"^\s*\d+\s*of\s*\d+\s*$", re.IGNORECASE),
]

# 零宽/不可见字符
_INVISIBLE_CHARS = re.compile(r"[\u200b\u200c\u200d\ufeff\u00a0]")
# 全角空格 -> 半角
_FULLWIDTH_SPACE = "\u3000"
# PDF 字形缺失占位符,如 (cid:999)
_CID_PLACEHOLDER = re.compile(r"\(cid:\d+\)")
# 期刊页眉特征: 期刊名 + 卷期 + 页码(每页页码不同,故用前缀匹配)
# 注意: PDF 字形缺失时 "Purification" 可能被 (cid:999) 占位符损坏，
#       经 _CID_PLACEHOLDER 清洗后变为 "Purication"，故用 Pur\w*cation 容错
_JOURNAL_HEADER_PREFIXES = [
    re.compile(r"^\s*Separation\s+and\s+Pur\w*cation\s+Technology", re.IGNORECASE),
    re.compile(r"^\s*Journal\s+of\s+", re.IGNORECASE),
    re.compile(r"^\s*ScienceDirect", re.IGNORECASE),
    re.compile(r"^\s*Contents\s+lists\s+available\s+at\s+ScienceDirect", re.IGNORECASE),
    re.compile(r"^\s*www\.elsevier\.com", re.IGNORECASE),
    re.compile(r"^\s*Elsevier", re.IGNORECASE),
    re.compile(r"^\s*journal\s+homepage\s*:", re.IGNORECASE),
    re.compile(r"^\s*Chemical\s+Engineering\s+Journal", re.IGNORECASE),
    re.compile(r"^\s*Materials\s+Science\s+and\s+Engineering", re.IGNORECASE),
]
# 页脚元信息模式: 通讯作者/邮箱/DOI/收稿日期/版权声明等
# 注意: PDF 提取时连字(无空格)很常见,模式需兼容 "nCorrespondingauthor." / "E-mailaddress:" 等
_FOOTER_METADATA_PATTERNS = [
    # 通讯作者: * Corresponding / ** Corresponding / nCorrespondingauthor. / 通信作者：
    re.compile(r"^\s*\*+\s*Corresponding\s+author", re.IGNORECASE),
    re.compile(r"^\s*\w*corresponding\s*author\b", re.IGNORECASE),
    re.compile(r"^\s*通\s*信\s*作\s*者\s*[:：]", re.IGNORECASE),
    # E-mail / E-mail addresses: (含连字无空格版本,复数形式)
    re.compile(r"^\s*\**\s*E-?mail\s*(address(es)?)?\s*[:：]", re.IGNORECASE),
    # E-mail 后直接跟邮箱地址(无冒号): "* E-mail xxx@xxx" / "E-mail xxx@xxx"
    re.compile(r"^\s*\**\s*E-?mail\s+\S+@", re.IGNORECASE),
    re.compile(r"^\s*https?://doi\.?\.?org?/", re.IGNORECASE),  # DOI URL (含拆分残余 "https://doi.")
    re.compile(r"^\s*Received\s+\d", re.IGNORECASE),
    re.compile(r"^\s*Accepted\s+\d", re.IGNORECASE),
    re.compile(r"^\s*Available\s+online", re.IGNORECASE),
    re.compile(r"^\s*\d{4}-\d{4}/©", re.IGNORECASE),
    # ISSN+年份+版权声明: "1226-086X/ 2023 The Korean Society..." / "1226-086X/2023..."
    # 注意: ISSN末位可能是X(校验位),用[\dX]兼容
    re.compile(r"^\s*\d{4}-\d{3}[\dXx]/\s*\d{4}\s", re.IGNORECASE),
    # Elsevier 期刊版权行: "0308-8146/ © 2020 Elsevier Ltd." (ISSN/ © 年份 Elsevier)
    # 兼容有无空格: "0308-8146/© 2020" / "0308-8146/ © 2020"
    re.compile(r"^\s*\d{4}-\d{4}/\s*©\s*\d{4}\s+Elsevier", re.IGNORECASE),
    # Elsevier 版权声明: "© 2020 Elsevier Ltd." / "© 2020 The Authors"
    re.compile(r"^\s*©\s*\d{4}\s+Elsevier\s+(Ltd|B\.?\s*V\.?)", re.IGNORECASE),
    # Hans 出版社 DOI 页眉: "DOI: 10.12677/meng.2018.52008 56 冶金工程"
    # 特征: 行首"DOI:"+数字+期刊缩写+页码+中文期刊名
    re.compile(r"^\s*DOI\s*[:：]\s*\d+\.\d+/[\w.]+\s*\d+\s+[\u4e00-\u9fff]+", re.IGNORECASE),
    # "Published by Elsevier B.V. All rights reserved." (不以©开头)
    re.compile(r"^\s*Published\s+by\s+Elsevier\s+B\.?\s*V\.?", re.IGNORECASE),
    # 版权声明: © 2014 Elsevier / &2014Elsevier (PDF连字 & 代替 ©)
    re.compile(r"^\s*[&©]\s*\d{4}\s*Elsevier", re.IGNORECASE),
    re.compile(r"^\s*©\s*\d{4}\s+Published\s+by\s+Elsevier", re.IGNORECASE),
    re.compile(r"^\s*CRediT\s+authorship", re.IGNORECASE),
    re.compile(r"^\s*Declaration\s+of\s+competing", re.IGNORECASE),
    re.compile(r"^\s*Data\s+(?:will\s+be\s+)?made\s+available", re.IGNORECASE),
    re.compile(r"^\s*Please\s+cite\s+this\s+article", re.IGNORECASE),
    re.compile(r"^\s*Project\s*support", re.IGNORECASE),
    re.compile(r"^\s*Foundation\s+of\s+China", re.IGNORECASE),
    # 注意: 关键词行("Keywords:" / "Key words：") 不在此处删除
    # structurer 会识别关键词标记并提取, 删除会导致关键词丢失
    # 通讯作者地址续行残余: 如 "650093, China." (前一行 * Corresponding author 已被过滤)
    re.compile(r"^\s*\d{5,6}\s*,\s*[A-Z][a-zA-Z]+\.?\s*$"),
    # 独立邮箱行(不带 E-mail address 前缀): 如 "20080063@kust.edu.cn (Y. Li)."
    re.compile(r"^\s*[\w.+-]+@[\w.-]+\s*(\([^)]*\))?\.?\s*$"),
    # 中文期刊页脚: 收稿日期(可能因双栏分割出现字符重复: "收收稿稿日日期期：：")
    re.compile(r"^\s*(收)\1?(稿)\2?(日)\3?(期)\4?\s*[:：]", re.IGNORECASE),
    # 作者简介
    re.compile(r"^\s*作\s*者\s*简\s*介\s*[:：]", re.IGNORECASE),
    # 基金项目
    re.compile(r"^\s*基\s*金\s*项\s*目\s*[:：]", re.IGNORECASE),
    # 中图分类号/文献标识码/文章编号
    re.compile(r"^\s*中\s*图\s*分\s*类\s*号\s*[:：]", re.IGNORECASE),
    re.compile(r"^\s*文\s*献\s*标\s*识\s*码\s*[:：]", re.IGNORECASE),
    re.compile(r"^\s*文\s*章\s*编\s*号\s*[:：]", re.IGNORECASE),
    # 作者简介续行: 职称/研究方向开头(双栏分割导致续行散落)
    re.compile(r"^\s*(初级|中级|高级|正高|副高)\s*职\s*称", re.IGNORECASE),
    re.compile(r"^\s*研\s*究\s*方\s*向\s*[:：为]", re.IGNORECASE),
    # 期刊页眉(作者名+期刊名+卷期页码): "J. Wang et al. Physica B 711 (2025) 417293"
    re.compile(r"^\s*J\.\s*\w+\s+et\s+al\.?\b", re.IGNORECASE),
    # 通用期刊页眉: 任意缩写名+et al+期刊信息(如 "Z. Zhao et al. J o u r n a l o f H a z a r d o u s M a t e r i a l s")
    # 注意: 期刊名可能含字间空格(J o u r n a l),用 .{0,3}? 兼容
    re.compile(r"^\s*[A-Z]\.\s*[A-Z][a-z]+\s+et\s+al\.?\s+\S.*(?:Journal|Science|Acta|Trans|Materials|Chemical|Sensors|Actuators|Research|Environment)", re.IGNORECASE),
    # 期刊页眉(无et al): "R. Furue et al. / Sensors and Actuators B 240 (2017) 657–663 659"
    re.compile(r"^\s*[A-Z]\.\s*[A-Z][a-z]+\s+et\s+al\.?\s*[/／]\s*\S", re.IGNORECASE),
    # 运行标题: 页码+作者+et al+期刊信息 (如 "3136 Bai-qi SUN, et al/Trans. Nonferrous Met. Soc. China 35(2025) 3134−3146")
    re.compile(r"^\s*\d+\s+\S+.*et\s+al\.?\s*[/／]", re.IGNORECASE),
    # 期刊名带字间空格的运行标题: "J o u r n a l o f H a z a r d o u s M a t e r i a l s415(2021)125642"
    # 特征: 单字符(J/o/u/r/n/a/l)被空格分隔,后接卷(年)页码
    re.compile(r"^\s*(?:[A-Za-z]\s){8,}[A-Za-z]\s*\d+\s*\(\d{4}\)\s*\d+", re.IGNORECASE),
    # 中文期刊页眉: 年月+期刊名+页码 (如 "2025年 9月下 世界有色金属 189")
    re.compile(r"^\s*\d{4}\s*年\s*\d+\s*月\S{0,8}\s+\D+\d+\s*$"),
    # 页码+中文期刊名+年月 (如 "190 世界有色金属 2025年 9月下")
    re.compile(r"^\s*\d+\s+[\u4e00-\u9fff]{2,}\s+\d{4}\s*年"),
    # 间隔字母期刊名: "P h y s i c a B : C o n d e n s e d M a t t e r"
    re.compile(r"^\s*(?:\w\s){5,}\w\s*[:：]", re.IGNORECASE),
    # DOI 拆分残余: "org/10.1016/..." (前一行 "https://doi." 已被过滤)
    re.compile(r"^\s*org/10\.\d{4,}/", re.IGNORECASE),
    # Appendix/Supplementary data 标记
    re.compile(r"^\s*Appendix\s+[A-Z]\.\s+Supplementary", re.IGNORECASE),
    re.compile(r"^\s*Supplementary\s+data\s+to\s+this\s+article", re.IGNORECASE),
    # 中文期刊"开放科学(资源服务)标识码(OSID)"标记
    re.compile(r"^\s*开\s*放\s*科\s*学\s*[\(（].*?标\s*识\s*码", re.IGNORECASE),
    # 作者单位英文续行: "2.ChinaStateScienceDingshiEnvironmentEngineeringCo.,Ltd.,Beijing100015,China)"
    # 特征: 数字+.开头,含机构关键词(Co./Ltd./University/Institute等),以)结尾
    re.compile(r"^\s*\d+\.\s*\w*(China|Co\.|Ltd\.|University|Institute|College|Laboratory|Department|Academy|Engineering|Technology|Ministry|Bureau)", re.IGNORECASE),
    # 英文作者行(Elsevier/ScienceDirect 风格): "Andrzej Strugała a" / "Stanis aw Budzyn" / "R. Furue et al."
    # 特征: 行首大写字母开头名+逗号/空格+多个大写名,长度<=60,不含句号
    # 注意: 限制行长度和不允许句末标点,避免误伤正文
    re.compile(r"^\s*[A-Z][a-z]+\s+[A-Z][a-z]+\s*[,a-d]\s*$", re.IGNORECASE),
    # 英文作者机构行(含部门+大学): "a Faculty of Energy and Fuels, AGH University"
    re.compile(r"^\s*[a-d]\s+(Faculty|Department|Institute|College|School|Center|Centre|Laboratory|Division)", re.IGNORECASE),
    # 英文机构+地址行: "AGH University of Science and Technology, Krakow, Poland"
    re.compile(r"^\s*[A-Z][a-zA-Z]+\s+(University|Institute|College|School|Society|Academy)\s+of\s+", re.IGNORECASE),
    # Hans 出版社版权声明: "Copyright © 2018 by authors and Hans Publishers Inc."
    re.compile(r"^\s*Copyright\s*©\s*\d{4}\s*by\s*authors\s+and\s+Hans\s+Publishers", re.IGNORECASE),
    # Creative Commons 许可声明: "This work is licensed under the Creative Commons..."
    re.compile(r"^\s*This\s+work\s+is\s+licensed\s+under\s+the\s+Creative\s+Commons", re.IGNORECASE),
    # CC BY 标记独立行
    re.compile(r"^\s*CC\s*BY\s*$", re.IGNORECASE),
    # 中文期刊页眉: 期刊名双字重复(如"中中 国国 瓜瓜 菜菜")
    # 特征: 每个中文字符重复2次; 行中可能还含卷期信息(如"2026，39（2）：143-151 中中国国瓜瓜菜菜")
    # 注意: 此模式在 _is_footer_metadata 中用 search 匹配(非整行),需配合行长度限制
    re.compile(r"([\u4e00-\u9fff])\1([\u4e00-\u9fff])\2([\u4e00-\u9fff])\3([\u4e00-\u9fff])\4"),
    # 中文期刊"年,卷(期):页码"页眉: "2026,39(2):143-151" 或 "2026，39（2）：143-151"
    # 兼容全角标点; 不要求行尾匹配($),允许行后还有期刊名等内容
    re.compile(r"^\s*\d{4}\s*[,，]\s*\d+\s*[（(]\s*\d+\s*[)）]\s*[:：]\s*\d+\s*-\s*\d+"),
    # Hans 出版社页眉: "Metallurgical Engineering 冶金工程, 2018, 5(2), 55-61"
    re.compile(r"^\s*[A-Z][a-zA-Z]+\s+Engineering\s+[\u4e00-\u9fff]+\s*,\s*\d{4}\s*,\s*\d+\s*\(\d+\)\s*,\s*\d+\s*-\s*\d+\s*$", re.IGNORECASE),
    # Hans 出版信息行: "Published Online June 2018 in Hans. http://..."
    re.compile(r"^\s*Published\s+Online\s+\w+\s+\d{4}\s+in\s+Hans\b", re.IGNORECASE),
    # Environmental Science & Technology 期刊页眉(含被切形式和全角&)
    # 如 "Environm ental Science＆ Technology M ay 2010"
    re.compile(r"Environm\s*ental\s*Science\s*[&＆]\s*Technology", re.IGNORECASE),
    # 中文期刊栏目页眉: "试验研究" 独立短行(2-4字,常出现在第1页顶部)
    # 注意: 只过滤独立短行,正文中的"试验研究"不会被过滤(cleaner按行处理)
    re.compile(r"^\s*试验研究\s*$"),
    # 中文期刊页眉: 期刊名 + "第 X 卷/期" (如 "中国瓜菜 第 39 卷" / "有色金属 第 5 期")
    # 注意: 行首匹配 + 行尾要求(短行),避免误伤正文中"第3卷第2期"等描述
    re.compile(r"^\s*[\u4e00-\u9fff]{2,8}\s*第\s*\d+\s*[卷期][\s\d]*$"),
    # 中文期刊运行标题: "第 X 期 作者名,等" (如 "第 5期 边德军 ,等")
    # 特征: 短行,以"第 X 期"开头,后跟中文姓名+逗号+"等"
    re.compile(r"^\s*第\s*\d+\s*期\s+[\u4e00-\u9fff]{2,4}\s*[，,]\s*等\s*$"),
    # 中文期刊运行标题(双字污染版): "第 2 期 秦,玉等燕:硒,等砷:..." (每个字重复2次夹杂标点)
    # 特征: 行首"第 X 期 中文",含多个逗号和冒号,中文字符占比>60%
    re.compile(r"^\s*第\s*\d+\s*期\s+[\u4e00-\u9fff].*[,，].*[:：]"),
    # 中文期刊页眉: 论文标题/期刊名+页码 (如 "有色金属冶炼含砷铁酸性废水处理工艺设计方案 153")
    # 特征: 短行(<=50),中文标题(>=10字符) + 末尾数字(页码)
    re.compile(r"^\s*[\u4e00-\u9fff]{10,}\s+\d+\s*$"),
    # 中文期刊运行标题(双字污染版,无卷期前缀): "秦,玉等燕:硒,等砷:交硒互砷作交用互对作芸用薹对属芸蔬薹菜属抗蔬氧菜化抗系氧统化的系影统响的影响"
    # 特征: 中文+标点中,每个汉字重复2次(如"秦秦,玉玉等燕燕:硒硒,等砷砷:"),长度>=20
    # 用search匹配,限制行长度<=80
    re.compile(r"([\u4e00-\u9fff])\1([,，:：、])\s*([\u4e00-\u9fff])\3"),
    # CRediT 作者贡献声明(各种粘连/空格变体): "CR edi T authorship" / "CRediT authorship"
    re.compile(r"^\s*cr\s*ed?i\s*t\s+authorship", re.IGNORECASE),
    # 期刊作者简介(中文): 含"男/女"+出生年+"教授/副教授/博士/工程师"
    re.compile(r"^\s*[男女]\s*[，,]?\s*\d{4}\s*年\s*[出生]?", re.IGNORECASE),
    # 期刊作者简介(博士/教授研究方向): "(19XX-)XX,XX,博士,教授,主要从事"
    re.compile(r"^\s*\(\s*\d{4}\s*-\s*\)?\s*[\u4e00-\u9fff]"),
    # 引用格式行: "引用格式:李田玉, 黄凌云,..." / "引用格式：..."
    re.compile(r"^\s*引\s*用\s*格\s*式\s*[:：]"),
    # DOI 行(中文期刊): "DOI: 10.20237/j.issn.1007-7545.2026.01.001."
    re.compile(r"^\s*DOI\s*[:：]\s*10\.\d+", re.IGNORECASE),
    # 期刊网站行: "· 2 · 有色金属(冶炼部分)( https://mete.cbpt.cnki.net/)"
    re.compile(r"^\s*[·•・]\s*\d+\s*[·•・]\s*[\u4e00-\u9fff]+.*https?://"),
    # 中文期刊页眉/页脚: "·数字· 中文期刊名" (如 "·160· 能源环境保护" / "·162· 能源环境保护")
    # 特征: ·数字·开头 + 中文期刊名(2-8字),短行
    re.compile(r"^\s*[·•・]\s*\d+\s*[·•・]\s*[\u4e00-\u9fff]{2,8}\s*$"),
    # 中文期刊页眉: "期刊名 年份 年 月" (如 "中国有色金属学报 2021 年 6 月")
    # 特征: 中文期刊名(>=4字) + 4位年份 + "年" + 1-2位月 + "月",短行
    re.compile(r"^\s*[\u4e00-\u9fff]{4,12}\s*\d{4}\s*年\s*\d{1,2}\s*月\s*$"),
    # 中文期刊页脚: 页码+栏目名+期刊名+卷号 (如 "3516 综合评述硅酸盐通报第 34卷")
    # 特征: 行首数字(页码) + 中文栏目名 + 中文期刊名 + "第 X 卷"
    re.compile(r"^\s*\d+\s+[\u4e00-\u9fff]{2,6}\s+[\u4e00-\u9fff]{2,8}\s*第\s*\d+\s*卷"),
    # 中文期刊页眉/页脚: "第 X卷第 X期期刊名 Vo1.XX No.XX" (如 "第 34卷第 12期硅酸盐通报 Vo1.34 No.12")
    re.compile(r"^\s*第\s*\d+\s*卷\s*第\s*\d+\s*期\s*[\u4e00-\u9fff]+\s*Vo[l1]\.\s*\d+", re.IGNORECASE),
    # email 信息行(独立行或仅含email): "zhengkan@ njust. edu. cn." / ",1394885997@ qq. com."
    # 兼容行首逗号和多种结尾符(.;。)
    re.compile(r"^\s*[,\s]*[\w\.\-]+\s*@\s*[\w\.\s]+\.\s*(?:com|cn|edu|org|net)\s*[;。.]?\s*$", re.IGNORECASE),
    # Elsevier 版权声明: "0304-3894/$ – see front matter © 2007 Elsevier B.V. All rights reserved."
    # 特征: ISSN号/$ + "see front matter" + "Elsevier"
    re.compile(r"^\s*\d{4}-\d{3,4}[/＼\\]\$\s*[-–]\s*see\s+front\s+matter", re.IGNORECASE),
    re.compile(r"^\s*[·•・]?\s*see\s+front\s+matter\s*©\s*\d{4}\s+Elsevier", re.IGNORECASE),
    # Elsevier 期刊页眉: "S. Kundu, A.K. Gupta / Journal of Hazardous Materials 153 (2008) 434–443"
    # 特征: 作者缩写名(1-2个首字母)+姓 + " / " + 期刊名 + 卷(年)页码
    # 注意: 作者格式可能是 "S. Kundu"(1首字母) 或 "A.K. Gupta"(2首字母)
    re.compile(r"^\s*\d*\s*[A-Z]\.(?:\s*[A-Z]\.)?\s*[\w\-]+,\s+[A-Z]\.(?:\s*[A-Z]\.)?\s*[\w\-]+\s*[/／]\s*Journal\s+of\s+Hazardous\s+Materials", re.IGNORECASE),
    # 通用 Elsevier 页眉: 任意作者缩写 + "/" + 期刊名 + 卷(年)页码
    # 匹配 "436 S. Kundu, A.K. Gupta / Journal..." 和 "S. Kundu, A.K. Gupta / Journal..."
    re.compile(r"^\s*\d*\s*[A-Z]\.(?:\s*[A-Z]\.)?\s*[\w\-]+,\s+[A-Z]\.(?:\s*[A-Z]\.)?\s*[\w\-]+\s*[/／]\s*[A-Z][a-zA-Z]+\s+\d+\s*\(\d{4}\)\s*\d+", re.IGNORECASE),
    # 脚注: "These authors contributed equally to this work..."
    re.compile(r"^\s*\d*\s*These\s+authors\s+contributed\s+equally", re.IGNORECASE),
    # 脚注: "Beijing 101408, PR China." 类作者单位信息(独立短行)
    re.compile(r"^\s*[\u4e00-\u9fffA-Z][\u4e00-\u9fffA-Za-z\s]{2,20}\s+\d{5,6}\s*,\s*PR\s+China\s*\.?\s*$", re.IGNORECASE),
    # 基金信息: "Fund:National Natural Science Foundation of China"
    re.compile(r"^\s*Fund\s*[:：]\s*National\s+Natural\s+Science\s+Foundation", re.IGNORECASE),
    # 收稿/修订/接受日期: "Received December 29, 2024; Revised February 28, 2025..."
    re.compile(r"^\s*Received\s+\w+\s+\d+,\s*\d{4}\s*;\s*Revised", re.IGNORECASE),
    # 期刊出版信息: "Surface Engineeri 025,38(5):99-106." 类
    re.compile(r"^\s*Surface\s+Engineer\w*\s+\d{3}\s*,\s*\d+\s*\(\d+\)\s*[:：]\s*\d+", re.IGNORECASE),
    # 中文期刊页眉: "安全与环境学报第卷第期" (期刊名+第X卷第X期,数字可能丢失)
    re.compile(r"^\s*安全与环境学报\s*第\s*\d*\s*卷?\s*第\s*\d*\s*期?\s*$"),
    # 中文期刊页眉: "中国瓜菜 第 卷" (期刊名+第+空格+卷,数字丢失)
    # 特征: 中文期刊名(2-6字) + 空格 + "第" + 空格 + "卷" (数字丢失)
    re.compile(r"^\s*[\u4e00-\u9fff]{2,6}\s+第\s*\d*\s*卷\s*$"),
    # 中文期刊双栏页眉: "第期 秦,玉等燕:硒,等砷:交硒互砷作交用..." (双栏提取字符交错)
    # 特征: "第期"/"第 期" 开头 + 空格 + 重复字符模式(含冒号)
    # 这种页眉是双栏PDF提取时左右栏页眉合并导致,字符交错重复
    re.compile(r"^\s*第\s*\d*\s*期\s+[\u4e00-\u9fff,，：:]+\s*[:：]\s*[\u4e00-\u9fff,，]"),
    # 中文期刊双栏页眉变体: "第期 秦玉,等燕:硒,等砷:..." (作者名+等+标题,字符交错)
    re.compile(r"^\s*第\s*\d*\s*期\s+[\u4e00-\u9fff]{2,4}[，,]\s*等"),
    # 中文期刊运行标题(作者名+等+:+论文标题+页码)
    # 如 "屈文开等:铜火法冶炼过程中砷的形态演变与砷脱除策略 ·309:"
    # 特征: 行首中文姓名(2-4字)+"等"+":" + 中间任意内容 + 末尾页码(带·或数字)
    re.compile(r"^\s*[\u4e00-\u9fff]{2,4}等\s*[:：]\s*[\u4e00-\u9fff].*[·•・]?\s*\d+\s*[·••:：]?\s*$"),
    # 中文期刊运行标题(作者名+等+:+论文标题,无页码,短行)
    # 如 "屈文开等:铜火法冶炼过程中砷的形态演变与砷脱除策略"
    # 特征: 行首中文姓名(2-4字)+"等"+":" + 中文标题, 整行<=80字符
    re.compile(r"^\s*[\u4e00-\u9fff]{2,4}等\s*[:：]\s*[\u4e00-\u9fff]{8,}\s*$"),
    # 中文期刊页眉/页脚: "第 X卷第 X期 [作者名]等: [论文标题]"
    # 如 "第 43 卷第 1 期 周啸厉等: 不同铁基改性生物质炭对砷 (Ⅲ) 的吸附效果及机制"
    # 特征: "第X卷第X期" 开头 + 中文姓名(2-4字)+"等"+":" + 论文标题
    re.compile(r"^\s*第\s*\d+\s*卷\s*第\s*\d+\s*期\s+[\u4e00-\u9fff]{2,4}等\s*[:：]"),
    # 中文期刊页眉/页脚变体: "第 X卷第 X期[作者名],等:[标题] 页码" (无空格,带页码)
    # 如 "第 31 卷第 6 期张煜,等:铜冶炼过程中脱砷技术综述及展望 1583"
    re.compile(r"^\s*第\s*\d+\s*卷\s*第\s*\d+\s*期[\u4e00-\u9fff]{2,4}[，,]?\s*等\s*[:：]"),
    # 中文期刊页眉/页脚: "期刊名 第 X卷第 X期" (期刊名+卷+期,无作者)
    # 如 "能源环境保护 第 39 卷第 4 期"
    re.compile(r"^\s*[\u4e00-\u9fff]{2,10}\s+第\s*\d+\s*卷\s*第\s*\d+\s*期\s*$"),
    # 中文期刊页眉/页脚: "[作者名]等: [论文标题] 第X期" (卷期在末尾)
    # 如 "胡德勇等:贵州省晴隆县废弃锑冶炼区锑砷重金属污染特征及迁移规律研究 第4期"
    # 特征: 行首中文姓名(2-4字)+"等"+":" + 论文标题 + 末尾"第X期"
    re.compile(r"^\s*[\u4e00-\u9fff]{2,4}等\s*[:：]\s*[\u4e00-\u9fff].*第\s*\d+\s*期\s*$"),
    # 中文期刊页眉/页脚: "第X卷 [作者名]等: [论文标题]" (只有卷,无期)
    # 如 "第40卷 胡德勇等:贵州省晴隆县废弃锑冶炼区锑砷重金属污染特征及迁移规律研究"
    # 特征: "第X卷" 开头 + 中文姓名(2-4字)+"等"+":" + 论文标题
    re.compile(r"^\s*第\s*\d+\s*卷\s+[\u4e00-\u9fff]{2,4}等\s*[:：]"),
]
# 图表标题行: Fig. 1 / Figure 1 / Table 1 / 表1 / 图1 开头
_FIGURE_TABLE_LINE = re.compile(
    r"^\s*(Fig\.|Figure|Table|Scheme|Equation|Eq\.|表|图)\s*\d+", re.IGNORECASE
)
# 章节标题白名单: 这些短行不应被 _is_chart_fragment 误判为图表碎片过滤掉
# 否则 structurer 无法识别章节边界,导致摘要与引言内容混淆
# 兼容: 行首可有数字编号(如 "1. Introduction" / "1 引言"),冒号/分号结尾可选
_SECTION_TITLE_WHITELIST = re.compile(
    r"^\s*\d*[\.\s、)]?\s*"
    r"(Introduction|Method(s)?|Methodology|Materials?\s+and\s+Methods?|"
    r"Approach|Model|Background|Related\s+Work(s)?|Literature\s+Review|"
    r"Results?|Discussion|Results?\s+and\s+Discussion|"
    r"Conclusions?|Summary|Concluding\s+Remarks?|"
    r"Abstract|Keywords?|Index\s+Words?|References?|Bibliography|"
    r"Acknowledg\w*ments?|Appendix|Supplementary|"
    r"引言|前言|背景|相关工作|文献综述|"
    r"方法|研究方法|实验方法|实验|试验部分|试验原料|材料与方法|"
    r"结果|结果与分析|结果与讨论|效果分析|"
    r"结论|总结|结束语|"
    r"摘要|关键词|索引词|参考文献|致谢|附录|"
    r"作者贡献|利益冲突|数据可用性|基金资助)"
    r"\s*[:：]?\s*$",
    re.IGNORECASE,
)
# 利益冲突声明起始行: "The authors declare ..."
_CONFLICT_OF_INTEREST = re.compile(r"^\s*The\s+authors\s+declare\b", re.IGNORECASE)
# CRediT 作者贡献声明起始行: 人名 + 冒号 + 贡献动词
# 如 "Xiang Li: Writing original draft" / "Jintao Gao: Writing – review & editing"
_CREDIT_CONTRIBUTION = re.compile(
    r"^\s*[A-Z][a-z]+\s+[A-Z][a-z]+:\s*"
    r"(Writing|Validation|Conceptualization|Visualization|Methodology|Formal|"
    r"Supervision|Resources|Funding|Data|Investigation|Project|Software)",
    re.IGNORECASE,
)
# 参考文献列表起始行: [数字] 后跟大写字母或中文字符(作者名开头)
# 如 "[6] Y.D. Wu, X.X. Fan..." / "[2] 马永明，邱建文..." ; 正文引用如 "[6], in addition" 不会匹配
_REFERENCE_START = re.compile(r"^\s*\[\d+\]\s+[A-Z\u4e00-\u9fa5]")
# Elsevier/APA 风格参考文献起始行: "姓, 名首字母., 名首字母., ... (年份)."
# 如 "Alava, P., Van de Wiele, T., Tack, F., & Du Laing, G. (2012)."
# 特征: 大写姓+逗号+空格+大写字母+点+逗号, 至少2个作者
# 注意: 不匹配 "Smith, J. et al. reported..." (只有1个作者+et al., 这是正文引用)
_ELSEVIER_REFERENCE_START = re.compile(
    r"^\s*[A-Z][a-z]+,\s+[A-Z]\.\s*[A-Z]?\.?\s*,"
)

# 全角字符(U+FF01-FF5E) → 半角字符(U+0021-007E) 翻译表
_FULLWIDTH_TABLE = str.maketrans(
    "".join(chr(c) for c in range(0xFF01, 0xFF5F)),
    "".join(chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)),
)

# PDF 字体映射错误: 拉丁字母被映射为 CJK 字符(U+7280-U+72FF 范围内的"牛"旁字符)
# 注意: 此范围内有大量常见汉字(犯/狐/狗/独/狱/狸/状等),仅保留从实际PDF输出中验证的映射,
#       避免误将正文中的常见汉字转为ASCII字母。如遇新字符需扩展,请先确认目标字符为罕见字。
_GLYPH_MAP = {
    # 大写 (从 SP-MOC/Keywords/Abstract/Experimental/Leaching 中验证)
    "\u7283": "A",  # 犃
    "\u7285": "B",  # 犅
    "\u7286": "C",  # 犆
    "\u7287": "D",  # 犇
    "\u7288": "E",  # 犈
    "\u7289": "F",  # 犉 (从 Ferroplasma 字体映射错误中验证)
    "\u728e": "H",  # 犎
    "\u7293": "K",  # 犓
    "\u7294": "L",  # 犔
    "\u7295": "M",  # 犕
    "\u7297": "O",  # 犗
    "\u7298": "P",  # 犘
    "\u729a": "R",  # 犚 (从 Research progress 字体映射错误中验证)
    "\u729b": "S",  # 犛
    # 小写 (从 Keywords/Abstract/Experimental/Leaching/Solidified/Study 中验证)
    "\u72aa": "a",  # 犪
    "\u72ab": "b",  # 犫
    "\u72ae": "c",  # 犮
    "\u72b1": "d",  # 犱
    "\u72b2": "e",  # 犲
    "\u72b3": "f",  # 犳
    "\u72b5": "g",  # 犵
    "\u72ba": "h",  # 犺
    "\u72bb": "i",  # 犻
    "\u72bc": "j",  # 犼 (从 j.issn 字体映射错误中验证)
    "\u72be": "l",  # 犾
    "\u72bf": "m",  # 犿
    "\u72c0": "n",  # 狀 (狀为"状"繁体,简体中文不用)
    "\u72c5": "o",  # 狅
    "\u72c6": "p",  # 狆
    "\u72c9": "r",  # 狉
    "\u72ca": "s",  # 狊
    "\u72cb": "t",  # 狋
    "\u72cc": "u",  # 狌
    "\u72cf": "v",  # 狏 (从 removal 字体映射错误中验证)
    "\u72d1": "w",  # 狑
    "\u72d3": "x",  # 狓
    "\u72d4": "y",  # 狔
}
_GLYPH_TABLE = str.maketrans(_GLYPH_MAP)

# U+7280-U+72FF "犭/牛"部范围内的常见汉字白名单
# 这些是日常使用的汉字,绝不映射或删除(如"状态"的状、"独立"的独等)
# 扩展白名单时,请确认字符确实为常用字而非字体映射错误产物
_COMMON_HANZI_IN_GLYPH_RANGE = frozenset(
    "犯犴状犷犹狂狄狐狗狡狠独狮狯狱狲狳狴狷狸狼"
    "犭犷犸犹狁狃狄狍狎狩狒狖狘狚狛狞狟狢狣狥狦狧狨狡狪狫"
    "独狭狰狱狵狶狹狺狻狽狾"
)
# 注: 白名单采用"宁缺毋滥"原则,仅收录通用规范汉字表一级常用字;
#     如遇正文常见字被误删,请在此字符串中追加该字。

# pH 修复: PDF 提取时 p 字符丢失,"pH值" 显示为 "H值" 或 "H 值"
# 规则1: H+可选空格+值 → pH值 (如 "H值" / "H 值")
# 规则2: H+空格+中文字符 → pH+空格 (如 "H 对" / "H 达到"), 仅匹配后跟中文的情况
#   - 避免误改 H2O(提取为"H O")、C—H键、HJ/T299 等
#   - lookbehind 排除字母/数字/破折号,防止匹配 Fe2O3 中的 H、C—H 中的 H
_PH_H_VALUE = re.compile(r"(?<![A-Za-z\d\u2014\-])H\s*值")
_PH_H_CN_CONTEXT = re.compile(r"(?<![A-Za-z\d\u2014\-])H\s+(?=[\u4e00-\u9fff])")

# OCR 错误修复规则: 中文 PDF 提取时常见字符误识
# 注意: 每条规则需谨慎,避免误改正文
_OCR_FIXES = [
    # "酸 f生" / "酸 I生" → "酸性" (PDF 中"性"字被误识为"f生"/"I生")
    (re.compile(r"酸\s*[fIl]\s*生"), "酸性"),
    # "废冰" → "废水" (PDF 中"水"字被误识为"冰")
    (re.compile(r"废冰"), "废水"),
    # "30rain" / "60rain" → "30min" / "60min" (PDF 中"min"被误识为"rain")
    (re.compile(r"(\d+)\s*rain\b"), r"\1 min"),
    # "l0.5" → "10.5" (PDF 中数字"1"被误识为字母"l")
    (re.compile(r"(?<![A-Za-z])l(\d)"), r"1\1"),
    # "qC" / "q C" → "℃" (温度单位误识)
    (re.compile(r"\s*q\s*C\b"), " ℃"),
    # "见t表" / "见 I" → "见 1" (PDF 中数字"1"被误识为字母"I")
    (re.compile(r"见\s+表\s*I\b"), "见 表 1"),
    # "石灰一铁盐法" → "石灰-铁盐法" (连字符"-"被误识为"一")
    (re.compile(r"(石灰|三段中和|中和)\s*一\s*(铁盐|高铁|混凝)"), r"\1-\2"),
    # "SO:>5%" → "SO2>5%" (下标2被误识为":")
    (re.compile(r"SO\s*[:：]\s*([<>])"), r"SO2\1"),
    # "As O,, " / "As:O," → "As2O3" (下标2被误识为":" 或丢失,下标3被误识为",,")
    (re.compile(r"As\s*[:：]?\s*O\s*[,，]+\s*"), "As2O3 "),
    # "As 0," / "As 0。" → "As2O3" (下标2被误识为空格,下标3被误识为"。"或",")
    (re.compile(r"As\s+[0０]\s*[。.,，]"), "As2O3 "),
    # "As,O" / "As O" (后跟"烟尘"/"饱和") → "As2O3"
    (re.compile(r"As\s*[,:：]?\s*O\s*(?=(?:烟尘|饱和|综合|析出))"), "As2O3 "),
    # "CaCO。" → "CaCO3" (下标3被误识为句号)
    (re.compile(r"CaCO\s*[。.]"), "CaCO3 "),
    # "CaSO " / "CaSO" (后跟"沉淀"/"沉渣"/"渣池") → "CaSO4"
    (re.compile(r"CaSO\s*(?=(?:沉淀|沉渣|渣池))"), "CaSO4 "),
    # "FeSO " → "FeSO4" (后跟"投加量")
    (re.compile(r"FeSO\s*(?=投加)"), "FeSO4 "),
    # "AsO 一" → "AsO4³⁻" (下标4+电荷被误识为"一")
    (re.compile(r"AsO\s*一\b"), "AsO4 "),
    # "SO~2-离子" / "sog~离子" → "SO4²⁻ 离子"
    (re.compile(r"[Ss][Oo]\s*[~g～]+\s*2?\s*-\s*离子"), "SO4²⁻ 离子"),
    # "Fe 。" / "Fe " (后跟"的水解"/"的除砷") → "Fe3+"
    (re.compile(r"Fe\s*[。.]\s*(?=(?:的水解|的除砷))"), "Fe3+ "),
    # "As( III)" / "A(s III)" → "As(III)"
    (re.compile(r"A\s*\(\s*s\s*\(?\s*(III|V)\s*\)"), r"As(\1)"),
    # "Na HAsO · 7H O" → "Na2HAsO4·7H2O" (化学式下标恢复)
    (re.compile(r"Na\s+HAsO\s*[·•・]\s*7H\s+O"), "Na2HAsO4·7H2O"),
    # "Na SeO" → "Na2SeO3"
    (re.compile(r"Na\s+SeO\s*(?=[\s,，。.])"), "Na2SeO3 "),
    # "H O" (后跟中文) → "H2O" (在化学式语境中)
    (re.compile(r"(?<![A-Za-z])H\s+O\s+(?=[\u4e00-\u9fff])"), "H2O "),
    # "mg/m " → "mg/m3" (立方米下标3丢失)
    (re.compile(r"mg/m\s+(?=[以以下下])"), "mg/m3 "),
    # "l0" (数字1被误识为字母l, 在数字上下文)
    (re.compile(r"(?<=\s)l0(?=\s|/|$)"), "10"),
    # 中文逗号/句号占位符: "ꎬ" → ",", "ꎮ" → "。"
    (re.compile(r"ꎬ"), ","),
    (re.compile(r"ꎮ"), "。"),
    # "U 日IJ吾" → "引言" (PDF 严重 OCR 错误)
    (re.compile(r"U\s*日\s*IJ\s*吾"), "引言"),
    # "302" 在化学方程式中 → "3O2" (如 "4FeAsS+1002" 应为 "4FeAsS+10O2")
    (re.compile(r"(\d+FeAsS\+)(\d+)0\s*2\b"), r"\1\2O2"),
    # "一 " 在化学方程式中 → "→" (如 "As4+302一 As4O6(g)")
    (re.compile(r"(As4\+\d+O2|4FeAsS\+\d+O2)\s*一\s+"), r"\1 → "),
    # "1002" 在化学方程式中 → "10O2"
    (re.compile(r"4FeAsS\+1002"), "4FeAsS+10O2"),
    # 公式变量 "1TI" → "m2" (PDF 误识)
    (re.compile(r"1\s*TI\s*(?=[·•])"), "m2"),
    # "3111" → "cm3" (体积单位误识)
    (re.compile(r"3\s*1\s*1\s*1\b"), "cm3"),
    # "em" 在公式中(应为"cm")
    (re.compile(r"\(\s*em\s*·\s*s\s*\)"), "(cm·s)"),
    # "cu" → "Cu" (化学元素铜,句首) - 用非捕获组替代 lookbehind
    (re.compile(r"(?:^|\s|[\s，,。.；;：:])cu(?=[\u4e00-\u9fa5\s])"), " Cu"),
    # "phil 自动控制" → "[流程图符号]" (流程图碎片)
    (re.compile(r"phil\s+自动控制"), ""),
    # "排泥 i~'-.CaSO" → "排泥 [CaSO4]" (流程图碎片)
    (re.compile(r"排泥\s*i~['\"]?\s*-?\s*\.?\s*CaSO"), "排泥 [CaSO4]"),
    # "固fie'稳定化" / "固fie'稳" → "固化/稳定化" (PDF 字符映射错误: "化/" 被误识为 "fie'")
    (re.compile(r"固\s*fie\s*['\"]?\s*稳定"), "固化/稳定"),
    # "ms/L" / "m#L" / "m#L限值" → "mg/L" (PDF 字符"g"被误识为"s"或"#")
    # 上下文: 浓度单位,前有数字
    (re.compile(r"(\d+)\s*m[s#]\s*/\s*L"), r"\1 mg/L"),
    (re.compile(r"(\d+)\s*m[s#]L"), r"\1 mg/L"),
    # "AsH" 后跟空格或中文 → "AsH3 " (化学式下标3丢失,仅在化学式语境)
    # 排除 "AsH3" 已正确的情况; 排除 "AsHx" 等变量
    (re.compile(r"(?<![A-Za-z\d])AsH(?=\s|[\u4e00-\u9fff]|,|。|;|，|；|$)"), "AsH3 "),
]


class TextCleaner:
    """文本清洗器。"""

    def __init__(self, config: ProcessingConfig):
        self.cfg = config
        # 加载字形映射: 内置默认 + 用户配置文件(合并,用户优先)
        self._glyph_map: Dict[str, str] = dict(_GLYPH_MAP)
        self._load_user_glyph_map()
        self._glyph_table = str.maketrans(self._glyph_map)
        # 未映射牛旁字符报告收集器: {字符: [(上下文, ...), ...]}
        self._glyph_deleted: Dict[str, list] = defaultdict(list)

    def _load_user_glyph_map(self) -> None:
        """从配置文件加载用户自定义字形映射,合并到默认映射。"""
        path = self.cfg.glyph_map_file
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                user_map = json.load(f)
            if isinstance(user_map, dict):
                # 验证: 键为单字符,值为单ASCII字母
                for k, v in user_map.items():
                    if isinstance(k, str) and len(k) == 1 and \
                       isinstance(v, str) and len(v) == 1 and v.isascii():
                        self._glyph_map[k] = v
        except (json.JSONDecodeError, OSError):
            pass

    def clean(self, pages: List[str]) -> str:
        if not pages:
            return ""

        # 1. 识别重复页眉/页脚(按内容匹配)
        if self.cfg.remove_headers_footers and len(pages) >= self.cfg.header_footer_repeat_threshold:
            header_contents, footer_contents = self._detect_headers_footers(pages)
        else:
            header_contents, footer_contents = set(), set()

        cleaned_pages: List[str] = []
        for page in pages:
            lines = page.splitlines()
            # 记录每页非空行的首尾索引,用于判断是否属于页眉/页脚区域
            non_empty_idx = [i for i, l in enumerate(lines) if l.strip()]
            top_idx_set = set(non_empty_idx[:3])
            # 期刊页眉可能占据顶部5行(期刊名+ScienceDirect+期刊名+URL等)
            journal_header_idx_set = set(non_empty_idx[:5])
            bot_idx_set = set(non_empty_idx[-3:]) if len(non_empty_idx) >= 3 else set(non_empty_idx)
            kept: List[str] = []
            in_metadata_block = False  # CRediT/利益冲突声明块过滤状态
            for idx, raw in enumerate(lines):
                line = self._normalize_line(raw)
                if not line:
                    # 空行结束元信息块
                    in_metadata_block = False
                    # 保留段落分隔的空行,但连续空行合并
                    if kept and kept[-1] != "":
                        kept.append("")
                    continue
                # 元信息块续行过滤(CRediT/利益冲突声明可能跨多行)
                if in_metadata_block:
                    continue
                # 去页码
                if self.cfg.remove_page_numbers and self._is_page_number(line):
                    continue
                # 去期刊页眉(顶部5行中且命中期刊页眉特征)
                if idx in journal_header_idx_set and self._is_journal_header(line):
                    continue
                # 去页脚元信息(全文范围:通讯作者/DOI/版权等，这些不会出现在正文中)
                if self._is_footer_metadata(line):
                    continue
                # 去页眉页脚(顶部3行/底部3行中且内容命中重复集合)
                if (idx in top_idx_set and line in header_contents) or \
                   (idx in bot_idx_set and line in footer_contents):
                    continue
                # CRediT 作者贡献声明 / 利益冲突声明: 块过滤(跨多行,直到空行)
                if self._is_credit_conflict_start(line):
                    in_metadata_block = True
                    continue
                # 参考文献列表: [数字]+作者名开头,块过滤(默认去除参考文献)
                if not self.cfg.keep_references and (
                    _REFERENCE_START.match(line) or _ELSEVIER_REFERENCE_START.match(line)
                ):
                    in_metadata_block = True
                    continue
                # 图表标题行: 直接删除(只保留正文内容)
                if self._is_figure_table_line(line):
                    continue
                # 表格数据残留行: 多个数字+缺少句子结构(双栏提取时表格内容散落)
                if self._is_table_data_line(line):
                    continue
                # 图表/表格数据碎片行: 坐标轴标签/数据点/图例/表头等
                if self._is_chart_fragment(line):
                    continue
                # 过滤过短行(但保留可能是标题的短行后续结构化处理)
                if len(line) < self.cfg.min_line_length:
                    continue
                kept.append(line)
            # 去尾空行
            while kept and kept[-1] == "":
                kept.pop()
            cleaned_pages.append("\n".join(kept))

        # 页面间用单换行连接(非双换行): 双栏 PDF 跨页时右栏末尾与下页左栏开头
        # 属于同一段落,用 \n 可保持段落连续; 段落分隔由页内 \n\n 已标记
        text = "\n".join(p for p in cleaned_pages if p.strip())
        # 规整连续空行(最多保留一个空行作为段落分隔)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    # ---------- 辅助 ----------
    def _normalize_line(self, line: str) -> str:
        line = line.replace(_FULLWIDTH_SPACE, " ")
        line = _INVISIBLE_CHARS.sub("", line)
        line = _CID_PLACEHOLDER.sub("", line)
        # 删除所有 【】 符号(论文中只用作 摘要/关键词/Abstract 等标记,正文不使用)
        # 原 _normalize_line 仅剥离行首 【】,但 【摘要】 内容 形式下 】 在行中间,
        # structurer 提取摘要时会带入 】 前缀,故改为全局删除 【】 符号
        line = line.replace("【", "").replace("】", "")
        # 私有区字符替换为连字符(PDF 字体映射的连字符常落在私有区,如 \ue011)
        # 如 SP\ue011MOC → SP-MOC, arsenic\ue011contaminated → arsenic-contaminated
        line = re.sub(r"[\ue000-\uf8ff]", "-", line)
        # 全角字符转半角 (１２３→123, ｍ→m, ／→/ 等)
        line = line.translate(_FULLWIDTH_TABLE)
        # PDF 字体映射修复 (犛→S, 犘→P, 犕→M 等牛旁字符→ASCII字母)
        # 未映射的牛旁字符: 常见汉字保留, 其他删除并记录到报告
        line = self._apply_glyph_fix(line)
        # pH 修复 (H值/H 值→pH值, H+空格+中文→pH+空格+中文)
        line = _PH_H_VALUE.sub("pH值", line)
        line = _PH_H_CN_CONTEXT.sub("pH ", line)
        # OCR 错误修复 (酸f生→酸性, 30rain→30min, As O→As2O3, CaCO。→CaCO3 等)
        for pattern, replacement in _OCR_FIXES:
            line = pattern.sub(replacement, line)
        return line.strip()

    def _apply_glyph_fix(self, line: str) -> str:
        """字形映射修复: 已映射→转换, 常见汉字→保留, 其他牛旁字符→删除+记录。

        处理U+7280-U+72FF范围内的字符:
          - 已映射字符(如犛→S): 转换为对应ASCII字母
          - 常见汉字白名单(如犯/状/独): 保留原字符
          - 其他字符(罕见字/字体映射错误): 删除并记录上下文到报告
        """
        if not any(0x7280 <= ord(c) <= 0x72FF for c in line):
            # 快速路径: 无牛旁字符,仅做已映射转换
            return line.translate(self._glyph_table)
        result = []
        for c in line:
            if c in self._glyph_map:
                result.append(self._glyph_map[c])
            elif 0x7280 <= ord(c) <= 0x72FF:
                if c in _COMMON_HANZI_IN_GLYPH_RANGE:
                    result.append(c)  # 常见汉字保留
                else:
                    # 未映射的牛旁字符 → 删除 + 记录上下文
                    self._glyph_deleted[c].append(line)
            else:
                result.append(c)
        return "".join(result)

    def write_glyph_report(self, path: str) -> int:
        """生成未映射牛旁字符报告,返回被删除字符的种类数。

        报告内容: 每个被删除字符的码点、出现次数、上下文示例、启发式判定。
        用户可据此扩展 glyph_map.json(映射)或白名单(保留)。
        """
        if not self._glyph_deleted:
            # 无未映射字符时删除旧报告(避免残留误导)
            if os.path.exists(path):
                os.remove(path)
            return 0
        import datetime
        lines = []
        lines.append("=" * 70)
        lines.append("未映射牛旁字符报告 (U+7280-U+72FF 范围)")
        lines.append("=" * 70)
        lines.append(f"生成时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"被删除字符种类: {len(self._glyph_deleted)} 种")
        lines.append("")
        lines.append("说明: 这些字符已从输出中删除。如需修改处理方式:")
        lines.append("  - 字体映射错误(应为ASCII字母): 在 glyph_map.json 添加 {\"字符\": \"字母\"}")
        lines.append("  - 常见汉字被误删: 在 cleaner.py 的 _COMMON_HANZI_IN_GLYPH_RANGE 中添加")
        lines.append("")
        lines.append(f"{'字符':<6} {'码点':<10} {'次数':<6} {'启发式判定':<16} 上下文示例")
        lines.append("-" * 70)
        for char in sorted(self._glyph_deleted.keys()):
            contexts = self._glyph_deleted[char]
            count = len(contexts)
            codepoint = f"U+{ord(char):04X}"
            # 启发式判定: 检查上下文中前后字符是否为ASCII字母
            ascii_context = sum(
                1 for ctx in contexts
                if any(c.isascii() and c.isalpha() for c in ctx if c != char)
            )
            if ascii_context >= count * 0.5:
                hint = "可能映射错误"
            elif ascii_context > 0:
                hint = "混合上下文"
            else:
                hint = "可能正常汉字"
            # 上下文示例: 取前3个,截取字符前后各15字符
            examples = []
            for ctx in contexts[:3]:
                idx = ctx.find(char)
                if idx >= 0:
                    start = max(0, idx - 15)
                    end = min(len(ctx), idx + 16)
                    snippet = ctx[start:end].replace("\n", " ").strip()
                    examples.append(f"...{snippet}...")
                else:
                    examples.append(ctx[:30])
            example_str = " | ".join(examples)
            lines.append(f"{char:<6} {codepoint:<10} {count:<6} {hint:<16} {example_str}")
        lines.append("")
        lines.append("=" * 70)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return len(self._glyph_deleted)

    def _is_page_number(self, line: str) -> bool:
        for pat in _PAGE_NUMBER_PATTERNS:
            if pat.match(line):
                return True
        return False

    def _is_journal_header(self, line: str) -> bool:
        """识别期刊页眉(含页码导致每页不完全相同)。"""
        for pat in _JOURNAL_HEADER_PREFIXES:
            if pat.match(line):
                return True
        return False

    def _is_footer_metadata(self, line: str) -> bool:
        """识别页脚元信息(通讯作者/邮箱/DOI/收稿日期/版权声明等)。"""
        stripped = line.strip()
        for pat in _FOOTER_METADATA_PATTERNS:
            # 双字重复期刊页眉模式(无^前缀)用 search 匹配行中任意位置,
            # 但限制行长度<=80避免误伤正文(正文中的"一一对应"等不会被过滤)
            if pat.pattern.startswith("("):
                if len(stripped) <= 80 and pat.search(line):
                    return True
            elif pat.match(line):
                return True
        return False

    def _is_figure_table_line(self, line: str) -> bool:
        """识别图表标题行,这类行不应混入正文段落。"""
        return bool(_FIGURE_TABLE_LINE.match(line))

    def _is_table_data_line(self, line: str) -> bool:
        """识别纯数字数据行(双栏提取时表格内容散落到正文)。

        仅过滤明显的纯数字行,避免误删正文内容。
        """
        stripped = line.strip()
        if not stripped:
            return False
        # 含中文字符的行不过滤
        if re.search(r"[\u4e00-\u9fa5]", line):
            return False
        # 含中文标点的行不过滤(正文数值行常含、，；：等)
        if re.search(r"[、，；：。（）]", line):
            return False
        # 含化学式的行不过滤(如 Fe2O3、Fe3O4、FeAsO4 等字母+数字组合)
        if re.search(r"[A-Za-z]+\d+[A-Za-z\d]*", line):
            return False
        # 含句末标点的是正文(如 "99.99%, 0.033 ~ 0.036 mg / L, 。")
        if re.search(r"[。！？.!?]$", stripped):
            return False
        # 含百分号或单位的行是正文(如 "99.99%", "0.033 mg/L")
        if re.search(r"%|mg\s*/\s*L|mg/kg|mL/min|μg/L", stripped, re.IGNORECASE):
            return False
        # 纯数字行: 含3个以上数字,无句子结构
        numbers = re.findall(r"\d+\.?\d*", line)
        if len(numbers) >= 3 and not re.search(r"[a-zA-Z]{4,}", line):
            return True
        return False

    def _is_chart_fragment(self, line: str) -> bool:
        """识别图表/表格数据碎片行(坐标轴标签/数据点/图例/表头等)。

        这些碎片在双栏PDF提取时散落到正文,会产生无意义短段落,
        严重影响知识库切块质量。过滤策略:
          1. 坐标轴标签: "Time/h", "2θ/(°)", "Temperature/℃"
          2. 图例标记: 含特殊符号(♥□○●△▽等)
          3. 图表数据点: 短行,数字+空格+少量字母
          4. 表格数据行: 含多个数字,无完整句子
          5. 元素/化合物列表: 多个短token由空格分隔,无中文,无句末标点
        """
        stripped = line.strip()
        if not stripped:
            return False
        # 章节标题白名单: 章节标题短行绝不能被当作图表碎片过滤掉,
        # 否则 structurer 无法识别章节边界,导致摘要与引言内容混淆
        # 注意: PDF提取时中文标题可能含全角空格(如"前　言"/"引　言"),需去空格后匹配
        if _SECTION_TITLE_WHITELIST.match(stripped) or \
           _SECTION_TITLE_WHITELIST.match(re.sub(r"\s+", "", stripped)):
            return False
        # 长行(>60字符)通常是正文
        if len(stripped) > 60:
            return False
        # 含句末标点的是正文
        if re.search(r"[。！？.!?]$", stripped):
            return False
        # 含中文标点的是正文(正文数值行常含、，；：等)
        if re.search(r"[、，；：]", stripped):
            return False
        # 含化学式的行不过滤(如 Fe2O3、FeAsO4、As2O3 等字母+数字组合)
        if re.search(r"[A-Za-z]+\d+[A-Za-z\d]*", stripped):
            return False
        # 含较多中文字符(>=5)的是正文
        cn_count = sum(1 for c in stripped if '\u4e00' <= c <= '\u9fff')
        if cn_count >= 5:
            return False

        # 1. 坐标轴标签: "Time/h", "2θ/(°)", "Temperature/℃", "Volume/nm"
        if re.match(r"^[\w.%°θ℃]+/[\w°℃()]+$", stripped) and len(stripped) <= 25:
            return True

        # 2. 图例标记: 含特殊符号(♥□○●△▽◇☆■◆▲▼♦★※)
        if re.search(r"[♥□○●△▽◇☆■◆▲▼♦★※]", stripped):
            return True

        # 3. 图表数据点: 短行(<=15字符),数字/单字母/符号组合
        # 如 "e 40", "8 100", "100 1.0", "/ 0.6", "S 0.2", "/y 90"
        if len(stripped) <= 15:
            tokens = stripped.split()
            if tokens and all(
                re.match(r"^[\d./]+$", t) or len(t) <= 2 for t in tokens
            ):
                return True

        # 4. 表格数据行: 含多个数字,无完整句子,无中文
        # 如 "Content/% 0.27 0.09", "Proportion/% 16.67 2.34"
        if cn_count == 0:
            numbers = re.findall(r"\d+\.?\d*", stripped)
            if len(numbers) >= 2:
                # 排除含长英文单词(>=5字符)的行(可能是正文)
                long_words = re.findall(r"[A-Za-z]{5,}", stripped)
                if len(long_words) <= 1:
                    return True

        # 5. 元素/化合物列表: 多个短token由空格分隔,无中文,无句末标点
        # 如 "Fe Na Cu Si Al", "S As Sb F Cl K", "O V Na CO"
        if cn_count == 0:
            tokens = stripped.split()
            if len(tokens) >= 3:
                # 所有token都是短token(<=3字符),且无逗号(逗号可能是正文)
                if all(len(t) <= 3 for t in tokens) and not re.search(r"[,;:]", stripped):
                    return True

        # 6. 图表碎片行: 短行(<=15字符),不含中文,不含句末标点,不含动词/介词/冠词
        # 过滤坐标轴标签/数据点/图例等(如 "SP-MOC /%", "pH )1.", "0.1mg L")
        # 安全性: 短行+无动词+无介词+无冠词 = 几乎必然是图表碎片,不是正文句子
        if cn_count == 0 and len(stripped) <= 15 and not re.search(r"[。！？.!?]$", stripped):
            # 缩写/代号白名单: 去除连字符/空格/数字后全部为大写字母
            # 如 SP-MOC / XRD-700 / Fe-As / SEM-EDS 等是标题/副标题/材料代号,不是图表碎片
            letters_only = re.sub(r"[-\s\d]", "", stripped)
            if letters_only and letters_only.isupper() and len(letters_only) >= 2:
                return False
            # 不含介词/冠词/代词/连词等"句子连接词"
            if not re.search(
                r"\b(the|a|an|of|in|on|at|to|for|with|by|from|and|or|but|"
                r"that|which|this|these|those|as|than|when|where|while|"
                r"if|because|so|such|also|not|no|very|more|most|"
                r"some|any|each|every|all|both|other|another|same)\b",
                stripped, re.IGNORECASE,
            ):
                # 不含动词
                if not re.search(
                    r"\b(is|are|was|were|be|been|being|has|have|had|do|does|did|"
                    r"will|would|can|could|should|may|might|must|"
                    r"show|indicat|demonstrat|result|suggest|report|study|find|"
                    r"observ|obtain|achiev|use|employ|apply|compar|analyz|"
                    r"investigat|propos|develop|provid|present|exhibit|display|"
                    r"contain|consist|form|react|remov|precipitat|synthesiz|"
                    r"prepar|character|measur|detect|determin|evaluat|exam)\w*",
                    stripped, re.IGNORECASE,
                ):
                    return True

        return False

    def _is_credit_conflict_start(self, line: str) -> bool:
        """识别 CRediT 作者贡献声明 / 利益冲突声明的起始行。

        这类声明通常跨多行,起始后后续连续非空行一并过滤,直到空行。
        """
        # 利益冲突声明: "The authors declare ..."
        if _CONFLICT_OF_INTEREST.match(line):
            return True
        # CRediT 贡献声明: 人名 + 冒号 + 贡献动词(如 "Xiang Li: Writing original draft")
        if _CREDIT_CONTRIBUTION.match(line):
            return True
        return False

    def _detect_headers_footers(self, pages: List[str]) -> tuple:
        """检测跨页重复出现在顶部/底部的行内容。

        策略:
          1. 完全匹配: 统计每页前 K 行/后 K 行的内容,出现次数 >= 阈值视为页眉页脚。
          2. 前缀匹配: 期刊页眉常含页码导致每页不完全相同,取前 20 字符作为前缀,
             若该前缀在多页顶部出现 >= 阈值,则把所有以该前缀开头的顶部行视为页眉。
        返回 (header_contents, footer_contents) 两个集合。
        """
        K = 3  # 检查顶部/底部各 3 行
        top_counter: Counter = Counter()
        bot_counter: Counter = Counter()
        top_prefix_counter: Counter = Counter()
        for page in pages:
            lines = [self._normalize_line(l) for l in page.splitlines()]
            non_empty = [l for l in lines if l]
            for i in range(min(K, len(non_empty))):
                top_counter[non_empty[i]] += 1
                # 前 20 字符前缀,用于识别"期刊名+页码"这类近似重复
                prefix = non_empty[i][:20]
                if len(prefix) >= 8:
                    top_prefix_counter[prefix] += 1
            for i in range(min(K, len(non_empty))):
                bot_counter[non_empty[-(i + 1)]] += 1

        threshold = self.cfg.header_footer_repeat_threshold
        header_contents = {c for c, cnt in top_counter.items() if cnt >= threshold and c}
        footer_contents = {c for c, cnt in bot_counter.items() if cnt >= threshold and c}
        # 前缀匹配补充: 收集所有以高频前缀开头的顶部行
        frequent_prefixes = {p for p, cnt in top_prefix_counter.items() if cnt >= threshold}
        if frequent_prefixes:
            for page in pages:
                lines = [self._normalize_line(l) for l in page.splitlines()]
                non_empty = [l for l in lines if l]
                for i in range(min(K, len(non_empty))):
                    line = non_empty[i]
                    for prefix in frequent_prefixes:
                        if line.startswith(prefix):
                            header_contents.add(line)
                            break
        return header_contents, footer_contents
