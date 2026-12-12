from bot import create_bot
from config import DISCORD_BOT_TOKEN
from memory_engine import init_db


def main():
    if not DISCORD_BOT_TOKEN or DISCORD_BOT_TOKEN == "YOUR_DISCORD_BOT_TOKEN":
        raise RuntimeError("Vui lòng thiết lập biến môi trường DISCORD_BOT_TOKEN (trong .env hoặc biến hệ thống) trước khi chạy.")
    init_db()
    create_bot().run(DISCORD_BOT_TOKEN)


if __name__ == "__main__":
    main()
