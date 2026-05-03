import asyncio
import logging
import random
import os
import json
import pandas as pd
from collections import defaultdict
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

# Mandatory categories per complexity level
MANDATORY = {
    1: [],
    2: ['Герои'],
    3: ['Жанры', 'Атмосфера'],
}

# Max total categories per level
MAX_CATS = {1: 3, 2: 4, 3: len(CATEGORY_NAMES)}

ROLES = [
    ('писатель',  '✍️ Писатель, поэт'),
    ('сценарист', '🎬 Сценарист'),
    ('художник',  '🎨 Художник, иллюстратор'),
]
ROLE_DISPLAY = {key: label for key, label in ROLES}

COMPLEXITY_LABELS = {1: '1 — лёгкий', 2: '2 — средний', 3: '3 — тяжёлый'}

ROLE_GENITIVE = {
    'писатель':  'писателя или поэта',
    'сценарист': 'сценариста',
    'художник':  'художника, иллюстратора или дизайнера',
}

COMPLEXITY_WORD = {1: 'первый — лёгкий', 2: 'второй — средний', 3: 'третий — тяжёлый'}

db = {}
user_data = {}

# ── Ratings storage ───────────────────────────────────────────────────────────
# task_ratings[task_key] = {'likes': 0, 'dislikes': 0, 'text': '', 'items': {}}
task_ratings: dict = {}
# user_votes[user_id][task_key] = 'like' | 'dislike'
user_votes: dict = defaultdict(dict)


# ── FSM States ────────────────────────────────────────────────────────────────

class Onboarding(StatesGroup):
    role = State()
    complexity = State()

class CategorySelect(StatesGroup):
    selecting = State()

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


# ── Persistence ───────────────────────────────────────────────────────────────

DATA_PATH = os.path.join(os.path.dirname(__file__), 'data.json')

