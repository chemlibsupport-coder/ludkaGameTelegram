from datetime import UTC,datetime
from aiogram.types import Chat,Dice,Message,User
from bot.handlers.group import is_normal_message,message_time

def make_message(text=None,dice=None):
    return Message(message_id=20,date=datetime(2026,12,21,tzinfo=UTC),
        chat=Chat(id=-100123,type="supergroup"),
        from_user=User(id=44,is_bot=False,first_name="Тест"),
        text=text,dice=dice)

def test_only_human_non_command_text_counts_as_perebiv():
    assert is_normal_message(make_message("Привет"),999) is True
    assert is_normal_message(make_message("/help"),999) is False
    assert is_normal_message(make_message(dice=Dice(emoji="🎰",value=64)),999) is True

def test_message_time_is_normalized_to_naive_utc():
    value=datetime(2026,12,21,10,0,tzinfo=UTC)
    normalized=message_time(value)
    assert normalized.tzinfo is None
    assert normalized.hour==10
