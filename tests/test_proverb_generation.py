"""Unit tests for ground-truth Proverbs corpus selection and guardrails."""

from __future__ import annotations

import json
import re
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import main


class ProverbCorpusAndGuardrailTests(unittest.TestCase):
    def test_corpus_has_all_915_clean_verses(self) -> None:
        corpus = main.load_proverbs_corpus()
        self.assertEqual(len(corpus), 915)
        for ref, text in corpus.items():
            self.assertRegex(ref, r"^\d+:\d+$")
            self.assertTrue(text.strip())
            self.assertIsNone(re.search(r"[0-9A-Za-z<>]", text), f"Noise in {ref}: {text}")

        self.assertEqual(
            corpus["22:11"],
            "마음의 정결을 사모하는 자의 입술에는 덕이 있으므로 임금이 그의 친구가 되느니라",
        )
        self.assertEqual(
            corpus["11:25"],
            "구제를 좋아하는 자는 풍족하여질 것이요 남을 윤택하게 하는 자는 윤택하여지리라",
        )

    def test_select_candidate_verses_excludes_recent_and_fits_length(self) -> None:
        corpus = main.load_proverbs_corpus()
        recent = main.get_recent_proverb_refs(limit=60)
        self.assertIn("22:11", recent)
        self.assertIn("11:25", recent)

        candidates = main.select_candidate_verses(
            corpus,
            recent_refs=recent,
            date=datetime(2026, 12, 17, 7, 0, tzinfo=main.SEOUL),
            pool_size=30,
        )
        self.assertEqual(len(candidates), 30)
        for ref, text in candidates:
            self.assertNotIn(ref, recent)
            self.assertLessEqual(len(text), main.MAX_VERSE_LENGTH)

    def test_validate_encouragement_rejects_noise_and_leaks(self) -> None:
        ok, _ = main.validate_encouragement("비 내리는 수요일 아침, 따뜻한 말 한마디로 평안한 하루 보내세요.")
        self.assertTrue(ok)

        ok_date, _ = main.validate_encouragement("12월 17일 쌀쌀한 아침에도 지혜로운 마음으로 힘차게 시작하세요.")
        self.assertTrue(ok_date)

        bad_cases = [
            "입술의 3순전함을 지켜보세요.",
            "주의 말씀 대신 지혜를 구하세요.",
            '"따옴표"가 들어간 문장입니다.',
            "Hello 한국어 혼합 문장입니다.",
            "두 줄로\n나뉜 문장입니다.",
            "- 하이픈으로 시작하는 문장입니다.",
            "[오늘의 잠언] 중복 헤더가 들어간 문장입니다.",
            "짧음",
        ]
        for bad in bad_cases:
            valid, _ = main.validate_encouragement(bad)
            self.assertFalse(valid, f"Expected rejection for: {bad}")

    def test_generate_message_assembles_canonical_verse_from_corpus(self) -> None:
        corpus = main.load_proverbs_corpus()
        now = datetime(2026, 12, 17, 7, 0, tzinfo=main.SEOUL)
        candidates = main.select_candidate_verses(corpus, main.get_recent_proverb_refs(), now, attempt=0)
        chosen_ref, chosen_text = candidates[0]

        fake_response = SimpleNamespace(
            text=json.dumps(
                {
                    "ref": chosen_ref,
                    "encouragement": "맑은 겨울 아침, 지혜로운 선택으로 평안한 하루를 열어 보세요.",
                },
                ensure_ascii=False,
            ),
            candidates=[SimpleNamespace(finish_reason="STOP")],
        )

        class FakeModels:
            def generate_content(self, **kwargs):
                return fake_response

        fake_client = SimpleNamespace(models=FakeModels())
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), patch.object(
            main.genai, "Client", return_value=fake_client
        ):
            msg = main.generate_message(now, "Clear +2°C")

        self.assertLessEqual(len(msg), main.MAX_MESSAGE_LENGTH)
        self.assertIn(f'"{chosen_text}"', msg)
        ch, vs = chosen_ref.split(":")
        self.assertIn(f"(잠언 {ch}장 {vs}절)", msg)

    def test_generate_message_rejects_out_of_pool_and_falls_back_cleanly(self) -> None:
        now = datetime(2026, 12, 17, 7, 0, tzinfo=main.SEOUL)
        fake_response = SimpleNamespace(
            text=json.dumps(
                {
                    "ref": "99:99",
                    "encouragement": "존재하지 않는 구절을 고른 잘못된 응답입니다.",
                },
                ensure_ascii=False,
            ),
            candidates=[SimpleNamespace(finish_reason="STOP")],
        )

        class FakeModels:
            def generate_content(self, **kwargs):
                return fake_response

        fake_client = SimpleNamespace(models=FakeModels())
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), patch.object(
            main.genai, "Client", return_value=fake_client
        ):
            msg = main.generate_message(now, "Cloudy +1°C")

        corpus = main.load_proverbs_corpus()
        recent = set(main.get_recent_proverb_refs())
        match = re.search(r"\(잠언 (\d+)장 (\d+)절\)", msg)
        self.assertIsNotNone(match)
        ref = f"{match.group(1)}:{match.group(2)}"
        self.assertIn(ref, corpus)
        self.assertNotIn(ref, recent)
        self.assertIn(f'"{corpus[ref]}"', msg)
        self.assertLessEqual(len(msg), main.MAX_MESSAGE_LENGTH)


if __name__ == "__main__":
    unittest.main()
