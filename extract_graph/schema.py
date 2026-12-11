"""
schema.py
=========
铜冶炼砷资源化处理领域 —— 知识图谱抽取的强约束 Schema。

本文件定义两样东西：
1. 实体类型枚举 ENTITY_TYPES
2. 关系类型枚举 RELATION_TYPES

它们会以 function-calling 的方式注入智谱 GLM，强制模型只能从这些
枚举里挑选实体类别和关系类别，从而保证图谱整齐一致。

类型名统一使用英文，说明采用中英对照；旧中文类型作为兼容输入别名。

本模块是抽取端的类型、别名与关系语义契约来源。修改枚举名称时，还必须同步
RAG 端 domainGraphSchema.js、关系标签白名单及历史数据迁移；仅改说明不需要迁移。
关系端点约束用于提示词指导，不作为硬过滤器，以免因类型分类偏差丢失真实关系。
"""

SCHEMA_VERSION = "arsenic-english-2026-10-26-v1"

# ---------------------------------------------------------------------------
# 实体类型（12 类）
# 每个元素：(类型名, 简短说明/示例) —— 说明为中英对照，帮助模型把英文实体
# 准确映射到中文类型枚举。枚举值保持中文，保证图谱一致性与向后兼容。
# ---------------------------------------------------------------------------
ENTITY_TYPES = [
    ("Material",
     "原料或混合中间物流 | Material/feedstock: copper concentrate, matte, blister copper. "
     "保留物料限定词；明确的元素/化学式归化学元素/化合物，废渣/烟尘归产物废料。"),
    ("Process",
     "冶炼/化工单元操作 | Process/unit operation: smelting, converting, "
     "roasting, leaching, volatilization, electrolysis, stabilization. "
     "保留 alkaline/pressure/oxidative 等工艺限定词；表示处理操作时优先于工艺阶段。"),
    ("Equipment",
     "生产设备或装置 | Equipment/facility: flash furnace, Ausmelt furnace, "
     "converter, electrolytic cell, dust collection system"),
    ("Parameter",
     "可量化的工艺/质量参数 | Quantitative parameter: temperature, grade, "
     "recovery rate, arsenic removal rate, pH, current density, Fe/As ratio, leachability. "
     "包含对象、指标及原文数值/范围/单位，如 arsenic removal at 80 °C: 95%；允许原文明示的定性指标。"),
    ("ProductWaste",
     "工艺产出物或废弃物流 | Product/waste stream: cathode copper, slag, "
     "dust, lead-arsenic slag, arsenic-bearing sludge, leaching residue, waste acid. "
     "烟尘/炉渣/浸出渣分开命名，废物再次作为原料时仍保留其废物流身份。"),
    ("Organization",
     "单位、企业或研究机构 | Organization: named smelting company, research institute. "
     "GB/ISO 标准属于标准规范，炉体属于设备设施；不抽无关作者单位。"),
    ("Environment",
     "受影响环境介质、暴露或风险 | Environment/risk: soil, groundwater, ambient air, arsenic exposure. "
     "处理系统内的废水/废酸归产物废料；AsH3 等具体化学物种归化学元素/化合物。"),
    ("Chemical",
     "物质组成层面的元素或化合物 | Chemical element/compound: Cu, As, S, "
     "As(III), As(V), As2O3, As2S3, arsine, arsenate, scorodite, enargite. "
     "明确物种/价态/矿物相单独建实体；不得把所有含砷物种并成 As。"),
    ("Reagent",
     "辅助试剂/熔剂/沉淀剂等外加物质 | Additive/reagent/flux: fluxing "
     "agent, limestone, iron salt, coagulant, oxidizer, reductant. "
     "石灰石/铁盐等试剂类别或配方用本类；明确分子式统一归化学元素/化合物，试剂角色由消耗关系表达。"),
    ("AnalyticalMethod",
     "分析测试手段/表征技术 | Analytical/testing method: XRF, ICP-MS, XRD, "
     "SEM-EDS, AAS, chemical titration, phase analysis"),
    ("ProcessStage",
     "冶炼大流程阶段（区别于具体单元操作）| Metallurgical stage "
     "(broader than unit operation): smelting stage, refining stage, dust-treatment stage. "
     "仅明确阶段/工序区段用本类；不要将同一操作名在工艺过程与工艺阶段间反复改类。"),
    ("Standard",
     "有标识的标准、规范或明确规定限值 | Standard/regulation: named GB/ISO standard, "
     "reported discharge limit. 实测浓度是参数指标；未注明依据时不推断达标。"),
]

# 仅保留类型名（注入 GLM 的 enum 用）
ENTITY_TYPE_NAMES = [t for t, _ in ENTITY_TYPES]

