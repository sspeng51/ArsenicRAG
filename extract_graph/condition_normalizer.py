"""砷迁移转化条件归一化、兼容性评分和多源事件融合。"""
from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Dict, Iterable, List, Tuple

from event_models import MigrationEvent, stable_hash


_SPECIES = {
    "as(iii)": "As(III)", "asⅲ": "As(III)", "亚砷酸": "As(III)", "arsenite": "As(III)",
    "as(v)": "As(V)", "asⅴ": "As(V)", "砷酸": "As(V)", "arsenate": "As(V)",
    "as2o3": "As2O3", "as₂o₃": "As2O3", "三氧化二砷": "As2O3",
    "as": "As", "砷": "As", "arsenic": "As",
}
_CARRIERS = {
    "flue gas": "烟气", "off-gas": "烟气", "烟道气": "烟气",
    "dust": "烟尘", "flue dust": "烟尘", "烟灰": "烟尘",
    "slag": "炉渣", "smelting slag": "炉渣", "熔炼渣": "炉渣",
    "wastewater": "废水", "effluent": "废水", "含砷废水": "废水",
    "solution": "溶液", "leachate": "浸出液", "leaching solution": "浸出液",
}
_PROCESSES = {
    "roasting": "焙烧", "roast": "焙烧", "leaching": "浸出", "leach": "浸出",
    "oxidation": "氧化", "reduction": "还原", "precipitation": "沉淀",
    "adsorption": "吸附", "volatilization": "挥发", "smelting": "熔炼",
}
_STAGE_ORDER = {
    "原料制备": 10, "焙烧": 15, "熔炼": 20, "吹炼": 30, "精炼": 40,
    "烟气处理": 50, "烟尘处理": 55, "浸出": 60, "净化": 70,
    "沉淀": 80, "固化": 90, "处置": 100,
}

# English is the output language; legacy Chinese terms remain input aliases only.
_ENGLISH_TERMS = {
    "烟气": "flue gas", "烟尘": "flue dust", "炉渣": "slag", "废水": "wastewater",
    "溶液": "solution", "浸出液": "leachate", "焙烧": "roasting", "浸出": "leaching",
    "氧化": "oxidation", "还原": "reduction", "沉淀": "precipitation", "吸附": "adsorption",
    "挥发": "volatilization", "熔炼": "smelting", "原料制备": "feed preparation",
    "吹炼": "converting", "精炼": "refining", "烟气处理": "flue gas treatment",
    "烟尘处理": "flue dust treatment", "净化": "purification", "固化": "stabilization",
    "处置": "disposal",
}
for _mapping in (_CARRIERS, _PROCESSES):
    for _alias, _canonical_name in list(_mapping.items()):
        _mapping[_alias] = _ENGLISH_TERMS.get(_canonical_name, _canonical_name)
        _mapping[_canonical_name] = _mapping[_alias]
_PROCESSES.update(_ENGLISH_TERMS)
_STAGE_ORDER = {_ENGLISH_TERMS.get(key, key): rank for key, rank in _STAGE_ORDER.items()}


def _canonical(text: str, mapping: Dict[str, str]) -> str:
    value = re.sub(r"\s+", " ", (text or "").strip())
    if not value:
        return ""
    return mapping.get(value.lower(), mapping.get(value, value))


def normalize_species(value: str) -> str:
    return _canonical(value, _SPECIES)


def normalize_carrier(value: str) -> str:
    return _canonical(value, _CARRIERS)


def normalize_process(value: str) -> str:
    return _canonical(value, _PROCESSES)


def _numeric(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, (int, float)):
        return {"value": float(raw), "unit": "", "comparator": "=", "raw": str(raw)}
    if isinstance(raw, dict):
        parsed = _numeric(raw.get("value", ""))
        if raw.get("unit"):
            parsed["unit"] = str(raw["unit"]).replace("℃", "°C")
        if raw.get("comparator"):
            parsed["comparator"] = raw["comparator"]
        parsed["raw"] = str(raw.get("raw") or raw.get("value", ""))
        return parsed
    text = str(raw or "").strip()
    match = re.search(r"([<>≤≥≈~]?)\s*(-?\d+(?:\.\d+)?)\s*([A-Za-z°℃%/·^-]*)", text)
    if not match:
        return {"value": text, "unit": "", "comparator": "", "raw": text}
    unit = match.group(3).replace("℃", "°C")
    return {
        "value": float(match.group(2)), "unit": unit,
        "comparator": match.group(1) or "=", "raw": text,
    }


