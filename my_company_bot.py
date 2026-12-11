import json
import logging
import os
import threading
from datetime import datetime

import gspread
from dotenv import load_dotenv
from flask import Flask
from google.oauth2.service_account import Credentials
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
import storage

load_dotenv()

# ==============================
# 🔌 FLASK SERVER FOR RENDER HEALTH
# ==============================
app = Flask(__name__)

@app.route('/')
def home():
    return "OK", 200

@app.route('/health')
def health():
    return "Bot is alive", 200

def run_flask():
    port = int(os.environ.get('PORT', 10000))
    app.run(host='0.0.0.0', port=port, use_reloader=False)

logger = logging.getLogger(__name__)

USERS_SHEET = None
TESTS_SHEET = None


def start_health_server():
    """Start the HTTP endpoints used by the hosting health check."""
    thread = threading.Thread(
        target=run_flask,
        name="health-server",
        daemon=True,
    )
    thread.start()

# ==============================
# 📊 GOOGLE SHEETS INTEGRATION
# ==============================
def init_google_sheets():
    """Инициализация Google Таблиц"""
    try:
        scope = [
            "https://spreadsheets.google.com/feeds",
            "https://www.googleapis.com/auth/drive"
        ]
        
        json_key = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
        if not json_key:
            logger.info("Google Sheets отключены: GOOGLE_SERVICE_ACCOUNT_JSON не задан")
            return None, None
        
        try:
            credentials_dict = json.loads(json_key)
        except json.JSONDecodeError as e:
            logger.error(f"❌ Ошибка парсинга JSON: {e}")
            return None, None
        
        credentials = Credentials.from_service_account_info(credentials_dict, scopes=scope)
        client = gspread.authorize(credentials)
        
        sheet_url = os.getenv("GOOGLE_SHEET_URL")
        if not sheet_url:
            logger.info("Google Sheets отключены: GOOGLE_SHEET_URL не задан")
            return None, None
        
        # Открываем таблицу
        spreadsheet = client.open_by_url(sheet_url)
        logger.info(f"✅ Таблица открыта: {spreadsheet.title}")
        
        # Получаем или создаем листы
        users_sheet = get_or_create_worksheet(spreadsheet, "Пользователи", 
                                            ["user_id", "username", "fio", "city", "register_date", "last_activity"])
        
        tests_sheet = get_or_create_worksheet(spreadsheet, "Тесты",
                                            ["user_id", "fio", "test_name", "score", "max_score", "pass_date", "answers"])
        
        if users_sheet and tests_sheet:
            logger.info("✅ Все листы готовы к работе!")
            return users_sheet, tests_sheet
        else:
            logger.error("❌ Не удалось инициализировать листы")
            return None, None
        
    except Exception as e:
        logger.error(f"❌ Критическая ошибка инициализации Google Таблиц: {e}")
        return None, None

def get_or_create_worksheet(spreadsheet, sheet_name, headers):
    """Получает или создает лист с заголовками"""
    try:
        try:
            worksheet = spreadsheet.worksheet(sheet_name)
            logger.info(f"✅ Лист '{sheet_name}' найден")
            
            # Проверяем есть ли заголовки
            existing_headers = worksheet.row_values(1)
            if not existing_headers:
                worksheet.append_row(headers)
                logger.info(f"✅ Добавлены заголовки в лист '{sheet_name}'")
                
        except gspread.WorksheetNotFound:
            logger.info(f"📄 Создаем лист '{sheet_name}'")
            worksheet = spreadsheet.add_worksheet(title=sheet_name, rows="1000", cols=str(len(headers)))
            worksheet.append_row(headers)
            logger.info(f"✅ Лист '{sheet_name}' создан с заголовками")
        
        return worksheet
        
    except Exception as e:
        logger.error(f"❌ Ошибка работы с листом '{sheet_name}': {e}")
        return None

# ==============================
# 🧠 USER STATE & TESTS
# ==============================
USER_STATE = {}
TESTS = {
    "test_order": {
        "title": "Тест: Приём заказа",
        "questions": [
            {
                "question": "Что нужно сделать первым при приёме заказа?",
                "options": [
                    "Поприветствовать клиента по имени",
                    "Сразу запросить оплату",
                    "Уточнить адрес доставки",
                    "Открыть CRM-систему"
                ],
                "correct": 0
            },
            {
                "question": "Как правильно подтвердить заказ клиенту?",
                "options": [
                    "Отправить SMS или email с деталями",
                    "Позвонить и устно подтвердить",
                    "Ничего не делать — клиент сам разберётся",
                    "Отправить сообщение в WhatsApp"
                ],
                "correct": 0
            }
        ]
    },
    "test_shipping": {
        "title": "Тест: Отгрузка товара",
        "questions": [
            {
                "question": "Что проверить перед отгрузкой?",
                "options": [
                    "Оплату в системе",
                    "Цвет упаковки",
                    "Погоду на улице",
                    "Наличие кофе у сотрудника"
                ],
                "correct": 0
            }
        ]
    }
}

