import asyncio
import discord
import uvicorn

import config
import db
from bot import Store2002Bot
from web.app import create_app, set_bot


async def run_bot(token: str) -> None:
    bot = Store2002Bot(privileged=True)
    set_bot(bot)
    try:
        await bot.start(token)
    except discord.errors.PrivilegedIntentsRequired:
        print(
            "[2002store] WARNING: Privileged Intents (Server Members / Message Content) are not enabled in Discord Developer Portal. "
            "Falling back to standard intents so the bot can stay online. Enable them at https://discord.com/developers/applications for full message transcripts."
        )
        await bot.close()
        bot = Store2002Bot(privileged=False)
        set_bot(bot)
        await bot.start(token)


async def main() -> None:
    await db.init_db()

    bot = Store2002Bot(privileged=True)
    set_bot(bot)

    app = create_app()
    uv_config = uvicorn.Config(
        app,
        host=config.WEB_HOST,
        port=config.WEB_PORT,
        log_level="info",
    )
    server = uvicorn.Server(uv_config)

    tasks = [asyncio.create_task(server.serve())]

    token = config.DISCORD_BOT_TOKEN
    if token and "your_discord_" not in token:
        tasks.append(asyncio.create_task(run_bot(token)))
    else:
        print("[2002store] DISCORD_BOT_TOKEN is not set in .env — running Web Dashboard only.")

    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass


if __name__ == "__main__":
    asyncio.run(main())
