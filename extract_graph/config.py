"""
config.py
=========
全局配置中心。所有可调参数集中在此，敏感信息从 .env 读取。

修改任何运行参数（批次大小、并发数、切块大小、模型名等）只需改本文件。
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# 加载 .env（与 config.py 同级目录）
load_dotenv(Path(__file__).resolve().parent / ".env")

# ===========================================================================
# 路径配置
# ===========================================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"              # 文献输入目录（默认 Markdown）
PROGRESS_DIR = DATA_DIR / "progress"      # 断点续跑 / 失败记录目录
PROGRESS_DIR.mkdir(parents=True, exist_ok=True)

# ===========================================================================
# 智谱 GLM 配置
# ===========================================================================
ZHIPU_API_KEY = os.getenv("ZHIPU_API_KEY", "")

# 模型名称可通过 .env 中的 GLM_MODEL 覆盖。
GLM_MODEL = os.getenv("GLM_MODEL", "glm-5.3")

# 抽取参数
GLM_TEMPERATURE = 0.1   # 低温度，保证抽取稳定、可复现
# GLM-5.3 的生成预算也要容纳推理内容，不能沿用旧 flash 的 4096。
GLM_MAX_TOKENS = int(os.getenv("GLM_MAX_TOKENS", "16384" if GLM_MODEL.startswith("glm-5.3") else "4096"))
GLM_MAX_TOKENS_CAP = max(GLM_MAX_TOKENS, int(os.getenv("GLM_MAX_TOKENS_CAP", "32768")))
GLM_REASONING_EFFORT = os.getenv("GLM_REASONING_EFFORT", "low")


def glm_generation_options(max_tokens=None) -> dict:
    options = {"max_tokens": GLM_MAX_TOKENS if max_tokens is None else max_tokens}
    if GLM_MODEL.startswith("glm-5.3"):
        # 当前 zhipuai SDK 通过 extra_body 透传 reasoning_effort。
        options["extra_body"] = {"reasoning_effort": GLM_REASONING_EFFORT}
    return options

# 单次请求超时（秒）—— 精细化设置在 extractor.py 的 httpx.Timeout 里：
#   connect=10s, read=本值, write=30s, pool=30s
# ⚠ read timeout 是等待响应的最大时间。实测 flash 偶尔需要 120s+，
#   150s 给足余量，减少超时次数（实测 26 次超时/64 块 → 趋近 0）。
GLM_REQUEST_TIMEOUT = 150

# ===========================================================================
# 限流与重试配置
# ===========================================================================
# 并发数：每批内用线程池并发调用 GLM 的最大线程数
# ⚠ flash 免费层的限制是「瞬时并发数」≤16，不是纯 RPM：
#   16 并发 + interval=1 → 0 次 429、0 次超时，38.5 分钟稳定（2026-07-21 实测）
#   20 并发 + interval=2 → 98 次 429、46 次超时、64 块失败（QPS 更低但并发超限）
#   24 并发 + interval=1 → 立即 429 雪崩
# 结论：16 是 flash 免费层的瞬时并发硬上限，不可突破。
GLM_MAX_WORKERS = 16

# 全局节流器：滑动窗口大小（秒），窗口内最多 GLM_MAX_WORKERS 次调用
# ⚠ 实际 QPS = GLM_MAX_WORKERS / RATE_LIMIT_INTERVAL，RPM = QPS × 60
# 这是控制 429 限流的核心旋钮：
#   16 并发 + interval=1 → 16 QPS = 960 RPM（flash 免费层实测稳定上限）
#   20 并发 + interval=2 → 10 QPS = 600 RPM（QPS 更低但瞬时并发超限，仍 429）
#   24 并发 + interval=1 → 24 QPS = 1440 RPM（超限，立即 429 雪崩）
# 若仍频繁 429，先调大 interval，而不是降并发。
RATE_LIMIT_INTERVAL = 1

# API 调用重试：指数退避，遇 429/超时/限流时重试
# ⚠ 2 次而非 3 次：单个失败切块最坏 2 × 150s + 退避 = 306s，
# 3 次则 459s。失败块重跑时会重新抽取，不必在此过度重试。
MAX_API_RETRIES = 2       # API 层重试次数（限流/网络错误）
INITIAL_BACKOFF = 3       # 首次退避秒数，之后翻倍（3,6,12）
RATE_LIMIT_BACKOFF_CAP = 60  # 退避上限（秒）

# 单块抽取结果解析失败（JSON 不合法）时的重试次数
# ⚠ 从 2 降到 1：重试同样 prompt 大概率仍截断（finish_reason=length 时）
# 配合 extractor.py 的截断 JSON 容错修复，重试主要应对偶发的模型输出异常
PARSE_RETRIES = 1

# ===========================================================================
# 切块配置（段落 + 定长混合）
# 1000 字/块配合 max_tokens=1536：
# - 抽 8-10 实体，JSON 输出 800-1200 tokens，1536 足够不截断
# - flash 生成 1536 tokens 约 8-12s，150s timeout 足够
# - 比 1200 字块略小，但减少截断概率（实测 15 次解析失败/64 块）
# ===========================================================================
CHUNK_SIZE = 1000         # 目标切块大小（字符数）
CHUNK_OVERLAP = 100       # 相邻切块重叠（字符数），保留上下文
MIN_PARAGRAPH_MERGE = 120 # 短于该值的段落会与下一段合并

# ===========================================================================
# 批次配置
# ⚠ BATCH_SIZE 配合 GLM_MAX_WORKERS：每批至少 2× 并发数，让线程池充分填满。
# 16 并发 × 2 = 32 块/批，首批 16 块并发跑完，剩 16 块立即接上不空转。
BATCH_SIZE = 32                  # 每批最多处理的切块数
MAX_BATCH_CHARS = 60000          # 每批总字符上限

# ===========================================================================
# Neo4j Aura 配置
# ===========================================================================
NEO4J_URI = os.getenv("NEO4J_URI", "")
NEO4J_USERNAME = os.getenv("NEO4J_USERNAME", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "")
# 连接加密：Aura 必须用 neo4j+s://（见上方 URI），驱动会自动启用 TLS

# ===========================================================================
# 运行模式开关
# ===========================================================================
# 是否在抽取后立即写 Neo4j（False 时只抽取不写入，便于先验证抽取效果）
ENABLE_NEO4J_WRITE = True

# 是否启用断点续跑（跳过已完成的切块）
ENABLE_RESUME = True

# 条件事件流水线
EVENT_WINDOW_MAX_PARAGRAPHS = 5
EVENT_WINDOW_MAX_CHARS = 5000
EVENT_FUSION_THRESHOLD = 0.85
EVENT_REPAIR_ROUNDS = 2


def check_config() -> list:
    """检查必填配置是否就绪，返回缺失项列表（为空表示 OK）。"""
    missing = []
    if not ZHIPU_API_KEY or ZHIPU_API_KEY == "your_zhipu_api_key_here":
        missing.append("ZHIPU_API_KEY（请填写 .env）")
    if ENABLE_NEO4J_WRITE:
        if not NEO4J_URI or "xxxxxxxx" in NEO4J_URI:
            missing.append("NEO4J_URI（请填写 .env）")
        if not NEO4J_PASSWORD or NEO4J_PASSWORD == "your_neo4j_password_here":
            missing.append("NEO4J_PASSWORD（请填写 .env）")
    return missing


if __name__ == "__main__":
    # 自查配置
    print(f"BASE_DIR        : {BASE_DIR}")
    print(f"DATA_DIR        : {DATA_DIR}")
    print(f"GLM_MODEL       : {GLM_MODEL}")
    print(f"BATCH_SIZE      : {BATCH_SIZE}")
    print(f"GLM_MAX_WORKERS : {GLM_MAX_WORKERS}")
    print(f"CHUNK_SIZE      : {CHUNK_SIZE}（重叠 {CHUNK_OVERLAP}）")
    missing = check_config()
    if missing:
        print("\n[警告] 以下配置缺失：")
        for m in missing:
            print(f"  - {m}")
    else:
        print("\n[OK] 必填配置就绪")
