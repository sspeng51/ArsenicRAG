"""Canonical English labels; Chinese labels are accepted only as input aliases."""
ENTITY_LABELS = {
    "物料物质": "Material", "工艺过程": "Process", "设备设施": "Equipment",
    "参数指标": "Parameter", "产物废料": "ProductWaste", "组织机构": "Organization",
    "环境要素": "Environment", "化学元素/化合物": "Chemical", "添加剂": "Reagent",
    "检测方法": "AnalyticalMethod", "工艺阶段": "ProcessStage", "标准规范": "Standard",
}
RELATION_LABELS = {
    "含有": "CONTAINS", "产生": "PRODUCES", "消耗": "CONSUMES", "采用工艺": "USES_PROCESS",
    "发生于": "OCCURS_IN", "参数为": "HAS_PARAMETER", "转化为": "TRANSFORMS_INTO",
    "脱除/去除": "REMOVES", "回收": "RECOVERS", "富集于": "ENRICHED_IN",
    "挥发进入": "VOLATILIZES_INTO", "共沉淀": "COPRECIPITATES_INTO", "污染/危害": "HARMS",
    "属于/是一种": "IS_A", "处理/治理": "TREATS", "制造/实施方": "IMPLEMENTED_BY",
    "分解": "DECOMPOSES_INTO", "吸附": "ADSORBED_ON", "检测": "MEASURED_BY",
    "达到": "MEETS", "排放": "EMITS", "溶解": "DISSOLVES_IN", "沉淀": "PRECIPITATES_AS",
    "氧化/还原": "REDOX_TRANSFORMS_INTO",
}
