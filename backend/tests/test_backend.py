"""Çevrimdışı birim testleri (model, ağ ve anahtar gerekmez):

    cd backend && python -m unittest discover tests
"""

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rag.knowledge import (  # noqa: E402
    build_documents, build_profile_digest, build_tech_usage, load_knowledge, unknown_techs,
)
from rag.pipeline import LlmChain, StreamCleaner, clean_answer, intent_pins  # noqa: E402
from rag.textnorm import fold  # noqa: E402
from ratelimit import RateLimiter, visitor_key  # noqa: E402

KB = load_knowledge(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "data", "knowledge.json"))


class StreamCleanerTest(unittest.TestCase):
    def check(self, raw: str):
        for size in (1, 3, 7):
            cleaner, shown = StreamCleaner(), ""
            for i in range(0, len(raw), size):
                shown += cleaner.feed(raw[i:i + size])
                self.assertTrue(clean_answer(raw).startswith(shown), f"{size}: {shown!r}")
        return shown

    def test_markdown_never_shows(self):
        self.check("**SFDDS** projesinde `YOLO` kullandım.\n\n* Bir *iki* üç\n- [Site](https://a.b) burada\n# Son not")

    def test_phone_never_shows(self):
        for raw in ("Numaram 0555 123 45 67 ararsın.", "Numaram +90 (555) 123-45-67, ara."):
            self.assertNotIn("55", self.check(raw))

    def test_think_block_never_shows(self):
        self.check("<think>gizli plan</think>Merhaba, ben Buğra.")

    def test_plain_text_flows(self):
        self.assertEqual(self.check("Ben Buğra ve 3 proje yaptım bugün"), "Ben Buğra ve 3 proje yaptım")


class FakeClient:
    """models: ad → parça listesi (Exception ise o noktada fırlatılır)."""

    def __init__(self, models):
        self.models, self.calls = models, []
        self.chat = SimpleNamespace(completions=self)

    def create(self, model, **kw):
        self.calls.append((model, kw.get("extra_body")))
        return self._chunks(self.models[model])

    @staticmethod
    def _chunks(parts):
        for part in parts:
            if isinstance(part, Exception):
                raise part
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))])


class LlmChainTest(unittest.TestCase):
    def chain(self, **models):
        chain = LlmChain("http://localhost", "x", list(models), 0.3, 100)
        chain.client = FakeClient(models)
        return chain

    def test_thinking_is_off(self):
        chain = self.chain(a=["Merhaba"])
        self.assertEqual(chain.generate([]), ("Merhaba", "a"))
        self.assertFalse(chain.client.calls[0][1]["chat_template_kwargs"]["enable_thinking"])

    def test_empty_and_broken_answers_fall_back(self):
        with self.assertLogs("rag.pipeline", "ERROR"):
            self.assertEqual(self.chain(a=[], b=["Selam"]).generate([]), ("Selam", "b"))
            self.assertEqual(self.chain(a=["Yarım", RuntimeError()], b=["Tam"]).generate([]), ("Tam", "b"))


class RateLimiterTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.limiter = RateLimiter(2, 3, 4, clock=lambda: self.now)

    def test_limits(self):
        self.assertEqual([self.limiter.check("a") for _ in range(2)], [0, 0])
        self.assertGreater(self.limiter.check("a"), 0)          # dakikalık
        self.assertEqual(self.limiter.check("b"), 0)            # başka ziyaretçi etkilenmez
        self.now += 61
        self.assertEqual(self.limiter.check("a"), 0)
        self.now += 61
        self.assertGreater(self.limiter.check("a"), 3600)       # günlük
        self.assertGreater(self.limiter.check("c"), 3600)       # site toplamı
        self.now += 86_400
        self.assertEqual(self.limiter.check("a"), 0)

    def test_visitor_key(self):
        self.assertEqual(visitor_key("1.1.1.1, 2.2.2.2", "172.18.0.3"), "2.2.2.2")
        self.assertEqual(visitor_key(None, "127.0.0.1"), "127.0.0.1")
        self.assertEqual(visitor_key("2001:db8:1:2::5", None), visitor_key("2001:db8:1:2:9::1", None))


class QuestionTest(unittest.TestCase):
    def test_intents(self):
        for question, expected in {
            "Telefon uygulaması yaptın mı?": ["@category:mobile"],
            "Mail gönderen bir proje yaptın mı?": [],
            "Sana nasıl ulaşabilirim?": ["contact"],
            "Mail adresin ne?": ["contact"],
            "Telefon numaranı verebilir misin?": ["contact"],
            "What's your GitHub profile?": ["contact"],
            "What languages do you code in?": [],
            "Hangi dilleri konuşuyorsun?": ["languages"],
            "Şu an nerede çalışıyorsun?": ["@current"],
        }.items():
            self.assertEqual(intent_pins(fold(question)), expected, question)

    def test_unknown_tech_note(self):
        usage, docs = build_tech_usage(KB), build_documents(KB)
        note, = unknown_techs(fold("Kubernetes kullandın mı?"), usage, docs)
        self.assertIn("HCCDA-Cloud Native", note)
        self.assertEqual(unknown_techs(fold("Docker ve Flutter biliyor musun?"), usage, docs), [])


class KnowledgeTest(unittest.TestCase):
    def test_digest_lists_everything(self):
        digest = build_profile_digest(KB)
        for items in KB["skills"].values():
            for item in items:
                self.assertIn(fold(item), fold(digest))
        for p in KB["projects"]:
            self.assertIn(p["name"], digest)

    def test_every_project_has_site_card(self):
        for p in KB["projects"]:
            for field in ("short", "short_en", "description", "description_en", "stack", "year", "category"):
                self.assertTrue(p["site"].get(field), f"{p['name']}: {field}")


if __name__ == "__main__":
    unittest.main()
