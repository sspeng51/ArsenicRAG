"""
graph_store.py
==============
Neo4j Aura 图数据库的连接与批量写入。

设计要点：
- 用 neo4j+s:// 协议连接 Aura（驱动自动启用 TLS）
- UNWIND 批量写入：一批节点/关系用一条语句提交，大幅减少网络往返
- MERGE 幂等：同名实体/同三元组重复写入不会产生重复数据
- 实体节点带丰富属性：name/type/description/source/source_files/mention_count/created_at
- 关系采用【动态类型】：每种关系建成独立关系类型（如 :含有/:发生于），
  Neo4j 原生支持按关系类型查询过滤，图算法效果更好，展示更直观。
  关系类型无法参数化，故按类型分组 + 字符串拼接 Cypher；
  拼接前严格校验类型名在 schema 白名单内，杜绝注入。
- 连接池复用，单例驱动
- 写入自带断连重试：Aura 长时间空闲会主动断连，遇连接错误自动重连重试
"""
import logging
import json
import re
import time
from datetime import datetime
from typing import List, Dict

from neo4j import GraphDatabase

import config
from schema import ENTITY_TYPE_NAMES, RELATION_TYPE_NAMES
from event_models import MigrationEvent, stable_hash

logger = logging.getLogger(__name__)

# 写入断连重试参数
_WRITE_RETRIES = 3
_WRITE_RETRY_BACKOFF = 3  # 秒

# 关系类型白名单集合（用于动态拼接 Cypher 前的安全校验，防注入）
_RELATION_TYPE_WHITELIST = set(RELATION_TYPE_NAMES)
_ENTITY_TYPE_WHITELIST = set(ENTITY_TYPE_NAMES)


def _sanitize_entity_label(entity_type: str) -> str:
    """Return a safe Neo4j label for an entity type defined by the schema."""
    if entity_type not in _ENTITY_TYPE_WHITELIST:
        raise ValueError(f"非法实体类型（不在 schema 白名单）：{entity_type}")
    # Entity labels are currently Chinese names, but sanitise defensively in
    # case the schema later adds punctuation or spaces.
    safe = re.sub(r"[^\w\u4e00-\u9fa5]", "_", entity_type, flags=re.UNICODE).strip("_")
    if not safe:
        raise ValueError(f"实体类型合法化后为空：{entity_type}")
    return safe


def _sanitize_rel_type(rel_name: str) -> str:
    """
    把 schema 关系名转换为合法的 Neo4j 关系类型。

    Neo4j 关系类型规则：字母、数字、下划线，不能以数字开头。
    schema 里的中文关系名（如"CONTAINS"）Neo4j 允许（反引号包围即可），
    但含 "/" 的（如 "REMOVES"）必须替换，否则破坏 Cypher 语法。

    转换："/" → "_"，再去掉空格，最终用反引号包围。
    例："REMOVES" → `脱除_去除`，"CONTAINS" → `含有`
    """
    # 安全校验：必须在白名单内，杜绝注入
    if rel_name not in _RELATION_TYPE_WHITELIST:
        raise ValueError(f"非法关系类型（不在 schema 白名单）：{rel_name}")
    # 替换非法字符
    safe = re.sub(r"[^\w\u4e00-\u9fa5]", "_", rel_name, flags=re.UNICODE)
    # 去掉前后下划线
    safe = safe.strip("_")
    if not safe:
        raise ValueError(f"关系类型合法化后为空：{rel_name}")
    return safe