def save_data():
    try:
        payload = {
            'user_data': {str(k): v for k, v in user_data.items()},
            'task_ratings': task_ratings,
            'user_votes': {str(k): v for k, v in user_votes.items()},
        }
        with open(DATA_PATH, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Failed to save data: {e}")

def load_data():
    if not os.path.exists(DATA_PATH):
        return
    try:
        with open(DATA_PATH, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        for k, v in payload.get('user_data', {}).items():
            user_data[int(k)] = v
        task_ratings.update(payload.get('task_ratings', {}))
        for k, v in payload.get('user_votes', {}).items():
            user_votes[int(k)] = v
        logging.info(f"Loaded saved data: {len(user_data)} users, {len(task_ratings)} tasks")
    except Exception as e:
        logging.error(f"Failed to load data: {e}")

load_data()


# ── User data ─────────────────────────────────────────────────────────────────

def get_user(user_id: int) -> dict:
    if user_id not in user_data:
        user_data[user_id] = {
            'role': None,
            'complexity': None,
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
        [InlineKeyboardButton(text="🎲 Новое задание",               callback_data="new_task")],
        [InlineKeyboardButton(text="🔄 Сменить роль",               callback_data="change_role")],
        [InlineKeyboardButton(text="📊 Изменить уровень сложности",  callback_data="change_complexity")],
        [InlineKeyboardButton(text="⭐ Избранное",                   callback_data="favorites")],
        [InlineKeyboardButton(text="💬 Оставить отзыв",             callback_data="feedback")],
        [InlineKeyboardButton(text="📋 Правила бота",               callback_data="bot_rules")],
    ])

def category_select_keyboard(complexity: int, selected: list) -> InlineKeyboardMarkup:
    mandatory = MANDATORY[complexity]
    max_cats = MAX_CATS[complexity]
    optional_selected = len([c for c in selected if c not in mandatory])
    max_optional = max_cats - len(mandatory)

    rows = []
    for cat in CATEGORY_NAMES:
        if cat in mandatory:
            rows.append([InlineKeyboardButton(
                text=f"🔒 {cat}",
                callback_data="cat_mandatory"
            )])
        elif cat in selected:
            rows.append([InlineKeyboardButton(
                text=f"✅ {cat}",
                callback_data=f"catsel_{cat}"
            )])
        else:
            # Show as disabled if max reached
            if optional_selected >= max_optional:
                rows.append([InlineKeyboardButton(
                    text=f"☐ {cat}",
                    callback_data="cat_max_reached"
                )])
            else:
                rows.append([InlineKeyboardButton(
                    text=f"☐ {cat}",
                    callback_data=f"catsel_{cat}"
                )])

    total = len(selected)
    hint = f"{total}/{max_cats}"
    rows.append([InlineKeyboardButton(
        text=f"✨ Сгенерировать ({hint})",
        callback_data="do_generate"
    )])
    rows.append([InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def after_task_keyboard(task_key: str, task_num: int, user_vote: str | None = None) -> InlineKeyboardMarkup:
    like_text    = "👍✅" if user_vote == 'like'    else "👍"
    dislike_text = "👎✅" if user_vote == 'dislike' else "👎"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=like_text,    callback_data=f"rate_like_{task_key}"),
            InlineKeyboardButton(text=dislike_text, callback_data=f"rate_dislike_{task_key}"),
            InlineKeyboardButton(text="⭐ Сохранить", callback_data=f"fav_add_{task_num}"),
        ],
        [
            InlineKeyboardButton(text="🎲 Ещё",       callback_data="new_task"),
            InlineKeyboardButton(text="🏠 Меню",      callback_data="main_menu"),
        ],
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

def generate_task(user_id: int, categories: list) -> tuple[str, dict]:
    u = get_user(user_id)
    u['task_counter'] += 1
    task_num = u['task_counter']
    complexity = u['complexity'] or 2
    audience = [u['role']] if u['role'] else []

    result = {}
    for cat in categories:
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
    task_key = f"{user_id}:{task_num}"
    task_data = {'num': task_num, 'key': task_key, 'text': text, 'items': result}

    # Register in global ratings
    task_ratings[task_key] = {'likes': 0, 'dislikes': 0, 'text': text, 'items': result}
    save_data()

    return text, task_data


# ── Helper: send new message, remove old keyboard ────────────────────────────

async def send_new(callback: types.CallbackQuery, text: str, reply_markup=None, parse_mode: str | None = None):
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    await callback.answer()


# ── Helper: show main menu ────────────────────────────────────────────────────

async def show_main_menu(target, user_id: int):
    u = get_user(user_id)
    role_gen = ROLE_GENITIVE.get(u['role'], u['role'] or "—")
    complexity_word = COMPLEXITY_WORD.get(u['complexity'], str(u['complexity']))
    count = u['task_counter']
    text = (
        f"С возвращением!\n\n"
        f"Я помню, что ты выбрал(а): роль *{role_gen}*, уровень сложности *{complexity_word}*.\n"
        f"Всего ты сгенерировал(а) *{count}* творческих спринтов.\n\n"
        f"Что делаем дальше?"
    )
    if isinstance(target, types.Message):
        await target.answer(text, reply_markup=returning_keyboard(), parse_mode="Markdown")
    else:
        await send_new(target, text, reply_markup=returning_keyboard(), parse_mode="Markdown")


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
            "Привет! Я бот для творческих спринтов.\n\n"
            "Я собираю задания из случайных слов, чтобы помогать тебе придумывать тексты, сцены, иллюстрации и идеи.\n\n"
            "*Как я работаю:*\n"
            "1. Выбери, для кого нужны задания: писатель или поэт, сценарист, художник, иллюстратор или дизайнер.\n"
            "2. Выбери один из трёх уровней сложности.\n"
            "3. Нажми «Новое задание» и выбери категории, из которых я соберу для тебя творческое ТЗ.\n\n"
            "❗️ *Важно:*\n"
            "• В лёгком уровне доступны простые комбинации.\n"
            "• В среднем уровне обязательны герои и предметы.\n"
            "• В тяжёлом уровне обязательны жанр и атмосфера.\n"
            "• Ты можешь сохранять лучшие задания в избранное и ставить спринтам лайки или дизлайки.\n\n"
            "Начнём? Выбери свою роль:",
            reply_markup=role_keyboard(),
            parse_mode="Markdown",
        )


# ── Onboarding ────────────────────────────────────────────────────────────────

