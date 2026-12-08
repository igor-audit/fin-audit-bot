import asyncio, os, json, re, uuid
from datetime import date, datetime, timedelta
from html import escape as esc
from dotenv import load_dotenv
from openai import AsyncOpenAI
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

load_dotenv()
bot = Bot(os.getenv("BOT_TOKEN"))
dp = Dispatcher()
ai = AsyncOpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"), base_url="https://api.deepseek.com")

DB, INSTR, UNKNOWN_LOG = "clients.json", "instructions.md", "unknown_topics.log"
MIN_LOAN, MIN_CARD, BIG_AMOUNT = 250000, 300000, 2000000
FIRST_DELAY, DELAY = 5, 5
RETURN_DAYS = 14
GREETING = "1 сообщение, 4 пункта"
HELP_NAMES = ("Инструкция по запросу документов", "Текст обращения в банк")
GREETING_FALLBACK = ("Здравствуйте, для бесплатной проверки договора напишите одним сообщением по примеру: "
    "банк, когда брали, сумма, платите или закрыли (досрочно или по графику). Нужны все 4 пункта, обычным текстом, без скриншотов.\n\n"
    "Например: «Альфа, май 2026, 500 000 ₽, плачу».\n\n"
    "Проходят потреб., автокредиты и кредитные карты, взятые физлицами.")
PARAMS_FALLBACK = ("Подходят потребительские и автокредиты от 250 000 ₽ и кредитные карты с лимитом от 300 000 ₽. "
    "Кредит должен быть оформлен в последние 3 года (старше подходят только закрытые досрочно, взятые не раньше 2021 года, кроме Сбера). "
    "По Сберу подходят только закрытые кредиты. Не проходят: кредитные карты Сбера и МТС, ипотека, ИП и МФО.")
FALLBACK = {
    "Ипотека и ИП": "К сожалению, ипотека и ИП не проходят.",
    "Карты МТС": "К сожалению, кредитные карты МТС не проходят.",
    "МФО": "К сожалению, с микрозаймами и МФО мы не работаем.",
}
MULTI_TAIL = "Напишите, пожалуйста, по каждому кредиту: банк, когда брали, сумма, платите или закрыли (досрочно или по графику)."
MORE_Q = "Если у вас или у близких есть другие кредиты или кредитные карты, напишите, проверим."
TYPEWORD = {"auto": "автокредит", "card": "карта", "cash": "кредит"}
LABELS = {"bank": "банк", "date": "когда брали (месяц и год)", "amount": "сумму кредита при оформлении",
          "status": "платите сейчас или закрыли (досрочно или по графику)",
          "closed_kind": "закрыли досрочно или по графику",
          "month": "в каком месяце оформили",
          "day": "какого числа оформили",
          "stop_reason": "почему не платите (банкротство, просрочки или другое)"}
TYPES = {"cash": "потреб", "auto": "авто", "card": "карта", "mortgage": "ипотека", "mfo": "МФО"}
STATUS = {"paying": "платит", "closed_early": "закрыт досрочно", "closed_schedule": "закрыт по графику",
          "closed": "закрыт", "not_paying": "не платит"}
ROLE = {"client": "Клиент", "owner": "Я", "bot": "Я (бот)"}
MARK = {"ok": "✅", "ask": "❓", "review": "🔎", "reject": "❌"}
TBANK_Q = "Подскажите, пожалуйста, какой лимит по карте и как активно вы ею пользовались?"
OWNERS, DRAFTS, TIMERS = {}, {}, {}
LIST_RE = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s")


def kb_text():
    try:
        return open(INSTR, encoding="utf-8-sig").read().replace("\\", "")
    except Exception:
        return ""


