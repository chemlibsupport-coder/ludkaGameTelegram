"""FSM states for the inline admin panel."""
from aiogram.fsm.state import State,StatesGroup

class CreateGiveaway(StatesGroup):
    name=State()
    description=State()
    timer=State()
    participation=State()
    exclusions=State()
    extras=State()
    prize=State()
    announcement=State()

class EditGiveaway(StatesGroup):
    timer=State()

class AddAdmin(StatesGroup):
    user_id=State()

class AddExclusion(StatesGroup):
    user_id=State()

class SearchParticipant(StatesGroup):
    query=State()