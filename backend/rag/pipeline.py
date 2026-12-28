"""
pipeline.py — Soru → analiz → bağlam seçimi → prompt → LLM → temiz cevap + kaynak kartları.

Bağlam üç katmandan kurulur:
  1. Profil özeti   — her istekte; toplu soruları ("tüm projelerin?") garanti eder.
  2. Sabitlenen kayıtlar — soruda (veya takip sorusunda önceki turda) adı geçen
                       proje/şirket/okul; embedding kalitesinden bağımsızdır.
  3. Hibrit arama   — anlamsal + BM25 (RRF), alaka eşiğinden geçenler.
Teknoloji soruları ("Flutter ile ne yaptın?") için deterministik teknoloji→kullanım
notları eklenir; bu sayede model kullanmadığım bir teknoloji için proje uyduramaz.
"""

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date

from langchain_core.documents import Document

from .index import Hit, KnowledgeIndex, KnowledgeSnapshot
from .knowledge import Entity, TechUsage, describe_tech, match_entities, match_techs, unknown_techs
from .textnorm import fold, tokens

logger = logging.getLogger(__name__)

_TR_MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz",
              "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
_LANG_NAMES = {"tr": "Türkçe", "en": "English (İngilizce)"}
_TYPE_LABELS = {
    "about": "hakkımda", "skills": "beceriler", "project": "proje", "experience": "deneyim",
    "education": "eğitim", "certifications": "sertifikalar", "languages": "diller",
    "contact": "iletişim", "faq": "sık sorulan",
}

# ── Dil / niyet sezgileri (katlanmış token'lar üzerinde) ─────────────
_TR_CHARS = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
_TR_HINTS = frozenset("""
ne neler nedir nelerdir nasil hangi hangisi neden nicin nerede nereden kim kimsin kac
mi mu misin musun miydi var yok sen senin sana seni ben benim bana biraz anlat hakkinda
peki ve ile bir bu icin degil olarak merhaba selam tesekkurler tesekkur sagol proje
projen projelerin projeler projesi deneyim deneyimin calistin yaptin kullandin okuyorsun
universite iletisim ulasabilirim evet hayir tamam naber nasilsin gibi daha cok su an suan
nerde nerdesin calisiyorsun calisiyosun napiyorsun yapiyosun biliyosun misiniz musunuz
""".split())
_EN_HINTS = frozenset("""
what which how why where who when tell about your you are is do does did have has the and
project projects experience can could would me please work worked hi hello thanks thank
yes describe explain list skills contact reach built build used use any of in with for
from to
""".split())
_SMALLTALK = frozenset("""
merhaba merhabalar selam selamlar slm mrb hey hi hello hola naber nasilsin nasilsiniz iyi
misin gunaydin aksamlar gunler geceler tesekkurler tesekkur ederim sagol sag ol eyvallah
thanks thank you thx gorusuruz bye goodbye hosca kal tamam super harika cok guzel great
cool nice how are ok okay bugra dostum kanka hos buldum memnun oldum to meet too
""".split())
_ANAPHORA = frozenset("""
bu bunu bunda bunun buna bundan o onu onda onun ona ondan orada orda orasi oradaki su sunu
peki ya ayni it its that this there they them those these also more detail details daha
detay detayli fazla
""".split())
# Çoğul gönderim ("bunlardan hangileri…?") → önceki cevaptaki tüm varlıklar taşınır
_PLURAL_ANAPHORA = frozenset("""
bunlar bunlardan bunlarin bunlari bunlarda onlar onlardan onlarin onlari onlarda hangileri
hangisi hangisinde these those them they
""".split())


# Niyeti belli soruları embedding'e bırakmadan ilgili kayda sabitler (katlanmış metinde aranır).
# (desen, kayıt anahtarı, istisna deseni) — "@current" = devam eden ilk deneyim kaydı,
# "@category:x" = sitedeki kategorisi x olan projeler.
# "Telefon uygulaması / mail gönderen proje yaptın mı?" bir iletişim sorusu değil, iş sorusudur
_BUILD_WORDS = re.compile(r"uygulama|\bapps?\b|application|yaptin|yapmis|yapti|gelistir|gonderen|"
                          r"gonderim|proje|project|\bbuil|develop|\bmade\b")
