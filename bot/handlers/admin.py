"""Private inline admin panel and the complete giveaway wizard."""
import html
import logging
from aiogram import F,Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest,TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery,Message,InlineKeyboardButton,InlineKeyboardMarkup
from sqlalchemy import func,select,delete,or_
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.db.models import GroupBinding,Giveaway,Participant,Exclusion,Admin,AuditLog,GameEvent,NotificationOutbox
from bot.keyboards import main_menu,back,giveaway_list,giveaway_actions,confirm,mode_picker,wizard_preview,b
from bot.middleware import DatabaseMiddleware
from bot.security import Role,PermissionDenied,get_role,require_role,may_exclude
from bot.services import giveaways
from bot.services.audit import record
from bot.states import CreateGiveaway,EditGiveaway,AddAdmin,AddExclusion,SearchParticipant

logger=logging.getLogger(__name__)
router=Router(name="admin_panel")
PAGE=8


def _cancel_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[b("Отмена","wiz:cancel")]])

async def _guard(callback: CallbackQuery,session: AsyncSession,minimum: Role=Role.MODERATOR) -> bool:
    if callback.message is None or callback.message.chat.type!=ChatType.PRIVATE:
        await callback.answer("Панель доступна в личных сообщениях бота.",show_alert=True);return False
    try:
        await require_role(session,callback.from_user.id,minimum)
        return True
    except PermissionDenied:
        await callback.answer("Недостаточно прав.",show_alert=True);return False