def normalize_conditions(conditions: Dict[str, Any] | List[Dict[str, Any]]) -> Dict[str, Any]:
    if isinstance(conditions, list):
        source = {str(x.get("name", "")).strip(): x for x in conditions if isinstance(x, dict)}
    else:
        source = dict(conditions or {})
    result: Dict[str, Any] = {}
    aliases = {
        "temperature": "temperature", "温度": "temperature",
        "ph": "pH", "pH": "pH",
        "time": "time", "时间": "time",
        "pressure": "pressure", "压力": "pressure",
        "atmosphere": "atmosphere", "气氛": "atmosphere",
        "reagent": "reagent", "试剂": "reagent", "添加剂": "reagent",
        "solid_liquid_ratio": "solid_liquid_ratio", "固液比": "solid_liquid_ratio",
        "stage": "stage", "工艺阶段": "stage",
    }
    for key, value in source.items():
        name = aliases.get(str(key).strip(), str(key).strip())
        if not name:
            continue
        raw_value = value.get("value", value) if isinstance(value, dict) else value
        if name in {"temperature", "pH", "time", "pressure", "solid_liquid_ratio"}:
            result[name] = _numeric(value)
        elif name == "atmosphere":
            text = str(raw_value or "").lower()
            atmosphere = (
                "oxidizing" if any(x in text for x in ("氧化", "oxygen", "air", "o2")) else
                "reducing" if any(x in text for x in ("还原", "hydrogen", "co", "h2")) else
                "inert" if any(x in text for x in ("惰性", "nitrogen", "argon", "n2", "ar")) else
                str(raw_value or "").strip()
            )
            result[name] = {"value": atmosphere, "raw": str(raw_value or "")}
        else:
            result[name] = {"value": str(raw_value or "").strip(), "raw": str(raw_value or "")}
    return result


def normalize_event(event: MigrationEvent) -> MigrationEvent:
    item = deepcopy(event)
    item.source_carrier = normalize_carrier(item.source_carrier)
    item.destination_carrier = normalize_carrier(item.destination_carrier)
    item.input_species = normalize_species(item.input_species)
    item.output_species = normalize_species(item.output_species)
    item.process = normalize_process(item.process)
    item.stage = normalize_process(item.stage)
    item.conditions = normalize_conditions(item.conditions)
    item.branch_key = stable_hash(item.core_signature(), item.conditions, length=16)
    return item


def stage_rank(stage: str) -> int | None:
    canonical = normalize_process(stage)
    return _STAGE_ORDER.get(canonical)


def _condition_value(item: Any) -> Any:
    return item.get("value") if isinstance(item, dict) else item


def condition_compatibility(a: MigrationEvent, b: MigrationEvent) -> Tuple[float, List[str]]:
    """返回0~1兼容分和互斥条件；缺失值不被当作相等证据。"""
    keys = sorted(set(a.conditions) | set(b.conditions))
    if not keys:
        return 0.5, []
    weights = {"temperature": .30, "pH": .20, "atmosphere": .20,
               "reagent": .15, "time": .10, "pressure": .05}
    score = weight_sum = 0.0
    conflicts: List[str] = []
    for key in keys:
        weight = weights.get(key, .05)
        av = _condition_value(a.conditions.get(key))
        bv = _condition_value(b.conditions.get(key))
        if av in (None, "") or bv in (None, ""):
            sub = 0.5
        elif key == "temperature" and isinstance(av, (int, float)) and isinstance(bv, (int, float)):
            sub = max(0.0, 1.0 - abs(av - bv) / 100.0)
            if abs(av - bv) > 200:
                conflicts.append(key)
        elif key == "pH" and isinstance(av, (int, float)) and isinstance(bv, (int, float)):
            sub = max(0.0, 1.0 - abs(av - bv) / 4.0)
            if abs(av - bv) > 6:
                conflicts.append(key)
        else:
            sa, sb = str(av).strip().lower(), str(bv).strip().lower()
            sub = 1.0 if sa == sb else (0.7 if sa in sb or sb in sa else 0.0)
            if key == "atmosphere" and {sa, sb} in (
                {"oxidizing", "reducing"}, {"oxidizing", "inert"}, {"reducing", "inert"}
            ):
                conflicts.append(key)
        score += weight * sub
        weight_sum += weight
    return (score / weight_sum if weight_sum else 0.5), conflicts


def _same_core(a: MigrationEvent, b: MigrationEvent) -> bool:
    pairs = zip(a.core_signature(), b.core_signature())
    compared = [(x, y) for x, y in pairs if x and y]
    return bool(compared) and all(x == y for x, y in compared)


def fuse_events(events: Iterable[MigrationEvent], threshold: float = 0.85) -> List[MigrationEvent]:
    """融合核心角色一致且关键条件兼容的事件；冲突事件保持分支。"""
    fused: List[MigrationEvent] = []
    for original in events:
        event = normalize_event(original)
        target = None
        for candidate in fused:
            score, conflicts = condition_compatibility(candidate, event)
            if _same_core(candidate, event) and score >= threshold and not conflicts:
                target = candidate
                break
        if target is None:
            fused.append(event)
            continue
        for key, refs in event.field_evidence.items():
            known = {x.evidence_id for x in target.field_evidence.get(key, [])}
            target.field_evidence.setdefault(key, []).extend(x for x in refs if x.evidence_id not in known)
        target.source_document_ids = sorted(
            set(target.source_document_ids) | set(event.source_document_ids)
        )
        for key, value in event.conditions.items():
            target.conditions.setdefault(key, value)
        target.confidence = max(target.confidence, event.confidence)
        if event.result and event.result not in target.result:
            target.result = "; ".join(x for x in (target.result, event.result) if x)
    return fused