# ==============================
# 🎯 COMMAND HANDLERS
# ==============================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    USER_STATE.pop(user_id, None)
    user_state = get_user_state(user_id)

    if is_user_registered(user_id):
        storage.touch_user(user_id)
        await show_main_menu(update, context)
        if "test" in USER_STATE[user_id]:
            await send_test_question(update, context, user_id)
    else:
        if user_state.get("state") == "awaiting_city":
            await update.message.reply_text("Продолжим регистрацию. Введите город вашего ПВЗ:")
        else:
            USER_STATE[user_id] = {"state": "awaiting_fio"}
            storage.save_user_progress(user_id, USER_STATE[user_id])
            await update.message.reply_text("👋 Добро пожаловать!\nПожалуйста, введите ваше ФИО:")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "🆘 *Доступные команды:*\n"
        "/start — начать регистрацию или вернуться в меню\n"
        "/help — помощь\n"
        "/about — о боте\n\n"
        "Сначала необходимо зарегистрироваться (ФИО, город ПВЗ)."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    about_text = (
        "🎓 *Бот обучения партнёров ПВЗ*\n"
        "Интерактивная платформа для обучения и тестирования сотрудников пунктов выдачи заказов.\n\n"
        "© 2025 Команда разработки"
    )
    keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    if update.message:
        await update.message.reply_text(about_text, parse_mode="Markdown", reply_markup=reply_markup)
    else:
        await update.callback_query.edit_message_text(about_text, parse_mode="Markdown", reply_markup=reply_markup)

# ==============================
# 📝 TEXT HANDLER (for FIO and City)
# ==============================
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    text = update.message.text.strip()
    user_state = get_user_state(user_id)

    if not user_state.get("state"):
        await update.message.reply_text("Пожалуйста, начните с команды /start")
        return

    state = user_state.get("state")

    if state == "awaiting_fio":
        user_state["fio"] = text
        user_state["state"] = "awaiting_city"
        storage.save_user_progress(user_id, user_state)
        await update.message.reply_text(f"Спасибо, {text}!\nТеперь введите город вашего ПВЗ:")

    elif state == "awaiting_city":
        user_state["city"] = text
        user_state["username"] = user.username or "unknown"
        user_state["state"] = "registered"
        storage.save_user(user_id, user_state["username"], user_state["fio"], text)
        storage.save_user_progress(user_id, user_state)
        save_user_to_sheet(user_id, user_state)

        await update.message.reply_text(
            f"✅ Регистрация завершена!\n\n"
            f"ФИО: {user_state['fio']}\n"
            f"Город ПВЗ: {text}\n\n"
            "Теперь вы можете приступить к обучению!"
        )
        await show_main_menu(update, context)

