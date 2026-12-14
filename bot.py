import os
import signal
import hashlib
import asyncio
import logging
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from config import BOT_TOKEN, PROXY_URL, CUSTOM_API_SERVER
from database import init_db
from handlers import router, sc_api

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("sc_bot")


async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Запустить бота / главное меню"),
        BotCommand(command="help", description="Инструкция по использованию"),
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as e:
        logger.warning(f"Не удалось установить команды бота: {e}")


async def main():
    logger.info("Инициализация базы данных...")
    await init_db()

    logger.info("Запуск Telegram бота...")

    session = None
    if CUSTOM_API_SERVER:
        from aiogram.client.session.aiohttp import AiohttpSession
        from aiogram.client.telegram import TelegramAPIServer

        logger.info(f"Используется Cloudflare Worker / API шлюз: {CUSTOM_API_SERVER}")
        api = TelegramAPIServer.from_base(CUSTOM_API_SERVER)
        session = AiohttpSession(api=api)
    elif PROXY_URL:
        from aiogram.client.session.aiohttp import AiohttpSession
        logger.info(f"Используется прокси для Telegram API: {PROXY_URL}")
        session = AiohttpSession(proxy=PROXY_URL)

    bot = Bot(
        token=BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )
    dp = Dispatcher()
    dp.include_router(router)

    port = os.getenv("PORT")
    external_url = os.getenv("RENDER_EXTERNAL_URL")

    runner = None
    try:
        # Режим Webhook для Render (без самопинга — засыпает при простое и просыпается по сообщению)
        if external_url and port:
            from aiohttp import web
            from aiogram.webhook.aiohttp_server import SimpleRequestHandler

            base_url = external_url.rstrip("/")
            webhook_path = "/webhook"
            webhook_url = f"{base_url}{webhook_path}"
            secret_token = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:32]

            async def handle_ping(request):
                return web.Response(text="Bot is running!")

            app = web.Application()
            app.router.add_get("/", handle_ping)

            webhook_handler = SimpleRequestHandler(
                dispatcher=dp,
                bot=bot,
                handle_in_background=True,
                secret_token=secret_token,
            )
            webhook_handler.register(app, path=webhook_path)

            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "0.0.0.0", int(port))
            await site.start()
            logger.info(f"Webhook HTTP сервер запущен на порту {port}")

            await set_bot_commands(bot)
            await bot.set_webhook(
                url=webhook_url,
                secret_token=secret_token,
                drop_pending_updates=False,
            )
            logger.info(f"Webhook установлен ({webhook_url}). Бот переведен в экономный режим сна!")

            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, stop_event.set)
                except NotImplementedError:
                    pass

            await stop_event.wait()
            return

        # Локальный режим или хостинг без RENDER_EXTERNAL_URL: Polling
        if port:
            try:
                from aiohttp import web

                async def handle_ping(request):
                    return web.Response(text="Bot is running!")

                app = web.Application()
                app.router.add_get("/", handle_ping)
                runner = web.AppRunner(app)
                await runner.setup()
                site = web.TCPSite(runner, "0.0.0.0", int(port))
                await site.start()
                logger.info(f"Healthcheck HTTP сервер запущен на порту {port}")
            except Exception as e:
                logger.warning(f"Не удалось запустить healthcheck сервер: {e}")

        await set_bot_commands(bot)
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Бот успешно запущен (Polling) и готов к работе!")
        await dp.start_polling(bot)

    finally:
        logger.info("Завершение работы бота и освобождение ресурсов...")
        if runner:
            await runner.cleanup()
        await sc_api.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
