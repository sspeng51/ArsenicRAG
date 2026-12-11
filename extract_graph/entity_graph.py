"""将条件事件投影为共享实体和直接关系；事件、条件、证据仅作为属性。"""
from collections import defaultdict
import json
import logging

from condition_normalizer import normalize_event
from event_models import stable_hash


def project_events(events):
    nodes, edges = {}, {}
    for original in events:
        event = normalize_event(original)
        roles = {
            "source_carrier": (event.source_carrier, "Material"),
            "input_species": (event.input_species, "Chemical"),
            "process": (event.process, "Process"),
            "destination_carrier": (event.destination_carrier, "Material"),
            "output_species": (event.output_species, "Chemical"),
        }
        for name, kind in roles.values():
            if name:
                node = nodes.setdefault(name, {"name": name, "types": set(), "event_ids": set(),
                                               "standalone_assertions": {}})
                node["types"].add(kind)
                node["event_ids"].add(event.event_id)
        assertion = event.to_dict()
        linked = False
        # Event metadata stays attached to relationships, not a graph node.
        for left, relation, right in [
            ("source_carrier", "USES_PROCESS", "process"),
            ("process", "PRODUCES", "destination_carrier"),
            ("source_carrier", "CONTAINS", "input_species"),
            ("destination_carrier", "CONTAINS", "output_species"),
            ("input_species", "TRANSFORMS_INTO", "output_species"),
        ]:
            head, tail = roles[left][0], roles[right][0]
            if not head or not tail or head == tail:
                continue
            key = stable_hash(head, relation, tail, length=32)
            edge = edges.setdefault(key, {"key": key, "head": head, "tail": tail,
                                          "relation": relation, "assertions": {}})
            edge["assertions"][event.uid] = assertion
            linked = True
        if not linked:
            anchor = event.process or next((name for name, _ in roles.values() if name), "")
            if anchor:
                nodes[anchor]["standalone_assertions"][event.uid] = assertion
    for node in nodes.values():
        node["types"] = sorted(node["types"])
        node["event_ids"] = sorted(node["event_ids"])
    return list(nodes.values()), list(edges.values())


def merge_assertions(previous, incoming, superseded):
    """同一条边上保留各事件完整上下文；只失效指定版本，不影响其他来源。"""
    merged = {row["uid"]: dict(row) for row in previous}
    for uid in superseded:
        if uid in merged:
            merged[uid]["status"] = "superseded"
    merged.update(incoming)
    return [merged[uid] for uid in sorted(merged)]


def payload_batches(rows, max_rows=100, max_bytes=512 * 1024):
    """Bound each request by rows and estimated JSON bytes, without splitting an assertion."""
    batch, size = [], 0
    for row in rows:
        row_size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        if batch and (len(batch) >= max_rows or size + row_size > max_bytes):
            yield batch
            batch, size = [], 0
        if row_size > max_bytes:
            logging.getLogger(__name__).warning("单条图谱记录约 %.1f MB，超过分块目标大小", row_size / 1024 / 1024)
        batch.append(row)
        size += row_size
    if batch:
        yield batch


