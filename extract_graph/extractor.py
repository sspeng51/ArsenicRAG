"""
extractor.py
============
调用智谱 GLM 大模型，从一段文本中抽取实体与关系（强约束 schema）。

核心机制：
- 通过 function calling（tools）注入 schema 的 enum 约束，强制模型返回
  结构化 JSON：{"entities":[...], "relations":[...]}
- tool_choice="auto"：智谱不支持 "required"/对象格式，用 "auto" + prompt
  强制要求调用函数来保证结构化输出
- 三层重试保障：
    1) API 层：遇限流(429)/超时/网络错误，指数退避重试
    2) 解析层：JSON 不合法时重试（让模型重新生成）
    3) 字段层：对返回结果做规整与校验，剔除不合规条目
- 全局速率节流器：所有线程共享，保证实际 RPM 不超限
- SDK 内部重试已禁用（max_retries=0），避免与 extractor 重试叠加雪崩
"""
import json
import re
import time
import logging
import threading
from typing import Tuple, List, Dict, Any

import httpx
from zhipuai import ZhipuAI

import config
from extraction_rules import EXTRACTION_RULES, RULES_VERSION, clean_name, name_key
from schema import (
    ENTITY_TYPE_ALIASES as _EN_TYPE_ALIASES,
    RELATION_TYPE_ALIASES as _EN_RELATION_ALIASES,
    ENTITY_TYPE_NAMES,
    RELATION_TYPE_NAMES,
    schema_description_for_prompt,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 全局速率节流器：所有线程调用 GLM 前必须先排队，保证实际 RPM 不超限
# ---------------------------------------------------------------------------
class _RateLimiter:
    """
    线程安全的全局速率节流器（滑动窗口版）。

    保证任意 interval 秒窗口内，最多发出 max_calls 次请求。
    无论 GLM_MAX_WORKERS 设多大，真实打到智谱的频率被全局统一控制。

    ⚠ 关键实现要点：等待必须在锁外进行！否则多个线程会串行排队，
    完全丧失并发能力（实测 QPS 从理论的 5 跌到 2.85）。
    """
    def __init__(self, max_calls: int, interval: float):
        self._lock = threading.Lock()
        self._max_calls = max_calls
        self._interval = interval
        self._timestamps: list = []

    def acquire(self):
        """阻塞直到获得一个调用配额。等待在锁外进行，不阻塞其它线程。"""
        while True:
            # 锁内：只做快速判断和时间戳更新，不 sleep
            with self._lock:
                now = time.time()
                # 清理过期时间戳（窗口外）
                self._timestamps = [t for t in self._timestamps if now - t < self._interval]
                if len(self._timestamps) < self._max_calls:
                    # 有配额，立即占位并返回
                    self._timestamps.append(time.time())
                    return
                # 无配额，计算需要等待的时间
                wait = self._interval - (now - self._timestamps[0])
            # 锁外 sleep：不阻塞其它线程抢锁
            if wait > 0:
                time.sleep(min(wait + 0.05, 1.0))  # 多等 50ms 避免活锁
            else:
                # 防御性：理论上不会走到这里，避免忙等吃 CPU
                time.sleep(0.05)


# 全局实例：按 GLM_MAX_WORKERS × (1/RATE_LIMIT_INTERVAL) 控制实际 QPS
# 例：5 并发 × 1秒间隔 = 5 QPS = 300 RPM（glm-4-flash 免费层 30 并发，安全）
# ⚠ max_calls 必须等于 GLM_MAX_WORKERS，否则并发线程会互相抢配额，
#    实际 QPS 被锁死在 max_calls/interval，并发形同虚设。
_rate_limiter = _RateLimiter(
    max_calls=config.GLM_MAX_WORKERS,
    interval=config.RATE_LIMIT_INTERVAL,
)


# ---------------------------------------------------------------------------
# function calling 工具定义（强约束 schema）
# ---------------------------------------------------------------------------
def _build_extract_tool() -> list:
    """构造 function calling 工具，把实体/关系类型作为 enum 注入。"""
    return [
        {
            "type": "function",
            "function": {
                "name": "save_extraction",
                "description": "保存从文本中抽取到的实体与关系。只抽取明确出现在文本中的内容，禁止臆造。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "entities": {
                            "type": "array",
                            "description": "抽取到的实体列表",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {
                                        "type": "string",
                                        "description": "English entity name or chemical formula; preserve the English source terminology",
                                    },
                                    "type": {
                                        "type": "string",
                                        "enum": ENTITY_TYPE_NAMES,
                                        "description": "实体类型，必须从给定枚举中选择",
                                    },
                                    "name_zh": {"type": "string", "description": "Legacy field: always return an empty string"},
                                    "name_en": {"type": "string", "description": "实体的准确英文名称；化学式保持原样"},
                                    "aliases": {"type": "array", "items": {"type": "string"}, "description": "English synonyms, full names, abbreviations or chemical formulae only; keep distinct species separate"},
                                    "description": {
                                        "type": "string",
                                        "description": "对该实体的简短描述/定义（10-40字），基于文本内容概括其在该领域中的含义或作用",
                                    },
                                },
                                "required": ["name", "type", "description", "name_zh", "name_en", "aliases"],
                            },
                        },
                        "relations": {
                            "type": "array",
                            "description": "抽取到的关系列表（三元组）",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "head": {
                                        "type": "string",
                                        "description": "关系头实体名称（须在 entities 中出现）",
                                    },
                                    "relation": {
                                        "type": "string",
                                        "enum": RELATION_TYPE_NAMES,
                                        "description": "关系类型，必须从给定枚举中选择",
                                    },
                                    "tail": {
                                        "type": "string",
                                        "description": "关系尾实体名称（须在 entities 中出现）",
                                    },
                                },
                                "required": ["head", "relation", "tail"],
                            },
                        },
                    },
                    "required": ["entities", "relations"],
                },
            },
        }
    ]


