"""Shared definitions for slash suggestions, dispatch and help."""

from aiogram.types import BotCommand, BotCommandScopeChat, MenuButtonCommands

PUBLIC = {
    "start": ("home", "Главное меню"),
    "price": ("price:TON", "Условия уведомлений и лимиты цены"),
    "lowest": ("lowest:TON:0", "Самые дешёвые подарки"),
    "drops": ("drops", "Последние снижения цен"),
    "upgrades": ("upgrades", "Апгрейды по коллекциям"),
    "history": ("history", "История уведомлений"),
    "collections": ("cat", "Все коллекции и поиск"),
    "favorites": ("fav", "Избранные коллекции"),
    "scanner": ("scanner", "Состояние сканера"),
    "settings": ("settings", "Звук, тихие часы и сводки"),
    "help": ("help", "Как пользоваться ботом"),
}
ADMIN = {
    "admin": ("admin", "Управление сканером"),
    "health": ("health", "Проверить подключение"),
    "stats": ("stats", "Статистика сканера"),
    "logs": ("logs", "Последние ошибки"),
    "pause": ("pause", "Остановить сканер для всех"),
    "resume": ("resume", "Возобновить сканирование для всех"),
}


def route(text):
    if not text.startswith("/"):
        return "input"
    command = text.split()[0].partition("@")[0][1:].lower()
    return (PUBLIC | ADMIN).get(command, ("help", ""))[0]


def suggestions(admin):
    entries = PUBLIC | ADMIN if admin else PUBLIC
    return [BotCommand(command=name, description=hint) for name, (_, hint) in entries.items()]


async def publish(bot, uid, admin):
    scope = BotCommandScopeChat(chat_id=uid)
    commands = suggestions(admin)
    for lang in ("", "ru"):
        current = await bot.get_my_commands(scope=scope, language_code=lang)
        # Objects returned by aiogram carry a private bot binding.
        if [(x.command, x.description) for x in current] != [
            (x.command, x.description) for x in commands
        ]:
            await bot.set_my_commands(commands, scope=scope, language_code=lang)
    if not isinstance(await bot.get_chat_menu_button(chat_id=uid), MenuButtonCommands):
        await bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonCommands())