_CODING_WORDS = re.compile(r"program|\bkod|\bcod(e|ing)\b|yazilim")
_INTENT_PINS: list[tuple[re.Pattern, str, re.Pattern | None]] = [
    (re.compile(r"kendin(i|den|le)|kimsin|tanit|introduce|yourself|who are you|guclu yon|"
                r"strong|strength|neden seni|why should|why hire|ise almali|uzmanlik|expertise|"
                r"specializ|zayif yon|weakness"), "about", None),
    (re.compile(r"iletisim|ulasabil|ulasayim|sana ulas|size ulas|e-?posta|mail|linkedin|"
                r"telefon|numaran|phone|contact|reach you|sosyal medya|social media|youtube|"
                r"medium hesab|github hesab|github profil|github adres|your github"), "contact", _BUILD_WORDS),
    (re.compile(r"mobil|telefon uygulama|telefona uygulama|phone app|\bandroid\b|\bios\b"),
     "@category:mobile", None),
    (re.compile(r"\bdil(ler|leri|lerin|in|i)?\b|ingilizce|english level|languages? do you|"
                r"speak|yabanci dil"), "languages", _CODING_WORDS),
    (re.compile(r"sertifika|certific|katilim belge"), "certifications", None),
    (re.compile(r"\bsu ?an\b|\bsimdi\b|halen|currently|current (job|role|position)|right now|"
                r"nerede calis|nerde calis|where do you work|where are you working"), "@current", None),
]


# Toplu sorular ("hangi projelerin var?", "which companies…") — cevabın tamamı profil özetinde;
# arama burada yalnızca alakasız "hub" kayıtlar (beceri listeleri vb.) getirir.
_AGG_QUANT = re.compile(r"\b(hangi|hangileri|neler|nelerdir|tum|tumu|butun|kac|toplam|nerelerde|"
                        r"list|all|which|what|how many|so far)\b")
_AGG_NOUN = re.compile(r"\b(proje|project|oyun|game|sirket|compan|deneyim|experience|rol|role|"
                       r"odul|award|derece|yarisma|competition|hackathon|calistin|worked)")


# Konuşulan dil mi programlama dili mi olduğu belirsiz sorular ("Hangi dilleri biliyorsun?")
_SPOKEN_WORDS = re.compile(r"konus|speak|spoken|yabanci|ingilizce|english|turkce|turkish|seviye|level")


def is_aggregate(folded_query: str) -> bool:
    return bool(_AGG_QUANT.search(folded_query) and _AGG_NOUN.search(folded_query))


def intent_pins(folded_query: str) -> list[str]:
    keys = []
    for pattern, key, exclude in _INTENT_PINS:
        if pattern.search(folded_query) and not (exclude and exclude.search(folded_query)):
            keys.append(key)
    return keys


def detect_language(text: str, fallback: str = "tr") -> str:
    if _TR_CHARS.search(text):
        return "tr"
    toks = tokens(text, drop_stopwords=False)
    tr = sum(t in _TR_HINTS for t in toks)
    en = sum(t in _EN_HINTS for t in toks)
    if tr != en:
        return "tr" if tr > en else "en"
    return fallback if fallback in _LANG_NAMES else "tr"


def is_smalltalk(text: str) -> bool:
    toks = tokens(text, drop_stopwords=False)
    return 0 < len(toks) <= 6 and all(t in _SMALLTALK for t in toks)


def turkish_date(d: date) -> str:
    return f"{d.day} {_TR_MONTHS[d.month - 1]} {d.year}"


# ── Çıktı temizliği ──────────────────────────────────────────────────
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_PHONE_RE = re.compile(r"(?:\+?90[\s.-]?)?\(?0?5\d{2}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}")


