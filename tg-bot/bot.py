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

ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID")

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# ── Database config ───────────────────────────────────────────────────────────

CATEGORY_SHEET_MAP = {
    'Герои':      ('Герои с тегами',     None),
    'Места':      ('место с тегами',     None),
    'Действия':   ('действие',           1),
    'Эмоции':     ('Эмоции с тегом',    None),
    'Ощущения':   ('ощущения с тегом',  None),
    'Атмосфера':  ('Атмосфера с тегом', None),
    'Жанры':      ('Жанр с тегом',      None),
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

ROLES = [
    ('писатель',  '✍️ Писатель, поэт'),
    ('сценарист', '🎬 Сценарист'),
    ('художник',  '🎨 Художник, иллюстратор'),
]
ROLE_DISPLAY = {key: label for key, label in ROLES}

COMPLEXITY_LABELS = {1: '1 — лёгкий', 2: '2 — средний', 3: '3 — тяжёлый'}

db = {}
user_data = {}


# ── FSM States ────────────────────────────────────────────────────────────────

class Onboarding(StatesGroup):
    role = State()
    complexity = State()

class Feedback(StatesGroup):
    waiting = State()


# ── DB loading ────────────────────────────────────────────────────────────────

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
            logging.info(f"Loaded '{cat}' from '{sheet}' ({len(df)} rows)")
        except Exception as e:
            logging.warning(f"Could not load sheet '{sheet}': {e}")

load_db()


# ── User data ─────────────────────────────────────────────────────────────────

def get_user(user_id: int) -> dict:
    if user_id not in user_data:
        user_data[user_id] = {
            'role': None,
            'complexity': None,
            'categories': list(CATEGORY_NAMES),
            'favorites': [],
            'task_counter': 0,
            'last_task': None,
        }
    return user_data[user_id]

def is_onboarded(user_id: int) -> bool:
    u = get_user(user_id)
    return u['role'] is not None and u['complexity'] is not None


# ── Keyboards ─────────────────────────────────────────────────────────────────

def role_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"ob_role_{key}")]
        for key, label in ROLES
    ])

def complexity_onboard_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"ob_complexity_{lvl}")]
        for lvl, label in COMPLEXITY_LABELS.items()
    ])

def returning_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎲 Новое задание",              callback_data="new_task")],
        [InlineKeyboardButton(text="🔄 Сменить роль",              callback_data="change_role")],
        [InlineKeyboardButton(text="📊 Изменить уровень сложности", callback_data="change_complexity")],
        [InlineKeyboardButton(text="⭐ Избранное",                  callback_data="favorites")],
        [InlineKeyboardButton(text="💬 Оставить отзыв",             callback_data="feedback")],
    ])

def after_task_keyboard(task_num: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐ В избранное", callback_data=f"fav_add_{task_num}"),
            InlineKeyboardButton(text="🎲 Ещё",         callback_data="new_task"),
        ],
        [InlineKeyboardButton(text="🏠 Главное меню",   callback_data="main_menu")],
    ])

def favorites_keyboard(favorites: list) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"📌 Задание #{fav['num']}", callback_data=f"fav_view_{i}")]
        for i, fav in enumerate(favorites)
    ]
    rows.append([InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def change_complexity_keyboard(current: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{'✅ ' if lvl == current else ''}{label}",
            callback_data=f"set_complexity_{lvl}"
        )]
        for lvl, label in COMPLEXITY_LABELS.items()
    ]
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def change_role_keyboard(current: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"{'✅ ' if key == current else ''}{label}",
            callback_data=f"set_role_{key}"
        )]
        for key, label in ROLES
    ]
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Task generation ───────────────────────────────────────────────────────────

def generate_task(user_id: int) -> tuple[str, dict]:
    u = get_user(user_id)
    u['task_counter'] += 1
    task_num = u['task_counter']
    complexity = u['complexity'] or 2
    audience = [u['role']] if u['role'] else []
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

        if audience and 'Пригодность' in df.columns:
            pattern = '|'.join(audience) + '|все'
            mask = df['Пригодность'].astype(str).str.lower().str.contains(pattern, na=False)
            if mask.any():
                df = df[mask]

        if 'Сложность' in df.columns:
            try:
                filt = df[pd.to_numeric(df['Сложность'], errors='coerce') <= complexity]
                if not filt.empty:
                    df = filt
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


# ── Helper: show main menu text ───────────────────────────────────────────────

async def show_main_menu(target, user_id: int):
    u = get_user(user_id)
    role_label = ROLE_DISPLAY.get(u['role'], u['role'] or "—")
    complexity_label = COMPLEXITY_LABELS.get(u['complexity'], str(u['complexity']))
    count = u['task_counter']
    text = (
        f"С возвращением, {role_label}!\n\n"
        f"Уровень сложности твоих заданий: *{complexity_label}*\n"
        f"Всего ты сгенерировал *{count}* творческих спринтов.\n\n"
        f"Что будем делать сегодня?"
    )
    if isinstance(target, types.Message):
        await target.answer(text, reply_markup=returning_keyboard(), parse_mode="Markdown")
    else:
        await target.message.edit_text(text, reply_markup=returning_keyboard(), parse_mode="Markdown")
        await target.answer()


