import os
import re
import json
import hashlib
import httpx
import gspread
from bs4 import BeautifulSoup
from ddgs import DDGS
from google import genai
from google.genai import types

# --- НАСТРОЙКИ ИЗ GITHUB SECRETS ---
TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GOOGLE_CREDS_JSON = os.environ["GOOGLE_CREDS"]
SPREADSHEET_NAME = "Научные конференции ИБ 2026"

STATE_FILE = "seen.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# Первичный фильтр ключевых слов до вызова нейросети
IB_KEYWORDS = (
    "безопасност", "кибер", "крипто", "защит", "информац",
    "уязвим", "атак", "сетев", "искусственн", "ии", "ai",
    "ctf", "хакатон", "пентест", "форензик", "антифрод"
)

# Актуальный список публичных Telegram-каналов
TG_CHANNELS = [
    "universityNeimark",   # Неймарк (Нижний Новгород, ИТ/ИБ)
    "itmoru",              # Университет ИТМО
    "confsci",             # Научные конференции (фильтруем только ИТ/ИБ)
    "ctfnews",             # Соревнования CTF и мероприятия по ИБ
    "cybersec_events",     # События по кибербезопасности
    "iteventsrus",         # ИТ-мероприятия России
    "itmeeting",           # Анонсы ИТ-конференций
    "sevsu_live",          # СевГУ (Севастополь)
    "vernadskycfu",       # КФУ им. В.И. Вернадского (Симферополь)
    "kubstu_official",     # КубГТУ (Краснодар)
    "sfedu_official",      # ЮФУ (Ростов-на-Дону / Таганрог)
    "mtuci_official",      # МТУСИ (Москва, ИБ и связь)
]

gemini_client = genai.Client(api_key=GEMINI_API_KEY)


def load_state() -> dict:
    """Загружает историю ссылок, заголовков и счётчик найденных конференций."""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Совместимость со старым форматом списка
            if isinstance(data, list):
                return {"urls": data, "titles": [], "total_found": 0}
            return {
                "urls": data.get("urls", []),
                "titles": data.get("titles", []),
                "total_found": data.get("total_found", 0),
            }
    return {"urls": [], "titles": [], "total_found": 0}


