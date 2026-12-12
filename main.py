import asyncio
import logging
import os
import sys
import tempfile
import time
from collections import deque
from logging.handlers import RotatingFileHandler

import aiohttp
import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.types import BotCommand
from datetime import datetime, timedelta, timezone

from bot.handlers import register_handlers
from config import (
    BASE_DIR,
    DIGEST_HOUR_UTC,
    DISABLE_WEB,
    MIRROR_ACTIVE_FILE,
    MIRROR_STATS_FILE,
    PORT,
    SHADOW_ACTIVE_FILE,
    SHADOW_STATS_FILE,
    SHADOW_STRATEGIES,
    SYMBOLS_WHITELIST,
    TELEGRAM_TOKEN,
    USER_ID,
    WEB_HOST,
    WEB_URL,
    validate_config,
)
from core.api import get_all_tickers
from core.net import port_available
from core.pump_detector import PRICE_HISTORY, reset_pump_detector
from core.state import AppContext, BotState
from core.tracker import SignalTracker
from core.websocket import (
    expiry_loop,
    monitor_active_signals,
    reconcile_active_signals,
    websocket_listener,
)
from web.app import app


def setup_logging() -> None:
    formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(name)s - %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        root.addHandler(stream)

    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        try:
            file_handler = RotatingFileHandler(
                BASE_DIR / "bot.log",
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        except OSError:
            pass


setup_logging()
logger = logging.getLogger(__name__)


async def wait_for_tickers(
    session: aiohttp.ClientSession, attempts: int = 5
) -> dict[str, dict]:
    for attempt in range(1, attempts + 1):
        tickers = await get_all_tickers(session)
        if tickers:
            return tickers
        logger.warning(
            "Не удалось получить список тикеров (попытка %s/%s)", attempt, attempts
        )
        if attempt < attempts:
            await asyncio.sleep(5.0)
    raise RuntimeError(
        "BingX не вернул список тикеров. Проверьте интернет/доступ к API."
    )


async def keep_alive() -> None:
    while True:
        await asyncio.sleep(600)
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(f"{WEB_URL}/health") as response:
                    logger.info("Keep-alive: HTTP %s", response.status)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Keep-alive не прошёл: %s", exc)


async def daily_digest(ctx) -> None:
    """Evening Telegram digest: epoch summary + R-curve photo."""
    from aiogram.types import FSInputFile

    from bot.digest import build_equity_photo, load_outcomes

    while True:
        if DIGEST_HOUR_UTC < 0:
            return
        now = datetime.now(timezone.utc)
        target = now.replace(
            hour=DIGEST_HOUR_UTC, minute=0, second=0, microsecond=0
        )
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep((target - now).total_seconds() + 60)
        try:
            text = ctx.tracker.get_stats_text(ctx.state.session_start)
            if getattr(ctx, "shadow_tracker", None) is not None:
                text += (
                    "\n\n🧪 <b>Тени-стратегии</b> "
                    "(виртуально, не отправляются):\n"
                    + ctx.shadow_tracker.strategy_table_text()
                )
            await ctx.bot.send_message(
                ctx.user_id,
                "📬 <b>Ежедневная сводка</b>\n\n" + text,
            )

            outcomes = load_outcomes()
            photo = None
            try:
                with tempfile.NamedTemporaryFile(
                    suffix=".png", delete=False
                ) as tmp:
                    photo = build_equity_photo(outcomes, tmp.name)
            except Exception as exc:
                logger.warning("Не удалось построить кривую R: %s", exc)
            if photo is not None:
                try:
                    await ctx.bot.send_photo(
                        ctx.user_id,
                        FSInputFile(str(photo)),
                        caption="📈 Кривая эпохи (накопленный R)",
                    )
                finally:
                    try:
                        os.remove(str(photo))
                    except OSError:
                        pass
            logger.info("Дайджест отправлен")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Не удалось отправить дайджест: %s", exc)


async def _reconcile_then_monitor(
    session: aiohttp.ClientSession, ctx: AppContext
) -> None:
    await asyncio.sleep(3)
    try:
        await reconcile_active_signals(session, ctx)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Ошибка сверки сигналов: %s", exc)

    await asyncio.gather(
        monitor_active_signals(session, ctx),
        expiry_loop(ctx),
    )


async def run() -> None:
    validate_config()

    if not DISABLE_WEB and not port_available(WEB_HOST, PORT):
        raise RuntimeError(
            f"Порт {PORT} уже занят. Скорее всего, бот уже запущен.\n"
            "Остановите старый процесс (Ctrl+C в его окне) или измените "
            "PORT в .env."
        )

    # SignalTracker must be created before handlers: it restores open trades
    # from disk and fixes the old "55 pending forever" statistics.
    tracker = SignalTracker()
    shadow_tracker = None
    if SHADOW_STRATEGIES:
        # Candidate strategies trade virtually in a separate tracker:
        # no Telegram messages, their own stats/journal/files.
        shadow_tracker = SignalTracker(
            stats_file=str(SHADOW_STATS_FILE),
            active_file=str(SHADOW_ACTIVE_FILE),
        )
        logger.info(
            "Тени-стратегии (виртуально, без отправки): %s",
            ", ".join(SHADOW_STRATEGIES),
        )
    # Champion mirrors: every live entry re-traded with the challenger
    # geometry (MIRROR_*), in their own files.
    mirror_tracker = SignalTracker(
        stats_file=str(MIRROR_STATS_FILE),
        active_file=str(MIRROR_ACTIVE_FILE),
    )
    logger.info(
        "Зеркала-претенденты: чемпион торгует своими уровнями, зеркала — "
        "стоп %.1f ATR / TP %.2f/%.2f/%.2f ATR",
        1.0,
        1.5,
        1.75,
        2.5,
    )
    state = BotState()
    bot = Bot(
        TELEGRAM_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    ctx = AppContext(
        bot=bot,
        tracker=tracker,
        state=state,
        user_id=int(USER_ID),  # validate_config guarantees this is not None
        web_url="" if DISABLE_WEB else WEB_URL,
        shadow_tracker=shadow_tracker,
        mirror_tracker=mirror_tracker,
    )
    register_handlers(
        dp, tracker, reset_pump_detector, state, ctx.user_id,
        shadow_tracker=shadow_tracker,
    )

    def _tracker_notify(text: str) -> None:
        """Schedule a tracker follow-up without blocking the pipeline."""

        async def _send() -> None:
            try:
                await bot.send_message(ctx.user_id, text)
            except Exception as exc:  # follow-ups must never break tracking
                logger.warning("Не доставлено уведомление трекера: %s", exc)

        try:
            asyncio.create_task(_send())
        except RuntimeError:  # no running loop (e.g. early startup)
            pass

    tracker.set_notify(_tracker_notify)

    try:
        try:
            await bot.set_my_commands(
                [
                    BotCommand(
                        command="start", description="▶️ Запустить мониторинг"
                    ),
                    BotCommand(
                        command="status",
                        description="ℹ️ Статус и активные сигналы",
                    ),
                    BotCommand(command="stats", description="📊 Статистика"),
                    BotCommand(
                        command="stop", description="🛑 Остановить мониторинг"
                    ),
                ]
            )
        except TelegramUnauthorizedError as exc:
            raise RuntimeError(
                "Telegram отклонил TELEGRAM_TOKEN (401 Unauthorized).\n"
                "Токен недействителен, отозван или принадлежит удалённому боту.\n"
                "Получите актуальный токен: @BotFather -> /mybots -> ваш бот -> "
                "API Token (или /newbot для нового бота).\n"
                "Обновите TELEGRAM_TOKEN в .env и перезапустите бота.\n"
                "Проверка без запуска: python main.py --check-telegram"
            ) from exc

        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            tickers = await wait_for_tickers(session)
            symbols = sorted(tickers)
            if SYMBOLS_WHITELIST:
                wanted = set(SYMBOLS_WHITELIST)
                symbols = [s for s in symbols if s in wanted]
                missing = wanted - set(symbols)
                if missing:
                    logger.warning(
                        "Белый список: нет на бирже (проверьте написание): %s",
                        ", ".join(sorted(missing)),
                    )
                logger.info(
                    "Белый список инструментов: мониторим %s из %s: %s",
                    len(symbols),
                    len(wanted),
                    ", ".join(symbols),
                )
            logger.info("Ликвидных USDT-пар: %s", len(symbols))

            now = time.time()
            for symbol, info in tickers.items():
                PRICE_HISTORY[symbol] = deque([(now, float(info["price"]))])

            tasks: list[asyncio.Task] = [
                asyncio.create_task(
                    dp.start_polling(bot), name="telegram-polling"
                ),
                asyncio.create_task(
                    websocket_listener(session, symbols, ctx),
                    name="bingx-websocket",
                ),
                asyncio.create_task(
                    _reconcile_then_monitor(session, ctx),
                    name="signal-monitor",
                ),
                asyncio.create_task(
                    daily_digest(ctx), name="daily-digest"
                ),
            ]

            if not DISABLE_WEB:
                server = uvicorn.Server(
                    uvicorn.Config(
                        app,
                        host=WEB_HOST,
                        port=PORT,
                        log_level="warning",
                        access_log=False,
                    )
                )
                # asyncio.run() owns Ctrl+C handling; uvicorn must not steal
                # SIGINT, otherwise only the web server would stop.
                server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
                tasks.append(
                    asyncio.create_task(server.serve(), name="web-server")
                )
                tasks.append(asyncio.create_task(keep_alive(), name="keep-alive"))
                logger.info("Веб-интерфейс: %s", WEB_URL)

            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await bot.session.close()
        logger.info("Бот остановлен, ресурсы освобождены.")


async def check_telegram_token() -> int:
    """Verify TELEGRAM_TOKEN with a real getMe request (no bot startup)."""
    validate_config()
    bot = Bot(
        TELEGRAM_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        me = await bot.get_me()
        print(f"Токен действителен: @{me.username} (id={me.id})")
        return 0
    except TelegramUnauthorizedError:
        print(
            "Ошибка: Telegram отклонил TELEGRAM_TOKEN (401 Unauthorized).\n"
            "Токен недействителен или отозван. Получите новый у @BotFather."
        )
        return 1
    finally:
        await bot.session.close()


if __name__ == "__main__":
    if "--check" in sys.argv:
        try:
            validate_config()
        except RuntimeError as exc:
            print(exc)
            raise SystemExit(1) from exc
        print("Конфигурация корректна.")
        raise SystemExit(0)

    if "--check-telegram" in sys.argv:
        try:
            code = asyncio.run(check_telegram_token())
        except RuntimeError as exc:
            print(exc)
            code = 1
        except Exception as exc:
            print(f"Не удалось проверить токен: {exc}")
            code = 1
        raise SystemExit(code)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Остановлено пользователем.")
    except RuntimeError as exc:
        # Configuration / startup errors are expected to be readable.
        logger.error("%s", exc)
        raise SystemExit(1) from exc
    except Exception as exc:
        logger.exception("Критическая ошибка: %s", exc)
        raise SystemExit(1) from exc
