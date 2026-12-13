import os
import json
import hashlib
import httpx
import gspread
from bs4 import BeautifulSoup
from ddgs import DDGS
from google import genai
from google.genai import types

TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GOOGLE_CREDS_JSON = os.environ["GOOGLE_CREDS"]
SPREADSHEET_NAME = "Научные конференции ИБ 2026"

SEEN_FILE = "seen.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

IB_KEYWORDS = (
    "безопасност", "кибер", "крипто", "защит", "информац",
    "уязвим", "атак", "сетев", "искусственн", "цифров", "программ", "ctf", "хакатон"
)

# Публичные Telegram-каналы агрегаторов и вузов (можно пополнять любыми юзернеймами)
TG_CHANNELS = [
    "iteventsrus",
    "itmeeting",
    "ctfnews",
    "mephi_official",
    "mtuci_official",
    "itmo_news",
    "innopolis_university",
    "iritrtf_urfu",
]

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
    prompt = f"""
Проанализируй анонс мероприятия. Верни строго JSON:
- is_relevant (bool): true, ТОЛЬКО если мероприятие проводится в России (российский вуз, колледж, НИИ или ИТ-сообщество РФ), оно ещё НЕ прошло (дата актуальна на конец 2026 или 2027 год) И тематика подходит студентам кафедры Информационной безопасности (ИБ, кибербезопасность, криптография, защита данных, сети, ИТ, программирование). Иначе false.
- city (str): Город проведения в России (если полностью дистанционно — "Онлайн").
- date (str): Дата проведения в формате ДД.ММ.ГГГГ (или диапазон дат).
- title (str): Очищенное название конференции/форума.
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
        print(f"Ошибка Gemini для {url}: {e}")
        return None


def fetch_tg_channels() -> list[tuple[str, str]]:
    """Парсит веб-версии публичных Telegram-каналов t.me/s/..."""
    items = []
    for channel in TG_CHANNELS:
        try:
            r = httpx.get(f"https://t.me/s/{channel}", headers=HEADERS, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")
            for msg in soup.select(".tgme_widget_message"):
                text_el = msg.select_one(".tgme_widget_message_text")
                link_el = msg.select_one("a.tgme_widget_message_date")
                if not text_el or not link_el:
                    continue
                text = text_el.get_text(" ", strip=True)
                low = text.lower()
                if ("конференц" in low or "форум" in low or "хакатон" in low) and any(k in low for k in IB_KEYWORDS):
                    items.append((link_el["href"], text))
        except Exception as e:
            print(f"Ошибка TG канала {channel}: {e}")
    return items


def fetch_search_universities() -> list[tuple[str, str]]:
    """Ищет свежие анонсы конференций по ИБ на сайтах вузов РФ."""
    items = []
    queries = [
        'site:ru "научная конференция" "информационная безопасность" 2026 OR 2027',
        'site:ru "научно-практическая конференция" "кибербезопасность" 2026 OR 2027',
        'site:ict2go.ru "информационная безопасность" OR "кибербезопасность"',
    ]
    try:
        with DDGS() as ddgs:
            for q in queries:
                for res in ddgs.text(q, region="ru-ru", timelimit="w", max_results=10):
                    url = res.get("href", "")
                    snippet = f"{res.get('title', '')}. {res.get('body', '')}"
                    if url:
                        try:
                            page = httpx.get(url, headers=HEADERS, timeout=12, follow_redirects=True)
                            full = BeautifulSoup(page.text, "html.parser").get_text(" ", strip=True)
                            items.append((url, full if len(full) > 200 else snippet))
                        except Exception:
                            items.append((url, snippet))
    except Exception as e:
        print(f"Ошибка поискового модуля: {e}")
    return items


def fetch_aggregators() -> list[tuple[str, str]]:
    """Парсит konferencii.ru и lomonosov-msu.ru."""
    items = []
    # 1. konferencii.ru
    try:
        r = httpx.get("https://konferencii.ru/", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select("a[href*='/info/']"):
            title = a.get_text(" ", strip=True)
            if any(k in title.lower() for k in IB_KEYWORDS):
                link = a["href"] if a["href"].startswith("http") else "https://konferencii.ru" + a["href"]
                detail = httpx.get(link, headers=HEADERS, timeout=15)
                items.append((link, BeautifulSoup(detail.text, "html.parser").get_text(" ", strip=True)))
    except Exception as e:
        print(f"Ошибка konferencii.ru: {e}")

    # 2. lomonosov-msu.ru
    try:
        r = httpx.get("https://lomonosov-msu.ru/rus/event/all", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select("a[href*='/rus/event/']"):
            title = a.get_text(" ", strip=True)
            if len(title) > 15 and any(k in title.lower() for k in IB_KEYWORDS):
                link = a["href"] if a["href"].startswith("http") else "https://lomonosov-msu.ru" + a["href"]
                detail = httpx.get(link, headers=HEADERS, timeout=15)
                items.append((link, BeautifulSoup(detail.text, "html.parser").get_text(" ", strip=True)))
    except Exception as e:
        print(f"Ошибка lomonosov-msu.ru: {e}")
    return items


def append_to_sheets(conf: dict):
    creds_dict = json.loads(GOOGLE_CREDS_JSON)
    gc = gspread.service_account_from_dict(creds_dict)
    sh = gc.open(SPREADSHEET_NAME).sheet1
    sh.append_row([
        conf.get("date", ""),
        conf.get("city", ""),
        conf.get("title", ""),
        "Да" if conf.get("has_remote") else "Нет",
        conf.get("remote_note", ""),
        conf.get("url", ""),
    ])


def send_telegram(conf: dict):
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
            "disable_web_page_preview": True,
        },
        timeout=15,
    )


def main():
    seen = load_seen()
    candidates = fetch_aggregators() + fetch_tg_channels() + fetch_search_universities()
    print(f"Найдено кандидатов до проверки Gemini: {len(candidates)}")

    for url, text in candidates:
        uid = hashlib.md5(url.encode()).hexdigest()
        if uid in seen:
            continue

        seen.add(uid)
        result = analyze_with_gemini(text, url)
        if not result or not result.get("is_relevant"):
            continue

        try:
            append_to_sheets(result)
        except Exception as e:
            print(f"Ошибка Google Sheets: {e}")

        send_telegram(result)

    save_seen(seen)


if __name__ == "__main__":
    main()