def system_prompt():
    return ("Ты извлекаешь данные о кредитах клиента из переписки. Сегодня " + date.today().isoformat() + ". "
        "Клиент может писать в одну строку, в несколько строк (банк, дата, сумма на отдельных строках) или перечислять несколько кредитов, "
        "каждый кредит это отдельная запись в loans. Запись вида «2*50» означает две записи по 50 тысяч. Сообщения могут приходить частями. "
        "Если клиент назвал хотя бы банк, создай запись кредита с теми полями, которые известны, остальные null. "
        "Верни JSON с ключами loans, is_ip, multiple, offtopic, docs_help и answer. "
        "loans: ПОЛНЫЙ обновлённый список кредитов, включая известные ранее. "
        "У каждого кредита поля: bank, loan_type, amount, date, status, stop_reason, card_limit, card_usage. "
        "bank: каноническое название: Сбер, Т-Банк (Тинькофф и любые опечатки), МТС, ВТБ (если банк Открытие или присоединён к ВТБ, пиши ВТБ), "
        "Альфа, иначе как написал клиент. "
        "loan_type заполняй ТОЛЬКО если клиент назвал тип явно: cash (потребительский, наличными), auto (автокредит), card (кредитная карта), "
        "mortgage (ипотека), mfo (микрозайм, займ, МФО, МКК, МКО, а также известные МФО вроде Займер, MoneyMan, еКапуста, Webbankir, МигКредит, Быстроденьги); "
        "иначе null. "
        "amount: ПЕРВОНАЧАЛЬНАЯ сумма кредита (сумма займа) в рублях, а не остаток долга. Если названо две суммы, бóльшая это сумма кредита, "
        "меньшая это остаток или часть. Если назван только остаток, amount равен null. Для карты это лимит. "
        "Сокращения 500к, 500 тыс, 0,5 млн, 3 млн, «1млн 300» (1 300 000) переводи в рубли; "
        "если число без единиц и меньше 10000 (например 500), это тысячи рублей: 500 значит 500000. "
        "date: если известно число, пиши YYYY-MM-DD; если только месяц и год, пиши YYYY-MM (понимай май 2026, 05.2026, 5.26); "
        "если назван только год, пиши просто YYYY; если даже года нет, null. "
        "status: paying (платит, действующий), closed_early (закрыл досрочно), closed_schedule (закрыл по графику), "
        "closed (закрыл, но как не сказал), not_paying (не платит: банкротство, просрочки, перестал платить), или null. "
        "stop_reason: краткая причина, если status равен not_paying и клиент её назвал, иначе null. "
        "card_limit и card_usage (кратко, как пользовался картой) только для карт, иначе null. "
        "is_ip: true, если клиент ИП или кредит на ИП, иначе false или null. Заполняй только то, что клиент сказал явно. "
        "multiple: true, если клиент пишет, что у него несколько кредитов, но конкретных данных по ним нет, иначе false. "
        "offtopic: true, если сообщение не про проверку кредита и не содержит данных по кредитам (например, клиент пишет по видео или ролику, "
        "про СНИЛС, банкротство, задаёт общий вопрос не по теме или просто бессмыслица), иначе false. "
        "docs_help: true, если клиент жалуется, что не может получить документы по кредиту (банк не присылает, отказывает, затягивает, "
        "не получается найти или запросить) или просит объяснить, как добиться документов от банка; иначе false. Для docs_help answer равен null. "
        "answer: если клиент задал вопрос или пишет по ролику, и ответ прямо есть в базе знаний ниже, дай его: для типовых ответов из раздела "
        "«Типовые ответы» приводи текст дословно, для остальных вопросов отвечай коротко и вежливо от первого лица, используя только факты из базы. "
        "Приветствия (привет, здравствуйте), благодарности, плюсы и ок вопросом НЕ являются, для них answer равен null. "
        "Не обещай никаких действий от имени компании (не пиши, что подготовишь обращение, запросишь документы в банке и т.п.), "
        "не называй сумму возврата, не гарантируй результат. Не здоровайся и не пиши «чем могу помочь». "
        "Если в базе ответа нет или вопроса нет, answer равен null.\n\n"
        "БАЗА ЗНАНИЙ:\n" + kb_text())


def norm(s):
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip().lower()


def tidy(lines):
    lines = [l.rstrip() for l in lines]
    out = []
    for i, l in enumerate(lines):
        if l:
            out.append(l)
            continue
        if not out or not out[-1]:
            continue
        nxt = next((x for x in lines[i + 1:] if x), "")
        if LIST_RE.match(nxt) and (LIST_RE.match(out[-1]) or out[-1].endswith(":")):
            continue
        out.append("")
    return "\n".join(out).strip()


class Texts(dict):
    def get(self, k, d=None):
        return dict.get(self, norm(k), d)


def load_texts():
    texts, cur = {}, None
    raw = open(INSTR, encoding="utf-8-sig").read().replace("\xa0", " ").replace("\\", "")
    for line in raw.splitlines():
        s = line.strip()
        h2 = re.match(r"^##(?!#)\s*(.+)$", s)
        if h2:
            cur = norm(h2.group(1).replace("*", ""))
            texts[cur] = []
            continue
        if re.match(r"^#(?!#)", s) or re.fullmatch(r"-{3,}", s):
            cur = None
            continue
        if cur is not None and not s.startswith("**"):
            texts[cur].append(line)
    return Texts({k: tidy(v) for k, v in texts.items()})


