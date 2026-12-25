# bot.py
import asyncio
import io
import logging
import os
from pathlib import Path

import aiohttp
from aiohttp import web
from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession
from telethon.tl.functions.account import UpdateUsernameRequest
from telethon.tl.functions.channels import CreateChannelRequest, JoinChannelRequest
from telethon.tl.functions.photos import UploadProfilePhotoRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("userbot")

# ─── ENV ─────────────────────────────────────────────────────────────────────
BOT_TOKEN = os.environ["BOT_TOKEN"]                    # токен от @BotFather
TG_API_ID = int(os.environ["TG_API_ID"])               # my.telegram.org/apps
TG_API_HASH = os.environ["TG_API_HASH"]                # my.telegram.org/apps
GIGACHAT_CREDENTIALS = os.environ["GIGACHAT_CREDENTIALS"]
GIGACHAT_SCOPE = os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
GIGACHAT_MODEL = os.environ.get("GIGACHAT_MODEL", "GigaChat")
SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", "Ты — уверенный, дерзкий ассистент.")
PORT = int(os.environ.get("PORT", 10000))
ALLOWED_USERS = {int(x) for x in os.environ.get("ALLOWED_USERS", "").split(",") if x.strip()}

SESSION_FILE = Path("session.txt")

# ─── GigaChat (клиент создаём на каждый запрос — обходит проблему
#     «через 15 минут перестаёт работать», токен всегда свежий) ───────────────
async def ask_gigachat(user_text: str) -> str:
    def _call():
        with GigaChat(
            credentials=GIGACHAT_CREDENTIALS,
            scope=GIGACHAT_SCOPE,
            model=GIGACHAT_MODEL,
            verify_ssl_certs=False,
        ) as g:
            chat = Chat(messages=[
                Messages(role=MessagesRole.SYSTEM, content=SYSTEM_PROMPT),
                Messages(role=MessagesRole.USER, content=user_text),
            ])
            return g.chat(chat).choices[0].message.content
    return await asyncio.to_thread(_call)

async def download_image(url: str) -> bytes:
    async with aiohttp.ClientSession() as s:
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
            r.raise_for_status()
            return await r.read()

# ─── state ───────────────────────────────────────────────────────────────────
login_states: dict[int, dict] = {}
userbot: TelegramClient | None = None
our_sent_ids: set[int] = set()

auth_bot = TelegramClient("auth_bot", TG_API_ID, TG_API_HASH)

# ─── userbot handler (команды шлются в Saved Messages) ───────────────────────
async def register_userbot_handlers(ub: TelegramClient):
    @ub.on(events.NewMessage)
    async def ub_handler(event):
        me = await ub.get_me()
        if not (event.is_private and event.chat_id == me.id):
            return
        # защита от петли: пропускаем сообщения, которые мы сами отправили
        if event.id in our_sent_ids:
            our_sent_ids.discard(event.id)
            return

        text = (event.raw_text or "").strip()
        if not text:
            return

        if text.startswith("!"):
            parts = text.split(maxsplit=2)
            cmd = parts[0].lower()
            try:
                if cmd == "!avatar" and len(parts) >= 2:
                    data = await download_image(parts[1])
                    f = io.BytesIO(data); f.name = "avatar.jpg"
                    await ub(UploadProfilePhotoRequest(await ub.upload_file(f)))
                    resp = "Аватарка обновлена."
                elif cmd == "!nick" and len(parts) >= 2:
                    await ub(UpdateUsernameRequest(parts[1]))
                    resp = f"Ник: @{parts[1]}"
                elif cmd == "!join" and len(parts) >= 2:
                    entity = await ub.get_entity(parts[1])
                    await ub(JoinChannelRequest(entity))
                    resp = f"Подписка: {parts[1]}"
                elif cmd == "!create_channel" and len(parts) >= 2:
                    title = parts[1]
                    about = parts[2] if len(parts) > 2 else ""
                    r = await ub(CreateChannelRequest(title=title, about=about, megagroup=True))
                    resp = f"Канал: {r.chats[0].title}"
                elif cmd == "!send" and len(parts) >= 3:
                    entity = await ub.get_entity(parts[1])
                    await ub.send_message(entity, parts[2])
                    resp = "Отправлено."
                elif cmd == "!help":
                    resp = ("!avatar <url> | !nick <name> | !join <ch> | "
                            "!create_channel <title> | !send <chat> <text>. "
                            "Обычный текст → GigaChat.")
                else:
                    resp = "Неизвестная команда. !help"
            except Exception as e:
                log.exception("cmd error")
                resp = f"Ошибка: {e}"
            sent = await event.reply(resp)
            our_sent_ids.add(sent.id)
        else:
            try:
                ans = await ask_gigachat(text)
            except Exception as e:
                log.exception("gigachat error")
                ans = f"GigaChat недоступен: {e}"
            sent = await event.reply(ans)
            our_sent_ids.add(sent.id)

