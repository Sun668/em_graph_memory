"""Source-bound enriched discourse units built only from conversation Memory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from common.llm import run_chat
from em_graph.build.models import EMGraph, MemoryNode

EDU_EXTRACT_VERSION = "source_bound_enriched_edu_v1"
EDU_MAX_PER_SOURCE_DIALOG = 2
EDU_DIALOGS_PER_BATCH = 10
EDU_EXTRACTION_PROMPT = """Convert one conversation session into source-bound enriched discourse units (EDUs) for retrieval.

An EDU is a short self-contained proposition that preserves the explicit meaning of the source dialogue while bundling:
- participant: the person whose event/state is described;
- event: the explicit event, action, preference, relationship fact, or condition;
- time: explicit or session-level time when available;
- state: explicit emotional, physical, relational, or situational state when available;
- local_context: a short cause, target, object, negation, uncertainty, or qualifier needed to interpret the event.

Rules:
1. Use only the supplied conversation rows. Never use outside knowledge or infer an unstated diagnosis, motive, or fact.
2. Preserve negation, uncertainty, changes, and who experienced what.
3. Resolve local pronouns only when the supplied session makes the referent clear.
4. Emit at most two EDUs per source dialog. Skip greetings, generic acknowledgements, and support boilerplate with no durable user information.
5. Every EDU must cite one or more source_dialog_ids from the supplied rows. Do not invent ids.
6. Keep event self-contained and concise; do not copy the entire session or write a summary.
7. Return a JSON array only. Each object must have exactly these keys:
   source_dialog_ids (array of strings), participant (string), event (string),
   time (string), state (string), local_context (string).

Conversation rows:
{rows_json}

