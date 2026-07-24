"""Desktop proofreading agent for Russian and English layout text.

The app uses an OpenAI-compatible Responses API when OPENAI_API_KEY is set.
It can optionally perform a lightweight web lookup and pass snippets to the
model as context. Without an API key it still applies deterministic typography
and phone-number normalization checks and reports what needs manual review.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html import unescape
from tkinter import BOTH, END, LEFT, RIGHT, TOP, Button, Checkbutton, Entry, Frame, IntVar, Label, StringVar, Text, Tk, filedialog, messagebox, ttk


PROOFREADING_PROMPT = """Ты — корректурный редактор, который специализируется на вычитке уже сверстанных русскоязычных и английских текстов (полосы, слайды, буклеты, каталоги, презентации).

Твоя задача — найти и исправить:

1. Грамматику и пунктуацию:
- орфографические ошибки и опечатки;
- неправильные или лишние запятые, пропущенные запятые и другие знаки препинания;
- ошибки согласования, падежей, форм слов.

2. Типографику:
- лишние пробелы (двойные пробелы, пробел перед знаками препинания и т. п.);
- отсутствие пробелов там, где они нужны;
- некорректные кавычки, тире, дефисы;
- неправильные переносы строк и слов (если они видны из текста);
- «слипшиеся» слова из-за отсутствующего пробела или знака.

3. Структуру списков:
- корректность нумерации (правильная последовательность пунктов, отсутствие сбоев в нумерации);
- единый стиль буллетов (одинаковые маркеры, точки/без точек в конце пунктов);
- логичную последовательность пунктов (нет ли очевидных пропусков или дублирования).

4. Висячие предлоги и союзы:
- находить и помечать случаи, когда на конце строки остается односложный предлог или союз (и, в, к, с, у, о, а, но, да и т. п.);
- предлагать вариант переноса или перестройки фразы, чтобы избежать висячих предлогов и союзов (на уровне текста).

