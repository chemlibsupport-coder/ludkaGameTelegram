"""Centralized inline keyboards for the Telegram admin UI."""
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from bot.db.models import Giveaway

def b(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)

def main_menu(owner: bool = False,can_manage: bool = True) -> InlineKeyboardMarkup:
    rows=[
        [b("🎁 Все розыгрыши","list:all:0")]+([b("➕ Создать","create")] if can_manage else []),
        [b("▶️ Активные","list:active:0"),b("⏸ Приостановленные","list:paused:0")],
        [b("🏆 Завершённые","list:finished:0"),b("👥 Участники","participants:0")],
    ]
    rows.append([b("📊 Статистика","stats"),b("⚙️ Настройки","settings")] if can_manage else [b("⚙️ Настройки","settings")])
    if owner:
        rows.append([b("🛡 Администраторы","admins"),b("📋 Журнал","logs:0")])
    rows += [[b("🔎 Поиск участника","search"),b("❓ Помощь","help")],
             [b("🔄 Обновить","home")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def back(to: str = "home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[b("⬅️ Назад",to),b("⌂ Главное меню","home")]])

def mode_picker() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [b("🎰 777","wiz:mode:777"),b("🔁 Перебив","wiz:mode:perebiv")],
        [b("Отмена","wiz:cancel")],
    ])

def wizard_preview() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [b("✅ Создать черновик","wiz:save")],
        [b("↩️ Отмена","wiz:cancel")],
    ])

def status_icon(status: str) -> str:
    return {"draft":"📝","active":"🟢","paused":"🟡","finished":"🏁","cancelled":"⚪"}.get(status,"•")

def giveaway_list(items: list[Giveaway], page: int, total: int, bucket: str) -> InlineKeyboardMarkup:
    rows=[[b(f"{status_icon(g.status)} #{g.id} · {g.name[:30]}",f"g:{g.id}")] for g in items]
    nav=[]
    if page: nav.append(b("←",f"list:{bucket}:{page-1}"))
    if (page+1)*8 < total: nav.append(b("→",f"list:{bucket}:{page+1}"))
    if nav: rows.append(nav)
    rows.append([b("⌂ Главное меню","home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def giveaway_actions(g: Giveaway) -> InlineKeyboardMarkup:
    rows=[]
    if g.status=="draft":
        rows += [[b("▶️ Запустить",f"act:start:{g.id}"),b("⚙️ Настройки",f"act:settings:{g.id}")],
                 [b("🗑 Удалить",f"confirm:delete:{g.id}")]]
    elif g.status=="active":
        rows += [[b("⏸ Пауза",f"act:pause:{g.id}"),b("⏹ Завершить",f"confirm:finish:{g.id}")],
                 [b("⚙️ Настройки",f"act:settings:{g.id}")]]
    elif g.status=="paused":
        rows += [[b("▶️ Продолжить",f"act:resume:{g.id}"),b("⏹ Завершить",f"confirm:finish:{g.id}")],
                 [b("⚙️ Настройки",f"act:settings:{g.id}")]]
    else:
        rows += [[b("📊 Статистика",f"act:stats:{g.id}"),b("📜 История",f"act:history:{g.id}")],
                 [b("🗑 Удалить",f"confirm:delete:{g.id}")]]
    rows += [[b("👥 Участники",f"act:people:{g.id}"),b("🚫 Исключения",f"act:exclusions:{g.id}")],
             [b("⬅️ К списку","list:all:0"),b("⌂ Главное меню","home")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def confirm(action: str, giveaway_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [b("✅ Подтвердить",f"yes:{action}:{giveaway_id}")],
        [b("↩️ Отмена",f"g:{giveaway_id}")],
    ])

def slot_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎰 Скопировать слот",copy_text=CopyTextButton(text="🎰"))
    ]])
