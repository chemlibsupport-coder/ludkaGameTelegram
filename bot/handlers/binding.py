"""Owner-only binding and replacement of the single working group."""
from aiogram import F,Router
from aiogram.types import CallbackQuery,InlineKeyboardButton,InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.db.models import GroupBinding
from bot.services.audit import record
router=Router(name="group_binding")

def _kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить привязку / замену",callback_data="bind:begin")],
        [InlineKeyboardButton(text="⬅️ Главное меню",callback_data="home")]])

@router.callback_query(F.data=="bind:request")
async def request_bind(callback: CallbackQuery,session: AsyncSession):
    if callback.from_user.id!=settings.owner_id or callback.message.chat.type!="private":
        await callback.answer("Только главный администратор может привязать группу.",show_alert=True);return
    binding=await session.get(GroupBinding,1)
    if binding is None:
        binding=GroupBinding(id=1)
        session.add(binding)
    current=(f"Сейчас привязана группа «{binding.group_title}» (ID {binding.group_id}). Её привязка будет заменена новой группой. " if binding.group_id else "")
    prompt=(current+"Будет привязана первая группа, в которой вы добавите Ludka администратором. "
            "После добавления бот подтвердит привязку автоматически.\n\nПродолжить?")
    await callback.message.edit_text(prompt,reply_markup=_kb())
    await callback.answer()

@router.callback_query(F.data=="bind:begin")
async def begin_bind(callback: CallbackQuery,session: AsyncSession):
    if callback.from_user.id!=settings.owner_id or callback.message.chat.type!="private":
        await callback.answer("Недостаточно прав.",show_alert=True);return
    binding=await session.get(GroupBinding,1)
    if binding is None:
        binding=GroupBinding(id=1)
        session.add(binding)
    binding.bind_pending=True
    binding.changed_by=callback.from_user.id
    await session.commit()
    await record(session,callback.from_user.id,"group_binding_requested")
    await session.commit()
    await callback.message.edit_text(
        "Ожидаю добавления бота в группу с правами администратора.\n\n"
        "Добавьте Ludka в нужную группу и сделайте её администратором. "
        "Обычно привязка произойдёт автоматически. Если бот уже был добавлен ранее, отправьте в группе команду /bind от имени главного администратора.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Отмена",callback_data="bind:cancel")],[InlineKeyboardButton(text="⌂ Главное меню",callback_data="home")]]))
    await callback.answer("Ожидание привязки включено.")

@router.callback_query(F.data=="bind:cancel")
async def cancel_bind(callback: CallbackQuery,session: AsyncSession):
    if callback.from_user.id!=settings.owner_id:
        await callback.answer("Недостаточно прав.",show_alert=True);return
    binding=await session.get(GroupBinding,1)
    if binding:
        binding.bind_pending=False
        await session.commit()
    await callback.message.edit_text("Привязка отменена.",reply_markup=_kb())
    await callback.answer()