# ==============================
# 🖱️ CALLBACK HANDLER (Buttons)
# ==============================
async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    user_id = user.id
    get_user_state(user_id)

    # Проверка регистрации
    if not is_user_registered(user_id) and query.data not in ['back_to_main']:
        await query.edit_message_text("Пожалуйста, сначала зарегистрируйтесь через /start")
        return

    # 📚 Меню обучения
    if query.data == 'menu_training':
        keyboard = [
            [InlineKeyboardButton("📦 Приём заказа", callback_data='material_order')],
            [InlineKeyboardButton("🚚 Отгрузка товара", callback_data='material_shipping')],
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text("📚 *Выберите обучающий материал:*", reply_markup=reply_markup, parse_mode="Markdown")

    # 📥 Материал: Приём заказа
    elif query.data == 'material_order':
        text = (
            "📦 *Материал: Приём заказа*\n\n"
            "*Текстовый мануал:*\n"
            "1️⃣ Всегда начинайте с приветствия по имени клиента.\n"
            "2️⃣ Уточните артикул и количество товара.\n"
            "3️⃣ Согласуйте способ доставки и сроки.\n"
            "4️⃣ Создайте заказ в CRM-системе.\n"
            "5️⃣ Отправьте клиенту подтверждение (SMS/email).\n\n"
            "Видео-инструкция пока не добавлена."
        )
        keyboard = [
            [InlineKeyboardButton("✅ Пройти тест", callback_data='start_test_order')],
            [InlineKeyboardButton("🔙 Назад к материалам", callback_data='menu_training')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=reply_markup)

    # 📤 Материал: Отгрузка товара
    elif query.data == 'material_shipping':
        text = (
            "🚚 *Материал: Отгрузка товара*\n\n"
            "*Текстовый мануал:*\n"
            "1️⃣ Проверьте статус оплаты в системе.\n"
            "2️⃣ Скомплектуйте заказ на складе.\n"
            "3️⃣ Передайте посылку службе доставки.\n"
            "4️⃣ Отсканируйте трек-номер и внесите в систему.\n"
            "5️⃣ Уведомите клиента о передаче заказа.\n\n"
            "Видео-инструкция пока не добавлена."
        )
        keyboard = [
            [InlineKeyboardButton("✅ Пройти тест", callback_data='start_test_shipping')],
            [InlineKeyboardButton("🔙 Назад к материалам", callback_data='menu_training')],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=reply_markup)

    # 🧠 Начать тест
    elif query.data.startswith('start_test_'):
        test_key = query.data.replace('start_test_', '')
        if test_key in TESTS:
            USER_STATE[user_id]['test'] = {
                'key': test_key,
                'current_question': 0,
                'score': 0,
                'answers': []
            }
            storage.save_user_progress(user_id, USER_STATE[user_id])
            await send_test_question(update, context, user_id)

    # 📝 Ответ на вопрос теста
    elif query.data.startswith("answer:"):
        parts = query.data.split(":")
        if len(parts) != 4:
            return

        _, test_key, question_number, answer_number = parts
        try:
            question_index = int(question_number)
            answer_index = int(answer_number)
        except ValueError:
            return

        user_state = USER_STATE.get(user_id, {})
        user_test = user_state.get("test")
        if test_key not in TESTS or not user_test or user_test.get("key") != test_key:
            return
        if question_index != user_test.get("current_question"):
            return

        questions = TESTS[test_key]["questions"]
        if question_index < 0 or question_index >= len(questions):
            return

        question = questions[question_index]
        if answer_index < 0 or answer_index >= len(question["options"]):
            return

        is_correct = answer_index == question["correct"]
        user_test["answers"].append(is_correct)
        if is_correct:
            user_test["score"] += 1

        user_test["current_question"] += 1
        storage.save_user_progress(user_id, user_state)
        if user_test["current_question"] < len(questions):
            await send_test_question(update, context, user_id)
        else:
            await show_test_result(update, context, user_id)

    # ℹ️ О боте
    elif query.data == 'about':
        await about(update, context)

    # 🔙 Назад в главное меню
    elif query.data == 'back_to_main':
        await show_main_menu(update, context)

# ==============================
# 🎥 TEST FUNCTIONS
# ==============================
async def send_test_question(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int):
    """Отправляет текущий вопрос теста"""
    if user_id not in USER_STATE or 'test' not in USER_STATE[user_id]:
        return
    
    user_test = USER_STATE[user_id]['test']
    test_key = user_test['key']
    q_index = user_test['current_question']
    
    if q_index >= len(TESTS[test_key]['questions']):
        await show_test_result(update, context, user_id)
        return
    
    question_data = TESTS[test_key]['questions'][q_index]
    
    keyboard = []
    for i, option in enumerate(question_data['options']):
        callback_data = f"answer:{test_key}:{q_index}:{i}"
        keyboard.append([InlineKeyboardButton(option, callback_data=callback_data)])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    text = f"📝 *Вопрос {q_index + 1} из {len(TESTS[test_key]['questions'])}:*\n\n{question_data['question']}"
    
    # Отправляем новый вопрос как новое сообщение
    await context.bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown", reply_markup=reply_markup)

async def show_test_result(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int):
    """Показывает результат теста"""
    if user_id not in USER_STATE or 'test' not in USER_STATE[user_id]:
        return
    
    user_test = USER_STATE[user_id]['test']
    test_key = user_test['key']
    total_questions = len(TESTS[test_key]['questions'])
    score = user_test['score']
    
    completed_state = dict(USER_STATE[user_id])
    completed_state.pop('test', None)
    completed_state['state'] = 'registered'
    storage.complete_test(
        user_id=user_id,
        test_key=test_key,
        test_name=TESTS[test_key]['title'],
        score=score,
        max_score=total_questions,
        answers=user_test['answers'],
        state=completed_state,
    )
    USER_STATE[user_id] = completed_state

    # Сохраняем дополнительную копию результата в Google Таблице.
    if 'fio' in completed_state:
        save_test_result_to_sheet(
            user_id=user_id,
            fio=completed_state['fio'],
            test_name=TESTS[test_key]['title'],
            score=score,
            max_score=total_questions,
            answers=user_test['answers']
        )
    
    text = (
        f"🎉 *Тест завершён!*\n\n"
        f"Тест: {TESTS[test_key]['title']}\n"
        f"Результат: {score} из {total_questions}\n\n"
    )
    
    if score == total_questions:
        text += "🌟 Отлично! Вы прекрасно справились!"
    elif score >= total_questions * 0.7:
        text += "👍 Хорошо! Почти всё правильно."
    else:
        text += "📚 Нужно повторить материал."
    
    keyboard = [
        [InlineKeyboardButton("📚 Вернуться к материалам", callback_data='menu_training')],
        [InlineKeyboardButton("🏠 В главное меню", callback_data='back_to_main')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await context.bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown", reply_markup=reply_markup)

# ==============================
# 🖥️ MAIN MENU & UTILS
# ==============================
async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает главное меню"""
    keyboard = [
        [InlineKeyboardButton("📚 Обучение", callback_data='menu_training')],
        [InlineKeyboardButton("ℹ️ О боте", callback_data='about')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    text = "👋 Добро пожаловать в бот обучения партнёров ПВЗ!"
    
    if update.message:
        await update.message.reply_text(text, reply_markup=reply_markup)
    elif update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=reply_markup)

def is_user_registered(user_id: int) -> bool:
    """Check SQLite first and import a legacy Google Sheets profile if needed."""
    if storage.is_user_registered(user_id):
        return True

    if USERS_SHEET:
        try:
            cell = USERS_SHEET.find(str(user_id), in_column=1)
            if cell is None:
                return False

            row = USERS_SHEET.row_values(cell.row)
            if len(row) < 4:
                logger.warning("Пропускаю неполную запись пользователя из Google Sheets")
                return False

            user_data = {
                "state": "registered",
                "username": row[1] or "unknown",
                "fio": row[2],
                "city": row[3],
            }
            storage.save_user(user_id, user_data["username"], user_data["fio"], user_data["city"])
            storage.save_user_progress(user_id, user_data)
            USER_STATE[user_id] = user_data
            logger.info("Импортировал профиль пользователя из Google Sheets в SQLite")
            return True
        except Exception as e:
            logger.error(f"Ошибка импорта пользователя из Google Sheets: {e}")
    return False


def get_user_state(user_id: int) -> dict:
    """Load a user's saved registration or in-progress test state."""
    if user_id not in USER_STATE:
        state = storage.load_user_progress(user_id)
        if state is None:
            user = storage.get_user(user_id)
            state = (
                {
                    "state": "registered",
                    "username": user["username"],
                    "fio": user["full_name"],
                    "city": user["city"],
                }
                if user
                else {}
            )
        USER_STATE[user_id] = state
    return USER_STATE[user_id]

def save_user_to_sheet(user_id: int, user_data: dict) -> bool:
    """Сохраняет пользователя в Google Таблицу"""
    if not USERS_SHEET:
        logger.debug("Google Sheets отключены; профиль сохранён в SQLite")
        return False
    
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        # Логируем что пытаемся сохранить
        logger.info(f"📝 Сохраняем пользователя {user_id}: {user_data.get('fio', '')}")
        
        USERS_SHEET.append_row([
            str(user_id),
            user_data.get("username", ""),
            user_data.get("fio", ""),
            user_data.get("city", ""),
            now,
            now
        ])
        logger.info(f"✅ Пользователь {user_id} успешно сохранён в Google Таблицу")
        return True
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения пользователя {user_id}: {e}")
        return False

def save_test_result_to_sheet(user_id: int, fio: str, test_name: str, score: int, max_score: int, answers: list) -> bool:
    """Сохраняет результат теста в Google Таблицу"""
    if not TESTS_SHEET:
        logger.debug("Google Sheets отключены; результат сохранён в SQLite")
        return False
    
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        TESTS_SHEET.append_row([
            str(user_id),
            fio,
            test_name,
            str(score),
            str(max_score),
            now,
            str(answers)
        ])
        logger.info(f"✅ Результат теста для {user_id} сохранён")
        return True
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения результата теста: {e}")
        return False

# ==============================
# APPLICATION ENTRY POINT
# ==============================
def main():
    global USERS_SHEET, TESTS_SHEET

    logging.basicConfig(
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        level=logging.INFO,
    )

    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Переменная BOT_TOKEN не задана. Укажите её в .env или окружении.")

    storage.initialize_database()
    start_health_server()
    USERS_SHEET, TESTS_SHEET = init_google_sheets()

    if USERS_SHEET and TESTS_SHEET:
        logger.info("SQLite настроена; Google Sheets включены как дополнительное хранилище")
    else:
        logger.info("SQLite настроена; Google Sheets отключены")

    application = Application.builder().token(token).build()

    # Обработчики
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("about", about))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    application.add_handler(CallbackQueryHandler(button))

    # Обработчик ошибок
    async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        logger.error("Ошибка обработки update", exc_info=context.error)

    application.add_error_handler(error_handler)
    logger.info("Бот запущен")

    try:
        application.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )
    except Exception:
        logger.exception("Бот остановился из-за необработанной ошибки")
        raise

if __name__ == "__main__":
    main()