async def _edit(callback: CallbackQuery,text: str,markup: InlineKeyboardMarkup) -> None:
    try:
        await callback.message.edit_text(text,reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            await callback.message.answer(text,reply_markup=markup)

async def _home_text(session: AsyncSession) -> str:
    binding=await session.get(GroupBinding,1)
    if binding and binding.group_id:
        group=f"{html.escape(binding.group_title or 'Telegram-группа')} · <code>{binding.group_id}</code>"
        status="✅ права администратора есть" if binding.bot_is_admin else "⚠️ бот потерял права администратора"
    elif binding and binding.bind_pending:
        group="Ожидается добавление бота в группу"
        status="⏳ привязка ожидает подтверждения"
    else:
        group="Не привязана"
        status="Нажмите «Настройки», чтобы привязать группу."
    total=int(await session.scalar(select(func.count()).select_from(Giveaway)) or 0)
    active=int(await session.scalar(select(func.count()).select_from(Giveaway).where(Giveaway.status=="active")) or 0)
    paused=int(await session.scalar(select(func.count()).select_from(Giveaway).where(Giveaway.status=="paused")) or 0)
    return (f"⭐ <b>Ludka — управление розыгрышами</b>\n\n"
            f"Группа: {group}\n{status}\n\n"
            f"Всего розыгрышей: <b>{total}</b> · Активных: <b>{active}</b> · На паузе: <b>{paused}</b>\n\n"
            "Выберите раздел:")

@router.message(CommandStart())
async def start_panel(message: Message,session: AsyncSession,state: FSMContext) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    await state.clear()
    role=await get_role(session,message.from_user.id)
    if role is None:
        await message.answer("У вас нет доступа к панели управления Ludka.")
        return
    if role==Role.OWNER and await session.get(GroupBinding,1) is None:
        session.add(GroupBinding(id=1))
        await session.commit()
    await message.answer(await _home_text(session),reply_markup=main_menu(role==Role.OWNER,role>=Role.ADMIN))

@router.callback_query(F.data=="home")
async def home(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session): return
    await state.clear()
    await _edit(callback,await _home_text(session),main_menu(callback.from_user.id==settings.owner_id, await get_role(session,callback.from_user.id)>=Role.ADMIN))
    await callback.answer()

@router.callback_query(F.data.startswith("list:"))
async def list_games(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try:
        _,bucket,raw_page=callback.data.split(":")
        page=max(0,int(raw_page))
        if bucket not in {"all","active","paused","finished","draft"}: raise ValueError
    except (ValueError,AttributeError):
        await callback.answer("Некорректный запрос.",show_alert=True);return
    query=select(Giveaway)
    count=select(func.count()).select_from(Giveaway)
    if bucket!="all":
        query=query.where(Giveaway.status==bucket)
        count=count.where(Giveaway.status==bucket)
    total=int(await session.scalar(count) or 0)
    items=list((await session.execute(query.order_by(Giveaway.created_at.desc())
                 .offset(page*PAGE).limit(PAGE))).scalars().all())
    title={"all":"Все розыгрыши","active":"Активные","paused":"Приостановленные",
           "finished":"Завершённые","draft":"Черновики"}[bucket]
    text=f"🎁 <b>{title}</b> · {total}\n\n"+("Выберите розыгрыш:" if items else "В этом разделе пока пусто.")
    await _edit(callback,text,giveaway_list(items,page,total,bucket))
    await callback.answer()

@router.callback_query(F.data.startswith("g:"))
async def open_game(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: game=await session.get(Giveaway,int(callback.data.split(":",1)[1]))
    except ValueError: game=None
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    participants=int(await session.scalar(select(func.count()).select_from(Participant)
        .where(Participant.giveaway_id==game.id)) or 0)
    status={"draft":"Черновик","active":"Активен","paused":"Приостановлен",
            "finished":"Завершён","cancelled":"Отменён"}.get(game.status,game.status)
    deadline=game.timer_deadline_at.strftime("%d.%m.%Y %H:%M:%S UTC") if game.timer_deadline_at else "не установлен"
    text=(f"🎁 <b>{html.escape(game.name)}</b> · #{game.id}\n\n"
          f"Режим: <b>{'777' if game.mode=='777' else 'Перебив'}</b>\n"
          f"Статус: <b>{status}</b>\nПриз: {html.escape(game.prize)}\n"
          f"Участников: <b>{participants}</b>\nТаймер до: {deadline}")
    if game.description: text+=f"\n\n{html.escape(game.description)}"
    if game.winner_id: text+=f"\n\n🏆 Победитель: {html.escape(game.winner_label or str(game.winner_id))}"
    await _edit(callback,text,giveaway_actions(game));await callback.answer()

# ---- Creation wizard ----
@router.callback_query(F.data=="create")
async def create_start(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    await state.clear();await state.set_state(CreateGiveaway.name)
    await callback.message.answer("➕ <b>Создание розыгрыша · шаг 1/8</b>\nВведите название (1–100 символов).\nДля отмены нажмите кнопку ниже.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b("Отмена","wiz:cancel")]]))
    await callback.answer()

@router.message(CreateGiveaway.name)
async def wizard_name(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    name=(message.text or "").strip()
    if not 1<=len(name)<=100:
        await message.answer("Название должно содержать от 1 до 100 символов. Повторите ввод.");return
    await state.update_data(name=name);await state.set_state(CreateGiveaway.description)
    await message.answer("Шаг 2/8. Введите описание или отправьте «-», чтобы пропустить.",reply_markup=_cancel_markup())

@router.message(CreateGiveaway.description)
async def wizard_description(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    value=(message.text or "").strip()
    if len(value)>1500:
        await message.answer("Описание слишком длинное (максимум 1500 символов).");return
    await state.update_data(description="" if value=="-" else value)
    await state.set_state(CreateGiveaway.timer)
    await message.answer("Шаг 3/8. Выберите режим:",reply_markup=mode_picker())

@router.callback_query(F.data.startswith("wiz:mode:"))
async def wizard_mode(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    current=await state.get_state()
    if current!=CreateGiveaway.timer.state:
        await callback.answer("Сначала укажите название и описание.",show_alert=True);return
    mode=callback.data.rsplit(":",1)[1]
    if mode not in {"777","perebiv"}:
        await callback.answer("Неизвестный режим.",show_alert=True);return
    await state.update_data(mode=mode)
    prompt=("Шаг 4/8. Укажите продолжительность розыгрыша в секундах. "
            "Для 777 отправьте 0, чтобы отключить автозавершение."
            if mode=="777" else "Шаг 4/8. Укажите таймер «Перебива» в секундах (1–86400).")
    await callback.message.answer(prompt,reply_markup=_cancel_markup())
    await callback.answer()

@router.message(CreateGiveaway.timer)
async def wizard_timer(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    data=await state.get_data()
    try: value=int((message.text or "").strip())
    except ValueError:
        await message.answer("Нужно целое число секунд. Повторите ввод.");return
    mode=data.get("mode")
    if mode=="777":
        if value!=0 and not 1<=value<=86400:
            await message.answer("Для 777 введите 0 или число от 1 до 86400.");return
        value=None if value==0 else value
    elif mode=="perebiv":
        if not 1<=value<=86400:
            await message.answer("Для «Перебива» нужно число от 1 до 86400 секунд.");return
    else:
        await message.answer("Сначала выберите режим через кнопку.");return
    await state.update_data(timer_seconds=value,admins_participate=True,initial_exclusions=[],
                            auto_finish=bool(mode=="777" and value),notifications_enabled=True)
    await state.set_state(CreateGiveaway.participation)
    await message.answer("Шаг 5/8. Настройте допуск участников. По умолчанию администраторам группы разрешено участвовать.",
        reply_markup=_wizard_participation_markup(True))

def _wizard_participation_markup(enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [b(("✅ Администраторы участвуют" if enabled else "🚫 Администраторы не участвуют"),"wiz:admins:toggle")],
        [b("➕ Добавить ID исключений","wiz:exclude:add")],
        [b("Далее →","wiz:next")],
        [b("Отмена","wiz:cancel")]])

def _wizard_extras_markup(data: dict) -> InlineKeyboardMarkup:
    rows=[]
    if data.get("mode")=="777":
        enabled=bool(data.get("auto_finish"))
        rows.append([b(("✅ Автозавершение" if enabled else "⏹ Без автозавершения"),"wiz:auto:toggle")])
    notifications=bool(data.get("notifications_enabled",True))
    rows.append([b(("🔔 Уведомления включены" if notifications else "🔕 Уведомления выключены"),"wiz:notify:toggle")])
    rows.append([b("Далее →","wiz:next:prize")])
    rows.append([b("Отмена","wiz:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data=="wiz:admins:toggle")
async def wizard_toggle_admins(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    if await state.get_state()!=CreateGiveaway.participation.state:
        await callback.answer("Сначала завершите предыдущий шаг.",show_alert=True);return
    data=await state.get_data()
    enabled=not bool(data.get("admins_participate",True))
    await state.update_data(admins_participate=enabled)
    await callback.message.edit_reply_markup(reply_markup=_wizard_participation_markup(enabled))
    await callback.answer("Настройка обновлена")

@router.callback_query(F.data=="wiz:exclude:add")
async def wizard_exclusion_prompt(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    if await state.get_state()!=CreateGiveaway.participation.state:
        await callback.answer("Сначала завершите предыдущий шаг.",show_alert=True);return
    await state.set_state(CreateGiveaway.exclusions)
    await callback.message.answer("Отправьте Telegram ID для исключения через запятую (до 100 ID). Если исключения не нужны, отправьте -.",reply_markup=_cancel_markup())
    await callback.answer()

@router.message(CreateGiveaway.exclusions)
async def wizard_exclusions(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    raw=(message.text or "").strip()
    if raw=="-":
        ids=[]
    else:
        try:
            ids=[int(part.strip()) for part in raw.split(",") if part.strip()]
            if not ids or len(ids)>100 or any(uid<=0 for uid in ids) or len(set(ids))!=len(ids):
                raise ValueError
        except ValueError:
            await message.answer("Укажите до 100 уникальных положительных Telegram ID через запятую или отправьте -.")
            return
    await state.update_data(initial_exclusions=ids)
    await state.set_state(CreateGiveaway.participation)
    data=await state.get_data()
    await message.answer(f"Исключений добавлено: {len(ids)}.\nНастройки допуска:",
        reply_markup=_wizard_participation_markup(bool(data.get("admins_participate",True))))

@router.callback_query(F.data=="wiz:next")
async def wizard_to_extras(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    if await state.get_state()!=CreateGiveaway.participation.state:
        await callback.answer("Сначала завершите настройки участников.",show_alert=True);return
    await state.set_state(CreateGiveaway.extras)
    data=await state.get_data()
    await callback.message.answer("Шаг 6/8. Дополнительные параметры розыгрыша:",
        reply_markup=_wizard_extras_markup(data))
    await callback.answer()

@router.callback_query(F.data.in_({"wiz:auto:toggle","wiz:notify:toggle"}))
async def wizard_toggle_extras(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    if await state.get_state()!=CreateGiveaway.extras.state:
        await callback.answer("Сначала перейдите к дополнительным параметрам.",show_alert=True);return
    data=await state.get_data()
    field="auto_finish" if callback.data=="wiz:auto:toggle" else "notifications_enabled"
    if field=="auto_finish" and data.get("mode")!="777":
        await callback.answer("Автозавершение по длительности доступно в режиме 777.",show_alert=True);return
    current=data.get(field,field=="notifications_enabled")
    await state.update_data(**{field:not bool(current)})
    updated=await state.get_data()
    await callback.message.edit_reply_markup(reply_markup=_wizard_extras_markup(updated))
    await callback.answer("Сохранено")

@router.callback_query(F.data=="wiz:next:prize")
async def wizard_to_prize(callback: CallbackQuery,state: FSMContext,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    if await state.get_state()!=CreateGiveaway.extras.state:
        await callback.answer("Сначала завершите дополнительные параметры.",show_alert=True);return
    await state.set_state(CreateGiveaway.prize)
    await callback.message.answer("Шаг 7/8. Укажите приз розыгрыша (до 255 символов).",reply_markup=_cancel_markup())
    await callback.answer()

@router.message(CreateGiveaway.prize)
async def wizard_prize(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    prize=(message.text or "").strip()
    if not 1<=len(prize)<=255:
        await message.answer("Название приза должно содержать 1–255 символов.");return
    await state.update_data(prize=prize);await state.set_state(CreateGiveaway.announcement)
    await message.answer("Шаг 8/8. Дополнительный текст объявления в группу или «-» для стандартного текста.",reply_markup=_cancel_markup())

@router.message(CreateGiveaway.announcement)
async def wizard_announcement(message: Message,state: FSMContext,session: AsyncSession) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    text=(message.text or "").strip()
    if len(text)>3000:
        await message.answer("Текст объявления слишком длинный (максимум 3000 символов).");return
    await state.update_data(announcement_text="" if text=="-" else text)
    data=await state.get_data()
    mode="🎰 777" if data["mode"]=="777" else "🔁 Перебив"
    timer=data["timer_seconds"]
    preview=(f"👀 <b>Предварительный просмотр</b>\n\n"
             f"Название: <b>{html.escape(data['name'])}</b>\n"
             f"Описание: {html.escape(data['description'] or '—')}\n"
             f"Режим: {mode}\nТаймер: {str(timer)+' сек.' if timer else 'без автозавершения'}\n"
             f"Приз: <b>{html.escape(data['prize'])}</b>\n"
             f"Объявление: {html.escape(data['announcement_text'] or 'стандартное')}\n"
             f"Участие администраторов: {'разрешено' if data.get('admins_participate',True) else 'запрещено'}\n"
             f"Исключений: {len(data.get('initial_exclusions',[]))}\n"
             f"Автозавершение: {'включено' if data.get('auto_finish') else 'выключено'}\n"
             f"Уведомления: {'включены' if data.get('notifications_enabled',True) else 'выключены'}\n\n"
             "После подтверждения будет создан черновик. Запуск выполняется отдельно.")
    await message.answer(preview,reply_markup=wizard_preview())

@router.callback_query(F.data=="wiz:save")
async def wizard_save(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    data=await state.get_data()
    required={"name","description","mode","timer_seconds","prize","announcement_text"}
    if not required.issubset(data):
        await callback.answer("Мастер заполнен не полностью.",show_alert=True);return
    try:
        payload=dict(data)
        initial_exclusions=payload.pop("initial_exclusions",[])
        game=await giveaways.create_draft(session,**payload,created_by=callback.from_user.id)
        for excluded_id in initial_exclusions:
            session.add(Exclusion(giveaway_id=game.id,user_id=excluded_id,
                username=None,full_name=f"Пользователь {excluded_id}",added_by=callback.from_user.id))
        if initial_exclusions:
            await session.commit()
    except ValueError as exc:
        await callback.answer(str(exc),show_alert=True);return
    await state.clear()
    await callback.message.edit_text(f"✅ Создан черновик <b>{html.escape(game.name)}</b> · #{game.id}.\nОткройте карточку, чтобы запустить розыгрыш.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b("Открыть розыгрыш",f"g:{game.id}")],[b("⌂ Главное меню","home")]]))
    await callback.answer("Черновик сохранён")

@router.callback_query(F.data=="wiz:cancel")
async def wizard_cancel(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    await state.clear()
    await callback.message.edit_text("Создание отменено.",reply_markup=back())
    await callback.answer()

# ---- Giveaway actions ----
@router.callback_query(F.data.startswith("act:"))
async def actions(callback: CallbackQuery,bot,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    try: _,action,raw_id=callback.data.split(":");gid=int(raw_id)
    except ValueError:
        await callback.answer("Некорректное действие.",show_alert=True);return
    game=await session.get(Giveaway,gid)
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    try:
        if action=="start": changed=await giveaways.start(bot,session,gid,callback.from_user.id)
        elif action=="pause": changed=await giveaways.pause(session,gid,callback.from_user.id)
        elif action=="resume": changed=await giveaways.resume(bot,session,gid,callback.from_user.id)
        elif action=="settings":
            text=(f"⚙️ <b>{html.escape(game.name)}</b>\n\n"
                  f"Таймер: {game.timer_seconds if game.timer_seconds else 'не задан'} сек.\n"
                  f"Участие администраторов группы: {'разрешено' if game.admins_participate else 'запрещено'}\n"
                  f"Автозавершение: {'включено' if game.auto_finish else 'выключено'}\n"
                  f"Уведомления: {'включены' if game.notifications_enabled else 'выключены'}")
            markup=InlineKeyboardMarkup(inline_keyboard=[
                [b("👮 Участие администраторов",f"set:admins:{gid}")],
                [b("⏱ Изменить таймер",f"set:timer:{gid}")],
                [b("🏁 Автозавершение",f"set:auto:{gid}")],
                [b("🔔 Уведомления",f"set:notify:{gid}")],
                [b("⬅️ К розыгрышу",f"g:{gid}")]])
            await _edit(callback,text,markup);await callback.answer();return
        elif action=="people":
            await _people_page(callback,session,game,0);await callback.answer();return
        elif action=="exclusions":
            await _exclusions_page(callback,session,game);await callback.answer();return
        elif action=="stats":
            await _stats_game(callback,session,game);await callback.answer();return
        elif action=="history":
            await _history_game(callback,session,game);await callback.answer();return
        else:
            await callback.answer("Неизвестное действие.",show_alert=True);return
    except (RuntimeError,TelegramAPIError) as exc:
        logger.exception("Не удалось выполнить %s для розыгрыша #%s",action,gid)
        await callback.answer(str(exc)[:180],show_alert=True);return
    if not changed:
        await callback.answer("Действие недоступно для текущего статуса.",show_alert=True);return
    await session.refresh(game)
    await _edit(callback,f"✅ Операция выполнена.\n\n<b>{html.escape(game.name)}</b> · {game.status}",
                giveaway_actions(game))
    await callback.answer("Готово")

@router.callback_query(F.data.startswith("confirm:"))
async def confirm_action(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    try: _,action,raw_id=callback.data.split(":");gid=int(raw_id)
    except ValueError:
        await callback.answer("Некорректный запрос.",show_alert=True);return
    game=await session.get(Giveaway,gid)
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    if action not in {"finish","delete"}:
        await callback.answer("Неизвестное действие.",show_alert=True);return
    prompt=("Завершить розыгрыш сейчас? Последний участник «Перебива» станет победителем, если он есть."
            if action=="finish" else "Удалить розыгрыш и связанные данные? Это действие нельзя отменить.")
    await _edit(callback,f"⚠️ <b>{prompt}</b>",confirm(action,gid));await callback.answer()

@router.callback_query(F.data.startswith("yes:"))
async def apply_confirmed(callback: CallbackQuery,bot,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    try: _,action,raw_id=callback.data.split(":");gid=int(raw_id)
    except ValueError:
        await callback.answer("Некорректный запрос.",show_alert=True);return
    game=await session.get(Giveaway,gid)
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    if action=="finish":
        changed=await giveaways.finish(bot,session,gid,callback.from_user.id)
        if not changed:
            await callback.answer("Розыгрыш уже завершён.",show_alert=True);return
        await callback.message.edit_text("✅ Розыгрыш завершён.",reply_markup=giveaway_actions(game))
    elif action=="delete":
        if game.status in {"active","paused"}:
            await callback.answer("Сначала завершите розыгрыш.",show_alert=True);return
        pending=int(await session.scalar(select(func.count()).select_from(NotificationOutbox).where(
            NotificationOutbox.giveaway_id==gid,NotificationOutbox.delivered_at.is_(None))) or 0)
        if pending:
            await callback.answer("Сначала дождитесь доставки сохранённого результата. Бот повторит отправку автоматически.",show_alert=True)
            return
        await record(session,callback.from_user.id,"giveaway_deleted",gid,game.name)
        await session.execute(delete(Giveaway).where(Giveaway.id==gid))
        await session.commit()
        await callback.message.edit_text("🗑 Розыгрыш удалён. Журнал действий сохранён.",reply_markup=back("list:all:0"))
    else:
        await callback.answer("Неизвестное действие.",show_alert=True);return
    await callback.answer("Подтверждено")

# ---- Per-giveaway settings ----
@router.callback_query(F.data.startswith("set:"))
async def settings_change(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    try: _,field,raw_id=callback.data.split(":");gid=int(raw_id)
    except ValueError:
        await callback.answer("Некорректные данные.",show_alert=True);return
    game=await session.get(Giveaway,gid)
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    if field in {"name","description","prize","announcement"}:
        if game.status!="draft":
            await callback.answer("Текстовые поля можно менять только у черновика.",show_alert=True);return
        state_map={"name":EditGiveaway.name,"description":EditGiveaway.description,
                   "prize":EditGiveaway.prize,"announcement":EditGiveaway.announcement}
        prompts={"name":"Введите новое название (1–100 символов).",
                 "description":"Введите новое описание до 1500 символов. Отправьте - для очистки.",
                 "prize":"Введите новый приз (1–255 символов).",
                 "announcement":"Введите новый текст объявления до 3000 символов. Отправьте - для стандартного текста."}
        await state.set_state(state_map[field]);await state.update_data(giveaway_id=gid)
        await callback.message.answer(prompts[field],reply_markup=_cancel_markup())
        await callback.answer();return
    if field=="timer":
        await state.set_state(EditGiveaway.timer);await state.update_data(giveaway_id=gid)
        await callback.message.answer("Отправьте новое время в секундах. Для 777 можно указать 0 (без таймера); для «Перебива» — 1–86400.",reply_markup=_cancel_markup())
        await callback.answer();return
    if field=="auto":
        if game.mode!="777":
            await callback.answer("В режиме «Перебив» завершение уже управляется собственным таймером.",show_alert=True);return
        if game.status!="draft":
            await callback.answer("Настройку автозавершения 777 можно менять только у черновика.",show_alert=True);return
        if game.timer_seconds is None and not game.auto_finish:
            await callback.answer("Сначала задайте продолжительность 777.",show_alert=True);return
    mapping={"admins":"admins_participate","auto":"auto_finish","notify":"notifications_enabled"}
    if field not in mapping:
        await callback.answer("Неизвестная настройка.",show_alert=True);return
    attr=mapping[field]
    setattr(game,attr,not getattr(game,attr))
    await record(session,callback.from_user.id,f"setting_{field}_changed",gid,str(getattr(game,attr)))
    await session.commit()
    await callback.answer("Сохранено")
    await _open_settings(callback,game)

async def _open_settings(callback: CallbackQuery,game: Giveaway) -> None:
    auto_line=(f"Автозавершение: {'включено' if game.auto_finish else 'выключено'}"
               if game.mode=="777" else "Завершение: автоматически по таймеру «Перебива»")
    rows=[
        [b("✏️ Название",f"set:name:{game.id}"),b("📝 Описание",f"set:description:{game.id}")],
        [b("🎁 Приз",f"set:prize:{game.id}"),b("📣 Объявление",f"set:announcement:{game.id}")],
        [b("👮 Участие администраторов",f"set:admins:{game.id}")],
        [b("⏱ Изменить таймер",f"set:timer:{game.id}")],
    ]
    if game.mode=="777":
        rows.append([b("🏁 Автозавершение",f"set:auto:{game.id}")])
    rows += [[b("🔔 Уведомления",f"set:notify:{game.id}")],
             [b("⬅️ К розыгрышу",f"g:{game.id}")]]
    text=(f"⚙️ <b>{html.escape(game.name)}</b>\n\n"
          f"Таймер: {game.timer_seconds if game.timer_seconds else 'не задан'} сек.\n"
          f"Участие администраторов: {'разрешено' if game.admins_participate else 'запрещено'}\n"
          f"{auto_line}\nУведомления: {'включены' if game.notifications_enabled else 'выключены'}")
    await _edit(callback,text,InlineKeyboardMarkup(inline_keyboard=rows))

async def _save_text_setting(message: Message,session: AsyncSession,state: FSMContext,
                             field: str,maximum: int,allow_clear: bool=False) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied:
        await state.clear();await message.answer("Недостаточно прав.");return
    raw=(message.text or "").strip()
    if raw=="-" and allow_clear:
        value=None
    else:
        if not raw or len(raw)>maximum:
            await message.answer(f"Значение должно содержать от 1 до {maximum} символов. Повторите ввод.")
            return
        value=raw
    data=await state.get_data()
    game=await session.get(Giveaway,int(data["giveaway_id"]))
    if game is None:
        await state.clear();await message.answer("Розыгрыш не найден.");return
    if game.status!="draft":
        await state.clear();await message.answer("Настройки черновика больше недоступны после запуска.")
        return
    attr={"name":"name","description":"description","prize":"prize","announcement":"announcement_text"}[field]
    setattr(game,attr,value)
    await record(session,message.from_user.id,f"setting_{field}_changed",game.id)
    await session.commit();await state.clear()
    await message.answer("✅ Изменения сохранены.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b("Открыть розыгрыш",f"g:{game.id}")],[b("⌂ Главное меню","home")]]))

@router.message(EditGiveaway.name)
async def edit_name_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    await _save_text_setting(message,session,state,"name",100)

@router.message(EditGiveaway.description)
async def edit_description_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    await _save_text_setting(message,session,state,"description",1500,True)

@router.message(EditGiveaway.prize)
async def edit_prize_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    await _save_text_setting(message,session,state,"prize",255)

@router.message(EditGiveaway.announcement)
async def edit_announcement_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    await _save_text_setting(message,session,state,"announcement",3000,True)

@router.message(EditGiveaway.timer)
async def edit_timer_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.ADMIN)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    try: seconds=int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число секунд.");return
    data=await state.get_data();game=await session.get(Giveaway,int(data["giveaway_id"]))
    if game is None:
        await state.clear();await message.answer("Розыгрыш не найден.");return
    if game.mode=="perebiv" and not 1<=seconds<=86400:
        await message.answer("Для «Перебива» допустимо 1–86400 секунд.");return
    if game.mode=="777" and seconds!=0 and not 1<=seconds<=86400:
        await message.answer("Для 777 допустимо 0 или 1–86400 секунд.");return
    if game.status in {"active","paused"}:
        await message.answer("Менять продолжительность уже запущенного розыгрыша нельзя. Сначала завершите его.")
        await state.clear();return
    game.timer_seconds=None if seconds==0 else seconds
    if game.mode=="777": game.auto_finish=bool(seconds)
    await record(session,message.from_user.id,"setting_timer_changed",game.id,str(seconds))
    await session.commit();await state.clear()
    await message.answer("✅ Таймер сохранён.",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b("Открыть розыгрыш",f"g:{game.id}")],[b("Главное меню","home")]]))

# ---- Participants, exclusions, history and statistics ----
async def _people_page(callback: CallbackQuery,session: AsyncSession,game: Giveaway,page: int) -> None:
    query=select(Participant).where(Participant.giveaway_id==game.id)
    total=int(await session.scalar(select(func.count()).select_from(Participant).where(Participant.giveaway_id==game.id)) or 0)
    people=list((await session.execute(query.order_by(Participant.last_seen_at.desc()).offset(page*PAGE).limit(PAGE))).scalars().all())
    rows=[]
    for person in people:
        name=("@" + person.username) if person.username else person.full_name
        rows.append([b(f"👤 {name[:26]} · {person.messages_count+person.dice_count}",f"person:{game.id}:{person.user_id}")])
    nav=[]
    if page: nav.append(b("←",f"people:{game.id}:{page-1}"))
    if (page+1)*PAGE<total: nav.append(b("→",f"people:{game.id}:{page+1}"))
    if nav: rows.append(nav)
    rows += [[b("🚫 Исключённые",f"act:exclusions:{game.id}")],[b("⬅️ К розыгрышу",f"g:{game.id}")]]
    await _edit(callback,f"👥 <b>Участники · {html.escape(game.name)}</b>\nВсего: {total}",InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("people:"))
async def people_page(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: _,gid,p=callback.data.split(":");game=await session.get(Giveaway,int(gid));page=max(0,int(p))
    except ValueError: game=None;page=0
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    await _people_page(callback,session,game,page);await callback.answer()

@router.callback_query(F.data.startswith("person:"))
async def person_details(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: _,gid,uid=callback.data.split(":");gid=int(gid);uid=int(uid)
    except ValueError:
        await callback.answer("Некорректные данные.",show_alert=True);return
    person=await session.get(Participant,(gid,uid))
    if person is None:
        await callback.answer("Участник не найден.",show_alert=True);return
    excluded=await session.get(Exclusion,(gid,uid))
    name=("@" + person.username) if person.username else person.full_name
    text=(f"👤 <b>{html.escape(name)}</b>\nID: <code>{uid}</code>\n"
          f"Участий: {person.messages_count+person.dice_count}\n"
          f"Сообщений: {person.messages_count}\nБросков 🎰: {person.dice_count}\n"
          f"Статус: {'исключён' if excluded else 'допущен'}")
    rows=[]
    if await may_exclude(session,callback.from_user.id):
        action="restore" if excluded else "exclude"
        rows.append([b("↩️ Вернуть" if excluded else "🚫 Исключить",f"ex:{action}:{gid}:{uid}")])
    rows.append([b("📜 История активности",f"phistory:{gid}:{uid}")])
    rows.append([b("⬅️ К участникам",f"act:people:{gid}")])
    await _edit(callback,text,InlineKeyboardMarkup(inline_keyboard=rows));await callback.answer()

@router.callback_query(F.data.startswith("act:exclusions:"))
async def exclusions_page_handler(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: gid=int(callback.data.rsplit(":",1)[1]);game=await session.get(Giveaway,gid)
    except ValueError: game=None
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    await _exclusions_page(callback,session,game);await callback.answer()

async def _exclusions_page(callback: CallbackQuery,session: AsyncSession,game: Giveaway,page: int=0) -> None:
    total=int(await session.scalar(select(func.count()).select_from(Exclusion)
        .where(Exclusion.giveaway_id==game.id)) or 0)
    people=list((await session.execute(select(Exclusion).where(Exclusion.giveaway_id==game.id)
        .order_by(Exclusion.full_name).offset(page*PAGE).limit(PAGE))).scalars().all())
    rows=[]
    for person in people:
        label=("@" + person.username) if person.username else person.full_name
        rows.append([b(f"↩️ Вернуть {label[:24]}",f"ex:restore:{game.id}:{person.user_id}")])
    nav=[]
    if page: nav.append(b("←",f"expage:{game.id}:{page-1}"))
    if (page+1)*PAGE<total: nav.append(b("→",f"expage:{game.id}:{page+1}"))
    if nav: rows.append(nav)
    if await may_exclude(session,callback.from_user.id):
        rows.append([b("➕ Исключить по ID или @username",f"ex:add:{game.id}")])
    rows.append([b("⬅️ К розыгрышу",f"g:{game.id}")])
    await _edit(callback,f"🚫 <b>Исключения · {html.escape(game.name)}</b>\nПользователей: {total}\nИсключение действует только в этом розыгрыше.",InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("expage:"))
async def exclusion_page(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try:
        _,raw_id,raw_page=callback.data.split(":")
        game=await session.get(Giveaway,int(raw_id))
        page=max(0,int(raw_page))
    except ValueError:
        game=None;page=0
    if game is None:
        await callback.answer("Розыгрыш не найден.",show_alert=True);return
    await _exclusions_page(callback,session,game,page)
    await callback.answer()

@router.callback_query(F.data.startswith("ex:"))
async def exclusion_action(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session): return
    parts=callback.data.split(":")
    if len(parts)<3:
        await callback.answer("Некорректный запрос.",show_alert=True);return
    action=parts[1]
    if action=="add":
        try: gid=int(parts[2])
        except ValueError: await callback.answer("Некорректный ID.",show_alert=True);return
        if not await may_exclude(session,callback.from_user.id):
            await callback.answer("Нет права исключать участников.",show_alert=True);return
        await state.set_state(AddExclusion.user_id);await state.update_data(giveaway_id=gid)
        await callback.message.answer("Отправьте Telegram ID или @username пользователя для исключения из этого розыгрыша.",reply_markup=_cancel_markup())
        await callback.answer();return
    if len(parts)!=4:
        await callback.answer("Некорректный запрос.",show_alert=True);return
    if not await may_exclude(session,callback.from_user.id):
        await callback.answer("Нет права исключать участников.",show_alert=True);return
    try: gid,uid=int(parts[2]),int(parts[3])
    except ValueError:
        await callback.answer("Некорректный ID.",show_alert=True);return
    person=await session.get(Participant,(gid,uid))
    if action=="exclude":
        if person is None:
            await callback.answer("Пользователь не найден в участниках этого розыгрыша.",show_alert=True);return
        if await session.get(Exclusion,(gid,uid)) is None:
            session.add(Exclusion(giveaway_id=gid,user_id=uid,username=person.username,
                                  full_name=person.full_name,added_by=callback.from_user.id))
        log_action="participant_excluded"
    elif action=="restore":
        await session.execute(delete(Exclusion).where(Exclusion.giveaway_id==gid,Exclusion.user_id==uid))
        log_action="participant_restored"
    else:
        await callback.answer("Неизвестное действие.",show_alert=True);return
    await record(session,callback.from_user.id,log_action,gid,str(uid));await session.commit()
    await callback.answer("Список обновлён")
    game=await session.get(Giveaway,gid)
    if game: await _exclusions_page(callback,session,game)

@router.message(AddExclusion.user_id)
async def add_exclusion_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    if not await may_exclude(session,message.from_user.id):
        await state.clear();await message.answer("Недостаточно прав.");return
    raw=(message.text or "").strip()
    username=None
    full_name=None
    if raw.startswith("@") and len(raw)>1:
        known=(await session.execute(select(Participant).where(
            func.lower(Participant.username)==raw[1:].lower())
            .order_by(Participant.last_seen_at.desc()).limit(1))).scalar_one_or_none()
        if known is None:
            await message.answer("Не нашёл @username среди участников прошлых розыгрышей. Введите числовой Telegram ID.")
            return
        uid=known.user_id;username=known.username;full_name=known.full_name
    else:
        try: uid=int(raw)
        except ValueError:
            await message.answer("Введите числовой Telegram ID или @username.")
            return
        if uid<=0:
            await message.answer("Telegram ID должен быть положительным.")
            return
        known=(await session.execute(select(Participant).where(Participant.user_id==uid)
            .order_by(Participant.last_seen_at.desc()).limit(1))).scalar_one_or_none()
        if known is not None:
            username=known.username;full_name=known.full_name
    data=await state.get_data();gid=int(data["giveaway_id"])
    row=await session.get(Exclusion,(gid,uid))
    if row is None:
        session.add(Exclusion(giveaway_id=gid,user_id=uid,username=username,
                              full_name=full_name or f"Пользователь {uid}",added_by=message.from_user.id))
    await record(session,message.from_user.id,"participant_excluded",gid,str(uid))
    await session.commit();await state.clear()
    await message.answer(f"🚫 Пользователь {uid} исключён только из розыгрыша #{gid}.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b("К розыгрышу",f"g:{gid}")],[b("Главное меню","home")]]))

@router.callback_query(F.data.startswith("phistory:"))
async def participant_history(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try:
        _,raw_game,raw_user=callback.data.split(":")
        game_id,user_id=int(raw_game),int(raw_user)
    except ValueError:
        await callback.answer("Некорректный запрос.",show_alert=True);return
    game=await session.get(Giveaway,game_id)
    person=await session.get(Participant,(game_id,user_id))
    if game is None or person is None:
        await callback.answer("Участник не найден.",show_alert=True);return
    events=list((await session.execute(select(GameEvent).where(
        GameEvent.giveaway_id==game_id,GameEvent.user_id==user_id)
        .order_by(GameEvent.processed_at.desc()).limit(12))).scalars().all())
    lines=[]
    for event in events:
        stamp=event.message_date.strftime("%d.%m %H:%M:%S UTC")
        if event.event_type=="slot":
            lines.append(f"<code>{stamp}</code> · бросок 🎰 — {event.value}")
        else:
            lines.append(f"<code>{stamp}</code> · сообщение #{event.message_id}")
    name=("@" + person.username) if person.username else person.full_name
    text=f"📜 <b>Активность · {html.escape(name)}</b>\nРозыгрыш: {html.escape(game.name)}\n\n"
    text+=("\n".join(lines) if lines else "История событий пока пуста.")
    await _edit(callback,text,back(f"person:{game_id}:{user_id}"))
    await callback.answer()

@router.callback_query(F.data=="participants:0")
async def participant_directory(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    await _participant_directory(callback,session,0);await callback.answer()

@router.callback_query(F.data.startswith("participants:"))
async def participant_directory_page(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: page=max(0,int(callback.data.split(":")[1]))
    except (ValueError,IndexError): page=0
    await _participant_directory(callback,session,page);await callback.answer()

async def _participant_directory(callback: CallbackQuery,session: AsyncSession,page: int) -> None:
    unique_ids=(await session.execute(
        select(Participant.user_id,func.max(Participant.last_seen_at).label("last_seen"))
        .group_by(Participant.user_id)
        .order_by(func.max(Participant.last_seen_at).desc())
        .offset(page*PAGE).limit(PAGE)
    )).all()
    rows=[]
    for user_id,_ in unique_ids:
        person=(await session.execute(select(Participant).where(Participant.user_id==user_id)
            .order_by(Participant.last_seen_at.desc()).limit(1))).scalar_one()
        label=("@" + person.username) if person.username else person.full_name
        rows.append([b(f"{label[:26]} · ID {user_id}",f"puser:{user_id}")])
    nav=[]
    if page: nav.append(b("←",f"participants:{page-1}"))
    if len(unique_ids)==PAGE: nav.append(b("→",f"participants:{page+1}"))
    if nav: rows.append(nav)
    rows.append([b("🔎 Поиск участника","search"),b("⌂ Главное меню","home")])
    await _edit(callback,"👥 <b>Участники</b>\nОдин пользователь показывается один раз, даже если участвовал в разных розыгрышах.",InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("puser:"))
async def participant_overview(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: user_id=int(callback.data.rsplit(":",1)[1])
    except ValueError:
        await callback.answer("Некорректный ID.",show_alert=True);return
    rows=(await session.execute(select(Participant,Giveaway.name,Giveaway.status,Giveaway.winner_id)
        .join(Giveaway,Giveaway.id==Participant.giveaway_id)
        .where(Participant.user_id==user_id)
        .order_by(Participant.last_seen_at.desc()))).all()
    if not rows:
        await callback.answer("Участник не найден.",show_alert=True);return
    person=rows[0][0]
    label=("@" + person.username) if person.username else person.full_name
    total_messages=sum(item.messages_count for item,_,_,_ in rows)
    total_dice=sum(item.dice_count for item,_,_,_ in rows)
    wins=sum(1 for _,_,_,winner_id in rows if winner_id==user_id)
    lines=[f"• #{item.giveaway_id} · {html.escape(name)} — {status}"+(" 🏆" if winner_id==user_id else "") for item,name,status,winner_id in rows[:12]]
    buttons=[[b(f"Открыть розыгрыш #{item.giveaway_id}",f"person:{item.giveaway_id}:{user_id}")]
             for item,_,_,_ in rows[:8]]
    buttons.append([b("⬅️ К участникам","participants:0"),b("⌂ Главное меню","home")])
    text=(f"👤 <b>{html.escape(label)}</b>\nID: <code>{user_id}</code>\n"
          f"Участий в розыгрышах: {len(rows)}\nСообщений: {total_messages}\n"
          f"Бросков 🎰: {total_dice}\nПобед: {wins}\n\n"
          "<b>Розыгрыши:</b>\n"+"\n".join(lines))
    await _edit(callback,text,InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@router.callback_query(F.data=="search")
async def search_start(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session): return
    await state.set_state(SearchParticipant.query)
    await callback.message.answer("Введите ID, username или часть имени участника.")
    await callback.answer()

@router.message(SearchParticipant.query)
async def search_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    try: await require_role(session,message.from_user.id,Role.MODERATOR)
    except PermissionDenied: await state.clear();await message.answer("Недостаточно прав.");return
    q=(message.text or "").strip()
    if not q or len(q)>100:
        await message.answer("Введите запрос длиной от 1 до 100 символов.");return
    stmt=select(Participant)
    if q.isdigit(): stmt=stmt.where(Participant.user_id==int(q))
    else:
        normalized=q.lstrip("@").lower()
        stmt=stmt.where(or_(func.lower(Participant.username).contains(normalized),
                            func.lower(Participant.full_name).contains(normalized)))
    hits=list((await session.execute(stmt.order_by(Participant.last_seen_at.desc()).limit(30))).scalars().all())
    await state.clear()
    rows=[]
    seen=set()
    for p in hits:
        if p.user_id in seen: continue
        seen.add(p.user_id)
        name=("@" + p.username) if p.username else p.full_name
        rows.append([b(f"{name[:28]} · ID {p.user_id}",f"puser:{p.user_id}")])
    rows.append([b("⌂ Главное меню","home")])
    await message.answer(f"🔎 <b>Результаты поиска</b> · {len(seen)}",reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

async def _stats_game(callback: CallbackQuery,session: AsyncSession,game: Giveaway) -> None:
    people=int(await session.scalar(select(func.count()).select_from(Participant).where(Participant.giveaway_id==game.id)) or 0)
    msgs=int(await session.scalar(select(func.coalesce(func.sum(Participant.messages_count),0)).where(Participant.giveaway_id==game.id)) or 0)
    dice=int(await session.scalar(select(func.coalesce(func.sum(Participant.dice_count),0)).where(Participant.giveaway_id==game.id)) or 0)
    excluded=int(await session.scalar(select(func.count()).select_from(Exclusion).where(Exclusion.giveaway_id==game.id)) or 0)
    winner=html.escape(game.winner_label or str(game.winner_id)) if game.winner_id else "не определён"
    text=(f"📊 <b>{html.escape(game.name)}</b>\nСтатус: {game.status}\n"
          f"Участников: {people}\nСообщений: {msgs}\nБросков 🎰: {dice}\n"
          f"Исключено: {excluded}\nПобедитель: {winner}")
    await _edit(callback,text,back(f"g:{game.id}"))

@router.callback_query(F.data.startswith("act:stats:"))
async def game_stats_callback(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: game=await session.get(Giveaway,int(callback.data.rsplit(":",1)[1]))
    except ValueError: game=None
    if game is None: await callback.answer("Не найдено.",show_alert=True);return
    await _stats_game(callback,session,game);await callback.answer()

async def _history_game(callback: CallbackQuery,session: AsyncSession,game: Giveaway) -> None:
    events=list((await session.execute(select(GameEvent).where(GameEvent.giveaway_id==game.id)
        .order_by(GameEvent.processed_at.desc()).limit(10))).scalars().all())
    audits=list((await session.execute(select(AuditLog).where(AuditLog.giveaway_id==game.id)
        .order_by(AuditLog.created_at.desc()).limit(10))).scalars().all())
    lines=[]
    for event in events:
        stamp=event.message_date.strftime("%d.%m %H:%M:%S UTC")
        extra=f" · 🎰 {event.value}" if event.event_type=="slot" else ""
        lines.append((event.processed_at,f"<code>{stamp}</code> · участник {event.user_id}{extra}"))
    for item in audits:
        stamp=item.created_at.strftime("%d.%m %H:%M:%S UTC")
        detail=f" · {html.escape(item.details[:80])}" if item.details else ""
        lines.append((item.created_at,f"<code>{stamp}</code> · администратор {item.admin_id}: <b>{html.escape(item.action)}</b>{detail}"))
    lines.sort(key=lambda pair:pair[0],reverse=True)
    text="\n".join(line for _,line in lines[:15]) or "Событий пока нет."
    await _edit(callback,f"📜 <b>История · {html.escape(game.name)}</b>\n\n"+text,back(f"g:{game.id}"))

@router.callback_query(F.data.startswith("act:history:"))
async def game_history_callback(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    try: game=await session.get(Giveaway,int(callback.data.rsplit(":",1)[1]))
    except ValueError: game=None
    if game is None: await callback.answer("Не найдено.",show_alert=True);return
    await _history_game(callback,session,game);await callback.answer()

@router.callback_query(F.data=="stats")
async def stats(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.ADMIN): return
    async def count(**filters):
        q=select(func.count()).select_from(Giveaway)
        for key,value in filters.items(): q=q.where(getattr(Giveaway,key)==value)
        return int(await session.scalar(q) or 0)
    total=await count();active=await count(status="active");paused=await count(status="paused")
    finished=await count(status="finished");draft=await count(status="draft")
    participants=int(await session.scalar(select(func.count()).select_from(Participant)) or 0)
    unique_people=int(await session.scalar(select(func.count(func.distinct(Participant.user_id)))) or 0)
    winners=int(await session.scalar(select(func.count()).select_from(Giveaway).where(Giveaway.winner_id.is_not(None))) or 0)
    slot=await count(mode="777");perebiv=await count(mode="perebiv")
    activity=(await session.execute(select(AuditLog.admin_id,func.count().label("actions"))
        .group_by(AuditLog.admin_id).order_by(func.count().desc()).limit(5))).all()
    activity_text="\n".join(f"• {admin_id}: {actions}" for admin_id,actions in activity) or "нет записей"
    text=(f"📊 <b>Статистика Ludka</b>\n\nРозыгрышей: {total}\nАктивных: {active}\n"
          f"Приостановленных: {paused}\nЗавершённых: {finished}\nЧерновиков: {draft}\n"
          f"Уникальных участников: {unique_people}\nЗаписей участия: {participants}\nПобедителей: {winners}\n"
          f"\n🎰 777: {slot}\n🔁 Перебив: {perebiv}\n\n<b>Активность администраторов</b>\n{activity_text}")
    await _edit(callback,text,back());await callback.answer()

# ---- System settings and group binding ----
@router.callback_query(F.data=="settings")
async def system_settings(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    binding=await session.get(GroupBinding,1)
    if binding and binding.group_id:
        group=f"{html.escape(binding.group_title or 'Группа')} · <code>{binding.group_id}</code>"
        status="✅ активна" if binding.bot_is_admin else "⚠️ нет прав администратора"
    elif binding and binding.bind_pending: group="Ожидание привязки";status="⏳"
    else: group="Не привязана";status="—"
    rows=[]
    if callback.from_user.id==settings.owner_id:
        rows.append([b("🔗 Привязать группу","bind:request")])
    rows.append([b("⬅️ Главное меню","home")])
    await _edit(callback,f"⚙️ <b>Настройки системы</b>\n\nГруппа: {group}\nСтатус: {status}\n\nОдна установка Ludka обслуживает только одну группу.",InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()

# ---- Admin roles ----
@router.callback_query(F.data=="admins")
async def admins(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    items=list((await session.execute(select(Admin).order_by(Admin.role,Admin.user_id))).scalars().all())
    rows=[]
    for item in items:
        role="Администратор" if item.role=="admin" else "Модератор"
        rows.append([b(f"{item.user_id} · {role}",f"admin:view:{item.user_id}")])
    rows += [[b("➕ Администратор","admin:add:admin"),b("➕ Модератор","admin:add:moderator")],
             [b("⌂ Главное меню","home")]]
    text="🛡 <b>Администраторы</b>\nВладелец задаётся через OWNER_ID. Нажмите на запись для управления."
    await _edit(callback,text,InlineKeyboardMarkup(inline_keyboard=rows));await callback.answer()

@router.callback_query(F.data.startswith("admin:add:"))
async def admin_add_start(callback: CallbackQuery,session: AsyncSession,state: FSMContext) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    role=callback.data.rsplit(":",1)[1]
    if role not in {"admin","moderator"}:
        await callback.answer("Некорректная роль.",show_alert=True);return
    await state.set_state(AddAdmin.user_id);await state.update_data(role=role)
    await callback.message.answer("Отправьте числовой Telegram ID. Пользователь должен открыть бота в личных сообщениях.")
    await callback.answer()

@router.message(AddAdmin.user_id)
async def admin_add_input(message: Message,session: AsyncSession,state: FSMContext) -> None:
    if message.chat.type!=ChatType.PRIVATE or not message.from_user: return
    if message.from_user.id!=settings.owner_id:
        await state.clear();await message.answer("Только главный администратор может управлять ролями.");return
    try: uid=int((message.text or "").strip())
    except ValueError:
        await message.answer("Отправьте числовой Telegram ID.");return
    if uid<=0 or uid==settings.owner_id:
        await message.answer("Нужен положительный ID другого пользователя.");return
    data=await state.get_data();role=data.get("role","moderator")
    row=await session.get(Admin,uid)
    if row is None:
        session.add(Admin(user_id=uid,role=role,can_exclude=(role=="admin"),added_by=message.from_user.id))
    else:
        row.role=role;row.can_exclude=(role=="admin");row.added_by=message.from_user.id
    await record(session,message.from_user.id,"admin_added",None,f"user={uid}; role={role}")
    await session.commit();await state.clear()
    await message.answer(f"✅ Пользователь {uid} добавлен: {role}.")
    try: await message.bot.send_message(uid,"Вам выдан доступ к панели Ludka. Откройте /start.")
    except TelegramAPIError: logger.info("Не удалось отправить уведомление новому администратору %s",uid)

@router.callback_query(F.data.startswith("admin:view:"))
async def admin_view(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    try: uid=int(callback.data.rsplit(":",1)[1]);item=await session.get(Admin,uid)
    except ValueError: item=None
    if item is None: await callback.answer("Не найдено.",show_alert=True);return
    text=(f"🛡 <b>Пользователь {uid}</b>\nРоль: {item.role}\n"
          f"Может исключать участников: {'да' if item.can_exclude else 'нет'}")
    rows=[]
    if item.role=="moderator":
        rows.append([b("Переключить право исключения",f"admin:excludeperm:{uid}")])
    rows.append([b("🗑 Удалить доступ","admin:removeconfirm:"+str(uid))])
    rows.append([b("⬅️ К администраторам","admins")])
    await _edit(callback,text,InlineKeyboardMarkup(inline_keyboard=rows));await callback.answer()

@router.callback_query(F.data.startswith("admin:excludeperm:"))
async def mod_permission(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    try: uid=int(callback.data.rsplit(":",1)[1]);item=await session.get(Admin,uid)
    except ValueError: item=None
    if item is None or item.role!="moderator":
        await callback.answer("Модератор не найден.",show_alert=True);return
    item.can_exclude=not item.can_exclude
    await record(session,callback.from_user.id,"moderator_exclusion_permission_changed",None,f"user={uid}; allowed={item.can_exclude}")
    await session.commit()
    await callback.answer("Права обновлены")
    await admin_view(callback,session)

@router.callback_query(F.data.startswith("admin:removeconfirm:"))
async def admin_remove_confirm(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    await _edit(callback,"⚠️ Подтвердите удаление доступа этому пользователю.",
        InlineKeyboardMarkup(inline_keyboard=[[b("✅ Удалить",f"admin:remove:{callback.data.rsplit(':',1)[1]}")],[b("↩️ Отмена","admins")]]))
    await callback.answer()

@router.callback_query(F.data.startswith("admin:remove:"))
async def admin_remove(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    try: uid=int(callback.data.rsplit(":",1)[1]);item=await session.get(Admin,uid)
    except ValueError: item=None
    if item is None: await callback.answer("Пользователь не найден.",show_alert=True);return
    await record(session,callback.from_user.id,"admin_removed",None,str(uid))
    await session.delete(item);await session.commit()
    await callback.answer("Доступ удалён")
    await admins(callback,session)

@router.callback_query(F.data.startswith("logs:"))
async def audit_logs(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session,Role.OWNER): return
    try: page=max(0,int(callback.data.split(":")[1]))
    except (ValueError,IndexError): page=0
    items=list((await session.execute(select(AuditLog).order_by(AuditLog.created_at.desc())
        .offset(page*10).limit(10))).scalars().all())
    lines=[]
    for item in items:
        detail=f" · {html.escape(item.details[:70])}" if item.details else ""
        gid=f" · #{item.giveaway_id}" if item.giveaway_id else ""
        lines.append(f"<code>{item.created_at:%d.%m %H:%M:%S}</code> · {item.admin_id} · <b>{html.escape(item.action)}</b>{gid}{detail}")
    rows=[]
    nav=[]
    if page: nav.append(b("←",f"logs:{page-1}"))
    if len(items)==10: nav.append(b("→",f"logs:{page+1}"))
    if nav: rows.append(nav)
    rows.append([b("⌂ Главное меню","home")])
    await _edit(callback,"📋 <b>Журнал действий</b>\n\n"+("\n".join(lines) if lines else "Записей пока нет."),InlineKeyboardMarkup(inline_keyboard=rows));await callback.answer()

@router.callback_query(F.data=="help")
async def help_page(callback: CallbackQuery,session: AsyncSession) -> None:
    if not await _guard(callback,session): return
    text=("❓ <b>Помощь по Ludka</b>\n\n"
          "Создайте розыгрыш через мастер, затем откройте его карточку и нажмите «Запустить». "
          "У каждого розыгрыша свои участники, таймер, исключения и результаты.\n\n"
          "🎰 <b>777:</b> участники отправляют настоящий слот Telegram 🎰. Засчитывается значение 64 (три семёрки). "
          "Кнопка в объявлении копирует эмодзи, а не имитирует бросок.\n\n"
          "🔁 <b>Перебив:</b> каждое подходящее сообщение обновляет таймер. Побеждает последний участник до дедлайна. "
          "Результат может появиться с небольшой задержкой, пока бот проверяет уже доставленные Telegram сообщения.\n\n"
          "Для «Перебива» отключите Privacy Mode через BotFather. Бот должен быть администратором привязанной группы.")
    await _edit(callback,text,back());await callback.answer()
