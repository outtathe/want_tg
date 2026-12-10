import json
import os
import re
import secrets
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def env(name):
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Нет переменной {name} — скопируй .env.example в .env и заполни")
    return value


API_ID = int(env("TG_API_ID"))       # https://my.telegram.org
API_HASH = env("TG_API_HASH")
CHANNEL = env("TG_CHANNEL")          # @username или -100... id канала
DATE_FROM = datetime.fromisoformat(env("DATE_FROM"))  # включительно
DATE_TO = datetime.fromisoformat(env("DATE_TO"))      # включительно (весь день)

OUT = ROOT / "output"
OUT.mkdir(exist_ok=True)
CSV_ALL = OUT / "want_all.csv"        # все сообщения с "хочу"
CSV_UNIQUE = OUT / "want_unique.csv"  # уникальные люди
NICKS_TXT = OUT / "nicks.txt"         # список для рандомайзера
NICKS_JS = OUT / "nicks.js"           # его же подхватывает randomizer/index.html
PLOT_PNG = OUT / "want_stats.png"

# хочу / хочуууу / хочешь / хочется / хотим / хотите / хотят / хотел(а) / хотеть
# "хотя" и "хоть" не ловятся
WANT_RE = re.compile(r"\bх+о+(?:ч+\w*|т[еи]\w*|тя[тщ]\w*)", re.IGNORECASE)


# ---------- Telegram ----------

def get_history(app, chat_id, date_from, date_to):
    """Шаг 1: все сообщения за период -> {msg_id: Message} + статистика."""
    print(f"[1] Читаю историю чата {chat_id} с {date_from:%Y-%m-%d} по {date_to:%Y-%m-%d}...")
    messages = {}
    for msg in app.get_chat_history(chat_id, offset_date=date_to + timedelta(days=1)):
        if msg.date < date_from:
            print(f"[1] Дошёл до {msg.date}, это раньше периода — стоп")
            break
        messages[msg.id] = msg
        if len(messages) % 500 == 0:
            print(f"[1] ...загружено {len(messages)}, сейчас на {msg.date}")

    print(f"[1] Всего сообщений: {len(messages)}")
    if not messages:
        return messages

    dates = [m.date for m in messages.values()]
    with_text = sum(1 for m in messages.values() if m.text or m.caption)
    authors = Counter(m.from_user.id for m in messages.values() if m.from_user)
    print(f"[1] Период фактически: {min(dates)} — {max(dates)}")
    print(f"[1] С текстом/подписью: {with_text}, без текста: {len(messages) - with_text}")
    print(f"[1] Без from_user (от имени канала/группы): {len(messages) - sum(authors.values())}")
    print(f"[1] Уникальных авторов: {len(authors)}")
    print(f"[1] Топ-5 авторов по числу сообщений: {authors.most_common(5)}")
    return messages


def find_want(messages):
    """Шаг 2: оставить сообщения от людей, где есть форма слова 'хотеть'."""
    print(f"[2] Ищу 'хочу' в {len(messages)} сообщениях...")
    matched = []
    for msg in messages.values():
        text = msg.text or msg.caption or ""
        if not msg.from_user or not text:
            continue
        hit = WANT_RE.search(text)
        if hit:
            matched.append(msg)
            print(f"[2] + id={msg.id} {msg.from_user.id}: найдено '{hit.group()}' в «{text[:60]}»")
    print(f"[2] Совпадений: {len(matched)}, от {len({m.from_user.id for m in matched})} человек")
    return matched


def build_result(matched):
    """Шаг 3: список словарей по каждому сообщению."""
    print(f"[3] Собираю результат по {len(matched)} сообщениям...")
    result = []
    for msg in matched:
        u = msg.from_user
        text = msg.text or msg.caption
        result.append({
            "user_id": u.id,
            "name": " ".join(filter(None, [u.first_name, u.last_name])),
            "username": f"@{u.username}" if u.username else None,
            "date": msg.date,
            "text": text,
            "form": WANT_RE.search(text).group().lower(),
            "message_id": msg.id,
        })
    print(f"[3] Готово: {len(result)} записей")
    return result


# ---------- pandas ----------

def to_dataframes(result):
    """Шаг 4: все сообщения + уникальные хочухи (дубли чистим по user_id)."""
    df = pd.DataFrame(result)
    if df.empty:
        print("[4] Пусто — никто не хочет :(")
        return df, df
    df = df.sort_values("date").reset_index(drop=True)
    print(f"[4] DataFrame всех сообщений: {df.shape}")

    # user_id, а не ник: ник может быть пустым или смениться, id — нет
    df_unique = (
        df.groupby("user_id", as_index=False)
          .agg(name=("name", "first"),
               username=("username", "last"),
               first_want=("date", "min"),
               last_want=("date", "max"),
               n_wants=("message_id", "count"),
               first_text=("text", "first"))
          .sort_values("first_want")
          .reset_index(drop=True)
    )
    print(f"[4] Уникальных хочух: {len(df_unique)} (дублей убрано: {len(df) - len(df_unique)})")
    print(f"[4] Без ника: {df_unique['username'].isna().sum()}")
    print(df_unique[["name", "username", "first_want", "n_wants"]].to_string())

    df.to_csv(CSV_ALL, index=False, encoding="utf-8-sig")        # utf-8-sig — чтобы Excel не ломал кириллицу
    df_unique.to_csv(CSV_UNIQUE, index=False, encoding="utf-8-sig")
    print(f"[4] Сохранено: {CSV_ALL}, {CSV_UNIQUE}")
    return df, df_unique


