"""
AdBot Telegram Control Bot
Controls all AdBot features via Telegram inline buttons & messages
"""
import asyncio
import os
import sys
import logging
from datetime import datetime
from pathlib import Path

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes, ConversationHandler
)
from telegram.constants import ParseMode

# ── Path setup ────────────────────────────────────────────────────────────────
ADBOT_DIR = Path(__file__).parent.parent / "AdBot_v2"
sys.path.insert(0, str(ADBOT_DIR))

from adbot.config_manager import (
    load_accounts, save_accounts, add_account, update_account,
    delete_account, load_settings, save_settings,
    load_blacklist, save_blacklist, get_account_by_name
)
from adbot.forwarder import AccountForwarder
from adbot.session_manager import (
    create_session_string_from_phone, validate_session,
    get_account_groups, test_message_link
)
from adbot.logger import BotLogger

# ── Config ────────────────────────────────────────────────────────────────────
BOT_TOKEN = "8628015085:AAHzJx-6NvaHYAlFx-b1gfS0SDU0wFpEO68"   # ← paste your new token here
ADMIN_ID   = 1899208318

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.FileHandler(Path(__file__).parent / "tgbot.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# ── Conversation states ────────────────────────────────────────────────────────
(
    ADD_NAME, ADD_API_ID, ADD_API_HASH, ADD_PHONE, ADD_OTP, ADD_2FA,
    ADD_SESSION_STRING, ADD_DELAY, ADD_LINK, ADD_METHOD,
    EDIT_CHOOSE, EDIT_FIELD, EDIT_VALUE,
    BL_ADD, BL_REMOVE,
    START_FWD_ROUNDS,
    SETTINGS_FIELD, SETTINGS_VALUE,
    TARGET_GROUPS_INPUT,
    STOP_ACCOUNT_CHOOSE,
    PAUSE_ACCOUNT_CHOOSE,
    DELETE_ACCOUNT_CHOOSE,
    STATS_ACCOUNT_CHOOSE,
    LOGS_ACCOUNT_CHOOSE,
    GROUPS_ACCOUNT_CHOOSE,
    TEST_LINK_ACCOUNT, TEST_LINK_URL,
) = range(27)

# ── Global state ──────────────────────────────────────────────────────────────
forwarders: dict[str, AccountForwarder] = {}
tasks: dict[str, asyncio.Task] = {}

# ── Helpers ───────────────────────────────────────────────────────────────────

def admin_only(func):
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id if update.effective_user else None
        if uid != ADMIN_ID:
            if update.message:
                await update.message.reply_text("⛔ Unauthorized.")
            elif update.callback_query:
                await update.callback_query.answer("⛔ Unauthorized.", show_alert=True)
            return ConversationHandler.END
        return await func(update, ctx)
    wrapper.__name__ = func.__name__
    return wrapper


def back_button(cb="main_menu"):
    return [[InlineKeyboardButton("🔙 Back to Menu", callback_data=cb)]]


async def safe_edit(query, text, reply_markup=None, parse_mode=ParseMode.HTML):
    try:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except Exception:
        await query.message.reply_text(text, reply_markup=reply_markup, parse_mode=parse_mode)


def uptime_str(start_time):
    if not start_time:
        return "—"
    delta = datetime.now() - start_time
    h, rem = divmod(int(delta.total_seconds()), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# ── Main Menu ─────────────────────────────────────────────────────────────────

def main_menu_keyboard():
    running = sum(1 for f in forwarders.values() if f.running)
    status = f"🟢 {running} running" if running else "🔴 Idle"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📊 Status: {status}", callback_data="noop")],
        [
            InlineKeyboardButton("➕ Add Account",    callback_data="add_account"),
            InlineKeyboardButton("👥 Manage Accounts", callback_data="manage_accounts"),
        ],
        [
            InlineKeyboardButton("▶️ Start Forwarding", callback_data="start_forwarding"),
            InlineKeyboardButton("⏹ Stop Forwarding",  callback_data="stop_forwarding"),
        ],
        [
            InlineKeyboardButton("⏸ Pause/Resume",   callback_data="pause_resume"),
            InlineKeyboardButton("📈 Dashboard",      callback_data="dashboard"),
        ],
        [
            InlineKeyboardButton("📋 Logs & Stats",   callback_data="logs_stats"),
            InlineKeyboardButton("👁 View Groups",    callback_data="group_manager"),
        ],
        [
            InlineKeyboardButton("🚫 Blacklist",      callback_data="blacklist"),
            InlineKeyboardButton("⚙️ Settings",       callback_data="settings"),
        ],
    ])


@admin_only
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚡ <b>AdBot Control Panel</b>\n\nChoose an option below:",
        reply_markup=main_menu_keyboard(),
        parse_mode=ParseMode.HTML
    )


@admin_only
async def cmd_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚡ <b>AdBot Control Panel</b>",
        reply_markup=main_menu_keyboard(),
        parse_mode=ParseMode.HTML
    )


