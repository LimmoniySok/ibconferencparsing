import os
import json
import hashlib
import httpx
import gspread
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

# --- НАСТРОЙКИ ИЗ GITHUB SECRETS ---
TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GOOGLE_CREDS_JSON = os.environ["GOOGLE_CREDS"]
SPREADSHEET_NAME = "Научные конференции ИБ 2026"

SEEN_FILE = "seen.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# Первичный фильтр по словам до вызова нейросети
IB_KEYWORDS = (
    "безопасност", "кибер", "крипто", "защит", "информац",
    "уязвим", "атак", "сетев", "искусственн", "цифров", "программ"
)

gemini_client = genai.Client(api_key=GEMINI_API_KEY)


def load_seen() -> set:
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen: set):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen)), f, ensure_ascii=False, indent=2)


def analyze_with_gemini(text: str, url: str) -> dict | None:
    """Проверяет анонс через бесплатный Gemini API."""
    prompt = f"""
Проанализируй анонс научной конференции или студенческого мероприятия.
Верни JSON со следующими полями:
- is_relevant (bool): true, ТОЛЬКО если мероприятие проводится в России (российский вуз, колледж или НИИ) И тематика подходит студентам кафедры Информационной безопасности (ИБ, кибербезопасность, криптография, защита данных, сети, ИТ, программирование). Иначе false.
- city (str): Город проведения в России (если полностью дистанционно — напиши "Онлайн").
- date (str): Дата проведения в формате ДД.ММ.ГГГГ (или диапазон дат).
- title (str): Очищенное название конференции без лишнего капса и кавычек.
- has_remote (bool): true, если явно указана возможность дистанционного / онлайн / заочного участия или доклада по ВКС, иначе false.
- remote_note (str): Кратко формат участия (например: "Дистанционно по ВКС", "Очно и онлайн", "Только очно").

Текст анонса:
{text[:4000]}
"""
    try:
        response = gemini_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        data = json.loads(response.text)
        data["url"] = url
        return data
    except Exception as e:
        print(f"Ошибка Gemini API для {url}: {e}")
        return None


def fetch_konferencii() -> list[tuple[str, str]]:
    """Собирает ссылки и тексты свежих конференций с konferencii.ru."""
    items = []
    try:
        r = httpx.get("https://konferencii.ru/", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        for block in soup.select(".konf_item, .item"):
            preview = block.get_text(" ", strip=True).lower()
            if "россия" not in preview:
                continue
            if not any(k in preview for k in IB_KEYWORDS):
                continue
            a = block.find("a", href=True)
            if not a:
                continue
            link = a["href"]
            if not link.startswith("http"):
                link = "https://konferencii.ru" + link
            detail = httpx.get(link, headers=HEADERS, timeout=20)
            full_text = BeautifulSoup(detail.text, "html.parser").get_text(" ", strip=True)
            items.append((link, full_text))
    except Exception as e:
        print(f"Ошибка парсинга konferencii.ru: {e}")
    return items


def fetch_lomonosov() -> list[tuple[str, str]]:
    """Собирает свежие мероприятия с портала МГУ lomonosov-msu.ru."""
    items = []
    try:
        r = httpx.get("https://lomonosov-msu.ru/rus/event/all", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select("a[href*='/rus/event/']"):
            title = a.get_text(" ", strip=True)
            if len(title) < 15 or not any(k in title.lower() for k in IB_KEYWORDS):
                continue
            link = a["href"]
            if not link.startswith("http"):
                link = "https://lomonosov-msu.ru" + link
            detail = httpx.get(link, headers=HEADERS, timeout=20)
            full_text = BeautifulSoup(detail.text, "html.parser").get_text(" ", strip=True)
            items.append((link, full_text))
    except Exception as e:
        print(f"Ошибка парсинга lomonosov-msu.ru: {e}")
    return items


def append_to_sheets(conf: dict):
    """Добавляет строку в Google Таблицу."""
    creds_dict = json.loads(GOOGLE_CREDS_JSON)
    gc = gspread.service_account_from_dict(creds_dict)
    sh = gc.open(SPREADSHEET_NAME).sheet1
    sh.append_row([
        conf.get("date", ""),
        conf.get("city", ""),
        conf.get("title", ""),
        "Да" if conf.get("has_remote") else "Нет",
        conf.get("remote_note", ""),
        conf.get("url", "")
    ])


def send_telegram(conf: dict):
    """Отправляет готовый анонс в Telegram."""
    remote_badge = (
        f"💻 <b>Дистанционное участие: ДА</b> ({conf.get('remote_note')})"
        if conf.get("has_remote")
        else f"🏢 <b>Формат:</b> {conf.get('remote_note', 'уточняется')}"
    )
    msg = (
        f"🎓 <b>Новая конференция по ИБ / ИТ</b>\n\n"
        f"В г. <b>{conf.get('city')}</b> <b>{conf.get('date')}</b> пройдёт научная конференция "
        f"«{conf.get('title')}».\n\n"
        f"{remote_badge}\n"
        f"🔗 <a href=\"{conf.get('url')}\">Перейти к анонсу и регистрации</a>"
    )
    httpx.post(
        f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
        json={
            "chat_id": TG_CHAT_ID,
            "text": msg,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=15
    )


def main():
    seen = load_seen()
    candidates = [
        (
            "https://example.com/test-ib-conf-2026",
            "Всероссийская научная конференция студентов и молодых учёных «Кибербезопасность и защита информации 2026». "
            "Место проведения: Россия, г. Воронеж, ВГУ. Дата проведения: 25.12.2026. "
            "Формат участия: очный и дистанционный (онлайн-доклад по ВКС)."
        )
    ]

    for url, text in candidates:
        uid = hashlib.md5(url.encode()).hexdigest()
        if uid in seen:
            print(f"Пропущено (уже в seen.json): {url}")
            continue

        result = analyze_with_gemini(text, url)
        print("Ответ Gemini:", result)
        if not result or not result.get("is_relevant"):
            continue

        seen.add(uid)

        try:
            append_to_sheets(result)
            print("Успешно записано в Google Таблицу")
        except Exception as e:
            print(f"Ошибка записи в Google Sheets: {e}")

        resp = send_telegram(result)
        print("Ответ Telegram:", resp)

    save_seen(seen)


if __name__ == "__main__":
    main()