def save_state(state: dict):
    """Сохраняет обновлённое состояние в seen.json."""
    # Храним последние 300 заголовков, чтобы промпт не раздувался
    state["titles"] = state["titles"][-300:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def make_title_fingerprint(title: str, date_str: str) -> str:
    """Создаёт нормализованный отпечаток события для отсева дублей из разных каналов."""
    clean = re.sub(r"[^а-яa-z0-9]", "", title.lower())
    # Берём первые 45 символов очищенного названия + цифры даты
    digits = re.sub(r"\D", "", date_str)[:8]
    raw = f"{clean[:45]}_{digits}"
    return hashlib.md5(raw.encode()).hexdigest()


def analyze_with_gemini(text: str, url: str, recent_titles: list[str]) -> dict | None:
    """Анализирует анонс через Gemini с учётом тематики ИБ, географии и дублей."""
    recent_block = "\n".join(f"- {t}" for t in recent_titles[-40:]) or "пока пусто"

    prompt = f"""
Ты — научный ассистент кафедры Информационной безопасности. Проанализируй текст анонса мероприятия и верни строго JSON.

ПРАВИЛА ОТБОРА (is_relevant = true ТОЛЬКО если выполнены ВСЕ условия):
1. ТИП И ТЕМАТИКА: Предстоящая научная конференция, студенческий форум, соревнование (CTF, хакатон) или полезная открытая лекция/школа строго в области:
   - информационной безопасности, кибербезопасности, криптографии, защиты данных, форензики, сетевой безопасности;
   - искусственного интеллекта (ИИ/ML), связанного с безопасностью, защитой моделей, анализом угроз или смежным профильным ИТ.
   Обычные гуманитарные, экономические, медицинские или общие непрофильные мероприятия — строго false.
2. АКТУАЛЬНОСТЬ: Мероприятие ещё не прошло (дата проведения в будущем относительно середины декабря 2026 года или в 2027 году) и проводится в России (российский вуз, НИИ или ИТ-сообщество РФ).
3. ГЕОГРАФИЯ И ФОРМАТ УЧАСТИЯ (КРИТИЧЕСКИ ВАЖНО):
   - Определи, есть ли дистанционный формат (онлайн, ВКС, видеоподключение, заочно с онлайн-выступлением).
   - Если вуз/площадка находится далеко от Центральной России (например: Урал, Сибирь, Дальний Восток) или это Северная Россия (Архангельск, Мурманск, СПб/Ленобласть без онлайна и т.п.), то ТОЛЬКО ОЧНОЕ мероприятие НЕ ПОДХОДИТ (ставь is_relevant = false). Пропускай такие регионы ТОЛЬКО если есть дистанционное / онлайн-подключение.
   - Для Центральной России (Москва, Воронеж, Нижний Новгород, Тула и т.д.) и Юга России (Крым, Севастополь, Симферополь, Краснодар, Ростов-на-Дону, Таганрог) подходит и дистанционный, и очный формат (но дистанционный всегда в приоритете).
4. АНТИДУБЛЬ: Проверь список уже найденных ранее мероприятий ниже. Если это то же самое мероприятие (даже если текст переписан иначе или взят из другого канала), ставь is_duplicate = true.

Уже найденные мероприятия:
{recent_block}

Верни JSON с полями:
- is_relevant (bool)
- is_duplicate (bool)
- title (str): Краткое, чистое название мероприятия без лишнего капса.
- topic (str): Краткая тема / направление (3–7 слов, например: "Кибербезопасность и защита ИИ-систем").
- city (str): Город проведения в РФ (если полностью онлайн — "Онлайн").
- date (str): Дата проведения в формате ДД.ММ.ГГГГ (или диапазон дат).
- has_remote (bool): true, если есть дистанционное участие / ВКС, иначе false.
- remote_note (str): Кратко формат (например: "Дистанционно (ВКС)", "Очно и дистанционно", "Только очно").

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
                # Для узкопрофильных каналов по ИБ/CTF берём шире, для общих фильтруем по словам
                is_event = any(w in low for w in ("конференц", "форум", "хакатон", "ctf", "лекц", "соревнован", "олимпиад", "школ"))
                if is_event and any(k in low for k in IB_KEYWORDS):
                    items.append((link_el["href"], text))
        except Exception as e:
            print(f"Ошибка TG канала {channel}: {e}")
    return items


def fetch_search_universities() -> list[tuple[str, str]]:
    """Ищет свежие анонсы по вузам РФ, включая Крым, Севастополь и Краснодарский край."""
    items = []
    queries = [
        'site:ru ("конференция" OR "хакатон" OR "лекция") ("информационная безопасность" OR "кибербезопасность") ("дистанционно" OR "онлайн" OR "ВКС") 2026 OR 2027',
        '(site:sevsu.ru OR site:cfuv.ru OR site:kubstu.ru OR site:kubsu.ru OR site:sfedu.ru) ("конференция" OR "безопасность" OR "хакатон") 2026 OR 2027',
        '(site:ict2go.ru OR site:ibcourses.ru) ("информационная безопасность" OR "кибербезопасность") 2026 OR 2027',
    ]
    try:
        with DDGS() as ddgs:
            for q in queries:
                for res in ddgs.text(q, region="ru-ru", timelimit="w", max_results=10):
                    url = res.get("href", "")
                    snippet = f"{res.get('title', '')}. {res.get('body', '')}"
                    if not url:
                        continue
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
    """Записывает найденное мероприятие в Google Таблицу."""
    creds_dict = json.loads(GOOGLE_CREDS_JSON)
    gc = gspread.service_account_from_dict(creds_dict)
    sh = gc.open(SPREADSHEET_NAME).sheet1
    sh.append_row([
        conf.get("date", ""),
        conf.get("city", ""),
        conf.get("title", ""),
        conf.get("topic", ""),
        "Да" if conf.get("has_remote") else "Нет",
        conf.get("remote_note", ""),
        conf.get("url", ""),
    ])


def send_daily_report(found_today: list[dict], total_found: int):
    """Отправляет ежедневный итоговый отчёт в Telegram (даже если ничего не найдено)."""
    if not found_today:
        msg = (
            f"📭 <b>Сегодня ничего не нашёл</b>\n\n"
            f"Проверил все каналы, агрегаторы и сайты вузов — новых подходящих конференций, лекций или CTF по ИБ пока нет.\n"
            f"📊 Всего в копилке кафедры: <b>{total_found}</b>"
        )
    else:
        lines = [
            f"🎯 <b>Ежедневный дайджест по ИБ / ИИ (+{len(found_today)} за сегодня)</b>\n"
        ]
        for idx, c in enumerate(found_today, 1):
            remote_tag = "💻 Дистанционно" if c.get("has_remote") else f"📍 {c.get('city')}"
            lines.append(
                f"<b>{idx}. {c.get('title')}</b>\n"
                f"• <b>Тема:</b> {c.get('topic', 'Информационная безопасность')}\n"
                f"• <b>Дата:</b> {c.get('date')} ({remote_tag} — {c.get('remote_note')})\n"
                f"• <b>Источник:</b> <a href=\"{c.get('url')}\">перейти к посту / сайту</a>\n"
            )
        lines.append(f"📊 <b>Всего найдено за всё время: {total_found}</b>")
        msg = "\n".join(lines)

    # Telegram ограничивает длину одного сообщения 4096 символами
    for chunk_start in range(0, len(msg), 4000):
        httpx.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": TG_CHAT_ID,
                "text": msg[chunk_start:chunk_start + 4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )


def main():
    state = load_state()
    seen_urls = set(state["urls"])
    recent_titles = list(state["titles"])
    total_found = int(state["total_found"])

    # Храним отпечатки уже принятых событий в рамках прогона и истории
    seen_fingerprints = {
        hashlib.md5(re.sub(r"[^а-яa-z0-9]", "", t.lower())[:45].encode()).hexdigest()
        for t in recent_titles
    }

    candidates = fetch_aggregators() + fetch_tg_channels() + fetch_search_universities()
    print(f"Собрано кандидатов до проверки Gemini: {len(candidates)}")

    found_today = []

    for url, text in candidates:
        url_hash = hashlib.md5(url.encode()).hexdigest()
        if url_hash in seen_urls:
            continue

        seen_urls.add(url_hash)
        result = analyze_with_gemini(text, url, recent_titles)
        if not result or not result.get("is_relevant") or result.get("is_duplicate"):
            continue

        title = result.get("title", "").strip()
        date_str = result.get("date", "")
        fp = make_title_fingerprint(title, date_str)
        title_only_fp = hashlib.md5(re.sub(r"[^а-яa-z0-9]", "", title.lower())[:45].encode()).hexdigest()

        if fp in seen_fingerprints or title_only_fp in seen_fingerprints:
            print(f"Отсеян дубль из другого источника: {title}")
            continue

        seen_fingerprints.add(fp)
        seen_fingerprints.add(title_only_fp)
        recent_titles.append(f"{title} ({date_str}, {result.get('city', '')})")

        found_today.append(result)
        total_found += 1

        try:
            append_to_sheets(result)
        except Exception as e:
            print(f"Ошибка записи в Google Sheets: {e}")

    send_daily_report(found_today, total_found)

    state["urls"] = sorted(list(seen_urls))
    state["titles"] = recent_titles
    state["total_found"] = total_found
    save_state(state)


if __name__ == "__main__":
    main()