class GraphStore:
    """Neo4j Aura 的读写封装（单例驱动，连接池复用）。"""

    def __init__(
        self,
        uri: str = None,
        username: str = None,
        password: str = None,
    ):
        uri = uri or config.NEO4J_URI
        username = username or config.NEO4J_USERNAME
        password = password or config.NEO4J_PASSWORD
        if not uri or not password:
            raise ValueError("缺少 Neo4j 连接配置，请在 .env 中设置 NEO4J_URI / NEO4J_PASSWORD")

        self._uri = uri
        self._username = username
        self._password = password
        # max_connection_lifetime 设短一些，避免 Aura 空闲断连后用到僵死连接
        self.driver = GraphDatabase.driver(
            uri,
            auth=(username, password),
            max_connection_lifetime=300,  # 5 分钟主动刷新连接
            connection_acquisition_timeout=30,
        )

    def _reconnect(self):
        """关闭旧驱动并重建，用于断连后恢复。"""
        try:
            self.driver.close()
        except Exception:
            pass
        self.driver = GraphDatabase.driver(
            self._uri,
            auth=(self._username, self._password),
            max_connection_lifetime=300,
            connection_acquisition_timeout=30,
        )

    @staticmethod
    def _is_connection_err(e: Exception) -> bool:
        """判断异常是否为可重试的连接类错误（断连/路由失效/读失败）。"""
        msg = str(e).lower()
        return any(k in msg for k in (
            "defunct", "routing", "no data", "connection",
            "broken pipe", "timeout", "timed out", "reset",
        ))

    # -------------------------------------------------------------------
    # 生命周期
    # -------------------------------------------------------------------
    def close(self):
        if self.driver:
            self.driver.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def verify_connectivity(self) -> bool:
        """测试连接是否正常。"""
        try:
            self.driver.verify_connectivity()
            return True
        except Exception as e:
            logger.error("Neo4j 连接失败：%s", e)
            return False

    # -------------------------------------------------------------------
    # 初始化：建索引（首次运行加速查询/去重）
    # -------------------------------------------------------------------
    def ensure_indexes(self):
        """
        为实体名称建唯一性约束（保证 MERGE 去重高效、且防止重复节点）。
        幂等，重复执行不报错。
        """
        statements = [
            # 实体按 name 唯一
            "CREATE CONSTRAINT entity_name_unique IF NOT EXISTS "
            "FOR (n:Entity) REQUIRE n.name IS UNIQUE",
            # 实体名称索引（兜底，便于按名查找）
            "CREATE INDEX entity_name_index IF NOT EXISTS FOR (n:Entity) ON (n.name)",
            "CREATE CONSTRAINT migration_event_uid_unique IF NOT EXISTS "
            "FOR (e:MigrationEvent) REQUIRE e.uid IS UNIQUE",
            "CREATE CONSTRAINT evidence_id_unique IF NOT EXISTS "
            "FOR (e:Evidence) REQUIRE e.evidence_id IS UNIQUE",
        ]
        with self.driver.session() as session:
            for stmt in statements:
                session.run(stmt)
        logger.info("Neo4j 索引/约束已确保就绪")

    # -------------------------------------------------------------------
    # 批量写入：实体节点（带丰富属性）
    # -------------------------------------------------------------------
    def write_entities_batch(self, entities: List[Dict], source_chunk: str = None):
        """
        用 UNWIND 批量 MERGE 实体节点，写入丰富属性和实体类别标签。

        参数
        ----
        entities     : [{"name","type","description","source","source_file"}, ...]
                       若 item 自带 source 字段则优先使用，否则用 source_chunk 参数。
        source_chunk : 可选，当 entities item 未自带 source 时的统一来源标识。

        写入的节点属性：
        - name          : 实体名称（主键）
        - type          : 实体类型属性（便于筛选和兼容旧查询）
        - :实体类型     : 实体类别标签（让 Neo4j Browser 可按类别自动着色）
        - description   : 实体描述（首次写入后保留，不覆盖已有值）
        - source        : 首次来源切块标识
        - source_files  : 出现过的文档列表（自动累积）
        - mention_count: 被抽取到的总次数（每次 +1）
        - created_at    : 首次写入时间戳
        """
        if not entities:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        groups: Dict[str, List[Dict]] = {}
        for e in entities:
            src = e.get("source") or source_chunk or "unknown"
            src_file = src.split("#")[0] if "#" in src else src
            groups.setdefault(e["type"], []).append({
                "name": e["name"],
                "type": e["type"],
                "description": e.get("description", ""),
                "name_zh": e.get("name_zh", ""),
                "name_en": e.get("name_en", ""),
                "aliases": e.get("aliases", []),
                "source": src,
                "source_file": src_file,
                "created_at": now,
            })
        total = 0
        for entity_type, rows in groups.items():
            safe_label = _sanitize_entity_label(entity_type)
            # Labels cannot be Cypher parameters.  The label is built only
            # after validation against the local schema whitelist.
            cypher = f"""
            UNWIND $rows AS row
            MERGE (n:Entity {{name: row.name}})
            SET n:`{safe_label}`,
                n.type = row.type,
                n.description = coalesce(n.description, row.description),
                n.name_zh = CASE WHEN row.name_zh <> '' THEN row.name_zh ELSE coalesce(n.name_zh, '') END,
                n.name_en = CASE WHEN row.name_en <> '' THEN row.name_en ELSE coalesce(n.name_en, '') END,
                n.keywords = reduce(acc = coalesce(n.keywords, ''), alias IN row.aliases |
                    CASE WHEN alias IN split(acc, ' | ') THEN acc
                    ELSE acc + CASE WHEN acc = '' THEN '' ELSE ' | ' END + alias END),
                n.source = coalesce(n.source, row.source),
                n.created_at = coalesce(n.created_at, row.created_at),
                n.mention_count = coalesce(n.mention_count, 0) + 1,
                n.source_files = coalesce(n.source_files, []) + row.source_file
            """
            total += self._run_write_with_retry(cypher, rows, count_mode="rows")
        return total

    def sync_entity_type_labels(self) -> int:
        """Add category labels to existing ``:Entity`` nodes.

        This is idempotent and is intended as a one-time migration for graphs
        created before category labels were written.  It preserves ``:Entity``
        so the existing uniqueness constraint and all old queries keep working.
        """
        total = 0
        for entity_type in ENTITY_TYPE_NAMES:
            safe_label = _sanitize_entity_label(entity_type)
            cypher = f"""
            MATCH (n:Entity {{type: $entity_type}})
            SET n:`{safe_label}`
            RETURN count(n) AS count
            """
            with self.driver.session() as session:
                total += session.run(cypher, entity_type=entity_type).single()["count"]
        logger.info("已为 %d 个现有实体补充类别标签", total)
        return total

    # -------------------------------------------------------------------
    # 批量写入：关系
    # -------------------------------------------------------------------
    def write_relations_batch(self, relations: List[Dict], source_chunk: str = None):
        """
        用 UNWIND 批量建立关系（先 MATCH 两端节点，再 MERGE 关系）。

        参数
        ----
        relations    : [{"head":..., "relation":..., "tail":..., "source"?}, ...]
                       若 item 自带 source 字段则优先使用，否则用 source_chunk 参数。
        source_chunk : 可选，当 relations item 未自带 source 时的统一来源标识。

        实现方式：
        - 按 relation 类型分组，每种类型用独立的 Cypher 语句
        - 关系类型静态拼接到 Cypher（Neo4j 要求关系类型必须静态指定）
        - 拼接前用 _sanitize_rel_type 做白名单校验 + 非法字符替换，杜绝注入
        - 这样每种关系在图里是独立类型（如 :含有/:发生于），
          Neo4j Browser 会直接显示具体关系名，查询/算法效果更好

        遇连接类错误（Aura 空闲断连）会自动重连重试，避免整批数据丢失。
        """
        if not relations:
            return 0

        # 按 relation 类型分组
        groups: Dict[str, List[Dict]] = {}
        for r in relations:
            rel = r["relation"]
            src = r.get("source") or source_chunk or "unknown"
            groups.setdefault(rel, []).append({
                "head": r["head"],
                "tail": r["tail"],
                "source": src,
                "type": rel,
            })

        total_rels = 0
        for rel_name, rows in groups.items():
            # 合法化关系类型（白名单校验 + 非法字符替换）
            safe_type = _sanitize_rel_type(rel_name)
            # 用反引号包围，确保中文类型名也能正常解析
            cypher = f"""
            UNWIND $rows AS row
            MATCH (h:Entity {{name: row.head}})
            MATCH (t:Entity {{name: row.tail}})
            MERGE (h)-[r:`{safe_type}`]->(t)
            SET r.source = coalesce(r.source, row.source),
                r.type = coalesce(r.type, row.type)
            """
            total_rels += self._run_write_with_retry(cypher, rows, count_mode="rels")
        return total_rels

    # -------------------------------------------------------------------
    # 条件事件原子写入与版本失效
    # -------------------------------------------------------------------
    @staticmethod
    def _event_row(event: MigrationEvent) -> Dict:
        roles = [
            {"role": "source_carrier", "name": event.source_carrier},
            {"role": "input_species", "name": event.input_species},
            {"role": "process", "name": event.process},
            {"role": "destination_carrier", "name": event.destination_carrier},
            {"role": "output_species", "name": event.output_species},
            {"role": "result", "name": event.result},
            {"role": "stage", "name": event.stage},
        ]
        roles = [x for x in roles if x["name"]]
        conditions = []
        for name, value in event.conditions.items():
            raw = value.get("raw", "") if isinstance(value, dict) else str(value)
            normalized = value.get("value") if isinstance(value, dict) else value
            unit = value.get("unit", "") if isinstance(value, dict) else ""
            condition_id = stable_hash(name, normalized, unit, length=24)
            conditions.append({
                "condition_id": condition_id, "name": name,
                "value": str(normalized), "unit": unit, "raw": raw,
            })
        evidence_by_id: Dict[str, Dict] = {}
        for field, refs in event.field_evidence.items():
            for ref in refs:
                row = evidence_by_id.setdefault(ref.evidence_id, {
                    **ref.to_dict(), "fields": [],
                })
                if field not in row["fields"]:
                    row["fields"].append(field)
        return {
            "uid": event.uid, "event_id": event.event_id, "version": event.version,
            "document_id": event.document_id, "window_id": event.window_id,
            "location_key": event.location_key, "status": event.status,
            "branch_key": event.branch_key, "confidence": event.confidence,
            "content_hash": event.content_hash(), "created_at": event.created_at,
            "supersedes": event.supersedes, "repair_count": event.repair_count,
            "source_documents_json": json.dumps(event.source_document_ids, ensure_ascii=False),
            "conditions_json": json.dumps(event.conditions, ensure_ascii=False, sort_keys=True),
            "roles": roles, "conditions": conditions,
            "evidence": list(evidence_by_id.values()),
        }

    @staticmethod
    def _write_events_tx(
        tx, rows: List[Dict], superseded_uids: List[str] | None = None,
        changed_at: str = "",
    ) -> int:
        if superseded_uids:
            tx.run("""
            UNWIND $uids AS uid
            MATCH (e:MigrationEvent {uid: uid})
            SET e.status='superseded', e.valid_to=$changed_at
            """, uids=superseded_uids, changed_at=changed_at).consume()
        tx.run("""
        UNWIND $rows AS row
        MERGE (e:MigrationEvent {uid: row.uid})
        SET e.event_id=row.event_id, e.version=row.version,
            e.document_id=row.document_id, e.window_id=row.window_id,
            e.location_key=row.location_key, e.status=row.status,
            e.branch_key=row.branch_key, e.confidence=row.confidence,
            e.content_hash=row.content_hash, e.created_at=row.created_at,
            e.supersedes=row.supersedes, e.repair_count=row.repair_count,
            e.conditions_json=row.conditions_json,
            e.source_documents_json=row.source_documents_json
        """, rows=rows).consume()
        tx.run("""
        UNWIND $rows AS row
        MATCH (e:MigrationEvent {uid: row.uid})
        UNWIND row.roles AS role
        MERGE (n:Entity {name: role.name})
        MERGE (e)-[r:HAS_PARTICIPANT {role: role.role}]->(n)
        """, rows=rows).consume()
        tx.run("""
        UNWIND $rows AS row
        MATCH (e:MigrationEvent {uid: row.uid})
        UNWIND row.conditions AS condition
        MERGE (c:Condition {condition_id: condition.condition_id})
        SET c.name=condition.name, c.value=condition.value,
            c.unit=condition.unit, c.raw=condition.raw
        MERGE (e)-[:UNDER_CONDITION]->(c)
        """, rows=rows).consume()
        tx.run("""
        UNWIND $rows AS row
        MATCH (e:MigrationEvent {uid: row.uid})
        UNWIND row.evidence AS evidence
        MERGE (x:Evidence {evidence_id: evidence.evidence_id})
        SET x.document_id=evidence.document_id, x.file_name=evidence.file_name,
            x.page_start=evidence.page_start, x.page_end=evidence.page_end,
            x.paragraph_start=evidence.paragraph_start,
            x.paragraph_end=evidence.paragraph_end,
            x.char_start=evidence.char_start, x.char_end=evidence.char_end,
            x.quote=evidence.quote, x.window_id=evidence.window_id,
            x.section_path=evidence.section_path
        MERGE (e)-[r:SUPPORTED_BY]->(x)
        SET r.fields=evidence.fields
        """, rows=rows).consume()
        tx.run("""
        UNWIND $rows AS row
        WITH row WHERE row.supersedes <> ''
        MATCH (current:MigrationEvent {uid: row.uid})
        MATCH (previous:MigrationEvent {uid: row.supersedes})
        MERGE (current)-[:SUPERSEDES]->(previous)
        """, rows=rows).consume()
        tx.run("""
        UNWIND $rows AS row
        WITH row WHERE row.previous_uid <> ''
        MATCH (previous:MigrationEvent {uid: row.previous_uid})
        MATCH (current:MigrationEvent {uid: row.uid})
        MERGE (previous)-[:PRECEDES]->(current)
        """, rows=rows).consume()
        return len(rows)

    def write_events_atomic(
        self, events: List[MigrationEvent], superseded_uids: List[str] | None = None,
    ) -> Dict:
        """写入实体直接关系；不再创建事件、条件或证据节点。"""
        from entity_graph import project_events, write_projection_tx
        superseded_uids = superseded_uids or []
        nodes, edges = project_events(events)
        last_error = None
        for attempt in range(1, _WRITE_RETRIES + 1):
            try:
                with self.driver.session() as session:
                    result = session.execute_write(write_projection_tx, nodes, edges, superseded_uids)
                    return {**result, "events_written": len(events)}
            except Exception as exc:
                last_error = exc
                if not self._is_connection_err(exc) or attempt == _WRITE_RETRIES:
                    raise
                time.sleep(_WRITE_RETRY_BACKOFF)
                self._reconnect()
        raise last_error

    def supersede_event_versions(self, event_uids: List[str], reason: str = "document_changed") -> int:
        """使受修订文献影响的旧事件版本失效，保留历史节点及证据。"""
        if not event_uids:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        with self.driver.session() as session:
            record = session.execute_write(
                lambda tx: tx.run("""
                    UNWIND $uids AS uid
                    MATCH (e:MigrationEvent {uid: uid})
                    SET e.status='superseded', e.valid_to=$now,
                        e.supersede_reason=$reason
                    RETURN count(e) AS count
                """, uids=event_uids, now=now, reason=reason).single()
            )
        return int(record["count"] if record else 0)

    # -------------------------------------------------------------------
    # 写入重试封装：遇连接类错误自动重连重试
    # -------------------------------------------------------------------
    def _run_write_with_retry(self, cypher: str, params: list, count_mode: str) -> int:
        """
        执行写入 Cypher，遇连接类错误重连重试。

        count_mode:
            "rows" : 返回写入的行数（实体）
            "rels" : 返回创建的关系数
        重试耗尽后抛出最后一个异常，交由调用方决定降级策略（如缓存到本地）。
        """
        last_err = None
        for attempt in range(1, _WRITE_RETRIES + 1):
            try:
                with self.driver.session() as session:
                    result = session.run(cypher, rows=params)
                    if count_mode == "rels":
                        return result.consume().counters.relationships_created
                    return len(params)
            except Exception as e:
                last_err = e
                if not self._is_connection_err(e) or attempt == _WRITE_RETRIES:
                    raise
                logger.warning(
                    "Neo4j 写入连接失败（第 %d/%d 次），%.1fs 后重连重试：%s",
                    attempt, _WRITE_RETRIES, _WRITE_RETRY_BACKOFF, e,
                )
                time.sleep(_WRITE_RETRY_BACKOFF)
                self._reconnect()
        raise last_err

    # -------------------------------------------------------------------
    # 统计查询
    # -------------------------------------------------------------------
    def get_stats(self) -> Dict[str, int]:
        """返回当前图中实体数、关系数。"""
        with self.driver.session() as session:
            n_ent = session.run("MATCH (n:Entity) RETURN count(n) AS c").single()["c"]
            # 统计所有关系类型（不再只有 :RELATES）
            n_rel = session.run(
                "MATCH ()-[r]->() RETURN count(r) AS c"
            ).single()["c"]
        return {"entities": n_ent, "relations": n_rel}


if __name__ == "__main__":
    # 连接自测（需配置 Neo4j Aura）
    from config import check_config
    missing = [m for m in check_config() if "NEO4J" in m]
    if missing:
        print("Neo4j 配置缺失，跳过实测：", missing)
    else:
        with GraphStore() as gs:
            if gs.verify_connectivity():
                print("[OK] Neo4j 连接正常")
                gs.ensure_indexes()
                migrated = gs.sync_entity_type_labels()
                print(f"已同步类别标签：{migrated} 个实体")
                print("统计：", gs.get_stats())
            else:
                print("[失败] 无法连接 Neo4j")