# 系统提示词：领域说明 + schema 约束 + 抽取规则（支持中英文混合文档）
# ⚠ 精简版：保留核心规则，压缩冗余示例。输入 token 减约 30%，单请求耗时降。
_SYSTEM_PROMPT = (
    "你是「冶金/砷资源化处理」领域的知识图谱抽取专家。"
    "阅读中英文混合文本，抽取实体与关系。\n\n"
    "【语言规则】\n"
    "1. 所有实体 name、description 使用英文或化学式；英文原文名称不翻译成中文。\n"
    "2. 实体 description 用与 name 相同的语言，简述其在本领域中的含义或作用（10-40字）。\n"
    "2a. name_en 填英文名称，name_zh 留空，aliases 只填英文同义名与化学式；不把 As(III)、As(V)、As2O3 混为同义词。\n"
    "3. 实体 type 与关系 relation 必须从给定英文枚举中选择。name_zh 留空，aliases 仅使用英文或化学式。\n\n"
    "【抽取规则】\n"
    "1. 完整抽取原文支持的领域事实，优先保留可回答问题的关系。\n"
    "2. 只抽取文本明确出现的内容，禁止臆造，描述可基于文本合理概括。\n"
    "3. 关系的 head、tail 必须在已抽实体中（字符串严格匹配）。\n"
    "3a. 优先保留可回答问题的工艺—原料、工艺—试剂、工艺—条件、工艺—产物、工艺—去除率关系。"
    "参数实体保留原文报告的数值、范围和单位；没有数值的定性事实不丢弃。"
    "逐项区分不同实验条件，不把最高去除率与另一实验的温度配对。"
    "解析英文被动句（arsenic was removed by precipitation）、全称与缩写；只连接原文明确支持的实体。\n"
    "4. 无领域内容则返回空列表，必须调用 save_extraction 函数返回结果。\n\n"
    "【跨语言对齐示例】\n"
    "- 英文 'flash furnace' → type='Equipment'\n"
    "- 英文 'leaching recovers Cu' → relation='RECOVERS'，head='leaching', tail='Cu'\n\n"
    + schema_description_for_prompt() + "\n" + EXTRACTION_RULES
)


def _build_user_prompt(text: str) -> str:
    return (
        "请从以下文本中抽取实体与关系，并通过 save_extraction 函数返回结果。\n"
        "Extract entities and relations from the following text and return via save_extraction function.\n\n"
        f"文本 / Text：\n{text}"
    )


