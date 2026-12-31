import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

MEMORY_PATH = Path.home() / ".clickbot" / "web_text_memory.json"
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’-]{1,}")
STOP_WORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you",
    "are", "was", "were", "have", "has", "had", "will", "would", "can",
    "could", "should", "not", "but", "our", "their", "they", "them",
    "then", "than", "when", "where", "what", "which", "who", "how",
    "into", "onto", "over", "under", "about", "also", "more", "less",
    "please", "here", "there", "been", "being", "all", "any", "each",
}
SENSITIVE_PATTERNS = (
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    re.compile(r"\b(?:password|passcode|one[- ]time code|verification code)\s*[:=]\s*[^.!?;,]{1,100}", re.I),
    re.compile(r"\b(?:\+?\d[\d\s().-]{7,}\d)\b"),
)


class WebTextMemory:
    """Persistent, local word-sequence memory learned from browser page text."""

    def __init__(self):
        self.pages = []
        self.load()

    def load(self):
        try:
            data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == 1:
                pages = data.get("pages", [])
                self.pages = [p for p in pages if isinstance(p, dict) and
                              isinstance(p.get("text"), str)][-40:]
        except (OSError, ValueError, TypeError):
            self.pages = []

    @staticmethod
    def _clean(text):
        text = re.sub(r"https?://\S+", " ", str(text))
        text = re.sub(r"\s+", " ", text).strip()
        for pattern in SENSITIVE_PATTERNS:
            text = pattern.sub(" ", text)
        return text[:12000].strip()

    def learn(self, title, source, text):
        cleaned = self._clean(text)
        if len(cleaned) < 30:
            return False
        entry = {
            "title": str(title)[:180],
            "source": str(source)[:80],
            "learned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "text": cleaned,
        }
        key = (entry["title"].casefold(), entry["source"].casefold())
        self.pages = [p for p in self.pages
                      if (p.get("title", "").casefold(),
                          p.get("source", "").casefold()) != key]
        self.pages.append(entry)
        self.pages = self.pages[-40:]
        self.save()
        return True

    def save(self):
        try:
            MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            MEMORY_PATH.write_text(json.dumps({
                "version": 1,
                "pages": self.pages,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def vocabulary(self):
        transitions = defaultdict(Counter)
        for page in self.pages:
            tokens = [t.casefold() for t in TOKEN_RE.findall(page.get("text", ""))]
            for first, second in zip(tokens, tokens[1:]):
                if first not in STOP_WORDS and second not in STOP_WORDS:
                    transitions[first][second] += 1
        return transitions

    def suggest(self, prefix, max_words=12):
        """Continue a learned phrase only when the saved text contains a match."""
        words = TOKEN_RE.findall(str(prefix or ""))
        if not words:
            return ""
        transitions = self.vocabulary()
        output = [w.lower() for w in words]
        for _ in range(max_words):
            choices = transitions.get(output[-1].casefold())
            if not choices:
                break
            next_word, count = choices.most_common(1)[0]
            if count < 2 or next_word in output[-5:]:
                break
            output.append(next_word)
        return " ".join(output) if len(output) > len(words) else ""