def tpl(T, name):
    return T.get(name) or FALLBACK.get(name, "")


def load():
    if os.path.exists(DB):
        return json.load(open(DB, encoding="utf-8"))
    return {}


def save(d):
    json.dump(d, open(DB, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def log_unknown(c, text):
    with open(UNKNOWN_LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%d.%m.%Y %H:%M} | {c['name']} | {text}\n")


def add_hist(c, who_, text):
    c["history"].append({"t": datetime.now().isoformat(), "who": who_, "text": text})
    c["history"] = c["history"][-200:]


def transcript(c):
    role = {"client": "Клиент", "owner": "Менеджер", "bot": "Менеджер"}
    return "\n".join(f"{role[e['who']]}: {e['text']}" for e in c["history"][-14:])


def last_client_text(c):
    out = []
    for e in reversed(c["history"]):
        if e["who"] != "client":
            break
        out.append(e["text"])
    return "\n".join(reversed(out))


def toint(x):
    try:
        v = int(float(x)) if x else None
    except Exception:
        return None
    if v and 0 < v < 10000:
        v *= 1000
    return v


def valid_date(d):
    d = str(d or "")
    try:
        if re.fullmatch(r"\d{4}", d):
            return d if 1990 <= int(d) <= 2100 else None
        if re.fullmatch(r"\d{4}-\d{2}", d):
            date(int(d[:4]), int(d[5:7]), 1)
            return d
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            date.fromisoformat(d)
            return d
    except ValueError:
        return None
    return None


def clean(l):
    l = dict(l)
    l["date"] = valid_date(l.get("date"))
    l["amount"] = toint(l.get("amount"))
    l["card_limit"] = toint(l.get("card_limit"))
    return l


def money(n):
    return f"{n:,}".replace(",", " ") + " ₽"


def fmt_date(d):
    if not d:
        return ""
    if len(d) == 10:
        return f"{d[8:10]}.{d[5:7]}.{d[:4]}"
    if len(d) == 7:
        return f"{d[5:7]}.{d[:4]}"
    return d


def fmt_loan(l):
    parts = [l.get("bank"), TYPES.get(l.get("loan_type"))]
    amt = l.get("card_limit") or l.get("amount")
    if amt:
        parts.append(money(amt))
    if l.get("date"):
        parts.append(fmt_date(l["date"]))
    parts.append(STATUS.get(l.get("status")))
    if l.get("stop_reason"):
        parts.append("причина: " + str(l["stop_reason"]))
    if l.get("card_usage"):
        parts.append("карта: " + str(l["card_usage"]))
    return " · ".join(str(p) for p in parts if p)


def loan_lines(c):
    today = date.today()
    res = [(l,) + check(l, today) for l in c.get("loans", []) if fmt_loan(l)]
    order = {"ok": 0, "ask": 1, "review": 2, "reject": 3}
    size = lambda r: r[0].get("card_limit") or r[0].get("amount") or 0
    res.sort(key=lambda r: (order[r[1]], -size(r)))
    lines = []
    for i, (l, v, info) in enumerate(res):
        tail = ""
        if v == "reject":
            tail = " — " + info
        elif v == "ask":
            tail = " — не хватает данных"
        elif v == "review":
            tail = " — на твою оценку"
        elif v == "ok" and i == 0 and len(res) > 1:
            tail = " — проверяем этот"
        lines.append(MARK[v] + " " + fmt_loan(l) + tail)
    return lines


def who(c):
    if c.get("username"):
        url = "https://t.me/" + c["username"]
    else:
        url = "tg://user?id=" + str(c.get("id"))
    return f'{esc(c["name"])} (<a href="{url}">открыть чат</a>)'


def card_text(c, note=None, draft=None, msg=None):
    parts = ["<b>" + who(c) + "</b>"]
    m = msg if msg is not None else last_client_text(c)
    if m:
        parts.append(esc(m))
    lines = loan_lines(c)
    if lines:
        parts.append("\n".join(esc(x) for x in lines))
    if note:
        parts.append("⚠️ " + esc(note))
    if draft:
        parts.append("<b>Черновик:</b>\n" + esc(draft))
    return "\n\n".join(parts)


def hist_row(key):
    return [InlineKeyboardButton(text="Вся переписка", callback_data="hist:" + key)]


def kb_hist(key):
    return InlineKeyboardMarkup(inline_keyboard=[hist_row(key)])


async def notify(owner, text, kb=None):
    await bot.send_message(owner, text, parse_mode="HTML", reply_markup=kb)


def cutoff(today):
    try:
        return today.replace(year=today.year - 3)
    except ValueError:
        return today.replace(year=today.year - 3, day=28)


def bounds(d):
    y = int(d[:4])
    if len(d) == 4:
        return date(y, 1, 1), date(y, 12, 31)
    m = int(d[5:7])
    if len(d) == 7:
        first = date(y, m, 1)
        nxt = date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
        return first, nxt - timedelta(days=1)
    dd = date.fromisoformat(d)
    return dd, dd


def check(l, today):
    bank, t, st = l.get("bank"), l.get("loan_type"), l.get("status")
    if t == "mortgage":
        return "reject", "Ипотека и ИП"
    if t == "mfo":
        return "reject", "МФО"
    if t == "card" and bank == "Сбер":
        return "reject", "Кредитные карты Сбера"
    if t == "card" and bank == "МТС":
        return "reject", "Карты МТС"
    if bank == "Сбер" and st in ("paying", "not_paying"):
        return "reject", "Сбер только закрытые"
    amount = l.get("card_limit") or l.get("amount")
    if amount and amount < (MIN_CARD if t == "card" else MIN_LOAN):
        return "reject", "Сумма ниже исковой"
    miss = [k for k in ("bank", "date", "amount", "status") if not l.get(k)]
    if amount and amount >= BIG_AMOUNT and not t:
        miss.append("type_big")
    if st == "not_paying" and not l.get("stop_reason"):
        miss.append("stop_reason")
    if miss:
        return "ask", miss
    if st == "not_paying":
        return "review", "Неплатёж"
    first, last = bounds(l["date"])
    if first < cutoff(today):
        can_early = bank != "Сбер" and first.year >= 2021
        if st == "closed" and can_early:
            return "ask", ["closed_kind"]
        if not (st == "closed_early" and can_early):
            if last < cutoff(today):
                return "reject", "Срок исковой давности"
            return "ask", ["month" if len(l["date"]) == 4 else "day"]
    if bank == "Т-Банк" and t == "card" and not (l.get("card_limit") and l.get("card_usage")):
        return "ask", ["tbank"]
    return "ok", None


def ask_text(miss, l=None):
    big = "type_big" in miss
    rest = [k for k in miss if k != "type_big"]
    if big and not rest:
        return "Уточните, пожалуйста, это случайно не ипотека?"
    labels = dict(LABELS)
    if l and l.get("loan_type") == "card":
        labels["amount"] = "лимит по карте"
    parts = [labels[k] for k in rest] + (["это случайно не ипотека"] if big else [])
    return "Уточните, пожалуйста: " + ", ".join(parts) + "."


def need_text(miss, T, l=None):
    if "tbank" in miss:
        return T.get("Вопрос по Т-Банку") or TBANK_Q
    return ask_text(miss, l)


def cap(s):
    return s[:1].upper() + s[1:]


def low(s):
    return s[:1].lower() + s[1:]


def loan_ref(l):
    name = l.get("bank") or ("кредитная карта" if l.get("loan_type") == "card" else "кредит")
    d = []
    amt = l.get("card_limit") or l.get("amount")
    if amt:
        d.append(money(amt))
    if l.get("date"):
        d.append(fmt_date(l["date"]))
    return cap(name) + (" (" + ", ".join(d) + ")" if d else "")


def short_reason(T, name):
    t = tpl(T, name)
    if not t:
        return low(name)
    t = re.sub(r"^К сожалению,\s*", "", t.strip())
    first = re.split(r"(?<=[.!?])\s", t, maxsplit=1)[0].rstrip(".")
    return low(first)


def docs_for(l, T):
    bank, tw = l.get("bank"), TYPEWORD.get(l.get("loan_type"))
    names = []
    if bank and tw:
        names.append(f"{bank} {tw}")
    if bank:
        names.append(bank)
    names.append("Общий запрос")
    for n in names:
        t = T.get(n)
        if t:
            return t, n
    return "", names[0]


def decide(c, T, today):
    loans = [l for l in (c.get("loans") or []) if fmt_loan(l)]
    if c.get("is_ip"):
        return "reject", tpl(T, "Ипотека и ИП"), "Ипотека и ИП"
    if not loans:
        if c["stage"] == "new":
            return "ask", T.get(GREETING) or GREETING_FALLBACK, GREETING
        return "ask", ask_text(["bank", "date", "amount", "status"]), ""
    res = [(l,) + check(l, today) for l in loans]
    size = lambda r: r[0].get("card_limit") or r[0].get("amount") or 0
    oks = sorted([r for r in res if r[1] == "ok"], key=size, reverse=True)

    if len(loans) == 1:
        l, v, info = res[0]
        if v == "ok":
            text, name = docs_for(l, T)
            return "docs", text, name
        if v == "ask":
            return "ask", need_text(info, T, l), ""
        if v == "review":
            return "review", "", ""
        return "reject", tpl(T, info), info

    lines = []
    for l, v, info in res:
        if v == "reject":
            lines.append(f"{loan_ref(l)} — {short_reason(T, info)}.")
    asks = False
    for l, v, info in res:
        if v == "ask":
            asks = True
            lines.append(f"{loan_ref(l)}: {low(need_text(info, T, l))}")
    if oks:
        best = oks[0][0]
        docs_text, name = docs_for(best, T)
        if not docs_text:
            return "docs", "", name
        if len(oks) > 1:
            pre = "Подходит несколько кредитов. Для начала проверим один, где сумма больше: " + loan_ref(best) + "."
        else:
            pre = "Подходит: " + loan_ref(best) + "."
        head = "\n".join(lines) + ("\n\n" if lines else "")
        return "docs", head + pre + "\n\n" + docs_text, name
    if asks:
        return "ask", "\n".join(lines), ""
    if any(r[1] == "review" for r in res):
        return "review", "", ""
    return "reject", "\n".join(lines) + "\n\n" + MORE_Q, ""


async def owner_id(conn):
    if conn not in OWNERS:
        OWNERS[conn] = (await bot.get_business_connection(conn)).user.id
    return OWNERS[conn]


async def analyze(c):
    known = json.dumps({"loans": c["loans"], "is_ip": c.get("is_ip")}, ensure_ascii=False)
    r = await ai.chat.completions.create(
        model="deepseek-flash",
        messages=[
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": "Известные данные: " + known + "\nПереписка:\n" + transcript(c)},
        ],
        response_format={"type": "json_object"},
        extra_body={"thinking": {"type": "disabled"}},
    )
    return json.loads(r.choices[0].message.content)


async def process(key, conn, owner, chat_id):
    db = load()
    c = db[key]
    T = load_texts()
    try:
        res = await analyze(c)
    except Exception as e:
        print("Ошибка модели:", e)
        return

    parts = None
    if res.get("docs_help") and c["stage"] != "new":
        a, b = T.get(HELP_NAMES[0]), T.get(HELP_NAMES[1])
        if a:
            parts = [a] + ([b] if b else [])

    if parts:
        text = "\n\n— — —\n\n".join(parts)
    elif c["stage"] == "docs":
        text = (res.get("answer") or "").strip()
        if not text:
            log_unknown(c, last_client_text(c))
            await notify(owner, card_text(c, note="Ответа в базе нет, ответь сам."), kb_hist(key))
            return
    else:
        cl = [clean(l) for l in res.get("loans", []) if isinstance(l, dict)]
        c["loans"] = [l for l in cl if fmt_loan(l)]
        if res.get("is_ip") is not None:
            c["is_ip"] = res["is_ip"]
        tname = ""
        is_new = c["stage"] == "new"
        if not c["loans"] and not is_new and res.get("offtopic"):
            text = (res.get("answer") or "").strip()
            verdict = "answer"
            if not text:
                log_unknown(c, last_client_text(c))
                save(db)
                await notify(owner, card_text(c, note="Не по теме проверки, ответа в базе нет. Ответь сам."), kb_hist(key))
                return
        elif not c["loans"] and not is_new and res.get("multiple"):
            verdict = "ask"
            text = (T.get("Кому подходит") or PARAMS_FALLBACK) + "\n\n" + MULTI_TAIL
        else:
            verdict, text, tname = decide(c, T, date.today())
            if verdict == "ask" and tname != GREETING and res.get("answer"):
                text = res["answer"] + ("\n\n" + text if text else "")
        if verdict == "docs":
            c["stage"] = "docs"
        elif verdict == "review":
            c["stage"] = "manual"
        elif c["stage"] == "new":
            c["stage"] = "greeted"
        save(db)
        if verdict == "review":
            await notify(owner, card_text(c, note="Нужна твоя оценка, веди диалог сам."), kb_hist(key))
            return
        if not text:
            found = "; ".join(T.keys()) or "ни одного раздела"
            await notify(owner, card_text(c, note=f"Нет раздела «{tname}» в instructions.md. Вижу: {found}"), kb_hist(key))
            return

    did = uuid.uuid4().hex[:8]
    DRAFTS[did] = {"chat": chat_id, "conn": conn, "parts": parts or [text], "key": key}
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Отправить", callback_data="send:" + did),
         InlineKeyboardButton(text="Пропустить", callback_data="skip:" + did)],
        hist_row(key),
    ])
    await notify(owner, card_text(c, draft=text), kb)


