import asyncio
import sqlite3
from datetime import datetime, timedelta
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from dotenv import load_dotenv
import os

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID"))

bot = Bot(token=TOKEN)

CHECK_INTERVAL_SEC = 60
MARGIN_SEC = int(CHECK_INTERVAL_SEC * 1.25)  # небольшой запас, ~75 сек

async def check_bookings_loop():
    while True:
        now = datetime.now()

        conn = sqlite3.connect("users.db")
        cursor = conn.cursor()

        # --- Удаление конфликтующих записей (как было) ---
        cursor.execute("""
            SELECT id, telegram_id, date, time_from, time_to
            FROM bookings
            WHERE confirmed >= 0
            ORDER BY date, time_from
        """)
        bookings = cursor.fetchall()

        booked_map = {}  # (date, hour) -> booking_id

        for b_id, user_id, date_str, t_from, t_to in bookings:
            for h in range(int(t_from), int(t_to)):
                key = (date_str, h)
                if key in booked_map:
                    cursor.execute("UPDATE bookings SET confirmed = -1 WHERE id = ?", (b_id,))
                    conn.commit()
                    try:
                        await bot.send_message(
                            user_id,
                            "⚠️ Ваша запись была автоматически отменена, т.к. кто-то уже занял это время."
                        )
                    except Exception as e:
                        print(f"[notifier] conflict notify error: {e}")
                else:
                    booked_map[key] = b_id

        # --- Получаем записи для уведомлений с флагами ---
        cursor.execute("""
            SELECT id, telegram_id, date, time_from, time_to, confirmed, notified_24h, notified_1h
            FROM bookings
            WHERE confirmed >= 0
        """)
        rows = cursor.fetchall()

        for booking_id, user_id, date_str, time_from, time_to, confirmed, notified_24h, notified_1h in rows:
            # Время начала (час:00)
            start_hour = int(time_from) % 24
            dt_start = datetime.strptime(f"{date_str} {start_hour:02d}:00", "%Y-%m-%d %H:%M")
            diff_sec = (dt_start - now).total_seconds()

            # Нормализация часов отображения (если >23 — на следующий день визуально)
            tf = int(time_from)
            tt = int(time_to)
            if tf > 23: tf -= 24
            if tt > 23: tt -= 24

            # --- 24 часа до начала: единожды ---
            # условие: попали в окно [3600*24 - MARGIN, 3600*24 + MARGIN], и ещё не отправляли
            if confirmed >= 0 and not notified_24h and (86400 - MARGIN_SEC) <= diff_sec <= (86400 + MARGIN_SEC):
                try:
                    await bot.send_message(
                        user_id,
                        f"📅 До вашей записи осталось 24 часа!\nДата: {date_str}, Время: {tf:02d}:00–{tt:02d}:00"
                    )
                    cursor.execute("UPDATE bookings SET notified_24h = 1 WHERE id = ?", (booking_id,))
                    conn.commit()
                except Exception as e:
                    print(f"[notifier] 24h notify error: {e}")

            # --- За 1 час: отправляем 1 раз кнопку подтверждения ---
            # условие: confirmed==0 (ждём подтверждения), не отправляли, окно около 3600 сек
            elif confirmed == 0 and not notified_1h and (3600 - MARGIN_SEC) <= diff_sec <= (3600 + MARGIN_SEC):
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="✅ Я приду", callback_data=f"confirm_booking|{booking_id}")]
                ])
                try:
                    await bot.send_message(
                        user_id,
                        "⏰ Ваша сессия скоро начнётся!\nПодтвердите, что вы придёте.",
                        reply_markup=kb
                    )
                    cursor.execute("UPDATE bookings SET notified_1h = 1 WHERE id = ?", (booking_id,))
                    conn.commit()
                except Exception as e:
                    print(f"[notifier] 1h notify error: {e}")

            # --- Автоотмена за 10 минут до начала (если не подтвердил) ---
            elif confirmed == 0 and 0 < diff_sec < 600:
                cursor.execute("UPDATE bookings SET confirmed = -1 WHERE id = ?", (booking_id,))
                conn.commit()
                try:
                    await bot.send_message(
                        user_id,
                        "❌ Ваша запись была отменена, так как вы не подтвердили участие за 10 минут до начала."
                    )
                except Exception as e:
                    print(f"[notifier] autocancel notify error: {e}")

        # --- Админу о прошедших: как было ---
        cursor.execute("""
            SELECT id, telegram_id, date, time_from, time_to
            FROM bookings
            WHERE confirmed = 1
        """)
        passed = cursor.fetchall()

        for b_id, user_id, date_str, t_from, t_to in passed:
            dt_end = datetime.strptime(f"{date_str} {int(t_to) % 24:02d}:00", "%Y-%m-%d %H:%M")
            if dt_end < now:
                cursor.execute("UPDATE bookings SET confirmed = 3 WHERE id = ?", (b_id,))
                conn.commit()

                try:
                    user = await bot.get_chat(user_id)
                    username = f"@{user.username}" if user.username else f"id:{user.id}"
                except Exception:
                    username = f"id:{user_id}"

                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="✅ Пришёл", callback_data=f"user_came|{b_id}")]
                ])
                try:
                    await bot.send_message(
                        chat_id=ADMIN_ID,
                        text=(
                            f"📌 <b>Прошла запись пользователя</b> {username}\n"
                            f"📅 {date_str} ⏰ {t_from}:00–{t_to}:00\n\n"
                            f"Нажмите, если он <b>пришёл</b> ⬇️"
                        ),
                        reply_markup=kb,
                        parse_mode="HTML"
                    )
                except Exception as e:
                    print(f"[notifier] admin notify error: {e}")

        conn.close()
        await asyncio.sleep(CHECK_INTERVAL_SEC)
