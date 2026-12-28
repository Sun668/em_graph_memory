"""Offline tests of the shared BM25 entity and query tokenizer."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "code"))

from em_graph.build.models import EMGraph, EntityNode
from em_graph.recall.entity_bm25_index import EntityBM25Index
from em_graph.recall.tokenize import normalize_entity_key, tokenize_for_bm25


def _index(*names):
    graph = EMGraph(sample_id="synthetic")
    for i, name in enumerate(names):
        graph.add_entity(EntityNode(str(i), normalize_entity_key(name), name, "What"))
    return EntityBM25Index.build(graph)


class BM25TokenizationTests(unittest.TestCase):
    def test_english_keeps_stemming_stopwords_and_term_frequency_without_jieba(self):
        with patch.dict(sys.modules, {"jieba": None}):
            self.assertEqual(
                tokenize_for_bm25("The C cats RUNNING, cats 2026!"),
                ["cat", "run", "cat", "2026"],
            )

    def test_han_words_and_overlapping_bigrams(self):
        self.assertCountEqual(
            tokenize_for_bm25("清华大学"), ["清华大学", "清华", "华大", "大学"]
        )
        self.assertCountEqual(tokenize_for_bm25("北京北京"), ["北京", "京北", "北京"])
        self.assertEqual(tokenize_for_bm25("猫"), ["猫"])

    def test_bigrams_do_not_cross_boundaries(self):
        for separator in ("，", " ", "AI", "2026", "-"):
            with self.subTest(separator=separator):
                self.assertEqual(
                    tokenize_for_bm25("北京" + separator + "上海"),
                    ["北京", *tokenize_for_bm25(separator), "上海"],
                )

    def test_partial_and_exact_han_matches(self):
        index = _index("清华大学", "北京大学", "图书馆", "数学", "物理")
        self.assertEqual(index.match_q_keys(["清华"]), {"0": {"清华": 1.0}})
        self.assertEqual(index.match_q_keys(["清华大学"])["0"]["清华大学"], 1.0)

    def test_mixed_query_distinguishes_shared_acronyms(self):
        index = _index("清华大学 AI", "北京大学 AI", "音乐", "数学", "物理")
        scores = index.scores_for_query("清华 AI")
        self.assertGreater(scores["0"], scores["1"])

    def test_english_scores_keep_original_lengths_even_in_mixed_corpus(self):
        mixed = _index("清华大学 AI", "AI lab", "北京", "music", "physics", "math")
        original = _index("AI", "AI lab", "", "music", "physics", "math")
        self.assertEqual(mixed.scores_for_query("AI"), original.scores_for_query("AI"))
        self.assertEqual(mixed.match_q_keys(["AI"]), original.match_q_keys(["AI"]))


if __name__ == "__main__":
    unittest.main()