# ---------------------------------------------------------------------------
# 单次 GLM 调用（含 API 层指数退避重试）
# ---------------------------------------------------------------------------
def _call_glm_once(client: ZhipuAI, text: str, parse_retry: int = 0) -> Any:
    """
    调用 GLM chat completions（带 tools），返回原始响应对象。
    遇限流/超时/网络错误时指数退避重试（SDK 内部重试已禁用，重试仅此一处）。

    parse_retry：解析层重试次数（>0 表示上次解析失败，加强 prompt 提醒模型必须调函数）。
    """
    backoff = config.INITIAL_BACKOFF
    last_err = None
    # 解析重试时追加更强提示，逼模型这次必须调用函数
    user_content = _build_user_prompt(text)
    if parse_retry > 0:
        user_content += (
            "\n\n【重要提醒】上次未通过 save_extraction 函数返回结果。"
            "这次必须调用 save_extraction 函数返回 entities、relations 数组，检查类型枚举、"
            "关系方向及端点是否存在于实体列表，不得用空对象代替抽取结果。"
        )

    for attempt in range(1, config.MAX_API_RETRIES + 1):
        try:
            _rate_limiter.acquire()  # 全局节流：确保不超 RPM
            # ⚠ 重试时 timeout 保持固定，不递增！
            # 之前代码 timeout 会随 attempt 线性增长（120/240/360/480/600s），
            # 单个失败切块最坏耗时 1800s+backoff，是 78 分钟运行的真正元凶。
            # 重试通常是网络抖动/限流，不是模型慢，固定 timeout 足够。
            resp = client.chat.completions.create(
                model=config.GLM_MODEL,
                temperature=config.GLM_TEMPERATURE,
                **config.glm_generation_options(),
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                tools=_build_extract_tool(),
                # 智谱 GLM 不支持 tool_choice 的对象格式（仅支持 "auto"/"none"），
                # 用 "auto" + system prompt 强制要求调用函数来保证结构化输出
                tool_choice="auto",
                # ⚠ 不传 per-request timeout！
                # 之前传 timeout=int 会被 httpx 解读为 Timeout(所有维度=int)，
                # 覆盖 GLMExtractor.__init__ 里精心设置的精细 timeout
                # （connect=10, read=150, write=30, pool=30）。
                # 不传则用 httpx.Client 的默认 timeout，即我们的精细设置。
            )
            return resp
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            # 限流 / 超时 / 临时性错误才重试
            retryable = any(k in msg for k in (
                "429", "rate", "timeout", "timed out",
                "connection", "temporar", "overload", "again",
            ))
            if not retryable or attempt == config.MAX_API_RETRIES:
                raise
            # 429 限流时退避更激进（额外加长），其它错误用标准退避
            is_rate_limit = "429" in msg or "rate" in msg or "1302" in msg
            wait = min(backoff * (2 if is_rate_limit else 1),
                       getattr(config, "RATE_LIMIT_BACKOFF_CAP", 80))
            logger.warning(
                "GLM 调用失败（第 %d/%d 次），%.1fs 后重试（超时%ds）：%s",
                attempt, config.MAX_API_RETRIES, wait, config.GLM_REQUEST_TIMEOUT, e,
            )
            time.sleep(wait)
            backoff = min(backoff * 2, getattr(config, "RATE_LIMIT_BACKOFF_CAP", 80))
    raise RuntimeError(f"GLM 调用耗尽重试次数：{last_err}")


