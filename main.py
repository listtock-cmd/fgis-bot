"""Desktop proofreading agent for Russian and English layout text.

The app uses an OpenAI-compatible Responses API when OPENAI_API_KEY is set.
It can optionally perform a lightweight web lookup and pass snippets to the
model as context. Without an API key it still applies deterministic typography
and phone-number normalization checks and reports what needs manual review.
"""

from __future__ import annotations

import json
import base64
import mimetypes
import os
import re
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from html import unescape
from tkinter import BOTH, END, LEFT, RIGHT, TOP, Button, Checkbutton, Entry, Frame, IntVar, Label, Menu, StringVar, Text, Tk, filedialog, messagebox, ttk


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


@dataclass
class UploadedFile:
    path: Path
    mime_type: str
    data_url: str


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



def build_uploaded_file(path: str) -> UploadedFile:
    file_path = Path(path)
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    allowed = {"application/pdf", "image/png", "image/jpeg"}
    if mime_type not in allowed:
        raise ValueError("Поддерживаются только PDF, PNG и JPEG-файлы.")
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return UploadedFile(file_path, mime_type, f"data:{mime_type};base64,{encoded}")

def call_openai(text: str, web_context: str = "", api_key: str = "", model: str = "", uploaded_file: UploadedFile | None = None) -> str:
    api_key = api_key.strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OpenAI API key is not set")
    user_content = [
        {
            "type": "input_text",
            "text": f"Контекст из веб-поиска (если нужен):\n{web_context}\n\nТекст из левого поля (если есть):\n{text or '[пусто]'}",
        }
    ]
    if uploaded_file:
        user_content.append(
            {
                "type": "input_text",
                "text": "Проанализируй прикрепленный файл. Если это PDF или изображение, сначала извлеки весь видимый текст, затем выполни корректуру по системным правилам. В списке проблем указывай страницу/область файла, если можешь определить.",
            }
        )
        if uploaded_file.mime_type == "application/pdf":
            user_content.append({"type": "input_file", "filename": uploaded_file.path.name, "file_data": uploaded_file.data_url})
        else:
            user_content.append({"type": "input_image", "image_url": uploaded_file.data_url})

    payload = {
        "model": model.strip() or os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
        "input": [
            {"role": "system", "content": PROOFREADING_PROMPT},
            {"role": "user", "content": user_content},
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
        self.selected_file_path: str | None = None
        self.selected_file = StringVar(value="Файл не выбран")
        self._build_ui()

    def _build_ui(self) -> None:
        top = Frame(self.root)
        top.pack(side=TOP, fill="x", padx=10, pady=8)
        Label(top, text="1) Вставьте текст  2) при наличии вставьте API-ключ  3) нажмите «Проверить»").pack(side=LEFT)
        Button(top, text="Проверить", command=self.run).pack(side=RIGHT)
        Button(top, text="Скопировать результат", command=self.copy_result).pack(side=RIGHT, padx=8)
        Button(top, text="Сохранить результат", command=self.save_result).pack(side=RIGHT)
        Button(top, text="Открыть TXT/PDF/PNG/JPEG", command=self.open_supported_file).pack(side=RIGHT, padx=8)

        settings = Frame(self.root)
        settings.pack(side=TOP, fill="x", padx=10, pady=4)
        Label(settings, text="OpenAI API-ключ:").pack(side=LEFT)
        self.api_key_entry = Entry(settings, textvariable=self.api_key, show="*", width=38)
        self.api_key_entry.pack(side=LEFT, padx=6)
        Label(settings, text="Модель:").pack(side=LEFT, padx=(12, 0))
        self.model_entry = Entry(settings, textvariable=self.model, width=18)
        self.model_entry.pack(side=LEFT, padx=6)
        Checkbutton(settings, text="искать контекст в сети", variable=self.use_web).pack(side=LEFT, padx=16)

        file_row = Frame(self.root)
        file_row.pack(side=TOP, fill="x", padx=10, pady=4)
        Label(file_row, textvariable=self.selected_file).pack(side=LEFT)
        Button(file_row, text="Убрать файл", command=self.clear_selected_file).pack(side=RIGHT)

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill=BOTH, expand=True, padx=10, pady=6)
        self.input_text = Text(panes, wrap="word", undo=True)
        self.output_text = Text(panes, wrap="word", undo=True)
        panes.add(self.input_text, weight=1)
        panes.add(self.output_text, weight=1)
        self._enable_paste_shortcuts(self.input_text)
        self._enable_paste_shortcuts(self.output_text)
        self._enable_paste_shortcuts(self.api_key_entry)
        self._enable_paste_shortcuts(self.model_entry)
        Label(self.root, textvariable=self.status, anchor="w").pack(fill="x", padx=10, pady=6)

    def _enable_paste_shortcuts(self, widget) -> None:
        menu = Menu(widget, tearoff=False)
        menu.add_command(label="Вставить", command=lambda: self._paste_into(widget))

        def show_menu(event):
            widget.focus_set()
            menu.tk_popup(event.x_root, event.y_root)

        widget.bind("<Button-3>", show_menu)
        widget.bind("<Control-v>", lambda event: self._paste_into(widget))
        widget.bind("<Control-V>", lambda event: self._paste_into(widget))
        widget.bind("<Command-v>", lambda event: self._paste_into(widget))
        widget.bind("<Command-V>", lambda event: self._paste_into(widget))

    def _paste_into(self, widget) -> str:
        try:
            text = self.root.clipboard_get()
        except Exception:
            return "break"
        try:
            widget.delete("sel.first", "sel.last")
        except Exception:
            pass
        widget.insert("insert", text)
        return "break"

    def run(self) -> None:
        text = self.input_text.get("1.0", END).strip()
        if not text and not self.selected_file_path:
            messagebox.showinfo("Нет текста или файла", "Вставьте текст или откройте PDF/PNG/JPEG/TXT-файл для проверки.")
            return
        self.status.set("Проверяю...")
        threading.Thread(target=self._work, args=(text,), daemon=True).start()

    def _work(self, text: str) -> None:
        try:
            normalized, findings = normalize_typography(text) if text else ("", [])
            findings.extend(detect_hanging_words(text))
            uploaded_file = build_uploaded_file(self.selected_file_path) if self.selected_file_path else None
            search_query = text[:400] or (uploaded_file.path.stem if uploaded_file else "")
            web_context = web_search(search_query) if self.use_web.get() and search_query else ""
            try:
                result = call_openai(normalized, web_context, self.api_key.get(), self.model.get(), uploaded_file)
            except Exception as exc:
                notes = "\n".join(f"- строка {f.line}: {f.kind}: {f.before} → {f.after}" for f in findings) or "- Автоматические локальные проверки не нашли явных проблем."
                file_note = "\n\nПрикрепленные PDF/PNG/JPEG можно анализировать только в AI-режиме с OpenAI API-ключом." if uploaded_file else ""
                result = f"ИСПРАВЛЕННЫЙ ВАРИАНТ ТЕКСТА ЦЕЛИКОМ\n\n{normalized or '[текст не извлечен локально]'}\n\nКРАТКИЙ СПИСОК НАЙДЕННЫХ ПРОБЛЕМ\n{notes}{file_note}\n\nПримечание: глубокая грамматика, пунктуация и анализ файлов требуют OpenAI API-ключ. Ошибка API: {exc}"
            self.root.after(0, self._show_result, result)
        except Exception as exc:
            self.root.after(0, lambda: messagebox.showerror("Ошибка", str(exc)))
            self.root.after(0, lambda: self.status.set("Ошибка"))

    def open_supported_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Открыть файл",
            filetypes=(
                ("Supported files", "*.txt *.pdf *.png *.jpg *.jpeg"),
                ("Text files", "*.txt"),
                ("PDF files", "*.pdf"),
                ("Images", "*.png *.jpg *.jpeg"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        suffix = Path(path).suffix.lower()
        if suffix == ".txt":
            with open(path, "r", encoding="utf-8") as file:
                self.input_text.delete("1.0", END)
                self.input_text.insert("1.0", file.read())
            self.selected_file_path = None
            self.selected_file.set(f"Открыт текстовый файл: {Path(path).name}")
            return
        if suffix not in {".pdf", ".png", ".jpg", ".jpeg"}:
            messagebox.showerror("Неподдерживаемый файл", "Выберите TXT, PDF, PNG или JPEG.")
            return
        self.selected_file_path = path
        self.selected_file.set(f"Выбран файл для AI-анализа: {Path(path).name}")

    def clear_selected_file(self) -> None:
        self.selected_file_path = None
        self.selected_file.set("Файл не выбран")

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
