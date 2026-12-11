"""用大模型抽取砷迁移转化条件事件，并支持字段级定向重抽取。"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import config
from event_models import EVENT_FIELDS, EvidenceWindow, MigrationEvent, stable_hash
from extractor import GLMExtractor, _parse_arguments, _rate_limiter


logger = logging.getLogger(__name__)


def _validate_payload(value, schema, path="result"):
    """校验模型输出的基本 JSON Schema，错误结构必须重试而非静默丢弃。"""
    kind = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "number": (int, float)}
    if kind in types and (not isinstance(value, types[kind]) or kind == "number" and isinstance(value, bool)):
        raise ValueError(f"{path} 必须是 {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} 不在允许值中")
    if kind == "object":
        for name in schema.get("required", []):
            if name not in value:
                raise ValueError(f"{path} 缺少字段 {name}")
        for name, child in schema.get("properties", {}).items():
            if name in value:
                _validate_payload(value[name], child, f"{path}.{name}")
    elif kind == "array":
        for index, item in enumerate(value):
            _validate_payload(item, schema.get("items", {}), f"{path}[{index}]")


def _event_properties() -> Dict[str, Any]:
    return {
        "source_carrier": {"type": "string", "description": "迁移前承载砷的物料、介质或环境载体"},
        "input_species": {"type": "string", "description": "处理前的砷形态"},
        "process": {"type": "string", "description": "引起迁移或转化的处理过程"},
        "conditions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}, "value": {"type": "string"},
                    "unit": {"type": "string"}, "comparator": {"type": "string"},
                    "raw": {"type": "string"},
                },
                "required": ["name", "value"],
            },
        },
        "destination_carrier": {"type": "string", "description": "迁移后的物料、介质或环境载体"},
        "output_species": {"type": "string", "description": "处理后的砷形态"},
        "result": {"type": "string", "description": "迁移比例、转化结果或定性结论"},
        "stage": {"type": "string", "description": "所属工艺阶段"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence": {
            "type": "array",
            "description": "每个事件字段对应的原文原句；quote必须逐字来自输入文本",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "enum": list(EVENT_FIELDS)},
                    "quote": {"type": "string"},
                },
                "required": ["field", "quote"],
            },
        },
    }


def _build_event_tool() -> List[Dict[str, Any]]:
    return [{
        "type": "function",
        "function": {
            "name": "save_migration_events",
            "description": "保存文本中明确描述的砷迁移转化条件事件及字段级原文证据",
            "parameters": {
                "type": "object",
                "properties": {
                    "events": {
                        "type": "array",
                        "items": {
                            "type": "object", "properties": _event_properties(),
                            "required": ["process", "evidence"],
                        },
                    }
                },
                "required": ["events"],
            },
        },
    }]


_SYSTEM_PROMPT = """你是砷迁移转化知识抽取专家。抽取的最小单元不是三元组，而是一次完整的条件事件。
同一事件应尽量绑定来源载体、输入砷形态、处理过程、作用条件、去向载体、输出砷形态、结果和工艺阶段。
只填写原文明示的内容；缺失字段返回空字符串或空数组，禁止凭常识补全。
不同温度、气氛、试剂或阶段下的结论不得合并为同一事件。
每个非空字段都应附逐字来自输入文本的quote，并通过save_migration_events返回。
Read English and Chinese papers, including passive voice, abbreviations and chemical formulae.
Extract arsenic removal, recovery, partitioning, immobilization, dissolution, adsorption,
scorodite formation and gas/dust/slag transfer, even when not all event fields are reported.
An incomplete but supported event must NOT be discarded because its oxidation state or destination is unknown.
Resolve 'the residue', 'the solution', 'it' only when the antecedent is explicit in this window.
All extracted carrier names, species names, processes, stages, conditions and results MUST be English.
Preserve English scientific terminology and chemical formulae. Do not translate English into Chinese.
Evidence quotes MUST remain in the original language, never translate or paraphrase them.
For conditions, preserve exact values, ranges, comparators and units (temperature, pH, time,
pressure, reagent concentration, Fe/As ratio, liquid/solid ratio, atmosphere).
For results, record arsenic-specific efficiency, recovery, concentration and stability with units.
Do not substitute copper extraction efficiency for arsenic removal efficiency.
Separate experimental runs; do not combine an optimum from one run with another run's conditions.
Do not treat reference titles or an unperformed proposed experiment as measured findings.
Example: 'Arsenic was leached from flue dust with NaOH at 80 °C for 2 h; removal reached 95%.'
supports source_carrier=flue dust, process=leaching, temperature=80 °C, time=2 h, reagent=NaOH,
result='arsenic removal 95%'; input_species and output_species remain unknown.
Return all supported events through save_migration_events.
Always return a result, including when no event is supported: call save_migration_events with {"events": []}.
Never explain that no event exists in prose; never ask for more text. Empty results are valid."""


def _build_repair_tool(fields: Iterable[str]) -> List[Dict[str, Any]]:
    allowed = [f for f in fields if f in EVENT_FIELDS]
    return [{
        "type": "function",
        "function": {
            "name": "save_field_repairs",
            "description": "只返回指定异常字段的修正值和逐字原文证据",
            "parameters": {
                "type": "object",
                "properties": {
                    "repairs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string", "enum": allowed},
                                "value": {"description": "For all fields except conditions, return a single string, never an array, object or null. For conditions, return an array of condition objects with name and value."},
                                "quote": {"type": "string"},
                            },
                            "required": ["field", "value", "quote"],
                        },
                    }
                },
                "required": ["repairs"],
            },
        },
    }]


class EventExtractor:
    """条件事件抽取器；可注入已有GLMExtractor以复用连接池。"""

    def __init__(self, api_key: str = None, base_extractor: Optional[GLMExtractor] = None):
        self.base = base_extractor or GLMExtractor(api_key=api_key)
        self.client = self.base.client
        self.cache_dir = config.PROGRESS_DIR / "event_response_cache"

    def _call(self, system: str, user: str, tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        cache_dir = getattr(self, "cache_dir", None)
        cache_path = None
        if cache_dir is not None:
            key = stable_hash("response-v1", config.GLM_MODEL, config.glm_generation_options(),
                              system, user, tools, length=64)
            cache_path = Path(cache_dir) / (key + ".json")
            if cache_path.exists():
                try:
                    payload = json.loads(cache_path.read_text(encoding="utf-8"))
                    _validate_payload(payload, tools[0]["function"]["parameters"])
                    return payload
                except (ValueError, OSError):
                    pass
        payload = self._request(system, user, tools)
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            temporary.replace(cache_path)
        return payload

    def _request(self, system: str, user: str, tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        last_error: Exception | None = None
        function = tools[0]["function"]
        parameters = function["parameters"]
        result_key = parameters["required"][0]
        json_fallback = False
        token_budget = config.GLM_MAX_TOKENS
        transport_failures = parse_failures = 0
        max_attempts = config.MAX_API_RETRIES + config.PARSE_RETRIES + 1
        for attempt in range(1, max_attempts + 1):
            received = False
            try:
                _rate_limiter.acquire()
                request_system = system
                request_user = user
                options = {"tools": tools, "tool_choice": "auto"}
                if json_fallback:
                    # 部分模型在 auto 工具模式下返回空消息；改用正文 JSON。
                    options = {"response_format": {"type": "json_object"}}
                    request_system = (
                        "根据用户提供的原文完成结构化抽取。只返回符合以下 JSON Schema 的"
                        " JSON 对象，不调用函数，不输出解释。没有结果也必须返回空数组。\n"
                        + json.dumps(parameters, ensure_ascii=False)
                        + '\n没有可抽取内容时必须返回：' + json.dumps({result_key: []})
                        + '\n数组元素必须是对象，不能是 null、字符串或数组。'
                        + '\nAll extracted values must be English; preserve verbatim evidence quotes.'
                    )
                    request_user = system + "\n\n" + user + (
                        "\n本次通过正文 JSON 返回，替代上述函数调用要求。"
                    )
                response = self.client.chat.completions.create(
                    model=config.GLM_MODEL,
                    temperature=config.GLM_TEMPERATURE,
                    **config.glm_generation_options(token_budget),
                    messages=[{"role": "system", "content": request_system},
                              {"role": "user", "content": request_user}],
                    **options,
                )
                received = True
                if response.choices and getattr(response.choices[0], "finish_reason", None) == "length":
                    previous_budget = token_budget
                    token_budget = min(token_budget * 2, config.GLM_MAX_TOKENS_CAP)
                    # 不把截断 JSON 修补成看似成功的部分事件；也不读取推理作为答案。
                    raise ValueError(
                        f"生成达到长度上限（max_tokens={previous_budget}），"
                        f"重试预算={token_budget}；未接受不完整结果"
                    )
                try:
                    parsed, _ = _parse_arguments(response)
                    # 兼容模型在完整结果对象外额外包装单元素数组。
                    if (isinstance(parsed, list) and len(parsed) == 1
                            and isinstance(parsed[0], dict) and result_key in parsed[0]):
                        parsed = parsed[0]
                    if not isinstance(parsed, dict) or not isinstance(parsed.get(result_key), list):
                        raise ValueError(f"响应必须包含数组字段 {result_key}")
                    if any(not isinstance(item, dict) for item in parsed[result_key]):
                        raise ValueError(f"{result_key} 中的每一项必须是对象")
                    _validate_payload(parsed, parameters)
                except (ValueError, IndexError, AttributeError):
                    json_fallback = True
                    raise
                return parsed
            except Exception as exc:
                last_error = exc
                if received:
                    parse_failures += 1
                else:
                    transport_failures += 1
                if (parse_failures >= config.PARSE_RETRIES + 1
                        or transport_failures >= config.MAX_API_RETRIES):
                    break
                logger.warning(
                    "条件事件请求失败（%d/%d，模型 %s），重试模式=%s：%s",
                    attempt, max_attempts, config.GLM_MODEL,
                    "正文JSON" if json_fallback else "工具调用", exc,
                )
                time.sleep(min(config.INITIAL_BACKOFF * (2 ** (attempt - 1)),
                               config.RATE_LIMIT_BACKOFF_CAP))
        raise RuntimeError(f"条件事件抽取失败：{last_error}")

    @staticmethod
    def _evidence_map(raw: Dict[str, Any], window: EvidenceWindow) -> Dict[str, list]:
        mapped: Dict[str, list] = {}
        for item in raw.get("evidence", []) or []:
            if not isinstance(item, dict):
                continue
            field = str(item.get("field", "")).strip()
            if field not in EVENT_FIELDS:
                continue
            ref = window.locate_quote(str(item.get("quote", "")))
            if ref is not None:
                mapped.setdefault(field, []).append(ref)
        return mapped

    def extract(self, window: EvidenceWindow) -> List[MigrationEvent]:
        payload = self._call(
            _SYSTEM_PROMPT,
            "请从以下证据窗口抽取砷迁移转化条件事件。\n\n" + window.text,
            _build_event_tool(),
        )
        events: List[MigrationEvent] = []
        for index, raw in enumerate(payload.get("events", []) or []):
            if not isinstance(raw, dict) or not str(raw.get("process", "")).strip():
                continue
            conditions = raw.get("conditions", []) or []
            if isinstance(conditions, list):
                conditions = {
                    str(x.get("name", "")).strip(): x for x in conditions
                    if isinstance(x, dict) and str(x.get("name", "")).strip()
                }
            events.append(MigrationEvent(
                event_id=stable_hash(window.document_id, window.location_key, index),
                document_id=window.document_id,
                window_id=window.window_id,
                location_key=window.location_key,
                source_carrier=str(raw.get("source_carrier", "")).strip(),
                input_species=str(raw.get("input_species", "")).strip(),
                process=str(raw.get("process", "")).strip(),
                conditions=conditions if isinstance(conditions, dict) else {},
                destination_carrier=str(raw.get("destination_carrier", "")).strip(),
                output_species=str(raw.get("output_species", "")).strip(),
                result=str(raw.get("result", "")).strip(),
                stage=str(raw.get("stage", "")).strip(),
                field_evidence=self._evidence_map(raw, window),
                confidence=float(raw.get("confidence", 0) or 0),
            ))
        return events

    def reextract_fields(
        self, window: EvidenceWindow, event: MigrationEvent, fields: Iterable[str],
        neighbor_summary: str = "",
    ) -> Dict[str, Dict[str, Any]]:
        allowed = [f for f in fields if f in EVENT_FIELDS]
        if not allowed:
            return {}
        event_snapshot = event.to_dict()
        # 创建时间不是抽取语义；排除它，让重跑后的修正请求命中缓存。
        event_snapshot.pop("created_at", None)
        prompt = (
            "Return corrected values in English, preserving chemical formulae and verbatim evidence quotes.\n"
            "路径校验发现以下字段可能错误或缺失：" + ", ".join(allowed) + "。\n"
            "只允许返回这些字段，不得修改其他字段；找不到原文依据时不要返回该字段。\n"
            "当前事件：" + json.dumps(event_snapshot, ensure_ascii=False, default=str) + "\n"
            "相邻事件：" + neighbor_summary + "\n证据窗口：\n" + window.text
        )
        payload = self._call(
            '你负责根据路径异常定向修正事件字段。所有quote必须逐字来自证据窗口。'
            '没有证据支持修正时必须调用 save_field_repairs 返回 {"repairs": []}，不得输出解释。',
            prompt,
            _build_repair_tool(allowed),
        )
        repairs: Dict[str, Dict[str, Any]] = {}
        for item in payload.get("repairs", []) or []:
            if not isinstance(item, dict):
                continue
            field = str(item.get("field", "")).strip()
            if field not in allowed:
                continue
            ref = window.locate_quote(str(item.get("quote", "")))
            if ref is not None:
                value = item.get("value")
                if field == "conditions" and isinstance(value, list):
                    value = {
                        str(x.get("name", "")).strip(): x for x in value
                        if isinstance(x, dict) and str(x.get("name", "")).strip()
                    }
                expected = dict if field == "conditions" else str
                if not isinstance(value, expected):
                    logger.warning(
                        "忽略类型错误的模型修正：field=%s expected=%s actual=%s；保留原值",
                        field, expected.__name__, type(value).__name__,
                    )
                    continue
                repairs[field] = {"value": value, "evidence": [ref]}
        return repairs