# ── /start ────────────────────────────────────────────────────────────────────

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id

    if is_onboarded(user_id):
        await show_main_menu(message, user_id)
    else:
        await state.set_state(Onboarding.role)
        await message.answer(
            "🎨 *Творческий Генератор*\n\n"
            "Создавай уникальные задания для письма, рисования и сценария!\n\n"
            "Выбери свою роль для творчества:",
            reply_markup=role_keyboard(),
            parse_mode="Markdown",
        )


# ── Onboarding ────────────────────────────────────────────────────────────────

@dp.callback_query(Onboarding.role, F.data.startswith("ob_role_"))
async def ob_role(callback: types.CallbackQuery, state: FSMContext):
    role = callback.data[len("ob_role_"):]
    await state.update_data(role=role)
    await state.set_state(Onboarding.complexity)
    await callback.message.edit_text(
        "Прекрасно, творец! Выбери уровень сложности заданий:",
        reply_markup=complexity_onboard_keyboard(),
    )
    await callback.answer()


@dp.callback_query(Onboarding.complexity, F.data.startswith("ob_complexity_"))
async def ob_complexity(callback: types.CallbackQuery, state: FSMContext):
    lvl = int(callback.data[len("ob_complexity_"):])
    data = await state.get_data()
    u = get_user(callback.from_user.id)
    u['role'] = data.get('role')
    u['complexity'] = lvl
    await state.clear()
    await callback.message.edit_text(
        "Отлично! Теперь я готов раскачать твою фантазию. 🚀",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Новое задание", callback_data="new_task")]
        ]),
    )
    await callback.answer()


# ── Main menu ─────────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await show_main_menu(callback, callback.from_user.id)


# ── New task ──────────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "new_task")
async def cb_new_task(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    text, task_data = generate_task(user_id)
    u = get_user(user_id)
    u['last_task'] = task_data
    await callback.message.edit_text(
        text,
        reply_markup=after_task_keyboard(task_data['num']),
        parse_mode="Markdown",
    )
    await callback.answer()


# ── Change role ───────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "change_role")
async def cb_change_role(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await callback.message.edit_text(
        "Выбери свою роль:",
        reply_markup=change_role_keyboard(u['role'] or ''),
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("set_role_"))
async def cb_set_role(callback: types.CallbackQuery):
    role = callback.data[len("set_role_"):]
    u = get_user(callback.from_user.id)
    u['role'] = role
    label = ROLE_DISPLAY.get(role, role)
    await callback.answer(f"Роль: {label}")
    await show_main_menu(callback, callback.from_user.id)


# ── Change complexity ─────────────────────────────────────────────────────────

@dp.callback_query(F.data == "change_complexity")
async def cb_change_complexity(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await callback.message.edit_text(
        "Выбери уровень сложности:",
        reply_markup=change_complexity_keyboard(u['complexity'] or 2),
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("set_complexity_"))
async def cb_set_complexity(callback: types.CallbackQuery):
    lvl = int(callback.data[len("set_complexity_"):])
    u = get_user(callback.from_user.id)
    u['complexity'] = lvl
    await callback.answer(f"Сложность: {COMPLEXITY_LABELS[lvl]}")
    await show_main_menu(callback, callback.from_user.id)


# ── Favorites ─────────────────────────────────────────────────────────────────

@dp.callback_query(F.data.startswith("fav_add_"))
async def cb_fav_add(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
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
            "⭐ *Избранное пусто*\n\nГенерируй задания и сохраняй понравившиеся!",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
            ]),
            parse_mode="Markdown",
        )
    else:
        await callback.message.edit_text(
            f"⭐ *Избранное* — {len(favs)} заданий:",
            reply_markup=favorites_keyboard(favs),
            parse_mode="Markdown",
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
    favs = u['favorites']
    if favs:
        await callback.message.edit_text(
            f"⭐ *Избранное* — {len(favs)} заданий:",
            reply_markup=favorites_keyboard(favs),
            parse_mode="Markdown",
        )
    else:
        await callback.message.edit_text(
            "⭐ *Избранное пусто*\n\nГенерируй задания и сохраняй понравившиеся!",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
            ]),
            parse_mode="Markdown",
        )


# ── Feedback ──────────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "feedback")
async def cb_feedback_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(Feedback.waiting)
    await callback.message.edit_text(
        "💬 *Обратная связь*\n\n"
        "Напиши свой отзыв или пожелание — я передам его автору бота.\n\n"
        "Просто отправь сообщение:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="feedback_cancel")]
        ]),
        parse_mode="Markdown",
    )
    await callback.answer()

@dp.callback_query(F.data == "feedback_cancel")
async def cb_feedback_cancel(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await show_main_menu(callback, callback.from_user.id)

@dp.message(Feedback.waiting)
async def cb_feedback_receive(message: types.Message, state: FSMContext):
    await state.clear()
    user = message.from_user
    user_info = f"@{user.username}" if user.username else f"{user.full_name} (id: {user.id})"

    if ADMIN_CHAT_ID:
        try:
            await bot.send_message(
                chat_id=int(ADMIN_CHAT_ID),
                text=(
                    f"💬 *Новый отзыв*\n\n"
                    f"От: {user_info}\n"
                    f"ID: `{user.id}`\n\n"
                    f"{message.text}"
                ),
                parse_mode="Markdown",
            )
        except Exception as e:
            logging.error(f"Failed to forward feedback: {e}")

    await message.answer(
        "Спасибо за отзыв! 🙏 Я передал его автору бота.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏠 Главное меню", callback_data="main_menu")]
        ]),
    )


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    logging.info("Starting bot...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
