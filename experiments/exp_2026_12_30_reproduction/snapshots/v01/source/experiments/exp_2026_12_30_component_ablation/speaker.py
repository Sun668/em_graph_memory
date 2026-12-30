"""Remove only auto-added speaker links while retaining explicit mentions."""
from em_graph.build.builder import _dialog_extraction_text
from em_graph.build.entity_keys import normalize_entity_key
from em_graph.build.entity_extractor import ExtractedEntity, postprocess_entities
from em_graph.cache.entity import EntityCache


def remove_injected(graph, cache, model):
    injected = set()
    expected = set()
    for m in graph.memories.values():
        text = _dialog_extraction_text({'blip_caption': m.blip_caption}, m.text_normalized)
        if not text:
            continue
        raw = cache.get(text, model)
        if raw is None:
            raise ValueError(f'Missing conversation extraction {m.id}')
        keys = {normalize_entity_key(e.value.strip()) for e in
                postprocess_entities([ExtractedEntity.from_dict(x) for x in raw])}
        expected.update(('entity:' + key, m.id) for key in keys if key)
        speaker = normalize_entity_key(m.speaker)
        if speaker and speaker not in keys:
            injected.add(('entity:' + speaker, m.id))
    actual = {(e.entity_id, e.memory_id) for e in graph.edges}
    if actual != expected | injected:
        raise ValueError((graph.sample_id, len(actual - expected - injected),
                          len((expected | injected) - actual)))
    graph.edges = [e for e in graph.edges if (e.entity_id, e.memory_id) in expected]
    retained = {eid for eid, _ in expected}
    graph.entities = {k: v for k, v in graph.entities.items() if k in retained}
    return len(injected)