# ---------------------------------------------------------------------------
# 截断 JSON 容错修复：finish_reason=length 时尝试补全未闭合的括号
# ---------------------------------------------------------------------------
def _repair_truncated_json(raw: str) -> str:
    """
    尝试修复被 max_tokens 截断的不完整 JSON。

    策略：
    1. 状态机统计未闭合的 { } 和 [ ]，跳过字符串内部括号
    2. 若字符串未闭合（末尾 in_string=True），先补一个 " 再继续处理
    3. 根据栈顶上下文清理尾部不完整片段：
       - 对象上下文（栈顶 '{'）：丢弃末尾不完整的键值对（"key": 无值）
       - 数组上下文（栈顶 '['）：保留末尾完整元素，仅清理悬挂逗号
    4. 逆序补全未闭合的括号

    无法修复时返回原字符串，由上层报错。
    """
    if not raw or not raw.strip():
        return raw

    # 状态机：跟踪引号和转义
    in_string = False
    escape = False
    stack: List[str] = []  # 开放的括号栈，元素为 '{' 或 '['

    for ch in raw:
        if escape:
            escape = False
            continue
        if ch == '\\':
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in '{[':
            stack.append(ch)
        elif ch == '}':
            if stack and stack[-1] == '{':
                stack.pop()
        elif ch == ']':
            if stack and stack[-1] == '[':
                stack.pop()

    if not stack and not in_string:
        return raw  # 括号和字符串都已平衡，无需修复

    # 若字符串未闭合，先补一个闭合引号
    repaired = raw.rstrip()
    if in_string:
        repaired = repaired + '"'

    # 根据最内层上下文清理尾部
    inner = stack[-1] if stack else None
    if inner == '{':
        # 对象上下文：丢弃末尾不完整的键值对（"key": 无值）
        # 注意：不处理 "key" 无冒号的情况，因为正则无法区分"键"和"值"，
        # 会误伤合法的字符串值（如 "含}括号"）
        repaired = re.sub(r',?\s*"[^"]*"\s*:\s*$', '', repaired)
        # 末尾悬挂逗号
        repaired = re.sub(r',\s*$', '', repaired)
    elif inner == '[':
        # 数组上下文：仅清理末尾悬挂逗号，保留完整元素
        repaired = re.sub(r',\s*$', '', repaired)

    # 逆序补全未闭合的括号
    suffix = ''.join('}' if b == '{' else ']' for b in reversed(stack))
    repaired = repaired + suffix
    return repaired


# ---------------------------------------------------------------------------
# 响应解析：从 tool_calls 提取并校验结构化结果
# ---------------------------------------------------------------------------
def _parse_arguments(resp: Any) -> Tuple[Dict, str]:
    """
    从响应里取出 function arguments 的 dict。
    返回 (parsed_dict, raw_json_string)。解析失败抛 ValueError。

    glm-4-flash 常见问题：
    - tool_calls 存在但 function.arguments 为空字符串/空白
    - 模型把 JSON 放在 content 里而非 tool_calls（偶发）
    - content 是带 markdown 围栏的 JSON（```json ... ```）
    - content 是纯文本（非 JSON），无法解析
    - finish_reason=length 时 JSON 被截断（尝试自动补全未闭合括号）

    本函数按优先级尝试多种来源，并做容错处理。
    """
    choice = resp.choices[0]
    msg = choice.message
    finish_reason = getattr(choice, "finish_reason", None)

    # 收集所有可能的来源（按优先级）
    candidates: List[str] = []

    # 1. tool_calls 的 arguments（最优先）
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        raw_args = tool_calls[0].function.arguments
        if raw_args and isinstance(raw_args, str) and raw_args.strip():
            candidates.append(raw_args.strip())
        elif isinstance(raw_args, dict):
            # 少数 SDK 会直接返回 dict
            return raw_args, json.dumps(raw_args, ensure_ascii=False)

    # 2. content 文本（可能是 JSON 或带围栏的 JSON）
    content = getattr(msg, "content", None)
    if content and isinstance(content, str) and content.strip():
        candidates.append(content.strip())

    if not candidates:
        # 所有来源都为空 → 诊断
        reasoning = getattr(msg, "reasoning_content", None)
        has_reasoning = bool(reasoning and reasoning.strip())
        raise ValueError(
            f"响应中未找到 function arguments 或 content"
            f"（finish_reason={finish_reason}, "
            f"tool_calls={'有' if tool_calls else '无'}, "
            f"content={'有' if getattr(msg, 'content', None) else '空'}, "
            f"reasoning_content={'有' if has_reasoning else '无'}）"
        )

    # 尝试解析每个候选来源
    last_err = None
    is_truncated = finish_reason == "length"
    for i, raw in enumerate(candidates):
        # 直接尝试
        try:
            parsed = json.loads(raw)
            return parsed, raw
        except json.JSONDecodeError as e:
            last_err = e

        # 尝试从 markdown 围栏中提取 JSON（```json ... ``` 或 ``` ... ```）
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", raw, re.DOTALL)
        if fence_match:
            try:
                parsed = json.loads(fence_match.group(1))
                logger.info("从 markdown 围栏中提取到 JSON")
                return parsed, fence_match.group(1)
            except json.JSONDecodeError:
                pass

        # 尝试提取裸 JSON 对象（{ ... }）
        brace_match = re.search(r"\{.*\}", raw, re.DOTALL)
        if brace_match:
            try:
                parsed = json.loads(brace_match.group(0))
                logger.info("从文本中提取到裸 JSON 对象")
                return parsed, brace_match.group(0)
            except json.JSONDecodeError:
                pass

        # finish_reason=length 时尝试修复截断的 JSON（补全未闭合括号）
        # 这是关键容错：避免对截断响应做无意义的 GLM 重试（重试同样 prompt 大概率仍截断）
        if is_truncated:
            # 优先修复 markdown 围栏内的内容
            trunc_match = re.search(r"```(?:json)?\s*(\{.*)", raw, re.DOTALL)
            trunc_raw = trunc_match.group(1) if trunc_match else raw
            # 提取最外层 { 开头的部分
            outer = re.search(r"\{.*", trunc_raw, re.DOTALL)
            if outer:
                target = outer.group(0)
            else:
                target = trunc_raw
            repaired = _repair_truncated_json(target)
            if repaired != target:
                try:
                    parsed = json.loads(repaired)
                    logger.info(
                        "截断 JSON 已自动修复（finish_reason=length，补全 %d 个括号）",
                        len(repaired) - len(target),
                    )
                    return parsed, repaired
                except json.JSONDecodeError as e:
                    last_err = e

        # 当前候选解析失败，打印前 200 字符辅助诊断
        logger.debug("候选 %d 解析失败，前 200 字符：%s", i + 1, raw[:200])

    # 所有候选都解析失败：打印 content 前 200 字符到 warning，便于诊断剩余失败 case
    # （之前只打 debug，INFO 级别日志看不到，无法判断 content 是 markdown 围栏截断还是纯文本）
    if content and isinstance(content, str):
        logger.warning("解析全部失败，content 前 200 字符：%s", content[:200])
    elif tool_calls:
        raw_args = tool_calls[0].function.arguments
        if isinstance(raw_args, str):
            logger.warning("解析全部失败，tool_calls.arguments 前 200 字符：%s", raw_args[:200])

    # 所有候选都解析失败
    raise ValueError(
        f"所有候选来源均无法解析为 JSON"
        f"（finish_reason={finish_reason}, "
        f"tool_calls={'有' if tool_calls else '无'}, "
        f"content={'有' if content else '空'}, "
        f"最后错误：{last_err}）"
    )


