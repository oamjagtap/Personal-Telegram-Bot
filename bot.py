"""Telegram bot: Fyers login + intraday alerts on the watchlist.

Run:  python bot.py
"""
import asyncio
import json
import logging
from datetime import datetime
from datetime import time as dtime
from html import escape

from telegram import BotCommand, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import config
import engine
import fyers_auth as fa
import scanner
from symbols import BOOK

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs URLs that contain the bot token
log = logging.getLogger("bot")

OWNER_FILE = config.DATA_DIR / "owner.json"
REMINDER_TIME = dtime(8, 45, tzinfo=fa.IST)  # weekdays, before the 9:15 open


# ---------------------------------------------------------------- owner lock
def get_owner_id() -> int | None:
    if config.TELEGRAM_CHAT_ID:
        return int(config.TELEGRAM_CHAT_ID)
    if OWNER_FILE.exists():
        return json.loads(OWNER_FILE.read_text()).get("chat_id")
    return None


async def authorised(update: Update) -> bool:
    chat_id = update.effective_chat.id
    owner = get_owner_id()
    if owner is None:
        OWNER_FILE.write_text(json.dumps({"chat_id": chat_id}))
        log.info("Bot claimed by chat %s", chat_id)
        await update.effective_message.reply_text(
            f"This bot is now locked to you (chat id {chat_id}).")
        return True
    if chat_id != owner:
        await update.effective_message.reply_text("Sorry, this is a private bot.")
        return False
    return True


# ---------------------------------------------------------------- login flow
def _profile_line(profile: dict) -> str:
    name = profile.get("name") or profile.get("display_name") or ""
    fy_id = profile.get("fy_id") or ""
    return f"{name} ({fy_id})".strip(" ()") or "your Fyers account"