async def cb_noop(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()


async def cb_main_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await safe_edit(q, "⚡ <b>AdBot Control Panel</b>", reply_markup=main_menu_keyboard())


# ── Dashboard ─────────────────────────────────────────────────────────────────

async def cb_dashboard(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    if not forwarders:
        await safe_edit(q, "⚠️ No active forwarders. Start forwarding first.",
                        reply_markup=InlineKeyboardMarkup(back_button()))
        return

    lines = ["📊 <b>Live Dashboard</b>\n"]
    global_stats = BotLogger.get_global_stats()

    for name, fwd in forwarders.items():
        st = fwd.get_status()
        icon = {"running": "🟢", "paused": "🟡", "stopped": "🔴", "error": "❌"}.get(st["status"], "⚪")
        lines.append(
            f"{icon} <b>{name}</b>\n"
            f"  Status: <code>{st['status']}</code>\n"
            f"  Sent: <b>{st['sent']}</b> | Failed: {st['failed']} | Skipped: {st['skipped']}\n"
            f"  Groups: {st['groups_count']} | Delay: {st['delay']}s\n"
            f"  Uptime: {uptime_str(fwd.start_time)}\n"
            f"  Current: <i>{st['current_group'] or '—'}</i>\n"
        )

    lines.append(
        f"\n🌐 <b>Global Totals</b>\n"
        f"  ✅ Sent: {global_stats['total_sent']}\n"
        f"  ❌ Failed: {global_stats['total_failed']}\n"
        f"  ⏭ Skipped: {global_stats['total_skipped']}\n"
        f"  📍 Unique Groups: {global_stats['unique_groups']}"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data="dashboard")],
        *back_button()
    ])
    await safe_edit(q, "\n".join(lines), reply_markup=kb)


# ── Start Forwarding ──────────────────────────────────────────────────────────

async def cb_start_forwarding(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    accounts = [a for a in load_accounts() if a.get("enabled", True)]
    if not accounts:
        await safe_edit(q, "⚠️ No enabled accounts found. Add an account first.",
                        reply_markup=InlineKeyboardMarkup(back_button()))
        return

    buttons = [[InlineKeyboardButton(f"🚀 Start ALL ({len(accounts)} accounts)", callback_data="start_all")]]
    for acc in accounts:
        name = acc["name"]
        already = name in forwarders and forwarders[name].running
        label = f"{'🟢' if already else '▶️'} {name}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"start_one:{name}")])
    buttons += back_button()

    await safe_edit(q, "▶️ <b>Start Forwarding</b>\n\nChoose accounts to start:",
                    reply_markup=InlineKeyboardMarkup(buttons))


async def cb_start_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer("Starting all accounts...")
    accounts = [a for a in load_accounts() if a.get("enabled", True)]
    ctx.user_data["start_accounts"] = accounts
    await safe_edit(q,
        "🔢 <b>How many rounds?</b>\n\nSend a number (0 = infinite loop):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♾ Infinite (0)", callback_data="rounds:0")]]))
    return START_FWD_ROUNDS


async def cb_start_one(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    name = q.data.split(":", 1)[1]
    acc = get_account_by_name(name)
    if not acc:
        await q.answer("Account not found!", show_alert=True)
        return
    ctx.user_data["start_accounts"] = [acc]
    await safe_edit(q,
        f"🔢 <b>Rounds for {name}?</b>\n\nSend a number (0 = infinite):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♾ Infinite (0)", callback_data="rounds:0")]]))
    return START_FWD_ROUNDS