# 英文 type/relation → 中文枚举的映射（用于容错模型返回英文标签的情况）
# 仅作为 _sanitize 的降级回退，不影响 schema 主定义
def _normalize_type(etype: str) -> str:
    """把模型返回的 type 规整到中文枚举；无法映射则降级为「物料物质」。"""
    etype = clean_name(etype)
    if etype in ENTITY_TYPE_NAMES:
        return etype
    # 尝试英文别名映射（大小写不敏感）
    lowered = etype.lower()
    if lowered in _EN_TYPE_ALIASES:
        return _EN_TYPE_ALIASES[lowered]
    return "Material"


def _normalize_relation(rel: str) -> str:
    """把模型返回的 relation 规整到中文枚举；无法映射则返回空串（剔除）。"""
    rel = clean_name(rel)
    if rel in RELATION_TYPE_NAMES:
        return rel
    lowered = rel.lower()
    if lowered in _EN_RELATION_ALIASES:
        return _EN_RELATION_ALIASES[lowered]
    return ""


def _sanitize(result: Dict, diagnostics=None) -> Tuple[List[Dict], List[Dict]]:
    """
    规整与校验抽取结果（支持中英文混合）：
    - entities：合并排版变体及其别名；化学式保留大小写区别
    - relations：匹配无歧义名称/别名、映射枚举，统计被过滤的关系
    - 错误结构或全部无效的非空结果抛 ValueError，触发上层重试
    """
    if not isinstance(result, dict) or any(
        not isinstance(result.get(key), list) for key in ("entities", "relations")
    ):
        raise ValueError("抽取结果必须包含 entities 和 relations 两个数组")
    raw_entities = result["entities"]
    raw_relations = result["relations"]
    counts = diagnostics if diagnostics is not None else {}
    counts.update(raw_entities=len(raw_entities), raw_relations=len(raw_relations),
                  invalid_entities=0, invalid_relations=0, unknown_relation=0,
                  unresolved_endpoint=0, duplicate_relations=0)

    # 实体
    entities: List[Dict] = []
    # 名称归一化键 → 首次 name；化学式大小写有语义，不折叠 Co 与 CO。
    seen_names_lower: dict = {}
    for e in raw_entities:
        if not isinstance(e, dict):
            counts["invalid_entities"] += 1
            continue
        name = clean_name(e.get("name"))
        if not name:
            counts["invalid_entities"] += 1
            continue
        etype = _normalize_type(e.get("type", ""))
        # 大小写不敏感去重：保留首次出现的 name 原文
        key = name_key(name)
        desc = clean_name(e.get("description"))
        name_zh = e.get("name_zh") if isinstance(e.get("name_zh"), str) else ""
        name_en = e.get("name_en") if isinstance(e.get("name_en"), str) else ""
        raw_aliases = e.get("aliases", [])
        raw_aliases = raw_aliases if isinstance(raw_aliases, list) else []
        aliases = list(dict.fromkeys(clean_name(x) for x in [name_zh, name_en, *raw_aliases]
                                    if clean_name(x) and clean_name(x) != name))
        if key in seen_names_lower:
            previous = next(x for x in entities if x["name"] == seen_names_lower[key])
            previous["aliases"] = list(dict.fromkeys(previous["aliases"] + aliases))
            for field, value in (("name_zh", name_zh), ("name_en", name_en), ("description", desc)):
                if not previous[field]:
                    previous[field] = clean_name(value)
            continue
        seen_names_lower[key] = name
        entities.append({"name": name, "type": etype, "description": desc,
                         "name_zh": name_zh.strip(), "name_en": name_en.strip(), "aliases": aliases})

    # 用小写键建立查找表，便于关系端点大小写不敏感匹配
    name_lookup = {k: v for k, v in seen_names_lower.items()}
    alias_targets = {}
    for entity in entities:
        for alias in entity["aliases"]:
            alias_targets.setdefault(name_key(alias), set()).add(entity["name"])
    for alias, targets in alias_targets.items():
        if len(targets) == 1 and alias not in name_lookup:
            name_lookup[alias] = next(iter(targets))

    # 关系：head/tail 必须在实体集合里（大小写不敏感）
    relations: List[Dict] = []
    seen_relations = set()
    for r in raw_relations:
        if not isinstance(r, dict):
            counts["invalid_relations"] += 1
            continue
        head = clean_name(r.get("head"))
        tail = clean_name(r.get("tail"))
        if not head or not tail:
            counts["invalid_relations"] += 1
            continue
        rel = _normalize_relation(r.get("relation", ""))
        if not rel:
            counts["unknown_relation"] += 1
            continue
        # 大小写不敏感匹配，匹配后用实体集中的原始 name（保证写入一致）
        head_key = name_key(head)
        tail_key = name_key(tail)
        if head_key not in name_lookup or tail_key not in name_lookup:
            counts["unresolved_endpoint"] += 1
            continue
        triple = (name_lookup[head_key], rel, name_lookup[tail_key])
        if triple in seen_relations:
            counts["duplicate_relations"] += 1
            continue
        seen_relations.add(triple)
        relations.append({
            "head": name_lookup[head_key],
            "relation": rel,
            "tail": name_lookup[tail_key],
        })

    counts["kept_entities"] = len(entities)
    counts["kept_relations"] = len(relations)
    if raw_entities and not entities:
        raise ValueError("模型返回的实体全部无效，不能作为空抽取成功")
    if raw_relations and not relations:
        raise ValueError(f"模型返回的关系全部无效，需要重抽：{counts}")
    if counts["unknown_relation"] or counts["unresolved_endpoint"]:
        logger.warning("部分关系未通过校验：%s", counts)
    return entities, relations