@dp.callback_query(Onboarding.role, F.data.startswith("ob_role_"))
async def ob_role(callback: types.CallbackQuery, state: FSMContext):
    role = callback.data[len("ob_role_"):]
    await state.update_data(role=role)
    await state.set_state(Onboarding.complexity)
    await send_new(callback, "Прекрасно, творец! Выбери уровень сложности заданий:", reply_markup=complexity_onboard_keyboard())

@dp.callback_query(Onboarding.complexity, F.data.startswith("ob_complexity_"))
async def ob_complexity(callback: types.CallbackQuery, state: FSMContext):
    lvl = int(callback.data[len("ob_complexity_"):])
    data = await state.get_data()
    u = get_user(callback.from_user.id)
    u['role'] = data.get('role')
    u['complexity'] = lvl
    await state.clear()
    save_data()
    await send_new(
        callback,
        "Отлично! Теперь я готов раскачать твою фантазию. 🚀",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Новое задание", callback_data="new_task")]
        ]),
    )


# ── Main menu ─────────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await show_main_menu(callback, callback.from_user.id)


# ── Bot rules ─────────────────────────────────────────────────────────────────

RULES_TEXT = (
    "📋 *Правила работы бота*\n\n"
    "• Ты сам выбираешь роль и уровень сложности.\n"
    "• Уровень 1 — до 3 категорий.\n"
    "• Уровень 2 — герои и предметы обязательны, всего до 4 категорий.\n"
    "• Уровень 3 — обязательны жанр и атмосфера, можно выбрать все категории.\n"
    "• Бот выдаёт задание после выбора категорий в формате несвязанных комбинаций слов, "
    "только чтобы направить твою фантазию по заданному курсу.\n"
    "• После генерации можно поставить лайк, дизлайк, сохранить в избранное или собрать новое задание.\n"
    "• В избранном можно хранить лучшие задания и добавлять к ним комментарии.\n"
    "• Отзывы приходят только владельцу бота. Статистика заданий тоже доступна только ему."
)

@dp.callback_query(F.data == "bot_rules")
async def cb_bot_rules(callback: types.CallbackQuery):
    await send_new(
        callback, RULES_TEXT,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
        ]),
        parse_mode="Markdown",
    )


# ── New task → Category selection ─────────────────────────────────────────────