async def later(delay, key, conn, owner, chat_id):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return
    try:
        await process(key, conn, owner, chat_id)
    except Exception as e:
        print("Ошибка обработки:", e)


def schedule(key, delay, conn, owner, chat_id):
    old = TIMERS.get(key)
    if old:
        old.cancel()
    TIMERS[key] = asyncio.create_task(later(delay, key, conn, owner, chat_id))


@dp.message(CommandStart())
async def start(m: Message):
    await m.answer("Готово. Сюда будут приходить черновики ответов клиентам.")


@dp.business_message()
async def on_msg(m: Message):
    conn = m.business_connection_id
    owner = await owner_id(conn)
    db = load()
    key = str(m.chat.id)
    c = db.setdefault(key, {"history": []})
    c["name"] = f"{m.chat.full_name} [{m.chat.id}]"
    c["id"] = m.chat.id
    c["username"] = m.chat.username or ""
    c.setdefault("loans", [])
    c.setdefault("stage", "new")
    now = datetime.now()
    prev = c.get("last_seen")
    gap = (now - datetime.fromisoformat(prev)).days if prev else 0
    c["last_seen"] = now.isoformat()

    if m.from_user and m.from_user.id == owner:
        old = TIMERS.get(key)
        if old:
            old.cancel()
        add_hist(c, "owner", m.text or "(файл)")
        save(db)
        return

    add_hist(c, "client", m.text or "(файл)")
    if c["stage"] != "new" and gap >= RETURN_DAYS:
        c["stage"] = "manual"
    save(db)

    if c["stage"] == "manual":
        note = f"Вернулся после паузы {gap} дн. Веди диалог сам." if gap >= RETURN_DAYS else "Ручной режим, веди диалог сам."
        await notify(owner, card_text(c, note=note, msg=m.text or "📎 прислал файл"), kb_hist(key))
        return
    if not m.text:
        await notify(owner, card_text(c, msg="📎 прислал файл"), kb_hist(key))
        return
    delay = FIRST_DELAY if c["stage"] == "new" else DELAY
    schedule(key, delay, conn, owner, m.chat.id)


