import asyncio
import logging
import random
import os
import pandas as pd
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

BOT_TOKEN = os.environ.get("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN environment variable is not set")

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Mapping from display category names to actual Excel sheet names
CATEGORY_SHEET_MAP = {
    'Герои':       ('Герои с тегами',    None),   # (sheet_name, header_row)
    'Места':       ('место с тегами',    None),
    'Действия':    ('действие',          1),       # first row is header row
    'Эмоции':      ('Эмоции с тегом',   None),
    'Ощущения':    ('ощущения с тегом', None),
    'Атмосфера':   ('Атмосфера с тегом',None),
    'Жанры':       ('Жанр с тегом',     None),
}

CATEGORY_NAMES = list(CATEGORY_SHEET_MAP.keys())

EMOJI_MAP = {
    'Герои':     '🧑',
    'Места':     '🏠',
    'Действия':  '⚡',
    'Эмоции':    '😊',
    'Ощущения':  '🔥',
    'Атмосфера': '🌫️',
    'Жанры':     '📚',
}

# Пригодность values in the Excel file use Russian labels
AUDIENCE_LABELS = {
    'писатель':   '✍️ Писатель/поэт',
    'художник':   '🎨 Художник/дизайнер',
    'сценарист':  '🎬 Сценарист',
}

db = {}
user_data = {}


def load_db():
    db_path = os.path.join(os.path.dirname(__file__), 'database.xlsx')
    if not os.path.exists(db_path):
        logging.warning("database.xlsx not found — bot will run without data")
        return
    for cat, (sheet, header) in CATEGORY_SHEET_MAP.items():
        try:
            kwargs = {'sheet_name': sheet}
            if header is not None:
                kwargs['header'] = header
            df = pd.read_excel(db_path, **kwargs)
            db[cat] = df
            logging.info(f"Loaded '{cat}' from sheet '{sheet}' ({len(df)} rows)")
        except Exception as e:
            logging.warning(f"Could not load sheet '{sheet}': {e}")


load_db()


def get_user(user_id: int) -> dict:
    if user_id not in user_data:
        user_data[user_id] = {
            'audience': [],
            'complexity': 2,
            'categories': list(CATEGORY_NAMES),
            'favorites': [],
            'task_counter': 0,
        }
    return user_data[user_id]


# ── Keyboards ────────────────────────────────────────────────────────────────

def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎲 Новое задание", callback_data="new_task")],
        [InlineKeyboardButton(text="⭐ Избранное", callback_data="favorites")],
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="settings")],
    ])


def settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎯 Аудитория", callback_data="set_audience")],
        [InlineKeyboardButton(text="📊 Сложность", callback_data="set_complexity")],
        [InlineKeyboardButton(text="📂 Категории", callback_data="set_categories")],
        [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")],
    ])


def audience_keyboard(selected: list) -> InlineKeyboardMarkup:
    rows = []
    for key, label in AUDIENCE_LABELS.items():
        mark = "✅" if key in selected else "☐"
        rows.append([InlineKeyboardButton(text=f"{mark} {label}", callback_data=f"aud_{key}")])
    rows.append([
        InlineKeyboardButton(text="✅ Готово", callback_data="aud_done"),
        InlineKeyboardButton(text="🔙 Назад", callback_data="settings"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def complexity_keyboard(current: int) -> InlineKeyboardMarkup:
    levels = [
        (1, "1️⃣ Легко (до 3 категорий)"),
        (2, "2️⃣ Средне (Герои + до 4)"),
        (3, "3️⃣ Сложно (Жанр + Атмосфера)"),
    ]
    rows = []
    for lvl, label in levels:
        mark = "✅ " if lvl == current else ""
        rows.append([InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"complexity_{lvl}")])
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def categories_keyboard(selected: list) -> InlineKeyboardMarkup:
    rows = []
    for cat in CATEGORY_NAMES:
        mark = "✅" if cat in selected else "☐"
        rows.append([InlineKeyboardButton(text=f"{mark} {cat}", callback_data=f"cat_{cat}")])
    rows.append([
        InlineKeyboardButton(text="✅ Готово", callback_data="cat_done"),
        InlineKeyboardButton(text="🔙 Назад", callback_data="settings"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def task_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐ В избранное", callback_data=f"fav_add_{task_id}"),
            InlineKeyboardButton(text="🎲 Ещё", callback_data="new_task"),
        ],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="main_menu")],
    ])