async def _login_ok(update: Update, ctx: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    ctx.chat_data.pop("awaiting_auth_code", None)
    profile = await asyncio.to_thread(fa.get_profile, token) or {}
    await update.effective_message.reply_text(
        f"✅ Logged in to Fyers as {_profile_line(profile)}.\n"
        "Access token saved for today. You're set for the market.")


def auto_login_usable(ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    return config.AUTO_LOGIN_ENABLED and not ctx.bot_data.get("auto_login_blocked")


async def try_auto_login(ctx: ContextTypes.DEFAULT_TYPE) -> tuple[str | None, str | None]:
    """(token, error). A credential error blocks further auto attempts until restart,
    so a wrong PIN can never be retried into an account lock."""
    try:
        return await asyncio.to_thread(fa.auto_login), None
    except fa.CredentialError as e:
        ctx.bot_data["auto_login_blocked"] = True
        log.error("Auto-login credentials rejected, auto-login paused: %s", e)
        return None, (f"{e}\n\nAuto-login is paused so the account doesn't get locked. "
                      "Fix FYERS_CLIENT_ID / FYERS_PIN / FYERS_TOTP_SECRET in .env "
                      "and restart the bot.")
    except fa.LoginError as e:
        log.warning("Auto-login failed: %s", e)
        return None, str(e)


async def do_login(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message

    if auto_login_usable(ctx):
        await msg.reply_text("🔐 Logging in to Fyers automatically…")
        token, error = await try_auto_login(ctx)
        if token:
            await _login_ok(update, ctx, token)
            return
        await msg.reply_text(f"⚠️ Auto-login failed: {error}\n\nFalling back to manual login.")
    elif ctx.bot_data.get("auto_login_blocked"):
        await msg.reply_text("ℹ️ Auto-login is paused (credentials were rejected). Using manual login.")

    url = await asyncio.to_thread(fa.login_url)
    ctx.chat_data["awaiting_auth_code"] = True
    await msg.reply_text(
        "🔐 <b>Fyers login</b>\n\n"
        f"1. Open this link and log in: <a href=\"{url}\">Login to Fyers</a>\n"
        f"2. You'll land on <code>{config.FYERS_REDIRECT_URL}</code>. "
        "Copy the full address from the browser bar (it contains <code>auth_code=</code>).\n"
        "3. Paste it here.",
        parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    session = await asyncio.to_thread(fa.current_session)
    if session:
        _, profile = session
        await update.effective_message.reply_text(
            f"✅ Already logged in today as {_profile_line(profile)}.\n"
            "Use /login to force a fresh login.")
        return
    await do_login(update, ctx)


async def login_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await authorised(update):
        await do_login(update, ctx)


async def status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    session = await asyncio.to_thread(fa.current_session)
    saved = fa.load_token()
    if session:
        text = (f"✅ Logged in as {_profile_line(session[1])}\n"
                f"Token created: {saved.get('created_at')}")
    else:
        text = "❌ No valid Fyers session for today. Send /start to log in."
    if auto_login_usable(ctx):
        mode = "automatic (TOTP), auto-login weekdays 8:45 IST"
    elif ctx.bot_data.get("auto_login_blocked"):
        mode = "manual (auto-login paused: credentials rejected)"
    else:
        mode = "manual (link + paste)"
    alerts = "⏸ paused" if ctx.bot_data.get("alerts_paused") else "▶️ on (every 5 min, 9:15–15:30)"
    await update.effective_message.reply_text(
        f"{text}\nLogin mode: {mode}\nAlerts: {alerts}\n"
        f"Watchlist: {', '.join(config.read_watchlist()) or '-'}")


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    auth_code = fa.extract_auth_code(update.effective_message.text or "")
    if not auth_code:
        if ctx.chat_data.get("awaiting_auth_code"):
            await update.effective_message.reply_text(
                "That doesn't look like the redirect URL. Paste the full address that "
                "contains auth_code=, or send /login for a new link.")
        else:
            await update.effective_message.reply_text(HELP, parse_mode=ParseMode.HTML)
        return
    await update.effective_message.reply_text("Got it, generating access token…")
    try:
        token = await asyncio.to_thread(fa.exchange_auth_code, auth_code)
    except fa.LoginError as e:
        await update.effective_message.reply_text(
            f"❌ {e}\nAuth codes expire quickly and work once. Send /login for a fresh link.")
        return
    await _login_ok(update, ctx, token)


# ---------------------------------------------------------------- watchlist & alerts
HELP = (
    "<b>Login</b>\n/start · /login · /status\n\n"
    "<b>Watchlist</b> (also editable in .env, picked up automatically)\n"
    "/watchlist: show it\n/add SBIN TCS: add stocks\n/remove SBIN: remove one\n\n"
    "<b>Analysis</b>\n/check SBIN: trend, EMA, VWAP, RSI, nearest S/R\n/levels SBIN: today's key levels\n\n"
    "<b>Alerts</b>\n/alerts: which alert types are on\n/alerts off ema volume · /alerts on ema\n"
    "/pause · /resume: stop / restart all alerts"
)


async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await authorised(update):
        await update.effective_message.reply_text(HELP, parse_mode=ParseMode.HTML)


async def watchlist_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    ok, bad = await asyncio.to_thread(scanner.Scanner.resolve_watchlist)
    lines = [f"<b>Watchlist ({len(ok)})</b>"] + [f"• {escape(n)}  <i>{escape(fy)}</i>" for n, fy in ok]
    for name, sugg in bad:
        hint = f" Did you mean: {escape(', '.join(sugg))}?" if sugg else ""
        lines.append(f"⚠️ {escape(name)}: not found, skipped.{hint}")
    if not ok and not bad:
        lines.append("Empty. Add stocks with /add SBIN TCS")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def add_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    if not ctx.args:
        await update.effective_message.reply_text("Usage: /add SBIN TCS NIFTYBANK")
        return
    current = config.read_watchlist()
    added, failed = [], []
    for raw in ctx.args:
        name = raw.strip(",").upper()
        if not name:
            continue
        if await asyncio.to_thread(BOOK.resolve, name):
            if name not in current:
                current.append(name)
                added.append(name)
        else:
            sugg = await asyncio.to_thread(BOOK.suggest, name)
            failed.append(f"{name}" + (f" (did you mean {', '.join(sugg)}?)" if sugg else ""))
    if added:
        config.write_watchlist(current)
    msg = []
    if added:
        msg.append(f"✅ Added: {', '.join(added)}")
    if failed:
        msg.append(f"❌ Not found: {'; '.join(failed)}")
    if not msg:
        msg.append("Already in the watchlist.")
    msg.append(f"Watchlist: {', '.join(current)}")
    await update.effective_message.reply_text("\n".join(msg))


async def remove_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    if not ctx.args:
        await update.effective_message.reply_text("Usage: /remove SBIN")
        return
    drop = {a.strip(",").upper() for a in ctx.args}
    current = config.read_watchlist()
    kept = [s for s in current if s not in drop]
    removed = [s for s in current if s in drop]
    if removed:
        config.write_watchlist(kept)
    await update.effective_message.reply_text(
        (f"🗑 Removed: {', '.join(removed)}" if removed else "None of those were in the watchlist.")
        + f"\nWatchlist: {', '.join(kept) or '-'}")


async def _analysis(update: Update, ctx: ContextTypes.DEFAULT_TYPE, fn, usage: str) -> None:
    if not await authorised(update):
        return
    if not ctx.args:
        await update.effective_message.reply_text(usage)
        return
    for name in ctx.args[:5]:
        try:
            text = await asyncio.to_thread(fn, name.upper())
        except scanner.NotLoggedIn:
            text = "❌ Not logged in to Fyers today. Send /start first."
        except Exception as e:
            log.exception("analysis failed")
            text = f"❌ {escape(name.upper())}: {escape(str(e))}"
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def check_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _analysis(update, ctx, scanner.snapshot, "Usage: /check SBIN")


async def levels_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _analysis(update, ctx, scanner.levels_report, "Usage: /levels SBIN")


async def alerts_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorised(update):
        return
    args = [a.lower() for a in ctx.args]
    if len(args) >= 2 and args[0] in ("on", "off"):
        unknown = [a for a in args[1:] if a not in engine.ALERT_TYPES]
        for a in args[1:]:
            if a in engine.ALERT_TYPES:
                scanner.set_type(a, args[0] == "on")
        if unknown:
            await update.effective_message.reply_text(f"Unknown type(s): {', '.join(unknown)}")
    off = scanner.disabled_types()
    lines = ["<b>Alert types</b>"]
    for name, (_, desc) in engine.ALERT_TYPES.items():
        lines.append(f"{'❌' if name in off else '✅'} <code>{name}</code>: {escape(desc)}")
    lines.append("\nSwitch with e.g. <code>/alerts off volume vwap</code> or <code>/alerts on volume</code>")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def pause_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await authorised(update):
        ctx.bot_data["alerts_paused"] = True
        await update.effective_message.reply_text("⏸ Alerts paused. /resume to restart.")


async def resume_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await authorised(update):
        ctx.bot_data["alerts_paused"] = False
        await update.effective_message.reply_text("▶️ Alerts resumed.")


# ---------------------------------------------------------------- 5-min scan
SCANNER = scanner.Scanner()
SCAN_START, SCAN_END = dtime(9, 20), dtime(15, 32)


def _chunks(messages: list[str], limit: int = 3800) -> list[str]:
    """Packs alert blocks into as few Telegram messages as possible."""
    out, cur = [], ""
    for m in messages:
        if cur and len(cur) + len(m) + 2 > limit:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{m}" if cur else m
    if cur:
        out.append(cur)
    return out


async def scan_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    now = datetime.now(fa.IST)
    if now.weekday() >= 5 or not (SCAN_START <= now.time() <= SCAN_END):
        return
    owner = get_owner_id()
    if owner is None or ctx.bot_data.get("alerts_paused"):
        return
    try:
        messages, notices = await asyncio.to_thread(SCANNER.scan, now)
    except scanner.NotLoggedIn as e:
        if ctx.bot_data.get("not_logged_in_warned") != now.date():
            ctx.bot_data["not_logged_in_warned"] = now.date()
            await ctx.bot.send_message(owner, f"❌ Alerts can't run: not logged in to Fyers ({e}). Send /start.")
        return
    except Exception:
        log.exception("Scan failed")
        return
    for text in notices + _chunks(messages):
        await ctx.bot.send_message(owner, text, parse_mode=ParseMode.HTML)
    if messages:
        log.info("Sent %d alert blocks", len(messages))


def seconds_to_next_candle(offset: int = 20) -> float:
    """Seconds until 20 s after the next 5-minute boundary (gives Fyers time to close the candle)."""
    now = datetime.now(fa.IST)
    into = (now.minute % 5) * 60 + now.second + now.microsecond / 1e6
    wait = 300 - into + offset
    return wait if wait > 0 else wait + 300


# ---------------------------------------------------------------- morning login
async def morning_login(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Weekdays 8:45 IST: log in automatically (or remind, if auto-login isn't usable)."""
    owner = get_owner_id()
    if owner is None or await asyncio.to_thread(fa.current_session):
        return
    if not auto_login_usable(ctx):
        await ctx.bot.send_message(owner, "⏰ Market opens at 9:15. Send /start to log in to Fyers.")
        return
    token, error = await try_auto_login(ctx)
    if token:
        profile = await asyncio.to_thread(fa.get_profile, token) or {}
        await ctx.bot.send_message(
            owner, f"☀️ Good morning! Auto-logged in to Fyers as {_profile_line(profile)}. Ready for 9:15.")
    else:
        await ctx.bot.send_message(owner, f"⚠️ Morning auto-login failed: {error}\nSend /start to log in.")


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Unhandled error", exc_info=ctx.error)


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("start", "Log in to Fyers (skips if already logged in today)"),
        BotCommand("login", "Force a fresh Fyers login"),
        BotCommand("status", "Login & alert status"),
        BotCommand("watchlist", "Show the watchlist"),
        BotCommand("add", "Add stocks: /add SBIN TCS"),
        BotCommand("remove", "Remove stocks: /remove SBIN"),
        BotCommand("check", "Trend snapshot: /check SBIN"),
        BotCommand("levels", "Key levels: /levels SBIN"),
        BotCommand("alerts", "Turn alert types on/off"),
        BotCommand("pause", "Pause all alerts"),
        BotCommand("resume", "Resume alerts"),
        BotCommand("help", "All commands"),
    ])


def main() -> None:
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("login", login_cmd))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("watchlist", watchlist_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("remove", remove_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.add_handler(CommandHandler("levels", levels_cmd))
    app.add_handler(CommandHandler("alerts", alerts_cmd))
    app.add_handler(CommandHandler("pause", pause_cmd))
    app.add_handler(CommandHandler("resume", resume_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)

    if app.job_queue:
        # PTB days: 0 = Sunday ... 6 = Saturday
        app.job_queue.run_daily(morning_login, REMINDER_TIME, days=(1, 2, 3, 4, 5))
        app.job_queue.run_repeating(scan_job, interval=300, first=seconds_to_next_candle(),
                                    name="scan")
    else:
        log.warning("Job queue unavailable (pip install \"python-telegram-bot[job-queue]\"); "
                    "morning reminder disabled.")

    log.info("Bot running. Auto-login: %s", config.AUTO_LOGIN_ENABLED)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