@dp.callback_query(F.data == "new_task")
async def cb_new_task(callback: types.CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    u = get_user(user_id)
    complexity = u['complexity'] or 2
    mandatory = MANDATORY[complexity]
    max_cats = MAX_CATS[complexity]

    # Start with mandatory pre-selected
    selected = list(mandatory)
    await state.set_state(CategorySelect.selecting)
    await state.update_data(selected=selected)

    mandatory_text = f" (обязательно: {', '.join(mandatory)})" if mandatory else ""
    max_text = f"до {max_cats}" if max_cats < len(CATEGORY_NAMES) else "любые"
    await send_new(
        callback,
        f"📂 *Выбери категории для задания*\n\n"
        f"Уровень {complexity}{mandatory_text}\n"
        f"Можно выбрать {max_text} категорий.\n\n"
        f"🔒 — обязательная  ✅ — выбрана  ☐ — не выбрана",
        reply_markup=category_select_keyboard(complexity, selected),
        parse_mode="Markdown",
    )


@dp.callback_query(CategorySelect.selecting, F.data == "cat_mandatory")
async def cb_cat_mandatory(callback: types.CallbackQuery):
    await callback.answer("Эта категория обязательна и не может быть снята.", show_alert=False)

@dp.callback_query(CategorySelect.selecting, F.data == "cat_max_reached")
async def cb_cat_max_reached(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    u = get_user(callback.from_user.id)
    complexity = u['complexity'] or 2
    max_cats = MAX_CATS[complexity]
    await callback.answer(f"Максимум {max_cats} категорий. Сними одну, чтобы добавить другую.", show_alert=True)

@dp.callback_query(CategorySelect.selecting, F.data.startswith("catsel_"))
async def cb_cat_toggle(callback: types.CallbackQuery, state: FSMContext):
    cat = callback.data[len("catsel_"):]
    data = await state.get_data()
    u = get_user(callback.from_user.id)
    complexity = u['complexity'] or 2
    mandatory = MANDATORY[complexity]
    max_cats = MAX_CATS[complexity]
    selected: list = list(data.get('selected', mandatory))

    if cat in selected:
        # Only remove if not mandatory
        if cat not in mandatory:
            selected.remove(cat)
    else:
        if len(selected) < max_cats:
            selected.append(cat)
        else:
            await callback.answer(f"Максимум {max_cats} категорий!", show_alert=True)
            return

    await state.update_data(selected=selected)
    await callback.message.edit_reply_markup(
        reply_markup=category_select_keyboard(complexity, selected)
    )
    await callback.answer()

@dp.callback_query(CategorySelect.selecting, F.data == "do_generate")
async def cb_cat_confirm(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    selected: list = data.get('selected', [])
    user_id = callback.from_user.id
    u = get_user(user_id)
    complexity = u['complexity'] or 2
    mandatory = MANDATORY[complexity]

    if not selected:
        await callback.answer("Выбери хотя бы одну категорию!", show_alert=True)
        return

    # Check mandatory
    for m in mandatory:
        if m not in selected:
            await callback.answer(f"Категория «{m}» обязательна!", show_alert=True)
            return

    await state.clear()
    text, task_data = generate_task(user_id, selected)
    u['last_task'] = task_data
    task_key = task_data['key']

    await send_new(
        callback, text,
        reply_markup=after_task_keyboard(task_key, task_data['num']),
        parse_mode="Markdown",
    )


# ── Ratings ───────────────────────────────────────────────────────────────────

@dp.callback_query(F.data.startswith("rate_like_") | F.data.startswith("rate_dislike_"))
async def cb_rate(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    data = callback.data

    if data.startswith("rate_like_"):
        vote = 'like'
        task_key = data[len("rate_like_"):]
    else:
        vote = 'dislike'
        task_key = data[len("rate_dislike_"):]

    if task_key not in task_ratings:
        await callback.answer("Задание не найдено.", show_alert=False)
        return

    existing = user_votes[user_id].get(task_key)

    if existing == vote:
        # Remove vote
        user_votes[user_id].pop(task_key)
        task_ratings[task_key]['likes' if vote == 'like' else 'dislikes'] -= 1
        await callback.answer("Оценка снята.")
    elif existing:
        # Switch vote
        task_ratings[task_key]['likes' if existing == 'like' else 'dislikes'] -= 1
        task_ratings[task_key]['likes' if vote == 'like' else 'dislikes'] += 1
        user_votes[user_id][task_key] = vote
        await callback.answer("👍 Нравится!" if vote == 'like' else "👎 Не нравится")
    else:
        # New vote
        task_ratings[task_key]['likes' if vote == 'like' else 'dislikes'] += 1
        user_votes[user_id][task_key] = vote
        await callback.answer("👍 Нравится!" if vote == 'like' else "👎 Не нравится")

    # Find task_num from key
    try:
        task_num = int(task_key.split(":")[1])
    except Exception:
        task_num = 0

    save_data()
    current_vote = user_votes[user_id].get(task_key)
    await callback.message.edit_reply_markup(
        reply_markup=after_task_keyboard(task_key, task_num, current_vote)
    )


# ── /stats (admin only) ───────────────────────────────────────────────────────

@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    if ADMIN_CHAT_ID and str(message.from_user.id) != str(ADMIN_CHAT_ID):
        return

    total_users = len(user_data)
    total_tasks = sum(u['task_counter'] for u in user_data.values())
    total_likes = sum(r['likes'] for r in task_ratings.values())
    total_dislikes = sum(r['dislikes'] for r in task_ratings.values())

    # Top liked tasks
    rated = [(k, v) for k, v in task_ratings.items() if v['likes'] > 0]
    top = sorted(rated, key=lambda x: x[1]['likes'], reverse=True)[:5]

    # Category stats from liked tasks
    cat_likes: dict = defaultdict(int)
    for _, r in task_ratings.items():
        if r['likes'] > 0:
            for cat in r.get('items', {}):
                cat_likes[cat] += r['likes']

    lines = [
        "📊 *Статистика бота*\n",
        f"👤 Пользователей: *{total_users}*",
        f"🎲 Заданий сгенерировано: *{total_tasks}*",
        f"👍 Лайков: *{total_likes}*",
        f"👎 Дизлайков: *{total_dislikes}*",
    ]

    if cat_likes:
        lines.append("\n🏆 *Популярные категории (по лайкам):*")
        for cat, cnt in sorted(cat_likes.items(), key=lambda x: -x[1]):
            lines.append(f"  {EMOJI_MAP.get(cat, '📄')} {cat}: {cnt}")

    if top:
        lines.append("\n⭐ *Топ заданий по лайкам:*")
        for key, r in top:
            preview = r['text'][:80].replace('\n', ' ')
            lines.append(f"  👍{r['likes']} — {preview}…")

    await message.answer("\n".join(lines), parse_mode="Markdown")


# ── Change role ───────────────────────────────────────────────────────────────

@dp.callback_query(F.data == "change_role")
async def cb_change_role(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await send_new(callback, "Выбери свою роль:", reply_markup=change_role_keyboard(u['role'] or ''))

@dp.callback_query(F.data.startswith("set_role_"))
async def cb_set_role(callback: types.CallbackQuery):
    role = callback.data[len("set_role_"):]
    u = get_user(callback.from_user.id)
    u['role'] = role
    save_data()
    await callback.answer(f"Роль: {ROLE_DISPLAY.get(role, role)}")
    await show_main_menu(callback, callback.from_user.id)


# ── Change complexity ─────────────────────────────────────────────────────────

@dp.callback_query(F.data == "change_complexity")
async def cb_change_complexity(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    await send_new(callback, "Выбери уровень сложности:", reply_markup=change_complexity_keyboard(u['complexity'] or 2))

@dp.callback_query(F.data.startswith("set_complexity_"))
async def cb_set_complexity(callback: types.CallbackQuery):
    lvl = int(callback.data[len("set_complexity_"):])
    u = get_user(callback.from_user.id)
    u['complexity'] = lvl
    save_data()
    await callback.answer(f"Сложность: {COMPLEXITY_LABELS[lvl]}")
    await show_main_menu(callback, callback.from_user.id)


# ── Favorites ─────────────────────────────────────────────────────────────────

@dp.callback_query(F.data.startswith("fav_add_"))
async def cb_fav_add(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    last = u.get('last_task')
    if last and last not in u['favorites']:
        u['favorites'].append(last)
        save_data()
        await callback.answer("⭐ Добавлено в избранное!")
    else:
        await callback.answer("Уже в избранном или задание не найдено.")

@dp.callback_query(F.data == "favorites")
async def cb_favorites(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    favs = u['favorites']
    if not favs:
        await send_new(
            callback,
            "⭐ *Избранное пусто*\n\nГенерируй задания и сохраняй понравившиеся!",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")]
            ]),
            parse_mode="Markdown",
        )
    else:
        await send_new(
            callback,
            f"⭐ *Избранное* — {len(favs)} заданий:",
            reply_markup=favorites_keyboard(favs),
            parse_mode="Markdown",
        )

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
    await send_new(callback, fav['text'], reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data.startswith("fav_del_"))
async def cb_fav_del(callback: types.CallbackQuery):
    u = get_user(callback.from_user.id)
    idx = int(callback.data.split("_")[-1])
    if idx < len(u['favorites']):
        u['favorites'].pop(idx)
        save_data()
        await callback.answer("Удалено из избранного.")
    favs = u['favorites']
    if favs:
        await send_new(
            callback,
            f"⭐ *Избранное* — {len(favs)} заданий:",
            reply_markup=favorites_keyboard(favs),
            parse_mode="Markdown",
        )
    else:
        await send_new(
            callback,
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
    await send_new(
        callback,
        "💬 *Обратная связь*\n\n"
        "Напиши свой отзыв или пожелание — я передам его автору бота.\n\n"
        "Просто отправь сообщение:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="feedback_cancel")]
        ]),
        parse_mode="Markdown",
    )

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