def favorites_keyboard(favorites: list) -> InlineKeyboardMarkup:
    rows = []
    for i, fav in enumerate(favorites):
        rows.append([InlineKeyboardButton(text=f"📌 Задание #{fav['num']}", callback_data=f"fav_view_{i}")])
    rows.append([InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Task generation ───────────────────────────────────────────────────────────

def generate_task(user_id: int) -> tuple[str, dict]:
    u = get_user(user_id)
    u['task_counter'] += 1
    task_num = u['task_counter']
    complexity = u['complexity']
    audience = u['audience']       # list of Russian keys: 'писатель', 'художник', 'сценарист'
    categories = list(u['categories'])

    if complexity == 1:
        max_cats = 3
    elif complexity == 2:
        if 'Герои' not in categories:
            categories.insert(0, 'Герои')
        max_cats = 4
    else:
        if 'Жанры' not in categories:
            categories.append('Жанры')
        if 'Атмосфера' not in categories:
            categories.append('Атмосфера')
        max_cats = len(categories)

    result = {}
    for cat in categories[:max_cats]:
        if cat not in db or db[cat].empty:
            continue
        df = db[cat].copy()

        # Filter by audience: Пригодность contains audience key OR "все"
        if audience and 'Пригодность' in df.columns:
            aud_pattern = '|'.join(audience) + '|все'
            mask = df['Пригодность'].astype(str).str.lower().str.contains(
                aud_pattern, na=False
            )
            filtered = df[mask]
            if not filtered.empty:
                df = filtered

        # Filter by complexity
        if 'Сложность' in df.columns:
            try:
                filtered = df[pd.to_numeric(df['Сложность'], errors='coerce') <= complexity]
                if not filtered.empty:
                    df = filtered
            except Exception:
                pass

        if df.empty:
            continue

        col = 'Запись' if 'Запись' in df.columns else df.columns[0]
        result[cat] = random.choice(df[col].dropna().tolist())

    lines = [f"🎨 *Задание №{task_num}*\n"]
    for cat, item in result.items():
        lines.append(f"{EMOJI_MAP.get(cat, '📄')} *{cat}:* {item}")

    if not result:
        lines.append("_(нет данных — проверьте database.xlsx)_")

    text = "\n".join(lines)
    return text, {'num': task_num, 'text': text, 'items': result}


# ── Handlers ──────────────────────────────────────────────────────────────────

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "🎨 *Творческий Генератор*\n\n"
        "Создавай уникальные задания для письма, рисования и сценария\\!\n\n"
        "Выбери действие:",
        reply_markup=main_keyboard(),
        parse_mode="MarkdownV2",
    )


@dp.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: types.CallbackQuery):
    await callback.message.edit_text(
        "🎨 *Творческий Генератор*\n\nВыбери действие:",
        reply_markup=main_keyboard(),
        parse_mode="MarkdownV2",
    )
    await callback.answer()


@dp.callback_query(F.data == "new_task")
async def cb_new_task(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text, task_data = generate_task(user_id)
    u = get_user(user_id)
    u['last_task'] = task_data
    await callback.message.edit_text(
        text,
        reply_markup=task_keyboard(task_data['num']),
        parse_mode="Markdown",
    )
    await callback.answer()


# ── Favorites ─────────────────────────────────────────────────────────────────

@dp.callback_query(F.data.startswith("fav_add_"))
async def cb_fav_add(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    u = get_user(user_id)
    last = u.get('last_task')
    if last and last not in u['favorites']:
        u['favorites'].append(last)
        await callback.answer("⭐ Добавлено в избранное!")
    else:
        await callback.answer("Уже в избранном или задание не найдено.")


@dp.callback_query(F.data == "favorites")
async def cb_favorites(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    favs = u['favorites']
    if not favs:
        await callback.message.edit_text(
            "⭐ *Избранное пусто*\n\nГенерируй задания и сохраняй понравившиеся\\!",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
            ]),
            parse_mode="MarkdownV2",
        )
    else:
        await callback.message.edit_text(
            f"⭐ *Избранное* ({len(favs)} заданий):",
            reply_markup=favorites_keyboard(favs),
            parse_mode="MarkdownV2",
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("fav_view_"))
async def cb_fav_view(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    idx = int(callback.data.split("_")[-1])
    favs = u['favorites']
    if idx >= len(favs):
        await callback.answer("Задание не найдено.")
        return
    fav = favs[idx]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Удалить", callback_data=f"fav_del_{idx}")],
        [InlineKeyboardButton(text="🔙 Избранное", callback_data="favorites")],
    ])
    await callback.message.edit_text(fav['text'], reply_markup=kb, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data.startswith("fav_del_"))
