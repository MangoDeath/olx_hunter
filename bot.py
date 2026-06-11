"""
Telegram bot — commands and notifications for OLX Hunter.

Access is restricted to MY_CHAT_ID. All other users receive "доступ закрыт".
"""
import io
import logging
from functools import wraps
from typing import Optional

import matplotlib
matplotlib.use("Agg")  # non-interactive backend, safe for threads
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from datetime import datetime

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

import db
from analyzer import format_notification_suffix, AnalysisResult
from config import MY_CHAT_ID, TELEGRAM_TOKEN, DEFAULT_CITY_ID, DEFAULT_DIST_KM

logger = logging.getLogger(__name__)


# ── access control ─────────────────────────────────────────────────────────────

def private(handler):
    """Decorator: reject any user whose chat_id != MY_CHAT_ID."""
    @wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat and update.effective_chat.id != MY_CHAT_ID:
            await update.message.reply_text("⛔ Доступ закрыт.")
            return
        return await handler(update, context)
    return wrapper


# ── helpers ────────────────────────────────────────────────────────────────────

def _search_label(row) -> str:
    status = "" if row["active"] else " ⏸"
    return f"[{row['id']}] {row['name']}{status}"


def _price_fmt(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{int(val):,}".replace(",", " ") + " тг"


async def _reply(update: Update, text: str, **kwargs) -> None:
    await update.message.reply_text(text, parse_mode="HTML", **kwargs)


# ── /start ─────────────────────────────────────────────────────────────────────

@private
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(
        update,
        "👋 <b>OLX Hunter</b> запущен.\n\n"
        "Отслеживаю объявления на olx.kz и шлю уведомления о выгодных ценах.\n\n"
        "Введи /help чтобы увидеть список команд.",
    )


# ── /help ──────────────────────────────────────────────────────────────────────

@private
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(
        update,
        "<b>Команды:</b>\n\n"
        "/add &lt;название&gt; &lt;olx_url&gt; — добавить поиск\n"
        "/list — список активных поисков\n"
        "/setprice &lt;id&gt; &lt;min&gt; &lt;max&gt; — ценовой диапазон\n"
        "/setdiscount &lt;id&gt; &lt;%&gt; — порог скидки от средней\n"
        "/pause &lt;id&gt; — приостановить поиск\n"
        "/resume &lt;id&gt; — возобновить поиск\n"
        "/stats — статистика за сегодня / неделю / месяц\n"
        "/history &lt;id&gt; — график цен за 30 дней\n"
        "/help — эта справка",
    )


# ── /add ───────────────────────────────────────────────────────────────────────

@private
async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if len(args) < 2:
        await _reply(update, "Использование: /add &lt;название&gt; &lt;olx_url&gt;")
        return

    url = args[-1]
    name = " ".join(args[:-1])

    if "olx.kz" not in url:
        await _reply(update, "⚠️ URL должен быть с olx.kz")
        return

    url = _inject_geo(url)
    search_id = db.add_search(name, url)
    await _reply(update, f'✅ Поиск <b>"{name}"</b> добавлен (id: {search_id}, Астана ±{DEFAULT_DIST_KM} км).')


def _inject_geo(url: str) -> str:
    """Add city_id and dist to URL if not already present."""
    from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    changed = False
    if "city_id" not in qs:
        qs["city_id"] = [str(DEFAULT_CITY_ID)]
        changed = True
    if "dist" not in qs:
        qs["dist"] = [str(DEFAULT_DIST_KM)]
        changed = True
    if not changed:
        return url
    new_query = urlencode({k: v[0] for k, v in qs.items()})
    return urlunparse(parsed._replace(query=new_query))


# ── /list ──────────────────────────────────────────────────────────────────────

@private
async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = db.get_searches(active_only=False)
    if not rows:
        await _reply(update, "Поисков пока нет. Добавь через /add.")
        return

    buttons = []
    lines = []
    for row in rows:
        label = _search_label(row)
        price_info = f"  💰 {_price_fmt(row['min_price'])} — {_price_fmt(row['max_price'])}"
        discount_info = f"  📉 Скидка ≥ {row['discount_threshold']:.0f}%"
        lines.append(f"<b>{label}</b>\n{price_info}\n{discount_info}")
        buttons.append([
            InlineKeyboardButton(f"🗑 Удалить [{row['id']}]", callback_data=f"del:{row['id']}")
        ])

    text = "\n\n".join(lines)
    await _reply(update, text, reply_markup=InlineKeyboardMarkup(buttons))


# ── /setprice ──────────────────────────────────────────────────────────────────

@private
async def cmd_setprice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if len(args) != 3:
        await _reply(update, "Использование: /setprice &lt;id&gt; &lt;min&gt; &lt;max&gt;")
        return

    try:
        search_id, min_p, max_p = int(args[0]), float(args[1]), float(args[2])
    except ValueError:
        await _reply(update, "⚠️ Все значения должны быть числами.")
        return

    if db.get_search(search_id) is None:
        await _reply(update, f"⚠️ Поиск с id {search_id} не найден.")
        return

    db.update_search_prices(search_id, min_p, max_p)
    await _reply(
        update,
        f"✅ Ценовой диапазон для поиска {search_id}: "
        f"{_price_fmt(min_p)} — {_price_fmt(max_p)}",
    )


# ── /setdiscount ───────────────────────────────────────────────────────────────

@private
async def cmd_setdiscount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if len(args) != 2:
        await _reply(update, "Использование: /setdiscount &lt;id&gt; &lt;процент&gt;")
        return

    try:
        search_id, threshold = int(args[0]), float(args[1])
    except ValueError:
        await _reply(update, "⚠️ Значения должны быть числами.")
        return

    if not (0 < threshold <= 100):
        await _reply(update, "⚠️ Процент должен быть от 1 до 100.")
        return

    if db.get_search(search_id) is None:
        await _reply(update, f"⚠️ Поиск с id {search_id} не найден.")
        return

    db.update_search_discount(search_id, threshold)
    await _reply(update, f"✅ Порог скидки для поиска {search_id}: {threshold:.0f}%")


# ── /pause & /resume ───────────────────────────────────────────────────────────

@private
async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _toggle_active(update, context, active=False)


@private
async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _toggle_active(update, context, active=True)


async def _toggle_active(
    update: Update, context: ContextTypes.DEFAULT_TYPE, active: bool
) -> None:
    args = context.args or []
    if not args:
        cmd = "resume" if active else "pause"
        await _reply(update, f"Использование: /{cmd} &lt;id&gt;")
        return

    try:
        search_id = int(args[0])
    except ValueError:
        await _reply(update, "⚠️ id должен быть числом.")
        return

    if db.get_search(search_id) is None:
        await _reply(update, f"⚠️ Поиск с id {search_id} не найден.")
        return

    db.set_search_active(search_id, active)
    icon = "▶️" if active else "⏸"
    word = "возобновлён" if active else "приостановлен"
    await _reply(update, f"{icon} Поиск {search_id} {word}.")


# ── /stats ─────────────────────────────────────────────────────────────────────

@private
async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    periods = {"Сегодня": 1, "Неделя": 7, "Месяц": 30}
    lines = []

    for label, days in periods.items():
        rows = db.get_stats(days)
        top = db.get_top_deals(days)

        section = [f"<b>📊 {label}</b>"]
        if not rows:
            section.append("  нет данных")
        else:
            for row in rows:
                avg = _price_fmt(row["avg_price"]) if row["avg_price"] else "—"
                section.append(
                    f"  <b>{row['name']}</b>: "
                    f"{row['total_ads']} объявл., "
                    f"{row['notified_ads']} уведомл., "
                    f"средняя {avg}"
                )

        if top:
            section.append("  <b>Топ-5 выгодных:</b>")
            for i, deal in enumerate(top[:5], 1):
                section.append(
                    f"  {i}. {deal['title'][:40]} — "
                    f"{_price_fmt(deal['min_price'])} "
                    f"(<a href='{deal['url']}'>ссылка</a>)"
                )

        lines.append("\n".join(section))

    await _reply(update, "\n\n".join(lines))


# ── /history ───────────────────────────────────────────────────────────────────

@private
async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if not args:
        await _reply(update, "Использование: /history &lt;id_поиска&gt;")
        return

    try:
        search_id = int(args[0])
    except ValueError:
        await _reply(update, "⚠️ id должен быть числом.")
        return

    search = db.get_search(search_id)
    if search is None:
        await _reply(update, f"⚠️ Поиск с id {search_id} не найден.")
        return

    rows = db.get_price_history_for_search(search_id, days=30)
    if not rows:
        await _reply(update, "📭 Нет данных о ценах за последние 30 дней.")
        return

    img = _build_price_chart(
        title=f"Цены: {search['name']} (30 дней)",
        rows=rows,
    )
    await update.message.reply_photo(photo=img, caption=f"📈 {search['name']}")


# ── inline callback buttons ────────────────────────────────────────────────────

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    data: str = query.data or ""

    if data.startswith("del:"):
        search_id = int(data.split(":")[1])
        db.delete_search(search_id)
        await query.edit_message_text(f"🗑 Поиск {search_id} удалён.")

    elif data.startswith("hide:"):
        ad_id = data.split(":", 1)[1]
        if not db.is_hidden(ad_id):
            db.record_user_action(ad_id, "hidden")
        await query.edit_message_reply_markup(reply_markup=None)
        await query.answer("Объявление скрыто.")

    elif data.startswith("bought:"):
        ad_id = data.split(":", 1)[1]
        db.record_user_action(ad_id, "bought")
        await query.edit_message_reply_markup(reply_markup=None)
        await query.answer("Отмечено как купленное ✅")

    elif data.startswith("hist:"):
        ad_id = data.split(":", 1)[1]
        rows = db.get_price_history_for_ad(ad_id)
        if not rows:
            await query.answer("Нет истории цен.")
            return
        img = _build_price_chart(title=f"История цен: {ad_id}", rows=rows)
        await context.bot.send_photo(
            chat_id=MY_CHAT_ID,
            photo=img,
            caption=f"📊 История цен для объявления {ad_id}",
        )


# ── send_notification (called by scheduler) ────────────────────────────────────

async def send_notification(
    bot: Bot,
    ad_id: str,
    title: str,
    price: Optional[float],
    location: Optional[str],
    url: str,
    photo_url: Optional[str],
    result: AnalysisResult,
) -> bool:
    """Send a formatted notification for a good-deal ad. Returns True if sent successfully."""
    price_str = _price_fmt(price)
    loc_str = location or "не указана"
    suffix = format_notification_suffix(result)

    caption = (
        f"<b>{title}</b>\n"
        f"💰 {price_str}\n"
        f"📍 {loc_str}\n"
        f"🔗 <a href='{url}'>Открыть объявление</a>"
    )
    if suffix:
        caption += f"\n{suffix}"

    keyboard = _deal_keyboard(ad_id)
    return await _send_card(bot, caption, keyboard, photo_url, ad_id)


def _deal_keyboard(ad_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🙈 Скрыть", callback_data=f"hide:{ad_id}"),
            InlineKeyboardButton("✅ Куплено", callback_data=f"bought:{ad_id}"),
            InlineKeyboardButton("📊 История", callback_data=f"hist:{ad_id}"),
        ]
    ])


