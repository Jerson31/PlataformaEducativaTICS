import argparse
import asyncio
from datetime import timedelta
import logging
from math import ceil
import os
from time import monotonic

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Bot, Update
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from app.config import Settings
from app.messaging.accounts import bot_username, configured
from app.messaging.delivery import LIMA

logger = logging.getLogger("teamproof.telegram")
HELP = ("/start — bienvenida y vinculación\n/ayuda — comandos disponibles\n"
        "/tareas — actividades asignadas\n/pendientes — actividades no completadas\n"
        "/bloqueo — reportar un bloqueo\n/cancelar — cancelar la operación actual")


class InternalError(Exception):
    pass


class InternalClient:
    def __init__(self, settings: Settings):
        origin = httpx.URL(settings.internal_api_url.rstrip("/"))
        if (not origin.host or origin.username or origin.password or origin.query or origin.fragment
                or origin.scheme not in {"http", "https"}
                or (origin.scheme == "http" and origin.host not in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError("La URL interna debe usar HTTP en loopback o HTTPS sin credenciales.")
        self.client = httpx.AsyncClient(
            base_url=str(origin) + "/interno/telegram/", timeout=8,
            headers={"Authorization": f"Bearer {settings.internal_api_key.get_secret_value()}"},
            follow_redirects=False, trust_env=False,
        )

    async def post(self, route: str, data: dict | None = None) -> dict:
        try:
            response = await self.client.post(route, json=data)
            if response.status_code in {400, 403, 404, 409, 422}:
                detail = response.json().get("detail")
                if isinstance(detail, str):
                    raise InternalError(detail)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            raise InternalError("TeamProof AI no está disponible. Intenta nuevamente en unos minutos.") from error


async def deliver_once(bot: Bot, service: InternalClient) -> tuple[int, int]:
    try:
        batch = (await service.post("notificaciones/reclamar"))["notifications"]
    except InternalError:
        logger.warning("No se pudieron consultar los recordatorios.")
        return 0, 1
    sent = errors = 0
    for item in batch:
        outcome, delay = "enviada", 0
        try:
            async with asyncio.timeout(12):
                await bot.send_message(chat_id=item["chat_id"], text=item["text"])
            sent += 1
        except RetryAfter as error:
            interval = error.retry_after
            delay = max(0, ceil(interval.total_seconds() if isinstance(interval, timedelta) else interval))
            outcome, delay = ("reintento", delay) if delay <= 604800 else ("fallida", 0)
        except BadRequest:
            outcome = "fallida"
        except (NetworkError, TimeoutError):
            outcome = "reintento"
        except TelegramError:
            outcome = "fallida"
        errors += outcome != "enviada"
        try:
            await service.post("notificaciones/resultado", {
                "id": item["id"], "claim": item["claim"], "outcome": outcome, "retry_after": delay,
            })
        except InternalError:
            errors += 1
            logger.warning("No se pudo confirmar una entrega en TeamProof AI.")
    return sent, errors


def identity(update: Update) -> dict:
    return {
        "telegram_id": update.effective_user.id, "chat_id": update.effective_chat.id, "chat_type": "private",
    }


def clear(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("blocker", None)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear(context)
    if not context.args:
        await update.message.reply_text("Bienvenido a TeamProof AI. Vincula tu cuenta desde la web o usa /ayuda.")
        return
    await api_reply(update, context, "vincular", {"token": context.args[0]},
                    "Cuenta vinculada. Usa /tareas para consultar tus actividades.")


async def help_command(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear(context)
    await update.message.reply_text("Operación cancelada.")


async def api_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, route: str, data: dict, success: str) -> None:
    try:
        await context.bot_data["service"].post(route, {**identity(update), **data})
    except InternalError as error:
        await update.message.reply_text(str(error))
    else:
        await update.message.reply_text(success)


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str) -> None:
    clear(context)
    try:
        result = await context.bot_data["service"].post("tareas", {**identity(update), "mode": mode})
    except InternalError as error:
        await update.message.reply_text(str(error))
        return
    items = result["tasks"]
    if not items:
        await update.message.reply_text("No tienes actividades en progreso para reportar un bloqueo." if mode == "bloqueables"
                                        else "No tienes actividades para esta consulta.")
        return
    lines = [f"{index}. {item['title'][:110]} — {item['status']} · {item['deadline']} 23:59"
             for index, item in enumerate(items, 1)]
    if mode == "bloqueables":
        context.user_data["blocker"] = {"options": [item["id"] for item in items], "expires": monotonic() + 600}
        lines.append("Responde con el número de la actividad o usa /cancelar.")
    if result["more"]:
        lines.append("Se muestran las primeras 20 actividades. Consulta el resto en la web.")
    await update.message.reply_text("Fechas en hora de Lima.\n\n" + "\n".join(lines))


async def tasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await list_tasks(update, context, "todas")


async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await list_tasks(update, context, "pendientes")


async def blocker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await list_tasks(update, context, "bloqueables")


async def blocker_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state = context.user_data.get("blocker")
    if not state:
        return
    if monotonic() > state["expires"]:
        clear(context)
        await update.message.reply_text("La operación venció. Inicia otra con /bloqueo.")
        return
    reply = update.message.text.strip()
    if "activity_id" not in state:
        options = state["options"]
        if not (reply.isascii() and reply.isdecimal() and len(reply) <= 2 and 1 <= int(reply) <= len(options)):
            await update.message.reply_text("Responde con uno de los números de la lista.")
            return
        state["activity_id"] = options[int(reply) - 1]
        await update.message.reply_text("Describe la dificultad en un mensaje (hasta 3000 caracteres).")
    elif "description" not in state:
        if not 1 <= len(reply) <= 3000:
            await update.message.reply_text("Escribe una descripción de 1 a 3000 caracteres.")
            return
        state["description"] = reply
        await update.message.reply_text("Escribe confirmar para registrar el bloqueo o usa /cancelar.")
    elif reply.casefold() == "confirmar":
        clear(context)
        await api_reply(update, context, "bloqueos", {
            "activity_id": state["activity_id"], "description": state["description"],
        }, "Bloqueo registrado. Puedes resolverlo desde la web.")
    else:
        await update.message.reply_text("Escribe confirmar para registrar el bloqueo o usa /cancelar.")


def verify_bot_name(bot: Bot, settings: Settings) -> None:
    if bot.username.casefold() != bot_username(settings).casefold():
        raise ValueError("El nombre configurado no coincide con el bot del token.")


async def run_once(settings: Settings) -> int:
    service = InternalClient(settings)
    try:
        async with Bot(settings.telegram_bot_token.get_secret_value()) as bot:
            verify_bot_name(bot, settings)
            sent, errors = await deliver_once(bot, service)
            print(f"Envíos aceptados: {sent}. Incidencias: {errors}.")
            return int(bool(errors))
    finally:
        await service.client.aclose()


def run_polling(settings: Settings) -> None:
    async def setup(app: Application) -> None:
        verify_bot_name(app.bot, settings)
        service = InternalClient(settings)
        app.bot_data["service"] = service
        scheduler = AsyncIOScheduler(timezone=LIMA)
        scheduler.add_job(deliver_once, "interval", seconds=settings.telegram_reminder_interval_seconds,
                          args=(app.bot, service), max_instances=1, coalesce=True)
        scheduler.start()
        app.bot_data["scheduler"] = scheduler

    async def stop(app: Application) -> None:
        if scheduler := app.bot_data.get("scheduler"):
            scheduler.shutdown(wait=False)
        if service := app.bot_data.get("service"):
            await service.client.aclose()

    async def handle_error(_update, _context):
        logger.warning("No se pudo procesar una operación del bot.")

    app = Application.builder().token(settings.telegram_bot_token.get_secret_value()).post_init(setup).post_stop(stop).build()
    private = filters.ChatType.PRIVATE
    for name, handler in (("start", start), ("ayuda", help_command), ("tareas", tasks), ("pendientes", pending),
                          ("bloqueo", blocker), ("cancelar", cancel)):
        app.add_handler(CommandHandler(name, handler, filters=private))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, blocker_message))
    app.add_error_handler(handle_error)
    app.run_polling(stop_signals=None, allowed_updates=["message"], bootstrap_retries=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Proceso de Telegram de TeamProof AI.")
    parser.add_argument("--recordatorios-ahora", action="store_true", help="Ejecuta el ciclo de envío una vez.")
    args = parser.parse_args()
    os.environ["PTB_TIMEDELTA"] = "true"
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    for name in ("telegram", "httpx", "httpcore", "apscheduler"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        settings = Settings()
        if not configured(settings):
            print("Configura el token, nombre del bot y una clave interna de al menos 32 caracteres.")
            return 2
        if args.recordatorios_ahora:
            return asyncio.run(run_once(settings))
        run_polling(settings)
    except (ValueError, TelegramError, httpx.HTTPError, httpx.InvalidURL):
        print("No se pudo iniciar Telegram. Verifica el token, el nombre, la URL interna y la conexión.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
