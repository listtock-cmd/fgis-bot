"""Local web proofreader with no OpenAI/API dependency.

The app runs a browser UI on http://127.0.0.1:5000 and uses local tools:
- LanguageTool for Russian/English grammar, spelling and punctuation checks;
- deterministic typography/phone/hanging-word checks from main.py;
- pypdf for text PDF extraction;
- Tesseract OCR via pytesseract for PNG/JPEG images when Tesseract is installed.
"""

from __future__ import annotations

import cgi
import html
import re
import threading
import webbrowser
from string import Template
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import language_tool_python
from pypdf import PdfReader
from PIL import Image
import pytesseract

from main import Finding, detect_hanging_words, normalize_typography

TOOLS: dict[str, language_tool_python.LanguageTool] = {}


@dataclass
class ProofreadResult:
    corrected_text: str
    problems: list[str]
    source_note: str


def get_tool(language: str) -> language_tool_python.LanguageTool:
    if language not in TOOLS:
        TOOLS[language] = language_tool_python.LanguageTool(language)
    return TOOLS[language]


def detect_language(text: str) -> str:
    cyrillic = len(re.findall(r"[А-Яа-яЁё]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return "ru-RU" if cyrillic >= latin else "en-US"


def apply_languagetool(text: str, language: str) -> tuple[str, list[str]]:
    tool = get_tool(language)
    matches = tool.check(text)
    corrected = language_tool_python.utils.correct(text, matches)
    problems: list[str] = []
    for match in matches[:80]:
        fragment = text[match.offset : match.offset + match.errorLength]
        replacements = ", ".join(match.replacements[:3]) or "нет варианта"
        problems.append(f"LanguageTool/{language}: {match.message}. Фрагмент: {fragment!r}. Варианты: {replacements}")
    if len(matches) > 80:
        problems.append(f"Показаны первые 80 замечаний из {len(matches)}.")
    return corrected, problems


def format_local_findings(findings: list[Finding]) -> list[str]:
    return [f"строка {item.line}: {item.kind}: {item.before} → {item.after}" for item in findings]


def extract_text_from_file(upload) -> tuple[str, str]:
    filename = upload.filename or "uploaded"
    suffix = Path(filename).suffix.lower()
    data = upload.file.read()
    if suffix == ".txt":
        return data.decode("utf-8", errors="replace"), f"TXT-файл: {filename}"

    with NamedTemporaryFile(delete=True, suffix=suffix) as tmp:
        tmp.write(data)
        tmp.flush()
        if suffix == ".pdf":
            reader = PdfReader(tmp.name)
            pages = []
            for index, page in enumerate(reader.pages, start=1):
                pages.append(f"[страница {index}]\n{page.extract_text() or ''}")
            return "\n\n".join(pages), f"PDF-файл: {filename}"
        if suffix in {".png", ".jpg", ".jpeg"}:
            text = pytesseract.image_to_string(Image.open(tmp.name), lang="rus+eng")
            return text, f"Изображение: {filename}"

    raise ValueError("Поддерживаются TXT, PDF, PNG и JPEG-файлы.")


def proofread(text: str, source_note: str = "Текст из поля") -> ProofreadResult:
    normalized, findings = normalize_typography(text)
    findings.extend(detect_hanging_words(text))
    language = detect_language(normalized)
    corrected, lt_problems = apply_languagetool(normalized, language)
    problems = format_local_findings(findings) + lt_problems
    if not problems:
        problems = ["Явных проблем не найдено."]
    return ProofreadResult(corrected, problems, source_note)


PAGE = Template("""
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Корректор RU/EN без API</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 0; background: #f6f7fb; color: #202124; }
    header { background: #1f4f8f; color: white; padding: 18px 28px; }
    main { padding: 20px 28px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
    textarea { width: 100%; min-height: 420px; padding: 12px; font-size: 16px; box-sizing: border-box; border: 1px solid #c8ced8; border-radius: 10px; }
    .card { background: white; border-radius: 14px; padding: 16px; box-shadow: 0 2px 14px #0001; }
    button { background: #1f4f8f; color: white; border: 0; border-radius: 10px; padding: 12px 18px; font-size: 16px; cursor: pointer; }
    input[type=file] { margin: 8px 0 16px; }
    pre { white-space: pre-wrap; background: #f0f3f8; padding: 12px; border-radius: 10px; }
    .hint { color: #5f6368; }
    @media (max-width: 900px) { .grid { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
<header>
  <h1>Корректор RU/EN без API</h1>
  <div>Работает локально в браузере через LanguageTool. OpenAI API-ключ не нужен.</div>
</header>
<main>
  <form method="post" enctype="multipart/form-data" class="card">
    <p class="hint">Вставьте текст или выберите TXT/PDF/PNG/JPEG-файл. Для PNG/JPEG нужен установленный Tesseract OCR.</p>
    <input type="file" name="file" accept=".txt,.pdf,.png,.jpg,.jpeg">
    <div class="grid">
      <label>Исходный текст<textarea name="text">$input_text</textarea></label>
      <label>Исправленный текст<textarea readonly>$corrected_text</textarea></label>
    </div>
    <p><button type="submit">Проверить</button></p>
  </form>
  <section class="card">
    <h2>Источник</h2>
    <p>$source_note</p>
    <h2>Найденные проблемы</h2>
    <pre>$problems</pre>
  </section>
</main>
</body>
</html>
""")


class ProofreaderHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._send_page()

    def do_POST(self) -> None:
        input_text = ""
        corrected_text = ""
        source_note = "Текст еще не проверялся."
        problems = ""
        try:
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={"REQUEST_METHOD": "POST", "CONTENT_TYPE": self.headers.get("Content-Type", "")},
            )
            input_text = form.getfirst("text", "")
            upload = form["file"] if "file" in form and getattr(form["file"], "filename", "") else None
            if upload is not None:
                input_text, source_note = extract_text_from_file(upload)
            if not input_text.strip():
                raise ValueError("Вставьте текст или выберите файл.")
            result = proofread(input_text, source_note)
            corrected_text = result.corrected_text
            source_note = result.source_note
            problems = "\n".join(f"- {problem}" for problem in result.problems)
        except Exception as exc:
            problems = f"Ошибка: {exc}"
        self._send_page(input_text, corrected_text, source_note, problems)

    def _send_page(self, input_text: str = "", corrected_text: str = "", source_note: str = "Текст еще не проверялся.", problems: str = "") -> None:
        body = PAGE.substitute(
            input_text=html.escape(input_text),
            corrected_text=html.escape(corrected_text),
            source_note=html.escape(source_note),
            problems=html.escape(problems),
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        return


def open_browser() -> None:
    webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    threading.Timer(1.0, open_browser).start()
    server = ThreadingHTTPServer(("127.0.0.1", 5000), ProofreaderHandler)
    print("Корректор открыт: http://127.0.0.1:5000")
    server.serve_forever()