Return only the JSON array:"""


@dataclass(frozen=True)
class EDUNode:
    id: str
    participant: str
    event: str
    time: str
    state: str
    local_context: str
    source_memory_ids: List[str]
    source_dialog_ids: List[str]
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def search_text(self) -> str:
        parts = [
            f"participant: {self.participant}" if self.participant else "",
            f"event: {self.event}",
            f"time: {self.time}" if self.time else "",
            f"state: {self.state}" if self.state else "",
            f"context: {self.local_context}" if self.local_context else "",
        ]
        return ". ".join(part for part in parts if part).strip() + "."

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "EDUNode":
        return cls(
            id=str(value["id"]),
            participant=str(value.get("participant") or ""),
            event=str(value.get("event") or ""),
            time=str(value.get("time") or ""),
            state=str(value.get("state") or ""),
            local_context=str(value.get("local_context") or ""),
            source_memory_ids=[str(item) for item in value.get("source_memory_ids") or []],
            source_dialog_ids=[str(item) for item in value.get("source_dialog_ids") or []],
            metadata=dict(value.get("metadata") or {}),
        )


@dataclass
class EDUGraph:
    sample_id: str
    nodes: Dict[str, EDUNode] = field(default_factory=dict)
    stats: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": "source_bound_edu_graph_v1",
            "sample_id": self.sample_id,
            "nodes": {key: node.to_dict() for key, node in self.nodes.items()},
            "stats": dict(self.stats),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "EDUGraph":
        if value.get("schema") != "source_bound_edu_graph_v1":
            raise ValueError("unsupported EDU graph schema")
        return cls(
            sample_id=str(value.get("sample_id") or ""),
            nodes={str(key): EDUNode.from_dict(node) for key, node in (value.get("nodes") or {}).items()},
            stats=dict(value.get("stats") or {}),
        )

    def save(self, path: Path) -> None:
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        temp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=f".{path.name}.",
                suffix=".tmp", dir=path.parent, delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()

    @classmethod
    def load(cls, path: Path) -> "EDUGraph":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _clean_text(value: Any, *, limit: int) -> str:
    text = " ".join(str(value or "").strip().split())
    return text[:limit].strip(" ,.;")


def _extract_json_array(response: str) -> List[Mapping[str, Any]]:
    cleaned = re.sub(r"```(?:json)?", "", str(response or "")).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("["), cleaned.rfind("]")
        if start < 0 or end <= start:
            raise ValueError("EDU response does not contain a JSON array")
        value = json.loads(cleaned[start : end + 1])
    if not isinstance(value, list):
        raise ValueError("EDU response root must be an array")
    return [item for item in value if isinstance(item, Mapping)]


def _node_id(source_dialog_ids: Sequence[str], text: str) -> str:
    material = json.dumps(
        {"source_dialog_ids": list(source_dialog_ids), "text": text},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "edu:" + hashlib.sha256(material).hexdigest()[:24]


def _dialog_sort_key(memory: MemoryNode) -> Tuple[int, int, str]:
    match = re.search(r"(\d+)$", str(memory.dia_id or ""))
    return (
        int(memory.session_num),
        int(match.group(1)) if match else 0,
        str(memory.dia_id),
    )


def _session_batches(
    memories: Iterable[MemoryNode],
) -> List[Tuple[str, int, List[MemoryNode]]]:
    grouped: Dict[int, List[MemoryNode]] = {}
    for memory in memories:
        grouped.setdefault(int(memory.session_num), []).append(memory)
    batches: List[Tuple[str, int, List[MemoryNode]]] = []
    for number, rows in sorted(grouped.items()):
        ordered = sorted(rows, key=_dialog_sort_key)
        for start in range(0, len(ordered), EDU_DIALOGS_PER_BATCH):
            batch_number = start // EDU_DIALOGS_PER_BATCH
            batches.append(
                (
                    f"{number}:{batch_number}",
                    number,
                    ordered[start : start + EDU_DIALOGS_PER_BATCH],
                )
            )
    return batches


class EDUExtractor:
    def __init__(self, model: str, *, max_retries: int = 3, wait_time: float = 0.2):
        self.model = str(model)
        self.max_retries = int(max_retries)
        self.wait_time = float(wait_time)

    def extract_session(self, session_num: int, memories: Sequence[MemoryNode]) -> List[EDUNode]:
        rows = [
            {
                "source_dialog_id": memory.dia_id,
                "date_time": memory.date_time,
                "speaker": memory.speaker,
                "text": memory.text,
                "image_caption": memory.blip_caption,
            }
            for memory in memories
        ]
        prompt = EDU_EXTRACTION_PROMPT.format(rows_json=json.dumps(rows, ensure_ascii=False))
        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries):
            try:
                response = run_chat(
                    prompt, model=self.model, num_tokens_request=4000,
                    temperature=0.0, wait_time=self.wait_time,
                )
                return self._validate(session_num, memories, _extract_json_array(response))
            except (ValueError, RuntimeError) as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    time.sleep(min(2.0 ** attempt, 4.0))
        raise RuntimeError(f"EDU extraction failed for session {session_num}") from last_error

    def _validate(
        self,
        session_num: int,
        memories: Sequence[MemoryNode],
        rows: Sequence[Mapping[str, Any]],
    ) -> List[EDUNode]:
        by_dialog = {memory.dia_id: memory for memory in memories}
        use_count: Dict[str, int] = {}
        nodes: List[EDUNode] = []
        for row in rows:
            source_ids = list(dict.fromkeys(str(item) for item in row.get("source_dialog_ids") or []))
            if not source_ids or any(source_id not in by_dialog for source_id in source_ids):
                continue
            if any(use_count.get(source_id, 0) >= EDU_MAX_PER_SOURCE_DIALOG for source_id in source_ids):
                continue
            event = _clean_text(row.get("event"), limit=360)
            if len(event) < 3:
                continue
            participant = _clean_text(row.get("participant"), limit=100)
            time_text = _clean_text(row.get("time"), limit=120)
            state = _clean_text(row.get("state"), limit=180)
            local_context = _clean_text(row.get("local_context"), limit=220)
            source_memory_ids = [by_dialog[source_id].id for source_id in source_ids]
            preview = EDUNode(
                id="", participant=participant, event=event, time=time_text,
                state=state, local_context=local_context,
                source_memory_ids=source_memory_ids, source_dialog_ids=source_ids,
                metadata={"session_num": int(session_num), "extract_version": EDU_EXTRACT_VERSION},
            )
            node = EDUNode(
                **{**preview.to_dict(), "id": _node_id(source_ids, preview.search_text)}
            )
            if node.id in {existing.id for existing in nodes}:
                continue
            nodes.append(node)
            for source_id in source_ids:
                use_count[source_id] = use_count.get(source_id, 0) + 1
        return nodes


def build_edu_graph(
    graph: EMGraph,
    *,
    model: str,
    output_path: Path,
    max_workers: int = 4,
) -> EDUGraph:
    """Build or resume a conversation-only EDU overlay over Memory nodes."""
    output_path = output_path.resolve()
    edu_graph = EDUGraph(sample_id=graph.sample_id)
    if output_path.exists():
        edu_graph = EDUGraph.load(output_path)
        if edu_graph.sample_id != graph.sample_id:
            raise ValueError("EDU graph sample mismatch")
        if not bool(edu_graph.stats.get("partial")):
            return edu_graph
    completed = {
        str(value) for value in edu_graph.stats.get("completed_batches") or []
    }
    all_batches = _session_batches(graph.memories.values())
    batches = [item for item in all_batches if item[0] not in completed]
    extractor = EDUExtractor(model)
    failures: List[Dict[str, Any]] = list(edu_graph.stats.get("failures") or [])
    workers = max(int(max_workers), 1)

    def extract(
        item: Tuple[str, int, List[MemoryNode]],
    ) -> Tuple[str, int, List[EDUNode], Optional[str]]:
        batch_id, number, rows = item
        try:
            return batch_id, number, extractor.extract_session(number, rows), None
        except Exception as exc:  # preserve failure and fail the build after checkpoint
            return batch_id, number, [], f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(extract, item) for item in batches]
        for index, future in enumerate(as_completed(futures), start=1):
            batch_id, number, nodes, error = future.result()
            if error:
                failures.append(
                    {
                        "batch_id": batch_id,
                        "session_num": number,
                        "error": error,
                    }
                )
            else:
                failures = [
                    failure
                    for failure in failures
                    if str(failure.get("batch_id")) != batch_id
                ]
                for node in nodes:
                    edu_graph.nodes[node.id] = node
                completed.add(batch_id)
            edu_graph.stats = {
                "extract_version": EDU_EXTRACT_VERSION,
                "extract_model": model,
                "prompt_scaffold_chars": len(EDU_EXTRACTION_PROMPT.format(rows_json="")),
                "source_memory_count": len(graph.memories),
                "edu_count": len(edu_graph.nodes),
                "completed_batches": sorted(completed),
                "batch_count": len(all_batches),
                "session_count": len(
                    {int(memory.session_num) for memory in graph.memories.values()}
                ),
                "failures": failures,
                "partial": True,
                "graph_constraint": "conversation Memory only; source ids required",
            }
            if index % 10 == 0 or index == len(futures):
                edu_graph.save(output_path)
                print(
                    f"  EDU batches {len(completed)}/{edu_graph.stats['batch_count']} "
                    f"nodes={len(edu_graph.nodes)} failures={len(failures)}",
                    flush=True,
                )
    if failures:
        edu_graph.save(output_path)
        raise RuntimeError(f"EDU extraction has {len(failures)} failed sessions")
    edu_graph.stats["partial"] = False
    edu_graph.save(output_path)
    return edu_graph


def validate_edu_graph(edu_graph: EDUGraph, graph: EMGraph) -> Dict[str, Any]:
    errors: List[str] = []
    source_ids = set(graph.memories)
    for node in edu_graph.nodes.values():
        if not node.source_memory_ids or any(source_id not in source_ids for source_id in node.source_memory_ids):
            errors.append(f"invalid source for {node.id}")
        if not node.event.strip():
            errors.append(f"empty event for {node.id}")
    if edu_graph.stats.get("partial"):
        errors.append("EDU graph is partial")
    if edu_graph.stats.get("failures"):
        errors.append("EDU graph has extraction failures")
    return {
        "schema": "source_bound_edu_graph_validation_v1",
        "status": "pass" if not errors else "fail",
        "sample_id": graph.sample_id,
        "memory_count": len(graph.memories),
        "edu_count": len(edu_graph.nodes),
        "errors": errors,
    }