# ─── запуск userbot из готовой сессии ────────────────────────────────────────
async def start_userbot(session_str: str):
    global userbot
    ub = TelegramClient(StringSession(session_str), TG_API_ID, TG_API_HASH)
    await ub.connect()
    if not await ub.is_user_authorized():
        await ub.disconnect()
        raise RuntimeError("Сессия не авторизована")
    if userbot is not None:
        try: await userbot.disconnect()
        except Exception: pass
    me = await ub.get_me()
    log.info("Userbot started as %s (id=%s)", me.username, me.id)
    our_sent_ids.clear()
    userbot = ub
    await register_userbot_handlers(ub)
    return ub

# ─── auth bot ────────────────────────────────────────────────────────────────
@auth_bot.on(events.NewMessage)
async def auth_handler(event):
    global userbot
    uid = event.sender_id
    if ALLOWED_USERS and uid not in ALLOWED_USERS:
        return

    text = (event.raw_text or "").strip()

    if text == "/start":
        if userbot is not None:
            await event.reply("Userbot активен. Команды шли в Saved Messages. /relogin — переавторизация.")
        elif SESSION_FILE.exists():
            await event.reply("Файл сессии есть, но userbot не запущен. /relogin — переавторизация.")
        else:
            await event.reply("Отправь /login (авторизация по телефону) или /session <string> (готовая сессия).")
        return

    if text == "/relogin":
        if userbot is not None:
            try: await userbot.disconnect()
            except Exception: pass
        userbot = None
        if SESSION_FILE.exists():
            SESSION_FILE.unlink()
        await event.reply("Сессия удалена. /login для новой авторизации.")
        return

    if text.startswith("/session "):
        session_str = text[9:].strip()
        try:
            await start_userbot(session_str)
            SESSION_FILE.write_text(session_str)
            await event.reply("✅ Сессия установлена и userbot активирован.")
        except Exception as e:
            await event.reply(f"Ошибка: {e}")
        return

    if text == "/login":
        st = login_states.get(uid)
        if st:
            try: await st["client"].disconnect()
            except Exception: pass
        c = TelegramClient(StringSession(), TG_API_ID, TG_API_HASH)
        await c.connect()
        login_states[uid] = {"client": c, "state": "phone"}
        await event.reply("Отправь номер телефона (+7XXXXXXXXXX):")
        return

    st = login_states.get(uid)
    if not st:
        return

    if st["state"] == "phone":
        try:
            sent = await st["client"].send_code_request(text)
            st["phone"] = text
            st["hash"] = sent.phone_code_hash
            st["state"] = "code"
            await event.reply("Код отправлен. Пришли код из Telegram:")
        except Exception as e:
            await event.reply(f"Ошибка: {e}")
        return

    if st["state"] == "code":
        try:
            await st["client"].sign_in(phone=st["phone"], code=text, phone_code_hash=st["hash"])
        except SessionPasswordNeededError:
            st["state"] = "password"
            await event.reply("Введи пароль 2FA:")
            return
        except Exception as e:
            await event.reply(f"Ошибка: {e}")
            return
        session_str = st["client"].session.save()
        SESSION_FILE.write_text(session_str)
        if userbot is not None:
            try: await userbot.disconnect()
            except Exception: pass
        userbot = st["client"]
        del login_states[uid]
        our_sent_ids.clear()
        await register_userbot_handlers(userbot)
        await event.reply("✅ Авторизация успешна! Userbot запущен. Команды → Saved Messages.")
        return

    if st["state"] == "password":
        try:
            await st["client"].sign_in(password=text)
        except Exception as e:
            await event.reply(f"Ошибка: {e}")
            return
        session_str = st["client"].session.save()
        SESSION_FILE.write_text(session_str)
        if userbot is not None:
            try: await userbot.disconnect()
            except Exception: pass
        userbot = st["client"]
        del login_states[uid]
        our_sent_ids.clear()
        await register_userbot_handlers(userbot)
        await event.reply("✅ Авторизация успешна! Userbot запущен.")
        return

# ─── web (для UptimeRobot) ───────────────────────────────────────────────────
async def health(_request):
    return web.Response(text="OK")

async def start_web():
    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("Health server on :%s", PORT)

# ─── main ────────────────────────────────────────────────────────────────────
async def main():
    await start_web()
    await auth_bot.start(bot_token=BOT_TOKEN)
    log.info("Auth bot started")

    if SESSION_FILE.exists():
        try:
            await start_userbot(SESSION_FILE.read_text().strip())
        except Exception as e:
            log.exception("Failed to restore session: %s", e)

    await auth_bot.run_until_disconnected()

if __name__ == "__main__":
    asyncio.run(main())