def write_projection_tx(tx, nodes, edges, superseded):
    """所有实体、关系和版本失效在一个事务内完成，返回真实创建计数。"""
    from graph_store import _sanitize_entity_label, _sanitize_rel_type
    created_nodes = created_relations = 0
    groups = defaultdict(list)
    for node in nodes:
        for kind in node["types"]:
            groups[kind].append({key: node[key] for key in ("name", "types", "event_ids")})
    for kind, rows in groups.items():
        label = _sanitize_entity_label(kind)
        for batch in payload_batches(rows):
            summary = tx.run(f"""
                UNWIND $rows AS row
                MERGE (n:Entity {{name: row.name}})
                ON CREATE SET n.created_at = toString(datetime())
                SET n:`{label}`, n.entity_projection = true,
                    n.type = coalesce(n.type, $kind),
                    n.entity_types = reduce(acc = coalesce(n.entity_types, []), kind IN row.types |
                        CASE WHEN kind IN acc THEN acc ELSE acc + kind END),
                    n.event_ids = reduce(acc = coalesce(n.event_ids, []), id IN row.event_ids |
                        CASE WHEN id IN acc THEN acc ELSE acc + id END)
            """, rows=batch, kind=kind).consume()
            created_nodes += summary.counters.nodes_created

    # Some incomplete events have no justified edge. Keep their provenance on a real entity.
    standalone = {node["name"]: node["standalone_assertions"] for node in nodes
                  if node["standalone_assertions"]}
    old_standalone = tx.run("""
        MATCH (n:Entity)
        WHERE n.name IN $names OR any(uid IN coalesce(n.standalone_event_uids, []) WHERE uid IN $superseded)
        RETURN n.name AS name, n.standalone_contexts_json AS contexts
    """, names=list(standalone), superseded=superseded)
    standalone_rows = []
    for record in old_standalone:
        assertions = merge_assertions(json.loads(record["contexts"] or "[]"),
                                      standalone.pop(record["name"], {}), superseded)
        standalone_rows.append({"name": record["name"], "contexts": json.dumps(assertions, ensure_ascii=False),
            "uids": [a["uid"] for a in assertions if a.get("status", "active") == "active"]})
    # EXPLAIN and mock transaction readers may return no records.
    for name, assertions in standalone.items():
        standalone_rows.append({"name": name, "contexts": json.dumps(list(assertions.values()), ensure_ascii=False),
                                "uids": list(assertions)})
    if standalone_rows:
        for batch in payload_batches(standalone_rows):
            tx.run("""
                UNWIND $rows AS row MATCH (n:Entity {name: row.name})
                SET n.standalone_contexts_json = row.contexts, n.standalone_event_uids = row.uids
            """, rows=batch).consume()

    # Read only affected edges; metadata is a JSON string because Neo4j properties cannot store maps.
    existing = tx.run("""
        MATCH (h:Entity)-[r]->(t:Entity)
        WHERE r.entity_projection = true AND
          (r.projection_key IN $keys OR any(uid IN coalesce(r.event_uids, []) WHERE uid IN $superseded))
        RETURN h.name AS head, t.name AS tail, type(r) AS relation,
               r.projection_key AS key, r.assertions_json AS assertions_json
    """, keys=[e["key"] for e in edges], superseded=superseded)
    edge_map = {edge["key"]: dict(edge) for edge in edges}
    previous = {}
    for record in existing:
        previous[record["key"]] = json.loads(record["assertions_json"] or "[]")
        edge_map.setdefault(record["key"], {"key": record["key"], "head": record["head"],
            "tail": record["tail"], "relation": record["relation"], "assertions": {}})
    groups = defaultdict(list)
    for edge in edge_map.values():
        assertions = merge_assertions(previous.get(edge["key"], []), edge["assertions"], superseded)
        active = [a for a in assertions if a.get("status", "active") == "active"]
        groups[edge["relation"]].append({
            **edge, "assertions": None,
            "assertions_json": json.dumps(assertions, ensure_ascii=False, sort_keys=True),
            "event_uids": sorted({a["uid"] for a in active}),
            "event_ids": sorted({a["event_id"] for a in active}),
            "document_ids": sorted({doc for a in active for doc in a["source_document_ids"]}),
            "source_files": sorted({ref["file_name"] for a in active
                                    for refs in a["field_evidence"].values() for ref in refs}),
            "active": bool(active),
        })
    for relation, rows in groups.items():
        safe = _sanitize_rel_type(relation)
        for batch in payload_batches(rows):
            summary = tx.run(f"""
                UNWIND $rows AS row
                MATCH (h:Entity {{name: row.head}}), (t:Entity {{name: row.tail}})
                MERGE (h)-[r:`{safe}`]->(t)
                ON CREATE SET r.entity_projection = true, r.created_at = toString(datetime())
                SET r.has_legacy_support = coalesce(r.has_legacy_support, r.entity_projection IS NULL),
                    r.entity_projection = true, r.projection_key = row.key,
                    r.event_ids = row.event_ids, r.event_uids = row.event_uids,
                    r.source_document_ids = row.document_ids, r.source_files = row.source_files,
                    r.assertions_json = row.assertions_json,
                    r.active = row.active OR r.has_legacy_support,
                    r.type = $relation
            """, rows=batch, relation=relation).consume()
            created_relations += summary.counters.relationships_created
    return {"nodes_created": created_nodes, "relationships_created": created_relations,
            "nodes_in_batch": len(nodes), "relationships_in_batch": len(edges)}