# ---------------------------------------------------------------------------
# 对外主接口
# ---------------------------------------------------------------------------
class GLMExtractor:
    """封装智谱 GLM 的实体关系抽取，含完整重试逻辑。"""

    def __init__(self, api_key: str = None):
        key = api_key or config.ZHIPU_API_KEY
        if not key:
            raise ValueError("缺少 ZHIPU_API_KEY，请在 .env 中配置")
        # ⚠ 用自定义 httpx.Client，解决 zhipuai SDK 默认连接池的并发瓶颈：
        # 1. max_connections=20：确保 N 个并发线程各有独立连接，不争抢
        # 2. max_keepalive_connections=20：全部保持复用，避免反复握手
        # 3. 精细 timeout：connect=10s（快速失败）, read=150s（容忍慢生成）,
        #    write=30s, pool=30s（等待连接池不卡太久）
        #    之前传 timeout=120 给 SDK，会被设为所有维度=120，connect 也=120，
        #    连接建立失败要等 120s 才超时，拖慢重试。
        # 4. 禁用 SDK 内部重试（max_retries=0），重试统一由 _call_glm_once 处理
        t = config.GLM_REQUEST_TIMEOUT
        custom_httpx = httpx.Client(
            limits=httpx.Limits(
                max_connections=config.GLM_MAX_WORKERS + 5,
                max_keepalive_connections=config.GLM_MAX_WORKERS + 5,
            ),
            timeout=httpx.Timeout(connect=10.0, read=float(t), write=30.0, pool=30.0),
        )
        self.client = ZhipuAI(
            api_key=key,
            max_retries=0,
            http_client=custom_httpx,
        )

    def extract(self, text: str) -> Dict[str, Any]:
        """
        从一段文本抽取实体与关系。

        返回
        ----
        {"success": bool,
         "entities": [{"name","type","description"}, ...],
         "relations": [{"head","relation","tail"}, ...]}

        success=True  : 抽取成功（entities 为空表示文本无领域内容，属正常）
        success=False : 抽取失败（重试耗尽/异常），不应标记切块为完成
        """
        if not text or not text.strip():
            return {"success": True, "entities": [], "relations": []}

        last_err = None
        for parse_attempt in range(config.PARSE_RETRIES + 1):
            try:
                resp = _call_glm_once(self.client, text, parse_retry=parse_attempt)
                parsed, raw = _parse_arguments(resp)
                diagnostics = {}
                entities, relations = _sanitize(parsed, diagnostics)
                return {"success": True, "entities": entities, "relations": relations,
                        "diagnostics": diagnostics, "rules_version": RULES_VERSION}
            except (json.JSONDecodeError, ValueError) as e:
                last_err = e
                logger.warning("结果解析失败（第 %d 次），将重试：%s", parse_attempt + 1, e)
                continue
            except Exception as e:
                last_err = e
                logger.error("GLM 抽取失败：%s", e)
                break

        logger.error("抽取彻底失败，返回空结果。最后错误：%s", last_err)
        return {"success": False, "entities": [], "relations": [],
                "error": str(last_err) if last_err else "未知错误"}