async def _send_card(
    bot: Bot,
    caption: str,
    keyboard: InlineKeyboardMarkup,
    photo_url: Optional[str],
    ad_id: str,
) -> bool:
    """
    Send a card with photo if available. If Telegram rejects the photo URL
    (OLX CDN links are sometimes unfetchable), fall back to a text-only message
    so the listing is never lost. Returns True if anything was delivered.
    """
    if photo_url:
        try:
            await bot.send_photo(
                chat_id=MY_CHAT_ID,
                photo=photo_url,
                caption=caption,
                parse_mode="HTML",
                reply_markup=keyboard,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Photo send failed for ad %s (%s) — falling back to text", ad_id, exc
            )

    try:
        await bot.send_message(
            chat_id=MY_CHAT_ID,
            text=caption,
            parse_mode="HTML",
            reply_markup=keyboard,
            disable_web_page_preview=False,
        )
        return True
    except Exception as exc:
        logger.error("Failed to send notification for ad %s: %s", ad_id, exc)
        return False


async def send_price_drop(
    bot: Bot,
    ad_id: str,
    title: str,
    old_price: float,
    new_price: float,
    drop_pct: float,
    location: Optional[str],
    url: str,
    photo_url: Optional[str],
) -> bool:
    """Send a re-alert for an already-seen ad whose price has dropped."""
    loc_str = location or "не указана"
    caption = (
        f"📉 <b>Цена снижена!</b>\n"
        f"<b>{title}</b>\n"
        f"💰 {_price_fmt(new_price)}  "
        f"<s>{_price_fmt(old_price)}</s>\n"
        f"🔻 На {drop_pct:.0f}% дешевле\n"
        f"📍 {loc_str}\n"
        f"🔗 <a href='{url}'>Открыть объявление</a>"
    )
    return await _send_card(bot, caption, _deal_keyboard(ad_id), photo_url, ad_id)


# ── chart builder ──────────────────────────────────────────────────────────────

def _build_price_chart(title: str, rows) -> io.BytesIO:
    """Render a price-over-time line chart and return it as a PNG BytesIO."""
    dates = []
    prices = []
    for row in rows:
        if row["price"] is None:
            continue
        try:
            dt = datetime.fromisoformat(row["recorded_at"])
        except ValueError:
            continue
        dates.append(dt)
        prices.append(row["price"] / 1000)  # display in thousands

    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(dates, prices, marker="o", linewidth=1.5, markersize=4, color="#2196F3")
    ax.fill_between(dates, prices, alpha=0.08, color="#2196F3")

    ax.set_title(title, fontsize=12, pad=10)
    ax.set_ylabel("Цена, тыс. тг")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    fig.autofmt_xdate(rotation=30)
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    plt.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf


# ── application factory ────────────────────────────────────────────────────────

def build_application() -> Application:
    """Create and configure the telegram Application. Does not start polling."""
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("setprice", cmd_setprice))
    app.add_handler(CommandHandler("setdiscount", cmd_setdiscount))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CallbackQueryHandler(on_callback))

    return app