# ---------- рандомайзер ----------

def export_nicks(df_unique):
    """Шаг 5: список для онлайн-рандомайзера + локальный розыгрыш на всякий случай."""
    labels = df_unique["username"].fillna(
        df_unique["name"] + " (id " + df_unique["user_id"].astype(str) + ")"
    ).tolist()
    with open(NICKS_TXT, "w", encoding="utf-8") as f:
        f.write("\n".join(labels))
    NICKS_JS.write_text(f"window.NICKS = {json.dumps(labels, ensure_ascii=False)};\n", encoding="utf-8")
    print(f"[5] {len(labels)} ников в {NICKS_TXT} и {NICKS_JS}")
    print(f"[5] Открывай randomizer/index.html — список подхватится сам")
    print(f"[5] Локальный контрольный выстрел (secrets): {secrets.choice(labels)}")
    return labels


# ---------- графики ----------

def plot_stats(df, df_unique, n_authors_total=None):
    """Шаг 6: картинка 2x2 со статистикой."""
    print("[6] Рисую графики...")
    plt.style.use("dark_background")
    fig, ax = plt.subplots(2, 2, figsize=(14, 10))
    fig.suptitle(f"Хочухи: {len(df_unique)} человек, {len(df)} «хочу»", fontsize=18, fontweight="bold")

    # 1. «хочу» по часам
    by_hour = df["date"].dt.hour.value_counts().reindex(range(24), fill_value=0)
    ax[0, 0].bar(by_hour.index, by_hour.values, color="#ff6b9d")
    ax[0, 0].set_title("В котором часу хочется")
    ax[0, 0].set_xlabel("час")
    ax[0, 0].set_xticks(range(0, 24, 2))

    # 2. накопительно уникальные хочухи во времени
    ax[0, 1].step(df_unique["first_want"], range(1, len(df_unique) + 1), where="post", color="#4ecdc4", lw=2)
    ax[0, 1].fill_between(df_unique["first_want"], range(1, len(df_unique) + 1), step="post", alpha=0.3, color="#4ecdc4")
    ax[0, 1].set_title("Рост армии хочух")
    ax[0, 1].tick_params(axis="x", rotation=30)

    # 3. топ самых хотящих
    top = df_unique.nlargest(10, "n_wants").iloc[::-1]
    labels = top["username"].fillna(top["name"])
    ax[1, 0].barh(labels, top["n_wants"], color="#ffe66d")
    ax[1, 0].set_title("Топ-10 самых хотящих")
    ax[1, 0].set_xlabel("сколько раз хотел(а)")

    # 4. формы слова или доля хочух среди всех комментаторов
    if n_authors_total:
        rest = max(n_authors_total - len(df_unique), 0)
        ax[1, 1].pie([len(df_unique), rest], labels=["хотят", "не хотят"],
                     colors=["#ff6b9d", "#555"], autopct="%1.0f%%", wedgeprops={"width": 0.4})
        ax[1, 1].set_title(f"Из {n_authors_total} комментаторов")
    else:
        forms = df["form"].value_counts().head(8)
        ax[1, 1].pie(forms.values, labels=forms.index, autopct="%1.0f%%", wedgeprops={"width": 0.4})
        ax[1, 1].set_title("Как именно хотят")

    plt.tight_layout()
    plt.savefig(PLOT_PNG, dpi=120)
    print(f"[6] Сохранено: {PLOT_PNG}")
    plt.show()


def main():
    from pyrogram import Client
    app = Client("my_account", api_id=API_ID, api_hash=API_HASH, workdir=str(ROOT))
    with app:
        linked = app.get_chat(CHANNEL).linked_chat
        if not linked:
            raise SystemExit("У канала нет группы обсуждений")
        print(f"[0] Канал {CHANNEL} -> группа обсуждений {linked.title} ({linked.id})")

        messages = get_history(app, linked.id, DATE_FROM, DATE_TO)
        matched = find_want(messages)
        result = build_result(matched)

    n_authors = len({m.from_user.id for m in messages.values() if m.from_user})
    df, df_unique = to_dataframes(result)
    if df.empty:
        return
    export_nicks(df_unique)
    plot_stats(df, df_unique, n_authors_total=n_authors)
    return df, df_unique


if __name__ == "__main__":
    main()
