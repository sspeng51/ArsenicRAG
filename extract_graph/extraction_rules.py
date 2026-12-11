"""Rules shared by the main.py triple extraction prompt and result validation."""
import re
import unicodedata
from schema import SCHEMA_VERSION

RULES_VERSION = "triples-2026-09-20-v2+" + SCHEMA_VERSION

EXTRACTION_RULES = """
【目标 / Grounded retrieval coverage】
抽取可用于回答问题的事实网络。覆盖砷的来源、形态、去向、处理方法、试剂、条件、
效率、稳定性及机理；也保留与砷处理有关的铜/铁/硫等共存元素事实。
不要求每段CONTAINS arsenic/砷 才能抽取。定性事实、负面结果和综述中明确报告的事实也有价值。
不得为了让图连通而编造关系；标题、参考文献列表、未来计划不当作已验证实验结果。

【实体边界与语言】
name 使用英文名称或化学式，保留英文原文术语，去掉排版空白，不用 it/the sample/该物质作为节点名；只有本段有
明确先行词才能消解指代。name_zh 留空，name_en 填英文名称；aliases 最多六个，
仅包含英文同义词、化学式与缩写。arsenic、As(III)、As(V)、As2O3 不互作别名。
烟尘、炉渣、浸出渣不得合并；具体工艺（alkaline pressure leaching）保留完整名称。
原文若明确说明具体工艺是某类工艺，可通过 IS_A 连接，禁止用常识补分类边。
description 用英文给出具体含义，英文不超过 25 words，避免泛泛百科定义。

【从句子到关系 / Direction contracts】
逐句检查：主语是什么、对什么进行什么处理、用了什么、得到什么、在什么条件下。
material --USES_PROCESS--> process；process --TREATS--> waste/feed；
process --CONSUMES--> reagent；process --PRODUCES--> product；
process --REMOVES--> removed species；process --RECOVERS--> recovered species；
process --OCCURS_IN--> equipment；process/material --HAS_PARAMETER--> named parameter；
species --ENRICHED_IN/VOLATILIZES_INTO--> carrier；input species --TRANSFORMS_INTO/REDOX_TRANSFORMS_INTO--> output species；
adsorbed species --ADSORBED_ON--> adsorbent；substance --DISSOLVES_IN--> solvent；
precipitating species --PRECIPITATES_AS--> precipitate；measured object --MEASURED_BY--> analytical method。
实体分类和关系边界以 schema 中的分类优先级与方向契约为准；这些方向不授权补充原文不存在的事实。
被动句 'arsenic was removed by precipitation' 必须输出 precipitation REMOVES arsenic。
共现不代表关系。仅离开固相不一定是挥发；未报告富集不能以 ENRICHED_IN 代替一般迁移。
relation 只能使用枚举；不要返回 uses/removal/has_condition 等自造标签。

【条件、结果与实验分组】
参数节点使用“对象 + 指标 + 数值/范围 + 单位”，如 'arsenic removal efficiency: 95%'、
'leaching temperature: 80 °C'；pH 和比例可无单位。原文无数值的定性参数仍可保留，不能编数值。
保留区间、<、>、约数和试剂浓度；Cu recovery 不能当成 As removal。
每一组实验只绑定自己明确报告的条件/结果，不把摘要最优值绑定到另一组实验。
三元组无法无歧义表示多个实验的条件对应时，将实验限定词纳入参数名称与描述，
例如 'As removal at 80 °C: 95%'；不把所有实验简化成裸数值节点。
否定关系不能反转为肯定：'no arsenic removal' 不生成 去除 边，可保留有据的
工艺 HAS_PARAMETER 'arsenic removal: not observed'。相对增减不擅自换算成绝对效率。
缺少完整条件不丢弃有依据的工艺—物料、工艺—产物等关系。

【输出前自查】
entities 和 relations 必须都是数组，空结果也保留这两个键。
每条边的 head/tail 与 entities.name 一致；需要的端点必须同时抽取，不自行补无依据端点。
不要只列出实体名而漏掉同句明确的动词关系；确实没有关系时允许只返回实体。
优先输出承载处理机理和工艺结果的节点/边，少输出作者、单位和无关仪器细节，控制输出长度。

【英文示例 / only facts explicitly in the sentence】
'Alkaline leaching of flue dust with NaOH at 80 °C removed 95% of arsenic.'
实体包含 alkaline leaching、flue dust、NaOH、arsenic、leaching temperature: 80 °C、
arsenic removal at 80 °C: 95%，所有名称使用英文或化学式，不生成中文译名。
关系：flue dust USES_PROCESS alkaline leaching；alkaline leaching CONSUMES NaOH；
alkaline leaching REMOVES arsenic；alkaline leaching HAS_PARAMETER leaching temperature: 80 °C；
alkaline leaching HAS_PARAMETER arsenic removal at 80 °C: 95%。
这句话没有给出去向或价态，不生成浸出液、As(III) 或 As(V) 节点。
"""


def clean_name(value):
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def name_key(value):
    """Fold typography, but preserve case-sensitive chemical formulae (Co != CO)."""
    text = clean_name(value)
    formula = r"(?:(?:As|Cu|Fe|Co|Ni|Zn|Pb|Cd|Sb|Ca|Na|Mg|Al|Si|Mn|Cr|Ti|C|H|O|N|S|P|K|F|Cl)\d*)+(?:\((?:III|II|IV|VI|V|I)\))?"
    if re.fullmatch(formula, text):
        return "formula:" + text
    return "text:" + text.casefold()