# ---------------------------------------------------------------------------
# 关系类型（24 类）
# 每个元素：(关系名, 简短说明 + 示例三元组) —— 说明为中英对照，帮助模型
# 把英文关系准确映射到中文类型枚举。
# ---------------------------------------------------------------------------
RELATION_TYPES = [
    ("CONTAINS",
     "物料含某种元素/化合物 | contains/contains-element. "
     "如「铜精矿 含有 As」/「copper concentrate 含有 As」"),
    ("PRODUCES",
     "工艺产出某产物 | process produces product. "
     "如「造锍熔炼 产生 冰铜」/「smelting 产生 matte」"),
    ("CONSUMES",
     "工艺消耗某物料 | process consumes material. "
     "如「浸出 消耗 硫酸」/「leaching 消耗 sulfuric acid」"),
    ("USES_PROCESS",
     "物料/产物采用某工艺 | material/product uses process. "
     "如「粗铜 采用工艺 火法精炼」/「blister copper 采用工艺 fire refining」"),
    ("OCCURS_IN",
     "工艺发生在某设备中 | process occurs in equipment. "
     "如「吹炼 发生于 转炉」/「converting 发生于 converter」"),
    ("HAS_PARAMETER",
     "工艺/设备的某项参数 | has parameter. "
     "如「造锍熔炼 参数为 熔炼温度: 1200℃」/「smelting 参数为 smelting temperature: 1200 °C」"),
    ("TRANSFORMS_INTO",
     "物质转化为产物 | transforms into. "
     "如「砷 转化为 As2O3」/「As 转化为 As2O3」"),
    ("REMOVES",
     "工艺脱除某物质 | removes/eliminates. "
     "如「焙烧 脱除/去除 砷」/「roasting 脱除/去除 As」"),
    ("RECOVERS",
     "工艺回收某元素 | recovers. "
     "如「浸出 回收 铜」/「leaching 回收 Cu」"),
    ("ENRICHED_IN",
     "元素富集到某产物中 | enriched in. "
     "如「砷 富集于 烟尘」/「As 富集于 dust」"),
    ("VOLATILIZES_INTO",
     "元素挥发进入某产物/物流 | volatilizes into. "
     "如「砷 挥发进入 烟气」/「As 挥发进入 flue gas」"),
    ("COPRECIPITATES_INTO",
     "物种进入明确报告的共沉淀固相 | co-precipitates into a host solid. "
     "若原文明确报告共沉淀，可写「arsenate 共沉淀 arsenic-bearing iron precipitate」；不得把普通沉淀自动升级为共沉淀。"),
    ("HARMS",
     "物质污染或危害环境要素 | pollutes/harms. "
     "如原文明确污染事实「As 污染/危害 groundwater」；仅测得含砷不代表已证明环境危害。"),
    ("IS_A",
     "实体间的分类/从属关系 | is-a/classification. "
     "如「闪速炉 属于/是一种 冶炼设备(设备设施)」/「flash furnace 属于/是一种 smelting equipment(设备设施)」"),
    ("TREATS",
     "工艺处理某废料/废水 | treats/processes waste. "
     "如「沉淀 处理/治理 含砷废水」/「precipitation 处理/治理 As-bearing wastewater」"),
    ("IMPLEMENTED_BY",
     "产物/工艺的实施组织 | manufactured/operated by. "
     "如「阴极铜 制造/实施方 某冶炼厂」/「cathode copper 制造/实施方 a smelter」"),
    ("DECOMPOSES_INTO",
     "物质分解为产物/组分 | decomposes into. "
     "方向为原物质→原文指定的分解产物；不得凭化学常识补分解产物。"),
    ("ADSORBED_ON",
     "物质吸附到某介质/吸附剂上 | adsorbs onto. "
     "如「砷 吸附 铁氧化物」/「As 吸附 iron oxide」"),
    ("MEASURED_BY",
     "用某方法检测/表征某物质 | detected/characterized by. "
     "如「砷含量 检测 ICP-MS」/「As content 检测 ICP-MS」"),
    ("MEETS",
     "参数/指标达到某标准或限值 | reaches/complies with. "
     "如「排水砷浓度 达到 GB 25467」/「effluent As 达到 GB 25467」"),
    ("EMITS",
     "工艺/设施排放某废料/污染物 | discharges/emits. "
     "如「冶炼 排放 含砷烟气」/「smelting 排放 As-bearing flue gas」"),
    ("DISSOLVES_IN",
     "物质溶解于某溶剂/溶液 | dissolves in. "
     "如「As2O3 溶解 硫酸」/「As2O3 溶解 sulfuric acid」"),
    ("PRECIPITATES_AS",
     "物质沉淀生成产物（区别于共沉淀，单组分沉淀）| precipitates as. "
     "如「砷酸根 沉淀 砷酸钙」/「arsenate 沉淀 calcium arsenate」"),
    ("REDOX_TRANSFORMS_INTO",
     "输入物种氧化/还原为输出物种（尾实体不是氧化剂）| oxidized/reduced to. "
     "如「As(III) 氧化/还原 As(V)」/「As(III) 氧化/还原 As(V)」"),
]