# 保留 LLMExtractor 作为别名，确保 batch_processor 等模块无需改动即可运行
LLMExtractor = GLMExtractor


if __name__ == "__main__":
    # 快速自测（需配置 API Key）
    from config import check_config
    missing = check_config()
    if missing:
        print("配置缺失，跳过实测：", missing)
    else:
        ex = GLMExtractor()
        # 中英文各一段 demo，验证跨语言抽取
        demos = [
            ("中文 demo",
             "在铜精矿的造锍熔炼过程中，部分砷会挥发进入烟气，并在收尘系统中富集于烟尘。"
             "吹炼阶段在转炉中进行，温度约 1200℃，砷进一步富集。"
             "后续通过湿法浸出回收铜，浸出渣经沉淀处理后得到含砷污泥。"),
            ("English demo",
             "During smelting of copper concentrate in a flash furnace, part of the arsenic "
             "volatilizes into the flue gas and is enriched in the dust collected by the "
             "dust collection system. Converting occurs in a converter at about 1200°C. "
             "Copper is then recovered by hydrometallurgical leaching."),
        ]
        for title, demo in demos:
            print(f"\n=== {title} ===")
            result = ex.extract(demo)
            print(f"success={result['success']}")
            print("实体：")
            for e in result["entities"]:
                print(f"  {e['name']}（{e['type']}）: {e['description']}")
            print("关系：")
            for r in result["relations"]:
                print(f"  {r['head']} -[{r['relation']}]-> {r['tail']}")
