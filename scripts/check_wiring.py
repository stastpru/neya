import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("BOT_TOKEN", "123:TEST")
os.environ.setdefault("LLM_API_KEY", "sk-test")

from aiogram import Dispatcher  # noqa: E402
from openai.resources.chat.completions import AsyncCompletions  # noqa: E402

from neya.handlers import setup_routers  # noqa: E402


def main() -> None:
    params = set(inspect.signature(AsyncCompletions.create).parameters)
    required = {"messages", "model", "tools", "tool_choice", "max_tokens", "temperature"}
    print("openai chat.completions.create параметры:", sorted(params)[:12], "...")
    print("поддерживаются нужные:", required <= params)

    dp = Dispatcher()
    setup_routers(dp)
    names = [r.name for r in dp.sub_routers]
    counts = {r.name: len(r.message.handlers) for r in dp.sub_routers}
    print("роутеры:", names)
    print("хендлеров:", counts)
    print("типы апдейтов:", sorted(dp.resolve_used_update_types()))


main()