# 仅保留关系名（注入 GLM 的 enum 用）
RELATION_TYPE_NAMES = [r for r, _ in RELATION_TYPES]

# (head role, tail role, semantic boundary). Guidance, not hard type rejection.
RELATION_CONSTRAINTS = {
    "CONTAINS": ("物料/产物/环境介质", "组分/物种", "表示组成，不把相邻提及当作含有"),
    "PRODUCES": ("工艺/阶段", "产物/物流/物种", "必须是产出，不能指向投入的试剂"),
    "CONSUMES": ("工艺/阶段", "投入物料/试剂", "本项目含明确投加使用；不推断试剂被完全消耗"),
    "USES_PROCESS": ("被处理物料/产物", "工艺", "方向与‘工艺处理物料’相反，勿颠倒"),
    "OCCURS_IN": ("工艺", "设备/装置", "不用于温度、地区或工艺阶段"),
    "HAS_PARAMETER": ("工艺/设备/物料/物种/阶段", "Parameter", "条件、结果、组成都可记录；保留实验限定，不能混配不同试验"),
    "TRANSFORMS_INTO": ("输入物种/物料", "输出物种/物料", "化学/物相转变；一般迁移到某载体不等于转化"),
    "REMOVES": ("工艺", "被去除物种", "去除不等于回收，否定或未观察到去除不建立此边"),
    "RECOVERS": ("工艺", "回收物种/产物", "原文须明确回收，溶出或分离不自动等于资源回收"),
    "ENRICHED_IN": ("物种", "载体/产物", "须明确富集/分配结论；含有不等于富集"),
    "VOLATILIZES_INTO": ("物种", "气相/烟气/原文明确的去向", "须有挥发证据，不能用于溶解或一般迁移"),
    "COPRECIPITATES_INTO": ("被固定物种", "共沉淀固相/载体", "需明确共沉淀；沉淀剂投加另用工艺 消耗 试剂"),
    "HARMS": ("污染物/有害物流", "环境介质/风险对象", "风险与事实按原文表述，不凭毒性常识补边"),
    "IS_A": ("具体实体/子类/单元操作", "类别/上位实体/明确所属阶段", "仅原文明示的分类或阶段归属，不用于一般相关"),
    "TREATS": ("工艺", "被处理物料/废物/介质", "治理对象而非工艺的产出物"),
    "IMPLEMENTED_BY": ("工艺/产品", "Organization", "作者单位不等于工艺实施方"),
    "DECOMPOSES_INTO": ("被分解物种", "分解产物", "尾端不是设备、试剂或分解温度"),
    "ADSORBED_ON": ("被吸附物种", "吸附剂/表面载体", "As 吸附 iron oxide；不是吸附剂→As，也不表示解吸"),
    "MEASURED_BY": ("被测物料/物种/指标", "AnalyticalMethod", "As content 检测 ICP-MS；检测仪器不自动当作方法"),
    "MEETS": ("实测指标/结果", "标准规范/明确目标", "必须有符合/达到结论；仅出现标准编号不算达标"),
    "EMITS": ("工艺/设备/设施", "排放物流/物种", "系统内部传递不自动解释为向环境排放"),
    "DISSOLVES_IN": ("被溶解物种", "溶剂/溶液", "方向不是溶剂→溶质；不表示固相沉淀"),
    "PRECIPITATES_AS": ("溶解物种", "沉淀产物", "输入→固相产物；必须明示产物，不凭反应常识补全"),
    "REDOX_TRANSFORMS_INTO": ("输入价态物种", "输出价态物种", "As(III)→As(V)；尾端不是氧化剂/还原剂"),
}

ENTITY_CLASSIFICATION_RULES = (
    "同一名称采用一致类别：明确化学式/价态/矿物相优先化学元素/化合物；具体废物流优先产物废料；"
    "其原料、试剂或污染物角色用关系表达。类别不是判断事实是否存在的依据。",
    "未知价态保留 arsenic，不补 As(III)/As(V)。别名只表示同一实体，不能把父类、成分和产物列为别名。",
    "没有恰好对应的关系时，不强塞进相近关系；能明确表达的工艺—处理对象/产物/参数仍应保留。"
    "例如固定化可抽固化工艺 处理/治理 废渣及原文明示的稳定性参数，不假定吸附或共沉淀机制。",
)