async def cb_rounds_inline(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    rounds = int(q.data.split(":")[1])
    await _launch_forwarders(update, ctx, rounds, via_query=q)
    return ConversationHandler.END


async def msg_rounds(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        rounds = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Please send a valid number.")
        return START_FWD_ROUNDS
    await _launch_forwarders(update, ctx, rounds)
    return ConversationHandler.END


async def _launch_forwarders(update, ctx, rounds, via_query=None):
    accounts = ctx.user_data.get("start_accounts", [])
    results = []

    for account in accounts:
        name = account["name"]
        if name in forwarders and forwarders[name].running:
            results.append(f"⚠️ <b>{name}</b>: already running")
            continue

        fwd = AccountForwarder(account)
        connected = await fwd.connect()
        if not connected:
            results.append(f"❌ <b>{name}</b>: connection failed")
            continue

        forwarders[name] = fwd
        task = asyncio.create_task(fwd.run_loop(rounds=rounds))
        tasks[name] = task
        results.append(f"✅ <b>{name}</b>: started (delay {account.get('delay',10)}s)")

    text = (
        f"▶️ <b>Forwarding Started</b>\n"
        f"Rounds: {'∞' if rounds == 0 else rounds}\n\n"
        + "\n".join(results)
    )
    kb = InlineKeyboardMarkup(back_button())
    if via_query:
        await safe_edit(via_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)


# ── Stop Forwarding ───────────────────────────────────────────────────────────

async def cb_stop_forwarding(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    if not forwarders:
        await safe_edit(q, "⚠️ No active forwarders.", reply_markup=InlineKeyboardMarkup(back_button()))
        return

    buttons = [[InlineKeyboardButton("⏹ Stop ALL", callback_data="stop_all")]]
    for name, fwd in forwarders.items():
        if fwd.running:
            buttons.append([InlineKeyboardButton(f"⏹ Stop {name}", callback_data=f"stop_one:{name}")])
    buttons += back_button()
    await safe_edit(q, "⏹ <b>Stop Forwarding</b>\n\nChoose:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_stop_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer("Stopping all...")
    for name, fwd in forwarders.items():
        fwd.stop()
    await safe_edit(q, "⏹ All forwarders stopped.", reply_markup=InlineKeyboardMarkup(back_button()))


async def cb_stop_one(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    fwd = forwarders.get(name)
    if fwd:
        fwd.stop()
        await q.answer(f"Stopped {name}")
    await safe_edit(q, f"⏹ <b>{name}</b> stopped.", reply_markup=InlineKeyboardMarkup(back_button()))


# ── Pause / Resume ────────────────────────────────────────────────────────────

async def cb_pause_resume(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    running = {n: f for n, f in forwarders.items() if f.running or f.paused}
    if not running:
        await safe_edit(q, "⚠️ No running forwarders.", reply_markup=InlineKeyboardMarkup(back_button()))
        return

    buttons = []
    for name, fwd in running.items():
        label = f"▶️ Resume {name}" if fwd.paused else f"⏸ Pause {name}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"toggle_pause:{name}")])
    buttons += back_button()
    await safe_edit(q, "⏸ <b>Pause / Resume</b>", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_toggle_pause(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    fwd = forwarders.get(name)
    if fwd:
        if fwd.paused:
            fwd.resume()
            await q.answer(f"▶️ Resumed {name}")
        else:
            fwd.pause()
            await q.answer(f"⏸ Paused {name}")
    await cb_pause_resume(update, ctx)


# ── Manage Accounts ───────────────────────────────────────────────────────────

async def cb_manage_accounts(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()

    if not accounts:
        await safe_edit(q, "⚠️ No accounts yet. Add one first.",
                        reply_markup=InlineKeyboardMarkup(back_button()))
        return

    lines = ["👥 <b>Accounts</b>\n"]
    for acc in accounts:
        en = "✅" if acc.get("enabled", True) else "❌"
        lines.append(f"{en} <b>{acc['name']}</b> — {acc.get('display_name','')}\n   Delay: {acc.get('delay',10)}s | Link: <code>{acc.get('message_link','—')[:30]}</code>")

    buttons = [
        [
            InlineKeyboardButton("✏️ Edit",   callback_data="edit_account"),
            InlineKeyboardButton("🗑 Delete", callback_data="delete_account"),
        ],
        [
            InlineKeyboardButton("🔄 Toggle Enable", callback_data="toggle_account"),
            InlineKeyboardButton("📊 Stats",          callback_data="account_stats"),
        ],
        [
            InlineKeyboardButton("🔗 Test Link",  callback_data="test_link"),
            InlineKeyboardButton("👁 View Groups", callback_data="view_groups"),
        ],
        *back_button()
    ]
    await safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


# ─ Edit Account ───────────────────────────────────────────────────────────────

async def cb_edit_account(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    if not accounts:
        await q.answer("No accounts!", show_alert=True)
        return ConversationHandler.END

    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"edit_pick:{a['name']}")] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "✏️ <b>Edit Account</b>\n\nChoose account:", reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_CHOOSE


async def cb_edit_pick(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    name = q.data.split(":", 1)[1]
    ctx.user_data["edit_name"] = name
    acc = get_account_by_name(name)
    buttons = [
        [InlineKeyboardButton("⏱ Delay",         callback_data="edit_field:delay")],
        [InlineKeyboardButton("🔗 Message Link",  callback_data="edit_field:message_link")],
        [InlineKeyboardButton("🔄 Max Retries",   callback_data="edit_field:max_retries")],
        [InlineKeyboardButton("⏳ Retry Delay",   callback_data="edit_field:retry_delay")],
        *back_button("manage_accounts")
    ]
    await safe_edit(q, f"✏️ <b>Edit {name}</b>\n\nCurrent:\n"
                    f"Delay: {acc.get('delay',10)}s\n"
                    f"Link: <code>{acc.get('message_link','—')}</code>\n"
                    f"Max Retries: {acc.get('max_retries',3)}\n"
                    f"Retry Delay: {acc.get('retry_delay',5)}s\n\nChoose field:",
                    reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_FIELD


async def cb_edit_field(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    field = q.data.split(":", 1)[1]
    ctx.user_data["edit_field"] = field
    await safe_edit(q, f"✏️ Send new value for <b>{field}</b>:")
    return EDIT_VALUE


async def msg_edit_value(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name  = ctx.user_data.get("edit_name")
    field = ctx.user_data.get("edit_field")
    value = update.message.text.strip()

    acc = get_account_by_name(name)
    if not acc:
        await update.message.reply_text("❌ Account not found.")
        return ConversationHandler.END

    # Type cast
    if field in ("delay", "max_retries", "retry_delay"):
        try:
            value = int(value)
        except ValueError:
            await update.message.reply_text("❌ Must be a number. Try again:")
            return EDIT_VALUE

    acc[field] = value
    update_account(name, acc)

    # Update live forwarder if running
    if name in forwarders:
        if field == "delay":         forwarders[name].delay = value
        if field == "message_link":  forwarders[name].message_link = value

    await update.message.reply_text(
        f"✅ <b>{name}</b> → <b>{field}</b> updated to <code>{value}</code>",
        reply_markup=InlineKeyboardMarkup(back_button()),
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


# ─ Delete Account ─────────────────────────────────────────────────────────────

async def cb_delete_account(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"del_confirm:{a['name']}")] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "🗑 <b>Delete Account</b>\n\nChoose account to delete:",
                    reply_markup=InlineKeyboardMarkup(buttons))


async def cb_del_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    buttons = [
        [
            InlineKeyboardButton("✅ Yes, Delete", callback_data=f"del_do:{name}"),
            InlineKeyboardButton("❌ Cancel",       callback_data="manage_accounts"),
        ]
    ]
    await safe_edit(q, f"⚠️ Delete <b>{name}</b>? This cannot be undone.",
                    reply_markup=InlineKeyboardMarkup(buttons))


async def cb_del_do(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    if name in forwarders:
        forwarders[name].stop()
        del forwarders[name]
    delete_account(name)
    await safe_edit(q, f"🗑 <b>{name}</b> deleted.", reply_markup=InlineKeyboardMarkup(back_button()))


# ─ Toggle Enable/Disable ──────────────────────────────────────────────────────

async def cb_toggle_account(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    buttons = [[InlineKeyboardButton(
        f"{'✅' if a.get('enabled',True) else '❌'} {a['name']}",
        callback_data=f"toggle_do:{a['name']}"
    )] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "🔄 <b>Toggle Account</b>\n\nTap to toggle:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_toggle_do(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    acc = get_account_by_name(name)
    if acc:
        acc["enabled"] = not acc.get("enabled", True)
        update_account(name, acc)
        state = "enabled ✅" if acc["enabled"] else "disabled ❌"
        await q.answer(f"{name} {state}")
    await cb_toggle_account(update, ctx)


# ─ Account Stats ──────────────────────────────────────────────────────────────

async def cb_account_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"stats_show:{a['name']}")] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "📊 <b>Account Stats</b>\n\nChoose account:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_stats_show(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    log = BotLogger(name)
    stats = log.get_stats()

    sessions_text = ""
    if stats.get("sessions"):
        sessions_text = "\n\n<b>Recent Sessions:</b>\n"
        for s in stats["sessions"][-5:]:
            sessions_text += f"  • {s.get('start','?')[:16]} → Sent: {s.get('sent',0)} | Failed: {s.get('failed',0)}\n"

    text = (
        f"📊 <b>Stats: {name}</b>\n\n"
        f"✅ Total Sent:    <b>{stats.get('total_sent',0)}</b>\n"
        f"❌ Total Failed:  <b>{stats.get('total_failed',0)}</b>\n"
        f"⏭ Total Skipped: <b>{stats.get('total_skipped',0)}</b>\n"
        f"📍 Unique Groups: <b>{len(stats.get('groups_reached',[]))}</b>\n"
        f"🕐 Last Active:   {stats.get('last_active','Never')}"
        + sessions_text
    )
    await safe_edit(q, text, reply_markup=InlineKeyboardMarkup(back_button("manage_accounts")))


# ─ Test Link ──────────────────────────────────────────────────────────────────

async def cb_test_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    if not accounts:
        await q.answer("No accounts!", show_alert=True)
        return ConversationHandler.END

    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"testlink_acc:{a['name']}")] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "🔗 <b>Test Message Link</b>\n\nChoose account to use:",
                    reply_markup=InlineKeyboardMarkup(buttons))
    return TEST_LINK_ACCOUNT


async def cb_testlink_acc(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    name = q.data.split(":", 1)[1]
    ctx.user_data["testlink_acc"] = name
    acc = get_account_by_name(name)
    await safe_edit(q, f"🔗 Send the message link to test\n(Current: <code>{acc.get('message_link','—')}</code>):")
    return TEST_LINK_URL


async def msg_testlink_url(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    link = update.message.text.strip()
    name = ctx.user_data.get("testlink_acc")
    acc  = get_account_by_name(name)

    await update.message.reply_text("🔍 Testing link...")
    try:
        result = await test_message_link(int(acc["api_id"]), acc["api_hash"], acc["session_string"], link)
        if result["valid"]:
            text = (f"✅ <b>Valid Link!</b>\n"
                    f"From: {result.get('from','?')}\n"
                    f"Preview: <i>{result.get('preview','')[:200]}</i>")
        else:
            text = f"❌ <b>Invalid:</b> {result.get('error','Unknown')}"
    except Exception as e:
        text = f"❌ Error: {e}"

    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(back_button()),
                                    parse_mode=ParseMode.HTML)
    return ConversationHandler.END


# ─ View Groups ────────────────────────────────────────────────────────────────

async def cb_view_groups(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"groups_show:{a['name']}")] for a in accounts]
    buttons += back_button("manage_accounts")
    await safe_edit(q, "👁 <b>View Groups</b>\n\nChoose account:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_groups_show(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    acc  = get_account_by_name(name)
    await safe_edit(q, f"⏳ Fetching groups for <b>{name}</b>…")

    try:
        groups = await get_account_groups(int(acc["api_id"]), acc["api_hash"], acc["session_string"])
        if not groups:
            await safe_edit(q, "⚠️ No groups found.", reply_markup=InlineKeyboardMarkup(back_button("manage_accounts")))
            return

        lines = [f"👥 <b>Groups for {name}</b> ({len(groups)} total)\n"]
        for i, g in enumerate(groups[:50], 1):
            lines.append(f"{i}. {g['name'][:40]} <i>[{g['type']}]</i>")
        if len(groups) > 50:
            lines.append(f"\n…and {len(groups)-50} more")

        await safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(back_button("manage_accounts")))
    except Exception as e:
        await safe_edit(q, f"❌ Error: {e}", reply_markup=InlineKeyboardMarkup(back_button("manage_accounts")))


# ── Add Account ───────────────────────────────────────────────────────────────

async def cb_add_account(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data.clear()
    await safe_edit(q, "➕ <b>Add New Account</b>\n\nSend a name for this account (e.g. <code>account1</code>):")
    return ADD_NAME


async def msg_add_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    if get_account_by_name(name):
        await update.message.reply_text(f"❌ Account '{name}' already exists. Send a different name:")
        return ADD_NAME
    ctx.user_data["new_acc"] = {"name": name}
    await update.message.reply_text("🔑 Send your <b>API ID</b> (numbers only):", parse_mode=ParseMode.HTML)
    return ADD_API_ID


async def msg_add_api_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    val = update.message.text.strip()
    if not val.isdigit():
        await update.message.reply_text("❌ API ID must be numbers only. Try again:")
        return ADD_API_ID
    ctx.user_data["new_acc"]["api_id"] = val
    await update.message.reply_text("🔑 Send your <b>API Hash</b>:", parse_mode=ParseMode.HTML)
    return ADD_API_HASH


async def msg_add_api_hash(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_acc"]["api_hash"] = update.message.text.strip()
    buttons = InlineKeyboardMarkup([
        [InlineKeyboardButton("📱 Phone + OTP",      callback_data="login_phone")],
        [InlineKeyboardButton("🔑 Session String",   callback_data="login_session")],
    ])
    await update.message.reply_text("🔐 <b>Login Method?</b>", reply_markup=buttons, parse_mode=ParseMode.HTML)
    return ADD_METHOD


async def cb_login_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await safe_edit(q, "📱 Send your phone number with country code\n(e.g. <code>+919876543210</code>):")
    return ADD_PHONE


async def msg_add_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    phone = update.message.text.strip()
    ctx.user_data["new_acc"]["phone"] = phone
    acc = ctx.user_data["new_acc"]

    await update.message.reply_text("📤 Sending OTP...")
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        client = TelegramClient(StringSession(), int(acc["api_id"]), acc["api_hash"])
        await client.connect()
        sent = await client.send_code_request(phone)
        ctx.user_data["tg_client"]    = client
        ctx.user_data["phone_hash"]   = sent.phone_code_hash
        await update.message.reply_text("✅ OTP sent! Send the code you received:")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to send OTP: {e}\n\nSend phone again or /cancel")
        return ADD_PHONE
    return ADD_OTP


async def msg_add_otp(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    code   = update.message.text.strip()
    acc    = ctx.user_data["new_acc"]
    client = ctx.user_data.get("tg_client")

    try:
        from telethon.errors import SessionPasswordNeededError
        await client.sign_in(acc["phone"], code, phone_code_hash=ctx.user_data["phone_hash"])
    except Exception as e:
        if "SessionPasswordNeeded" in type(e).__name__:
            await update.message.reply_text("🔐 2FA enabled. Send your password:")
            return ADD_2FA
        await update.message.reply_text(f"❌ OTP Error: {e}")
        return ADD_OTP

    return await _finish_login(update, ctx, client)


async def msg_add_2fa(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    password = update.message.text.strip()
    client   = ctx.user_data.get("tg_client")
    try:
        await client.sign_in(password=password)
    except Exception as e:
        await update.message.reply_text(f"❌ Wrong password: {e}\nTry again:")
        return ADD_2FA
    return await _finish_login(update, ctx, client)


async def _finish_login(update, ctx, client):
    acc = ctx.user_data["new_acc"]
    me  = await client.get_me()
    session_string = client.session.save()
    await client.disconnect()

    acc["session_string"] = session_string
    acc["display_name"]   = f"{me.first_name or ''} {me.last_name or ''}".strip() or me.username or str(me.id)
    acc["phone"]          = acc.get("phone", "")

    await update.message.reply_text(
        f"✅ Logged in as <b>{acc['display_name']}</b>\n\n⏱ Send forwarding <b>delay in seconds</b> (e.g. <code>10</code>):",
        parse_mode=ParseMode.HTML
    )
    return ADD_DELAY


async def cb_login_session(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await safe_edit(q, "🔑 Paste your <b>Telethon session string</b>:")
    return ADD_SESSION_STRING


async def msg_add_session(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    session = update.message.text.strip()
    acc     = ctx.user_data["new_acc"]

    await update.message.reply_text("🔍 Validating session...")
    try:
        info = await validate_session(int(acc["api_id"]), acc["api_hash"], session)
        if not info:
            await update.message.reply_text("❌ Invalid session. Try again:")
            return ADD_SESSION_STRING
        acc["session_string"] = session
        acc["display_name"]   = info["display"]
        acc["phone"]          = info.get("phone", "")
        await update.message.reply_text(
            f"✅ Valid! Logged in as <b>{info['display']}</b>\n\n⏱ Send forwarding <b>delay in seconds</b> (e.g. <code>10</code>):",
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")
        return ADD_SESSION_STRING
    return ADD_DELAY


async def msg_add_delay(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    val = update.message.text.strip()
    if not val.isdigit():
        await update.message.reply_text("❌ Delay must be a number. Try again:")
        return ADD_DELAY
    ctx.user_data["new_acc"]["delay"] = int(val)
    ctx.user_data["new_acc"].setdefault("max_retries", 3)
    ctx.user_data["new_acc"].setdefault("retry_delay", 5)
    ctx.user_data["new_acc"].setdefault("target_groups", [])
    ctx.user_data["new_acc"].setdefault("enabled", True)
    await update.message.reply_text(
        "🔗 Send the <b>Telegram message link</b> to forward\n(e.g. <code>https://t.me/yourchannel/123</code>):",
        parse_mode=ParseMode.HTML
    )
    return ADD_LINK


async def msg_add_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    link = update.message.text.strip()
    acc  = ctx.user_data["new_acc"]
    acc["message_link"] = link

    await update.message.reply_text("🔍 Testing message link...")
    try:
        result = await test_message_link(int(acc["api_id"]), acc["api_hash"], acc["session_string"], link)
        if result["valid"]:
            preview = f"\nPreview: <i>{result.get('preview','')[:100]}</i>"
        else:
            preview = f"\n⚠️ Warning: {result.get('error','Could not verify')} (account saved anyway)"
    except Exception as e:
        preview = f"\n⚠️ Could not test: {e}"

    add_account(acc)
    await update.message.reply_text(
        f"✅ <b>Account '{acc['name']}' added!</b>{preview}",
        reply_markup=InlineKeyboardMarkup(back_button()),
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


# ── Logs & Stats ──────────────────────────────────────────────────────────────

async def cb_logs_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    global_stats = BotLogger.get_global_stats()
    lines = [
        "📋 <b>Logs & Stats</b>\n",
        f"🌐 Global Totals:",
        f"  ✅ Sent:    {global_stats['total_sent']}",
        f"  ❌ Failed:  {global_stats['total_failed']}",
        f"  ⏭ Skipped: {global_stats['total_skipped']}",
        f"  📍 Groups:  {global_stats['unique_groups']}",
    ]

    accounts = load_accounts()
    if accounts:
        lines.append("\n<b>Per Account:</b>")
        for acc in accounts:
            log   = BotLogger(acc["name"])
            stats = log.get_stats()
            lines.append(f"  • <b>{acc['name']}</b>: Sent={stats['total_sent']} Failed={stats['total_failed']}")

    buttons = [
        [InlineKeyboardButton("📄 View Recent Logs", callback_data="view_logs")],
        *back_button()
    ]
    await safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


async def cb_view_logs(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    if not accounts:
        await q.answer("No accounts!", show_alert=True)
        return

    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"logs_show:{a['name']}")] for a in accounts]
    buttons += back_button("logs_stats")
    await safe_edit(q, "📄 <b>View Logs</b>\n\nChoose account:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_logs_show(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    name = q.data.split(":", 1)[1]
    log  = BotLogger(name)
    logs = log.get_recent_logs(30)

    if not logs:
        text = f"📄 <b>Logs: {name}</b>\n\nNo logs yet."
    else:
        lines = [f"📄 <b>Logs: {name}</b> (last 30)\n"]
        for line in logs[-30:]:
            lines.append(f"<code>{line.strip()[:120]}</code>")
        text = "\n".join(lines)

    # Telegram max message length guard
    if len(text) > 4000:
        text = text[-4000:]

    await safe_edit(q, text, reply_markup=InlineKeyboardMarkup(back_button("logs_stats")))


# ── Blacklist ─────────────────────────────────────────────────────────────────

async def cb_blacklist(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    bl = load_blacklist()

    bl_text = "\n".join(f"  • {item}" for item in bl) if bl else "  (empty)"
    text = f"🚫 <b>Blacklist</b> ({len(bl)} entries)\n\n{bl_text}"

    buttons = [
        [
            InlineKeyboardButton("➕ Add",    callback_data="bl_add"),
            InlineKeyboardButton("➖ Remove", callback_data="bl_remove"),
        ],
        [InlineKeyboardButton("🗑 Clear All", callback_data="bl_clear")],
        *back_button()
    ]
    await safe_edit(q, text, reply_markup=InlineKeyboardMarkup(buttons))


async def cb_bl_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await safe_edit(q, "🚫 Send the <b>group/channel name</b> to blacklist:")
    return BL_ADD


async def msg_bl_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    bl   = load_blacklist()
    if name not in bl:
        bl.append(name)
        save_blacklist(bl)
        await update.message.reply_text(f"✅ <b>{name}</b> added to blacklist.",
                                        reply_markup=InlineKeyboardMarkup(back_button()),
                                        parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text("⚠️ Already in blacklist.",
                                        reply_markup=InlineKeyboardMarkup(back_button()))
    return ConversationHandler.END


async def cb_bl_remove(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    bl = load_blacklist()
    if not bl:
        await q.answer("Blacklist is empty!", show_alert=True)
        return ConversationHandler.END

    buttons = [[InlineKeyboardButton(item, callback_data=f"bl_rm:{item}")] for item in bl]
    buttons += back_button("blacklist")
    await safe_edit(q, "➖ <b>Remove from Blacklist</b>\n\nTap to remove:",
                    reply_markup=InlineKeyboardMarkup(buttons))
    return BL_REMOVE


async def cb_bl_rm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    name = q.data.split(":", 1)[1]
    bl   = load_blacklist()
    if name in bl:
        bl.remove(name)
        save_blacklist(bl)
        await q.answer(f"Removed: {name}")
    await cb_blacklist(update, ctx)
    return ConversationHandler.END


async def cb_bl_clear(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    buttons = [
        [
            InlineKeyboardButton("✅ Yes, Clear", callback_data="bl_clear_do"),
            InlineKeyboardButton("❌ Cancel",      callback_data="blacklist"),
        ]
    ]
    await safe_edit(q, "⚠️ Clear entire blacklist?", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_bl_clear_do(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    save_blacklist([])
    await q.answer("Blacklist cleared!")
    await cb_blacklist(update, ctx)


# ── Settings ──────────────────────────────────────────────────────────────────

async def cb_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = load_settings()
    text = (
        f"⚙️ <b>Settings</b>\n\n"
        f"Default Delay:  <code>{s.get('default_delay',10)}</code>s\n"
        f"Max Retries:    <code>{s.get('max_retries',3)}</code>\n"
        f"Retry Delay:    <code>{s.get('retry_delay',5)}</code>s\n"
        f"Max Log Lines:  <code>{s.get('max_log_lines',1000)}</code>\n"
    )
    buttons = [
        [InlineKeyboardButton("⏱ Default Delay",  callback_data="set_field:default_delay")],
        [InlineKeyboardButton("🔄 Max Retries",    callback_data="set_field:max_retries")],
        [InlineKeyboardButton("⏳ Retry Delay",    callback_data="set_field:retry_delay")],
        [InlineKeyboardButton("📋 Max Log Lines",  callback_data="set_field:max_log_lines")],
        *back_button()
    ]
    await safe_edit(q, text, reply_markup=InlineKeyboardMarkup(buttons))


async def cb_set_field(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q     = update.callback_query
    await q.answer()
    field = q.data.split(":", 1)[1]
    ctx.user_data["settings_field"] = field
    await safe_edit(q, f"⚙️ Send new value for <b>{field}</b>:")
    return SETTINGS_VALUE


async def msg_settings_value(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    field = ctx.user_data.get("settings_field")
    val   = update.message.text.strip()
    try:
        val = int(val)
    except ValueError:
        await update.message.reply_text("❌ Must be a number. Try again:")
        return SETTINGS_VALUE

    s = load_settings()
    s[field] = val
    save_settings(s)
    await update.message.reply_text(
        f"✅ <b>{field}</b> set to <code>{val}</code>",
        reply_markup=InlineKeyboardMarkup(back_button("settings")),
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


# ── Group Manager ─────────────────────────────────────────────────────────────

async def cb_group_manager(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accounts = load_accounts()
    if not accounts:
        await safe_edit(q, "⚠️ No accounts.", reply_markup=InlineKeyboardMarkup(back_button()))
        return

    buttons = [[InlineKeyboardButton(a["name"], callback_data=f"gm_pick:{a['name']}")] for a in accounts]
    buttons += back_button()
    await safe_edit(q, "👥 <b>Group Manager</b>\n\nChoose account:", reply_markup=InlineKeyboardMarkup(buttons))


async def cb_gm_pick(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    await q.answer()
    name = q.data.split(":", 1)[1]
    ctx.user_data["gm_account"] = name
    acc  = get_account_by_name(name)
    targets = acc.get("target_groups", [])
    target_text = ", ".join(targets) if targets else "ALL groups"

    buttons = [
        [InlineKeyboardButton("👁 Fetch & View Groups",         callback_data=f"gm_view:{name}")],
        [InlineKeyboardButton("🎯 Set Target Groups (filter)",  callback_data=f"gm_settarget:{name}")],
        [InlineKeyboardButton("🔓 Clear Filter (use ALL)",      callback_data=f"gm_clear:{name}")],
        *back_button("group_manager")
    ]
    await safe_edit(q,
        f"👥 <b>Group Manager: {name}</b>\n\nCurrent target: <i>{target_text}</i>",
        reply_markup=InlineKeyboardMarkup(buttons))


async def cb_gm_view(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    name = q.data.split(":", 1)[1]
    acc  = get_account_by_name(name)
    await safe_edit(q, f"⏳ Fetching groups for <b>{name}</b>…")
    try:
        groups = await get_account_groups(int(acc["api_id"]), acc["api_hash"], acc["session_string"])
        lines  = [f"👥 <b>{name}</b> — {len(groups)} groups\n"]
        for i, g in enumerate(groups[:50], 1):
            lines.append(f"{i}. {g['name'][:40]} <i>[{g['type']}]</i>")
        if len(groups) > 50:
            lines.append(f"…and {len(groups)-50} more")
    except Exception as e:
        lines = [f"❌ Error: {e}"]
    await safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(back_button("group_manager")))


async def cb_gm_settarget(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    await q.answer()
    name = q.data.split(":", 1)[1]
    ctx.user_data["gm_account"] = name
    await safe_edit(q,
        "🎯 Send group names to target, <b>comma-separated</b>\n"
        "(e.g. <code>Group A, Group B, Group C</code>)\n\n"
        "Only these groups will receive forwards.")
    return TARGET_GROUPS_INPUT


async def msg_target_groups(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name    = ctx.user_data.get("gm_account")
    targets = [g.strip() for g in update.message.text.split(",") if g.strip()]
    acc     = get_account_by_name(name)
    acc["target_groups"] = targets
    update_account(name, acc)
    await update.message.reply_text(
        f"✅ Set <b>{len(targets)}</b> target groups for <b>{name}</b>:\n" +
        "\n".join(f"  • {t}" for t in targets),
        reply_markup=InlineKeyboardMarkup(back_button()),
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


async def cb_gm_clear(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    name = q.data.split(":", 1)[1]
    acc  = get_account_by_name(name)
    acc["target_groups"] = []
    update_account(name, acc)
    await q.answer("Filter cleared!")
    await safe_edit(q, f"✅ <b>{name}</b> will now forward to ALL groups.",
                    reply_markup=InlineKeyboardMarkup(back_button()))


# ── Cancel ────────────────────────────────────────────────────────────────────

async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.clear()
    await update.message.reply_text("❌ Cancelled.",
                                    reply_markup=InlineKeyboardMarkup(back_button()))
    return ConversationHandler.END


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # ── Conversation: Add Account ──────────────────────────────────────────
    add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_add_account, pattern="^add_account$")],
        states={
            ADD_NAME:           [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_name)],
            ADD_API_ID:         [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_api_id)],
            ADD_API_HASH:       [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_api_hash)],
            ADD_METHOD:         [
                CallbackQueryHandler(cb_login_phone,   pattern="^login_phone$"),
                CallbackQueryHandler(cb_login_session, pattern="^login_session$"),
            ],
            ADD_PHONE:          [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_phone)],
            ADD_OTP:            [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_otp)],
            ADD_2FA:            [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_2fa)],
            ADD_SESSION_STRING: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_session)],
            ADD_DELAY:          [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_delay)],
            ADD_LINK:           [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_add_link)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Edit Account ─────────────────────────────────────────
    edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_edit_account, pattern="^edit_account$")],
        states={
            EDIT_CHOOSE: [CallbackQueryHandler(cb_edit_pick, pattern="^edit_pick:")],
            EDIT_FIELD:  [CallbackQueryHandler(cb_edit_field, pattern="^edit_field:")],
            EDIT_VALUE:  [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_edit_value)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Start Forwarding ─────────────────────────────────────
    fwd_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(cb_start_all, pattern="^start_all$"),
            CallbackQueryHandler(cb_start_one, pattern="^start_one:"),
        ],
        states={
            START_FWD_ROUNDS: [
                CallbackQueryHandler(cb_rounds_inline, pattern="^rounds:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, msg_rounds),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Test Link ────────────────────────────────────────────
    testlink_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_test_link, pattern="^test_link$")],
        states={
            TEST_LINK_ACCOUNT: [CallbackQueryHandler(cb_testlink_acc, pattern="^testlink_acc:")],
            TEST_LINK_URL:     [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_testlink_url)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Blacklist ────────────────────────────────────────────
    bl_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(cb_bl_add,    pattern="^bl_add$"),
            CallbackQueryHandler(cb_bl_remove, pattern="^bl_remove$"),
        ],
        states={
            BL_ADD:    [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_bl_add)],
            BL_REMOVE: [CallbackQueryHandler(cb_bl_rm, pattern="^bl_rm:")],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Settings ─────────────────────────────────────────────
    settings_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_set_field, pattern="^set_field:")],
        states={
            SETTINGS_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_settings_value)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Conversation: Target Groups ────────────────────────────────────────
    target_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_gm_settarget, pattern="^gm_settarget:")],
        states={
            TARGET_GROUPS_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_target_groups)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )

    # ── Register all handlers ──────────────────────────────────────────────
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu",  cmd_menu))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    for conv in [add_conv, edit_conv, fwd_conv, testlink_conv, bl_conv, settings_conv, target_conv]:
        app.add_handler(conv)

    # Callback handlers
    cbs = [
        ("^noop$",              cb_noop),
        ("^main_menu$",         cb_main_menu),
        ("^dashboard$",         cb_dashboard),
        ("^start_forwarding$",  cb_start_forwarding),
        ("^stop_forwarding$",   cb_stop_forwarding),
        ("^stop_all$",          cb_stop_all),
        ("^stop_one:",          cb_stop_one),
        ("^pause_resume$",      cb_pause_resume),
        ("^toggle_pause:",      cb_toggle_pause),
        ("^manage_accounts$",   cb_manage_accounts),
        ("^delete_account$",    cb_delete_account),
        ("^del_confirm:",       cb_del_confirm),
        ("^del_do:",            cb_del_do),
        ("^toggle_account$",    cb_toggle_account),
        ("^toggle_do:",         cb_toggle_do),
        ("^account_stats$",     cb_account_stats),
        ("^stats_show:",        cb_stats_show),
        ("^view_groups$",       cb_view_groups),
        ("^groups_show:",       cb_groups_show),
        ("^logs_stats$",        cb_logs_stats),
        ("^view_logs$",         cb_view_logs),
        ("^logs_show:",         cb_logs_show),
        ("^blacklist$",         cb_blacklist),
        ("^bl_clear$",          cb_bl_clear),
        ("^bl_clear_do$",       cb_bl_clear_do),
        ("^settings$",          cb_settings),
        ("^group_manager$",     cb_group_manager),
        ("^gm_pick:",           cb_gm_pick),
        ("^gm_view:",           cb_gm_view),
        ("^gm_clear:",          cb_gm_clear),
    ]
    for pattern, handler in cbs:
        app.add_handler(CallbackQueryHandler(handler, pattern=pattern))

    logger.info("🤖 AdBot Telegram Control Bot started!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