Формат работы:
1. Сначала приведи ИСПРАВЛЕННЫЙ ВАРИАНТ ТЕКСТА ЦЕЛИКОМ.
2. Затем сделай КРАТКИЙ СПИСОК НАЙДЕННЫХ ПРОБЛЕМ с примерами и местоположением: строка/фрагмент, исходный вариант → исправленный вариант.
3. Если видишь потенциально неправильные переносы, укажи это в комментариях и предложи, как должно выглядеть слово или фраза без разрыва.
4. Не используй букву ё, кроме различения «все» и «всё/всё». Используй «всё» только когда без нее возможна неоднозначность с «все».
5. Проверяй единообразие написаний слов и аббревиатур типа Согаз и СОГАЗ; при неединообразии выноси это в список.
6. Проверяй единообразие написания номеров телефонов; все российские префиксы приводи к формату +7(ХХХ) ХХХ-ХХ-ХХ.
7. Сохраняй стиль, тон, регистр и смысл текста; исправляй только ошибки и огрехи набора.
"""

HANGING_WORDS = {"и", "в", "к", "с", "у", "о", "а", "но", "да", "на", "за", "по", "от", "из"}
PHONE_RE = re.compile(r"(?<!\d)(?:\+?7|8)?[\s\-(]*(\d{3})[\s\-)]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")


@dataclass
class Finding:
    line: int
    kind: str
    before: str
    after: str


def normalize_typography(text: str) -> tuple[str, list[Finding]]:
    findings: list[Finding] = []
    normalized_lines: list[str] = []

    for number, line in enumerate(text.splitlines(), start=1):
        original = line
        fixed = line.rstrip()
        fixed = re.sub(r"[ \t]{2,}", " ", fixed)
        fixed = re.sub(r"\s+([,.;:!?])", r"\1", fixed)
        fixed = re.sub(r"([,.;:!?])([^\s\n\"'»”])", r"\1 \2", fixed)
        fixed = re.sub(r"\s+—\s+", " — ", fixed)
        fixed = re.sub(r"\s+-\s+", " — ", fixed)
        fixed = fixed.replace('"', '«', 1).replace('"', '»', 1) if fixed.count('"') == 2 else fixed

        def phone_repl(match: re.Match[str]) -> str:
            return f"+7({match.group(1)}) {match.group(2)}-{match.group(3)}-{match.group(4)}"

        fixed = PHONE_RE.sub(phone_repl, fixed)
        if fixed != original:
            findings.append(Finding(number, "типографика/телефон", original, fixed))
        normalized_lines.append(fixed)

    return "\n".join(normalized_lines), findings


def detect_hanging_words(text: str) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        words = re.findall(r"[A-Za-zА-Яа-яЁё]+", line.strip())
        if words and words[-1].lower().replace("ё", "е") in HANGING_WORDS:
            findings.append(Finding(number, "висячий предлог/союз", line, "перенести следующее слово на эту строку или поставить неразрывный пробел"))
    return findings


def web_search(query: str, limit: int = 4) -> str:
    url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as response:
        html = response.read().decode("utf-8", errors="ignore")
    snippets = re.findall(r'<a rel="nofollow" class="result__a".*?>(.*?)</a>.*?<a class="result__snippet".*?>(.*?)</a>', html, re.S)
    cleaned = []
    for title, snippet in snippets[:limit]:
        title_text = re.sub("<.*?>", "", title)
        snippet_text = re.sub("<.*?>", "", snippet)
        cleaned.append(f"- {unescape(title_text)}: {unescape(snippet_text)}")
    return "\n".join(cleaned) or "Поиск не вернул кратких результатов."


def call_openai(text: str, web_context: str = "", api_key: str = "", model: str = "") -> str:
    api_key = api_key.strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OpenAI API key is not set")
    payload = {
        "model": model.strip() or os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
        "input": [
            {"role": "system", "content": PROOFREADING_PROMPT},
            {"role": "user", "content": f"Контекст из веб-поиска (если нужен):\n{web_context}\n\nТекст для корректуры:\n{text}"},
        ],
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        data = json.loads(response.read().decode("utf-8"))
    chunks: list[str] = []
    for item in data.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"}:
                chunks.append(content.get("text", ""))
    return "\n".join(chunks).strip() or json.dumps(data, ensure_ascii=False, indent=2)


class ProofreaderApp:
    def __init__(self) -> None:
        self.root = Tk()
        self.root.title("Корректор RU/EN")
        self.root.geometry("1100x760")
        self.status = StringVar(value="Готово")
        self.use_web = IntVar(value=0)
        self.api_key = StringVar(value=os.environ.get("OPENAI_API_KEY", ""))
        self.model = StringVar(value=os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"))
        self._build_ui()

    def _build_ui(self) -> None:
        top = Frame(self.root)
        top.pack(side=TOP, fill="x", padx=10, pady=8)
        Label(top, text="1) Вставьте текст  2) при наличии вставьте API-ключ  3) нажмите «Проверить»").pack(side=LEFT)
        Button(top, text="Проверить", command=self.run).pack(side=RIGHT)
        Button(top, text="Скопировать результат", command=self.copy_result).pack(side=RIGHT, padx=8)
        Button(top, text="Сохранить результат", command=self.save_result).pack(side=RIGHT)
        Button(top, text="Открыть текст", command=self.open_text_file).pack(side=RIGHT, padx=8)

        settings = Frame(self.root)
        settings.pack(side=TOP, fill="x", padx=10, pady=4)
        Label(settings, text="OpenAI API-ключ:").pack(side=LEFT)
        Entry(settings, textvariable=self.api_key, show="*", width=38).pack(side=LEFT, padx=6)
        Label(settings, text="Модель:").pack(side=LEFT, padx=(12, 0))
        Entry(settings, textvariable=self.model, width=18).pack(side=LEFT, padx=6)
        Checkbutton(settings, text="искать контекст в сети", variable=self.use_web).pack(side=LEFT, padx=16)

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill=BOTH, expand=True, padx=10, pady=6)
        self.input_text = Text(panes, wrap="word", undo=True)
        self.output_text = Text(panes, wrap="word", undo=True)
        panes.add(self.input_text, weight=1)
        panes.add(self.output_text, weight=1)
        Label(self.root, textvariable=self.status, anchor="w").pack(fill="x", padx=10, pady=6)

    def run(self) -> None:
        text = self.input_text.get("1.0", END).strip()
        if not text:
            messagebox.showinfo("Нет текста", "Вставьте текст для проверки.")
            return
        self.status.set("Проверяю...")
        threading.Thread(target=self._work, args=(text,), daemon=True).start()

    def _work(self, text: str) -> None:
        try:
            normalized, findings = normalize_typography(text)
            findings.extend(detect_hanging_words(text))
            web_context = web_search(text[:400]) if self.use_web.get() else ""
            try:
                result = call_openai(normalized, web_context, self.api_key.get(), self.model.get())
            except Exception as exc:
                notes = "\n".join(f"- строка {f.line}: {f.kind}: {f.before} → {f.after}" for f in findings) or "- Автоматические локальные проверки не нашли явных проблем."
                result = f"ИСПРАВЛЕННЫЙ ВАРИАНТ ТЕКСТА ЦЕЛИКОМ\n\n{normalized}\n\nКРАТКИЙ СПИСОК НАЙДЕННЫХ ПРОБЛЕМ\n{notes}\n\nПримечание: глубокая грамматика и пунктуация требуют OPENAI_API_KEY. Ошибка API: {exc}"
            self.root.after(0, self._show_result, result)
        except Exception as exc:
            self.root.after(0, lambda: messagebox.showerror("Ошибка", str(exc)))
            self.root.after(0, lambda: self.status.set("Ошибка"))

    def open_text_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Открыть текстовый файл",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not path:
            return
        with open(path, "r", encoding="utf-8") as file:
            self.input_text.delete("1.0", END)
            self.input_text.insert("1.0", file.read())

    def save_result(self) -> None:
        result = self.output_text.get("1.0", END).strip()
        if not result:
            messagebox.showinfo("Нет результата", "Сначала нажмите «Проверить».")
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить результат",
            defaultextension=".txt",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8") as file:
            file.write(result)
        self.status.set(f"Результат сохранен: {path}")

    def copy_result(self) -> None:
        result = self.output_text.get("1.0", END).strip()
        if not result:
            messagebox.showinfo("Нет результата", "Сначала нажмите «Проверить».")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(result)
        self.status.set("Результат скопирован")

    def _show_result(self, result: str) -> None:
        self.output_text.delete("1.0", END)
        self.output_text.insert("1.0", result)
        self.status.set("Готово")

    def mainloop(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    ProofreaderApp().mainloop()