@dp.callback_query(F.data.startswith("send:"))
async def send_draft(cb: CallbackQuery):
    d = DRAFTS.pop(cb.data.split(":")[1], None)
    if not d:
        await cb.answer("Устарело")
        return
    db = load()
    for p in d["parts"]:
        await bot.send_message(chat_id=d["chat"], text=p, business_connection_id=d["conn"])
        if d["key"] in db:
            add_hist(db[d["key"]], "bot", p)
    save(db)
    await cb.message.edit_text(cb.message.html_text + "\n\n<b>ОТПРАВЛЕНО</b>", parse_mode="HTML", reply_markup=kb_hist(d["key"]))
    await cb.answer()


@dp.callback_query(F.data.startswith("skip:"))
async def skip_draft(cb: CallbackQuery):
    d = DRAFTS.pop(cb.data.split(":")[1], None)
    kb = kb_hist(d["key"]) if d else None
    await cb.message.edit_text(cb.message.html_text + "\n\n<b>ПРОПУЩЕНО</b>", parse_mode="HTML", reply_markup=kb)
    await cb.answer()


@dp.callback_query(F.data.startswith("hist:"))
async def show_hist(cb: CallbackQuery):
    c = load().get(cb.data.split(":")[1])
    if not c:
        await cb.answer("Нет данных")
        return
    lines = []
    for e in c["history"]:
        t = datetime.fromisoformat(e["t"]).strftime("%d.%m %H:%M")
        lines.append(f"{t} {ROLE[e['who']]}: {e['text']}")
    text = "Переписка: " + c["name"] + "\n\n" + ("\n".join(lines) or "пусто")
    for i in range(0, len(text), 3800):
        await bot.send_message(cb.from_user.id, text[i:i + 3800])
    await cb.answer()


async def main():
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


asyncio.run(main())