def clean_answer(text: str) -> str:
    """Frontend düz metin gösterdiği için Markdown ve <think> artıklarını temizler."""
    text = _THINK_RE.sub("", text or "")
    if re.search(r"<think>", text, re.I):          # kapanmamış düşünme bloğu
        text = re.split(r"<think>", text, flags=re.I)[0]
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"(?m)^(\s*)[-*+]\s+", r"\1• ", text)
    text = re.sub(r"```[a-zA-Z]*\n?", "", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = _PHONE_RE.sub("[telefon numarası paylaşılmıyor]", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class StreamCleaner:
    """Akan ham metni clean_answer ile aynı kurallarla temizleyip yalnız yeni kısmı verir.

    Henüz tamamlanmamış olabilecek uç (yarım kelime, kapanmamış **, `, [ ya da < ve telefon
    numarası olabilecek rakam dizisi) bekletilir; bu yüzden Markdown ya da numara hiç sızmaz.
    """

    _DIGIT_TAIL = re.compile(r"[\d\s()+.\-]+$")

    def __init__(self) -> None:
        self.raw = ""
        self.sent = ""

    def feed(self, delta: str) -> str:
        self.raw += delta
        cleaned = clean_answer(self._stable_prefix())
        if not cleaned.startswith(self.sent):
            return ""            # sonraki parça ya da "done" düzeltir
        new, self.sent = cleaned[len(self.sent):], cleaned
        return new

    def _stable_prefix(self) -> str:
        text = self.raw[: max(self.raw.rfind(" "), self.raw.rfind("\n")) + 1]
        text = self._DIGIT_TAIL.sub("", text)
        start = text.rfind("\n") + 1
        line = text[start:]
        cut = 0 if re.fullmatch(r"\s*[-*+#]+", line) else len(line)   # yalnız madde/başlık işareti
        for mark in ("**", "__", "`"):
            if line.count(mark) % 2:
                cut = min(cut, line.rfind(mark))
        # Tek yıldız: satır başındaki madde işareti dışında açık kalan italik
        singles = [m.start() for m in re.finditer(r"(?<!\*)\*(?!\*)", line)
                   if line[: m.start()].strip() or line[m.end(): m.end() + 1].strip()]
        if len(singles) % 2:
            cut = min(cut, singles[-1])
        if line.rfind("[") > line.rfind(")"):
            cut = min(cut, line.rfind("["))
        if line.rfind("<") > line.rfind(">"):
            cut = min(cut, line.rfind("<"))
        return text[: start + cut]


# ── Veri yapıları ────────────────────────────────────────────────────
@dataclass
class PipelineSettings:
    system_prompt: str
    max_history_turns: int = 3
    max_search_records: int = 3       # aramadan gelen en fazla kayıt
    max_search_records_anchored: int = 2   # soru zaten sabitlenmiş kayıt içeriyorsa
    max_pinned_records: int = 4       # ada göre sabitlenen en fazla kayıt
    max_context_chars: int = 6000     # <detaylar> için yaklaşık karakter bütçesi
    dense_ood_threshold: float = 0.0  # en iyi anlamsal skor bunun altındaysa ve BM25 yoksa: alan dışı
    dense_margin: float = 1.0         # BM25 eşleşmesi olmayan aday en iyi skordan en fazla bu kadar düşük olabilir
    dense_margin_anchored: float = 0.05
    tech_pin_max_usages: int = 2      # teknolojiyi ≤ N proje kullanıyorsa o projeleri de sabitle
    max_source_cards: int = 4


@dataclass
class ContextRecord:
    doc: Document
    reason: str                       # "ad" | "takip" | "teknoloji" | "arama"
    hit: Hit | None = None

    @property
    def key(self) -> str:
        return self.doc.metadata["record_key"]


@dataclass
class PreparedTurn:
    query: str
    language: str
    smalltalk: bool
    followup: bool
    retrieval_query: str
    pinned: list[Entity]
    techs: list[TechUsage]
    records: list[ContextRecord]
    messages: list[dict]
    snapshot: KnowledgeSnapshot
    hits: list[Hit] = field(default_factory=list)
    aggregate: bool = False
    unknown_tech: bool = False        # soruda kullanım kaydım olmayan bir teknoloji geçiyor

    @property
    def record_keys(self) -> list[str]:
        return [r.key for r in self.records]


# ── Pipeline ─────────────────────────────────────────────────────────
class ChatPipeline:
    def __init__(self, index: KnowledgeIndex, settings: PipelineSettings, llm_chain=None):
        self.index = index
        self.s = settings
        self.llm_chain = llm_chain      # generate(messages) -> (text, model)

    # 1) Soru analizi + bağlam seçimi (LLM çağrısı yok; değerlendirmede tek başına kullanılır)
    def prepare(self, query: str, history: list[dict], ui_lang: str | None = None,
                today: date | None = None) -> PreparedTurn:
        snap = self.index.snapshot()
        query = query.strip()[:1000]
        history = [h for h in history if h.get("role") in ("user", "assistant")
                   and (h.get("content") or "").strip()]
        history = history[-(self.s.max_history_turns * 2):]

        language = detect_language(query, fallback=ui_lang or "tr")
        smalltalk = is_smalltalk(query)
        q_fold = fold(query)

        pinned = match_entities(q_fold, snap.entities)
        techs = [] if smalltalk else match_techs(q_fold, snap.tech_usage)
        intents = [] if smalltalk else intent_pins(q_fold)
        followup = False
        retrieval_query = query
        all_toks = set(tokens(query, drop_stopwords=False))
        plural = bool(all_toks & _PLURAL_ANAPHORA)
        aggregate = not (smalltalk or pinned or techs or plural) and is_aggregate(q_fold)

        # Takip sorusu: sorunun kendi çıpası (varlık/teknoloji/niyet/toplu soru) yoksa önceki
        # turdan taşı. Çıpası olan kısa soru ("Docker kullandın mı?") yeni konudur.
        if not (pinned or techs or intents or smalltalk or aggregate) and history:
            content_toks = tokens(query)
            if all_toks & (_ANAPHORA | _PLURAL_ANAPHORA) or len(content_toks) <= 4:
                prev_user = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")
                prev_bot = next((h["content"] for h in reversed(history) if h["role"] == "assistant"), "")
                carried = match_entities(fold(prev_user), snap.entities)
                if not carried:
                    bot_entities = match_entities(fold(prev_bot), snap.entities)
                    if plural or len(bot_entities) <= 2:
                        carried = bot_entities
                if carried or prev_user:
                    followup = True
                    pinned = carried[: (self.s.max_pinned_records if plural else 2)]
                    retrieval_query = f"{prev_user}\n{query}".strip()

        records: list[ContextRecord] = []
        seen: set[str] = set()

        def add(doc: Document | None, reason: str, hit: Hit | None = None) -> None:
            if doc is not None and doc.metadata["record_key"] not in seen:
                seen.add(doc.metadata["record_key"])
                records.append(ContextRecord(doc, reason, hit))

        for ent in pinned[: self.s.max_pinned_records]:
            add(snap.by_key.get(ent.record_key), "takip" if followup else "ad")

        if not smalltalk:
            for key in intents:
                for record_key in self._intent_records(key, snap):
                    add(snap.by_key.get(record_key), "niyet")

        for tech in techs:
            if 0 < len(tech.projects) <= self.s.tech_pin_max_usages:
                for name in tech.projects:
                    add(snap.by_key.get(f"project:{name}"), "teknoloji")

        hits: list[Hit] = []
        if not (smalltalk or aggregate):
            hits = self.index.hybrid_search(retrieval_query, snap)
            anchored = bool(records)
            limit = self.s.max_search_records_anchored if anchored else self.s.max_search_records
            for hit in self._gate(hits, anchored):
                if sum(r.reason == "arama" for r in records) >= limit:
                    break
                add(hit.doc, "arama", hit)
            if not records:
                # Değerlendirme/genel sorularda ("neden seni seçelim?") en zengin özet kayıt
                add(snap.by_key.get("about"), "varsayılan")

        notes = [] if smalltalk else unknown_techs(q_fold, snap.tech_usage, snap.docs)
        unknown_tech = bool(notes)
        if "languages" in intents and not _SPOKEN_WORDS.search(q_fold):
            notes.append("Soru konuşulan dilleri de programlama dillerini de kastediyor olabilir: "
                         "ikisini de kısaca söyle.")
        records = self._fit_budget(records)
        messages = self._build_messages(query, history, language, smalltalk, aggregate, techs,
                                        records, snap, today or date.today(), notes)
        return PreparedTurn(query, language, smalltalk, followup, retrieval_query, pinned,
                            techs, records, messages, snap, hits, aggregate, unknown_tech)

    @staticmethod
    def _intent_records(key: str, snap: KnowledgeSnapshot) -> list[str]:
        if key == "@current":
            # Devam eden rol + hakkımda (biten işler orada tarihiyle yazar)
            current = next((d.metadata["record_key"] for d in snap.docs
                            if d.metadata["source_type"] == "experience"
                            and "halen devam" in d.page_content), "")
            return [current, "about"]
        if key.startswith("@category:"):
            category = key.split(":", 1)[1]
            return [d.metadata["record_key"] for d in snap.docs
                    if d.metadata.get("category") == category]
        return [key]

    def _gate(self, hits: list[Hit], anchored: bool) -> list[Hit]:
        """Alaka kapısı: alan dışı sorularda hiç kayıt seçme, zayıf adayları ele.

        anchored: soru zaten ada/teknolojiye göre sabitlenmiş kayıt içeriyorsa
        arama yalnızca güçlü adaylarla tamamlar (gürültü bağlamı modeli dağıtır).
        """
        if not hits:
            return []
        top_dense = max(h.dense for h in hits)
        top_bm25 = max(h.bm25 for h in hits)
        if not anchored and top_bm25 <= 0 and top_dense < self.s.dense_ood_threshold:
            return []
        margin = self.s.dense_margin_anchored if anchored else self.s.dense_margin
        floor = top_dense - margin
        lexical_floor = top_bm25 * 0.25
        return [h for h in hits
                if (h.bm25_rank is not None and h.bm25 >= lexical_floor) or h.dense >= floor]

    def _fit_budget(self, records: list[ContextRecord]) -> list[ContextRecord]:
        kept, used = [], 0
        for r in records:
            size = len(r.doc.page_content)
            if kept and used + size > self.s.max_context_chars:
                continue
            kept.append(r)
            used += size
        return kept

    def _build_messages(self, query, history, language, smalltalk, aggregate, techs, records,
                        snap, today, notes=()) -> list[dict]:
        blocks = []
        for i, r in enumerate(records, 1):
            m = r.doc.metadata
            blocks.append(f'<bilgi no="{i}" tür="{_TYPE_LABELS.get(m["source_type"], m["source_type"])}" '
                          f'başlık="{m.get("title", "")}">\n{r.doc.page_content}\n</bilgi>')
        if techs:
            blocks.append("<teknoloji_kullanımı>\n"
                          + "\n".join(describe_tech(t) for t in techs)
                          + "\n</teknoloji_kullanımı>")
        if notes:
            blocks.append("<notlar>\n" + "\n".join(notes) + "\n</notlar>")
        if aggregate and re.search(r"proje|project", fold(query)):
            # Uzun listede model öğe atlayabiliyor; adların tamamı sona yakın bir kez daha verilir
            names = [d.metadata["title"] for d in snap.docs if d.metadata["source_type"] == "project"]
            blocks.append(f"Projelerimin adları ({len(names)}), tümü sorulduysa hiçbirini atlama: "
                          + "; ".join(names))
        if aggregate and re.search(r"sirket|compan|deneyim|experience|calistin|worked|\brol", fold(query)):
            roles = [d.metadata["title"] for d in snap.docs if d.metadata["source_type"] == "experience"]
            blocks.append(f"Çalıştığım yerler ve rollerim ({len(roles)}), hiçbirini atlama: " + "; ".join(roles))
        if aggregate:
            blocks.append("(Toplu bir soru: cevabı <profil>'deki ilgili listenin tamamından kur; "
                          "toplam sayıyı ve her öğeyi kısa bir somut detayla ver.)")
        if smalltalk:
            blocks.append("(Bu mesaj bir selamlaşma/nezaket ifadesi: kısa ve sıcak karşılık ver; "
                          "gerekiyorsa kendini tek cümleyle tanıt ve neler sorulabileceğini öner.)")
        elif not blocks:
            blocks.append("(Bu soruyla doğrudan eşleşen ek bilgi yok. Yalnızca <profil>'deki bilgileri "
                          "kullan; orada da yoksa bilmediğini dürüstçe söyle.)")

        system = self.s.system_prompt.format(
            today=turkish_date(today),
            answer_language=_LANG_NAMES.get(language, "Türkçe"),
            profile=snap.digest,
            details="\n\n".join(blocks),
        )
        messages = [{"role": "system", "content": system}]
        for h in history:
            limit = 900 if h["role"] == "assistant" else 500
            messages.append({"role": h["role"], "content": h["content"][:limit]})
        messages.append({"role": "user", "content": query})
        return messages

    # 2) Uçtan uca cevap
    def answer(self, query: str, history: list[dict], ui_lang: str | None = None) -> dict:
        prepared = self.prepare(query, history, ui_lang)
        answer, model = self.llm_chain.generate(prepared.messages)
        return self._result(answer, model, prepared)

    def stream(self, query: str, history: list[dict], ui_lang: str | None = None) -> Iterator[dict]:
        """Cevabı yazıldıkça verir:
          {"type": "delta", "text"}  temizlenmiş yeni parça
          {"type": "reset"}          model yarıda düştü, yedek model baştan yazıyor
          {"type": "done", "answer", "sources", "stem_hint"}  kesin son hâl
        """
        prepared = self.prepare(query, history, ui_lang)
        cleaner, model = StreamCleaner(), ""
        for attempt_model, delta in self.llm_chain.stream(prepared.messages):
            if model and attempt_model != model:
                cleaner = StreamCleaner()
                yield {"type": "reset"}
            model = attempt_model
            if text := cleaner.feed(delta):
                yield {"type": "delta", "text": text}
        result = self._result(clean_answer(cleaner.raw), model, prepared)
        yield {"type": "done", **{k: result[k] for k in ("answer", "sources", "stem_hint")}}

    def _result(self, answer: str, model: str, prepared: PreparedTurn) -> dict:
        sources = self.sources_for(answer, prepared)
        if sources:
            stem = "bass"
        elif prepared.records:
            stem = "arp"
        else:
            stem = "pad"
        return {"answer": answer, "sources": sources, "stem_hint": stem,
                "model": model, "prepared": prepared}

    def sources_for(self, answer: str, prepared: PreparedTurn) -> list[dict]:
        """Kaynak kartları: cevapta adı geçen (veya soruda açıkça sorulan) projeler."""
        snap = prepared.snapshot
        if prepared.unknown_tech and not (prepared.pinned or prepared.techs):
            return []        # "kullanmadım" cevabına proje kartı eklenmez
        keys = [e.record_key for e in match_entities(fold(answer), snap.entities)
                if e.kind == "project"]
        for ent in prepared.pinned:
            if ent.kind == "project" and ent.record_key not in keys:
                keys.append(ent.record_key)
        cards = []
        for key in keys[: self.s.max_source_cards]:
            meta = snap.by_key[key].metadata
            cards.append({
                "project_name": meta.get("project_name"),
                "source_type": "project",
                "github": meta.get("github") or None,
                "url": meta.get("url") or None,
                "tags": [t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
            })
        return cards


# ── LLM zinciri (birincil model + yedekler) ──────────────────────────
class LlmChain:
    """OpenAI uyumlu bir API'de sırayla modelleri dener: model kaldırılırsa, oran
    sınırına takılırsa (429) veya zaman aşımı olursa bir sonrakine geçer."""

    def __init__(self, base_url: str, api_key: str | None, models: list[str],
                 temperature: float, max_tokens: int, timeout: float = 90.0):
        from openai import OpenAI
        self.models = [m for i, m in enumerate(models) if m and m not in models[:i]]
        self.temperature = temperature
        self.max_tokens = max_tokens
        # Anahtar yokken servis yine açılır; sohbet istekleri kimlik hatasıyla düşer
        self.client = OpenAI(base_url=base_url, api_key=api_key or "eksik",
                             timeout=timeout, max_retries=0)

    def _create(self, model: str, messages: list[dict], **extra):
        """Düşünme (thinking) kapalı istek atar: açıkken model cevap sınırını iç düşünmeye
        harcayıp boş ya da yarım cevap verebiliyor. Bu ayarı tanımayan modelde ayarsız dener."""
        from openai import BadRequestError
        request = dict(model=model, messages=messages, temperature=self.temperature,
                       max_tokens=self.max_tokens, **extra)
        try:
            return self.client.chat.completions.create(
                **request, extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        except BadRequestError:
            return self.client.chat.completions.create(**request)

    def generate(self, messages: list[dict]) -> tuple[str, str]:
        text, answered_by = "", ""
        for model, delta in self.stream(messages):
            text = delta if model != answered_by else text + delta
            answered_by = model
        return clean_answer(text), answered_by

    def stream(self, messages: list[dict]) -> Iterator[tuple[str, str]]:
        """(model, metin parçası) üretir. Model boş dönerse ya da yarıda hata verirse sıradaki
        model baştan başlar; çağıran bunu model adının değişmesinden anlar."""
        last_exc: Exception | None = None
        for model in self.models:
            raw = ""
            try:
                for chunk in self._create(model, messages, stream=True):
                    delta = chunk.choices[0].delta.content if chunk.choices else None
                    if delta:
                        raw += delta
                        yield model, delta
                if clean_answer(raw):
                    return
                last_exc = RuntimeError("boş cevap")
            except Exception as exc:  # noqa: BLE001 — bir sonraki modeli dene
                last_exc = exc
            # Kullanıcı içeriği loglanmaz; yalnızca model ve hata türü
            logger.error("LLM başarısız (%s): %s", model, type(last_exc).__name__)
            if type(last_exc).__name__ == "AuthenticationError":
                break   # geçersiz anahtar tüm modellerde aynı sonucu verir
        raise RuntimeError("Hiçbir LLM modeli cevap üretemedi") from last_exc