async def cb_fav_del(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    idx = int(callback.data.split("_")[-1])
    if idx < len(u['favorites']):
        u['favorites'].pop(idx)
        await callback.answer("Удалено из избранного.")
    await callback.message.edit_text(
        f"⭐ *Избранное* ({len(u['favorites'])} заданий):",
        reply_markup=favorites_keyboard(u['favorites']) if u['favorites'] else InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
        ]),
        parse_mode="MarkdownV2",
    )


# ── Settings ──────────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "settings")
async def cb_settings(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    complexity_label = {1: "Легко", 2: "Средне", 3: "Сложно"}.get(u['complexity'], "—")
    audience_label = ", ".join(AUDIENCE_LABELS.get(a, a) for a in u['audience']) or "Все"
    await callback.message.edit_text(
        f"⚙️ *Настройки*\n\n"
        f"🎯 Аудитория: {audience_label}\n"
        f"📊 Сложность: {complexity_label}\n"
        f"📂 Категорий выбрано: {len(u['categories'])}",
        reply_markup=settings_keyboard(),
        parse_mode="MarkdownV2",
    )
    await callback.answer()


# Audience
@dp.callback_query(F.data == "set_audience")
async def cb_set_audience(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await callback.message.edit_text(
        "🎯 *Аудитория*\n\nВыбери для кого создаются задания:",
        reply_markup=audience_keyboard(u['audience']),
        parse_mode="MarkdownV2",
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("aud_") & ~F.data.in_(["aud_done"]))
async def cb_aud_toggle(callback: types.CallbackQuery):
    key = callback.data[4:]
    u = get_user(callback.from_user.id)
    if key in u['audience']:
        u['audience'].remove(key)
    else:
        u['audience'].append(key)
    await callback.message.edit_reply_markup(reply_markup=audience_keyboard(u['audience']))
    await callback.answer()


@dp.callback_query(F.data == "aud_done")
async def cb_aud_done(callback: types.CallbackQuery):
    await cb_settings(callback)


# Complexity
@dp.callback_query(F.data == "set_complexity")
async def cb_set_complexity(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await callback.message.edit_text(
        "📊 *Сложность заданий*\n\nВыбери уровень:",
        reply_markup=complexity_keyboard(u['complexity']),
        parse_mode="MarkdownV2",
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("complexity_"))
async def cb_complexity_set(callback: types.CallbackQuery):
    lvl = int(callback.data.split("_")[-1])
    u = get_user(callback.from_user.id)
    u['complexity'] = lvl
    await callback.message.edit_reply_markup(reply_markup=complexity_keyboard(lvl))
    await callback.answer(f"Сложность установлена: {lvl}")


# Categories
@dp.callback_query(F.data == "set_categories")
async def cb_set_categories(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await callback.message.edit_text(
        "📂 *Категории*\n\nВыбери какие категории использовать:",
        reply_markup=categories_keyboard(u['categories']),
        parse_mode="MarkdownV2",
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("cat_") & ~F.data.in_(["cat_done"]))
async def cb_cat_toggle(callback: types.CallbackQuery):
    cat = callback.data[4:]
    u = get_user(callback.from_user.id)
    if cat in u['categories']:
        if len(u['categories']) > 1:
            u['categories'].remove(cat)
        else:
            await callback.answer("Нужна хотя бы одна категория!")
            return
    else:
        u['categories'].append(cat)
    await callback.message.edit_reply_markup(reply_markup=categories_keyboard(u['categories']))
    await callback.answer()


@dp.callback_query(F.data == "cat_done")
async def cb_cat_done(callback: types.CallbackQuery):
    await cb_settings(callback)


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    logging.info("Starting bot...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
