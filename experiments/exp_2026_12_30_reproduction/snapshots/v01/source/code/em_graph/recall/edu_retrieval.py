"""Dense EDU-to-source-Memory fusion for graph-backed recall."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

from em_graph.build.edu import EDUGraph
from em_graph.build.models import EMGraph, MemoryNode
from em_graph.cache.query_embeddings import QueryEmbeddingArtifact
from em_graph.cache.text_embeddings import TextEmbeddingCache
from em_graph.recall.embedding_index import L2_NORMALIZATION, MemoryEmbeddingIndex
from em_graph.recall.retrieval import retrieve_dialog_ids
from em_graph.recall.service import EMGraphRecall, RecallResult, format_recalled_context

EDU_RETRIEVAL_VERSION = "base80_edu80_minmax_075_025_v1"
EDU_CANDIDATE_TOP_K = 80
EDU_WEIGHT = 0.25
BASE_WEIGHT = 0.75


def _normalize(scores: Mapping[str, float]) -> Dict[str, float]:
    if not scores:
        return {}
    low = min(float(value) for value in scores.values())
    high = max(float(value) for value in scores.values())
    if high <= low:
        return {str(key): 1.0 for key in scores}
    scale = high - low
    return {str(key): (float(value) - low) / scale for key, value in scores.items()}


def edu_as_memory_graph(edu_graph: EDUGraph) -> EMGraph:
    graph = EMGraph(sample_id=edu_graph.sample_id)
    for node in edu_graph.nodes.values():
        graph.add_memory(
            MemoryNode(
                id=node.id,
                dia_id=node.id,
                session_num=int(node.metadata.get("session_num", 0) or 0),
                date_time=node.time,
                speaker="EDU",
                text=node.search_text,
                text_normalized=node.search_text,
                metadata={"source_memory_ids": list(node.source_memory_ids)},
            )
        )
    return graph


def build_edu_embedding_index(
    edu_graph: EDUGraph,
    *,
    model_name: str,
    cache_path: Path,
    normalization: str = L2_NORMALIZATION,
    text_cache: Optional[TextEmbeddingCache] = None,
    query_cache: Optional[QueryEmbeddingArtifact] = None,
    strict_query_cache: bool = False,
    use_text_cache: bool = True,
) -> MemoryEmbeddingIndex:
    return MemoryEmbeddingIndex.build(
        edu_as_memory_graph(edu_graph),
        model_name=model_name,
        normalization=normalization,
        cache_path=str(cache_path),
        text_cache=text_cache,
        query_cache=query_cache,
        strict_query_cache=strict_query_cache,
        use_text_cache=use_text_cache,
    )


class EDUAugmentedRecall(EMGraphRecall):
    """Fuse pure EM-Graph ranking with dense source-bound EDU ranking."""

    def __init__(
        self,
        *args: Any,
        edu_graph: EDUGraph,
        edu_embedding_index: MemoryEmbeddingIndex,
        edu_candidate_top_k: int = EDU_CANDIDATE_TOP_K,
        edu_weight: float = EDU_WEIGHT,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        if edu_graph.sample_id != self.graph.sample_id:
            raise ValueError("EDU graph does not match EM graph")
        self.edu_graph = edu_graph
        self.edu_embedding_index = edu_embedding_index
        self.edu_candidate_top_k = int(edu_candidate_top_k)
        self.edu_weight = float(edu_weight)
        self.base_weight = 1.0 - self.edu_weight
        if not 0.0 <= self.edu_weight <= 1.0:
            raise ValueError("edu_weight must be in [0, 1]")

    def recall(
        self,
        sample: Mapping[str, Any],
        qa_index: int,
        question: str,
        top_k: int,
    ) -> RecallResult:
        sample_id = str(sample.get("sample_id") or "")
        if sample_id != self.graph.sample_id:
            raise ValueError("recall sample does not match graph")
        question_keys = self._question_keys(sample_id, int(qa_index), question)
        base_ranked = retrieve_dialog_ids(
            self.graph,
            question,
            top_k=max(int(top_k), self.edu_candidate_top_k),
            embedding_index=self.embedding_index,
            entity_bm25_index=self.entity_bm25_index,
            extractor=self.extractor,
            q_entity_keys=question_keys,
            entity_weight=self.entity_weight,
            semantic_weight=self.semantic_weight,
            semantic_score_normalization=self.semantic_score_normalization,
            expand_sequence=self.expand_sequence,
            sequence_secondary_scale=self.sequence_secondary_scale,
            entity_min_rel_score=self.entity_min_rel_score,
            entity_top_k_per_key=self.entity_top_k_per_key,
            who_only_dampen=self.who_only_dampen,
            degree_discount=self.degree_discount,
        )
        base_scores = {dialog_id: float(score) for dialog_id, score in base_ranked}
        edu_raw = self.edu_embedding_index.scores(question)
        best_edu = sorted(edu_raw.items(), key=lambda item: (-item[1], item[0]))[
            : self.edu_candidate_top_k
        ]
        source_scores: Dict[str, float] = {}
        for edu_id, score in best_edu:
            node = self.edu_graph.nodes.get(edu_id)
            if node is None:
                continue
            for memory_id in node.source_memory_ids:
                memory = self.graph.memories.get(memory_id)
                if memory is not None:
                    source_scores[memory.dia_id] = max(
                        source_scores.get(memory.dia_id, float("-inf")),
                        float(score),
                    )
        base_norm = _normalize(base_scores)
        edu_norm = _normalize(source_scores)
        candidate_ids = set(base_norm) | set(edu_norm)
        combined = [
            (
                dialog_id,
                self.base_weight * base_norm.get(dialog_id, 0.0)
                + self.edu_weight * edu_norm.get(dialog_id, 0.0),
            )
            for dialog_id in candidate_ids
        ]
        combined.sort(key=lambda item: (-item[1], item[0]))
        target = min(max(int(top_k), 0), len(self.graph.memories))
        dialog_ids = [dialog_id for dialog_id, _score in combined[:target]]
        if len(dialog_ids) < target:
            for dialog_id, _score in base_ranked:
                if dialog_id not in dialog_ids:
                    dialog_ids.append(dialog_id)
                if len(dialog_ids) >= target:
                    break
        self.last_trace = {
            "retrieval_version": EDU_RETRIEVAL_VERSION,
            "base_candidate_count": len(base_scores),
            "edu_candidate_count": len(best_edu),
            "edu_source_count": len(source_scores),
            "pure_top_ids": [dialog_id for dialog_id, _score in base_ranked[:target]],
            "final_ids": list(dialog_ids),
            "changed_from_pure": dialog_ids
            != [dialog_id for dialog_id, _score in base_ranked[:target]],
        }
        return RecallResult(
            context=format_recalled_context(self.graph, dialog_ids),
            context_ids=dialog_ids,
        )