# English labels accepted by extraction validation; canonical names stay Chinese.
ENTITY_TYPE_ALIASES = {
    "material": "Material", "feedstock": "Material", "raw material": "Material", "substance": "Material",
    "process": "Process", "operation": "Process", "unit operation": "Process",
    "equipment": "Equipment", "facility": "Equipment", "device": "Equipment",
    "parameter": "Parameter", "metric": "Parameter", "indicator": "Parameter",
    "product": "ProductWaste", "waste": "ProductWaste", "byproduct": "ProductWaste",
    "organization": "Organization", "institution": "Organization", "standard": "Standard",
    "environment": "Environment", "environmental element": "Environment",
    "chemical": "Chemical", "element": "Chemical",
    "compound": "Chemical", "chemical element": "Chemical",
    "chemical element/compound": "Chemical", "mineral phase": "Chemical",
    "additive": "Reagent", "reagent": "Reagent", "flux": "Reagent",
    "analytical method": "AnalyticalMethod", "characterization method": "AnalyticalMethod", "detection method": "AnalyticalMethod",
    "stage": "ProcessStage", "process stage": "ProcessStage", "regulation": "Standard", "specification": "Standard",
}

RELATION_TYPE_ALIASES = {
    "contains": "CONTAINS", "contains-element": "CONTAINS", "contain": "CONTAINS",
    "produces": "PRODUCES", "yield": "PRODUCES", "generates": "PRODUCES",
    "consumes": "CONSUMES",
    "uses-process": "USES_PROCESS", "uses process": "USES_PROCESS", "processed by": "USES_PROCESS",
    "occurs in": "OCCURS_IN", "occurs-in": "OCCURS_IN",
    "has parameter": "HAS_PARAMETER", "parameter": "HAS_PARAMETER",
    "transforms into": "TRANSFORMS_INTO", "transforms-into": "TRANSFORMS_INTO", "converts to": "TRANSFORMS_INTO",
    "removes": "REMOVES", "eliminates": "REMOVES",
    "recovers": "RECOVERS", "recover": "RECOVERS",
    "enriched in": "ENRICHED_IN", "enriched-in": "ENRICHED_IN",
    "volatilizes into": "VOLATILIZES_INTO", "volatilizes-into": "VOLATILIZES_INTO", "volatilises into": "VOLATILIZES_INTO",
    "co-precipitates into": "COPRECIPITATES_INTO", "coprecipitates into": "COPRECIPITATES_INTO", "co-precipitates": "COPRECIPITATES_INTO",
    "pollutes": "HARMS", "harms": "HARMS",
    "is-a": "IS_A", "is a": "IS_A", "classification": "IS_A",
    "treats": "TREATS", "processes": "TREATS",
    "manufactured by": "IMPLEMENTED_BY", "operated by": "IMPLEMENTED_BY",
    "decomposes into": "DECOMPOSES_INTO", "adsorbs onto": "ADSORBED_ON",
    "detected by": "MEASURED_BY", "characterized by": "MEASURED_BY",
    "complies with": "MEETS", "reaches": "MEETS",
    "discharges": "EMITS", "emits": "EMITS", "dissolves in": "DISSOLVES_IN",
    "precipitates as": "PRECIPITATES_AS", "oxidized to": "REDOX_TRANSFORMS_INTO", "reduced to": "REDOX_TRANSFORMS_INTO",
}


from english_schema import ENTITY_LABELS, RELATION_LABELS
ENTITY_TYPE_ALIASES.update(ENTITY_LABELS)
RELATION_TYPE_ALIASES.update(RELATION_LABELS)
ENTITY_TYPE_ALIASES.update({name.lower(): name for name in ENTITY_TYPE_NAMES})
RELATION_TYPE_ALIASES.update({name.lower(): name for name in RELATION_TYPE_NAMES})


def schema_description_for_prompt() -> str:
    """生成给 GLM 系统提示词用的 schema 说明文本（带示例，提升抽取质量）。"""
    lines = ["【实体类型（只能从以下选择）】"]
    for name, desc in ENTITY_TYPES:
        lines.append(f"- {name}：{desc}")
    lines.append("【分类优先级与边界】")
    lines.extend(f"- {rule}" for rule in ENTITY_CLASSIFICATION_RULES)
    lines.append("")
    lines.append("【关系类型（只能从以下选择）】")
    for name, desc in RELATION_TYPES:
        lines.append(f"- {name}：{desc}")
        head, tail, boundary = RELATION_CONSTRAINTS[name]
        lines.append(f"  方向：{head} → {tail}；{boundary}。")
    return "\n".join(lines)


if __name__ == "__main__":
    # 快速自查：打印 schema 全貌
    print("=== 实体类型 ===")
    for n, d in ENTITY_TYPES:
        print(f"  {n}：{d}")
    print(f"\n共 {len(ENTITY_TYPES)} 类实体")
    print("\n=== 关系类型 ===")
    for n, d in RELATION_TYPES:
        print(f"  {n}：{d}")
    print(f"\n共 {len(RELATION_TYPES)} 类关系")
