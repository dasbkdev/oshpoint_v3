from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InputMediaPhoto
from aiogram.fsm.context import FSMContext

from ..db.repo import Repository
from ..keyboards import inline as inline_kb
from ..keyboards import reply as reply_kb
from ..states.payment_states import PaymentStates
from ..services.i18n_filters import TextKey
from ..config import Settings

from ..services.ocr import ocr_text_from_any, extract_amount, extract_datetime, extract_phone
from ..services.pay_helpers import find_qr_for, in_time_windows

router = Router()

@router.message(TextKey("btn_payments"))
async def payments_entry(message: Message, t) -> None:
    await message.answer(t("payments_price"), reply_markup=inline_kb.payments_options_keyboard(t))

@router.callback_query(F.data.in_({"pay:30", "pay:50", "pay:200"}))
async def payments_choose(call: CallbackQuery, repo: Repository, t, state: FSMContext, settings: Settings) -> None:
    await call.answer()
    tg_user = call.from_user
    if not tg_user:
        return

    user = await repo.create_or_get_user(
        telegram_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name,
        last_name=tg_user.last_name,
    )
    amount = int((call.data or "pay:30").split(":")[1])
    kind = "extra" if amount == 30 else ("pin" if amount == 50 else "unlimited")

    payment = await repo.create_payment(user.id, kind=kind, amount=amount)

    # --- Выбор получателя по ротации ---
    recipient = settings.choose_recipient()

    # --- Сохраним контекст для окна времени ---
    await state.set_state(PaymentStates.WaitingReceipt)
    await state.update_data(
        payment_id=payment.id,
        requested_at=datetime.now(ZoneInfo(settings.check_tz)).isoformat(),
        recipient=recipient,
    )

    # --- Готовим медиа (QR + пример чека) ---
    qr = find_qr_for(recipient, settings.qr_dir)
    caption_qr = (
        f"💳 Реквизит: {recipient}\n"
        f"🧾 Акысы: {amount} сом\n\n"
        f"Төлөгөнүңүздү тастыктаган чек/скриншот (же PDF) жибериңиз."
    )
    caption_example = (
        "✅ Туура чек үлгүсү:\n"
        f" • Сумма ≥ {settings.min_amount} сом\n"
        f" • Убакыт ±{settings.time_window_minutes} мүн. ичинде\n"
        "Сүрөт так жана толук болсун."
    )

    sent_media = False
    if qr:
        try:
            await call.message.answer_photo(photo=qr, caption=caption_qr)
            sent_media = True
        except Exception:
            pass

    from pathlib import Path
    ex = Path(settings.example_receipt_path)
    if ex.exists():
        try:
            await call.message.answer_photo(photo=ex.open("rb"), caption=caption_example if not sent_media else None)
            if sent_media:
                await call.message.answer(caption_example)
        except Exception:
            pass

    if not sent_media and not ex.exists():
        await call.message.edit_text(
            caption_qr + "\n\n" + caption_example,
            reply_markup=inline_kb.payments_cancel_keyboard(t),
        )
    else:
        await call.message.answer(
            t("payments_upload_prompt"),
            reply_markup=inline_kb.payments_cancel_keyboard(t),
        )

@router.callback_query(F.data == "pay:cancel", PaymentStates.WaitingReceipt)
async def payments_cancel(call: CallbackQuery, t, state: FSMContext) -> None:
    await call.answer()
    await state.clear()
    await call.message.edit_text(t("payments_cancelled"))
    await call.message.answer(t("back_to_menu"), reply_markup=reply_kb.main_menu_kb(t))

# --- Загрузка чека и авто-валидация ---
@router.message(PaymentStates.WaitingReceipt)
async def payments_upload(message: Message, repo: Repository, t, state: FSMContext, settings: Settings) -> None:
    data = await state.get_data()
    payment_id = data.get("payment_id")
    requested_at_iso = data.get("requested_at")
    recipient_sent = data.get("recipient")

    if not payment_id:
        await state.clear()
        await message.answer(t("payments_cancelled"))
        return

    file_type = None
    file_id = None
    local_path = None

    # скачиваем файл локально для OCR
    try:
        if message.photo:
            file_type = "photo"
            file_id = message.photo[-1].file_id
        elif message.document:
            file_type = "document"
            file_id = message.document.file_id

        if not file_type or not file_id:
            await message.answer(t("payments_expect_receipt"))
            return

        dl = await message.bot.get_file(file_id)
        from pathlib import Path
        import tempfile
        dest = Path(tempfile.gettempdir()) / f"receipt_{payment_id}"
        # расширение косметическое
        dest = dest.with_suffix(".jpg" if file_type == "photo" else ".pdf")
        await message.bot.download_file(dl.file_path, destination=dest)
        local_path = str(dest)
    except Exception:
        await message.answer("Кечиресиз, чек жүктөлбөй калды. Кайра аракет кылыңыз.")
        return

    # OCR
    try:
        text = ocr_text_from_any(local_path)
    except Exception:
        text = ""

    amount = extract_amount(text)
    dt_check = extract_datetime(text)
    phone_on_check = extract_phone(text)

    logging.info("OCR TEXT (first 600): %s", (text or "")[:600])
    logging.info("PARSED amount=%s dt_check=%s phone_on_check=%s", amount, dt_check, phone_on_check)

    # Сохраним файл в записи о платеже (как и раньше)
    await repo.attach_payment_receipt(payment_id, file_type=file_type, file_id=file_id)

    # --- Авто-валидация ---
    auto_ok = True

    # сумма
    if amount is None or amount < settings.min_amount:
        auto_ok = False

    # получатель — по полному номеру (или по последним 9 цифрам, если OCR урезал)
    if auto_ok:
        recs = settings.recipients_list
        matched = False
        if text:
            for r in recs:
                if r in text:
                    matched = True
                    break
        if not matched and phone_on_check:
            for r in recs:
                if phone_on_check.endswith(r[-9:]):
                    matched = True
                    break
        if not matched:
            auto_ok = False

    # окно времени
    if auto_ok:
        if not (requested_at_iso and dt_check):
            auto_ok = False
        else:
            try:
                req_dt = datetime.fromisoformat(requested_at_iso)
                ok = in_time_windows(
                    dt_check=dt_check,
                    requested_at=req_dt,
                    msg_time_utc=message.date,          # Telegram UTC aware
                    tz=settings.check_tz,
                    window_min=settings.time_window_minutes,
                )
                if not ok:
                    auto_ok = False
            except Exception:
                auto_ok = False

    if auto_ok:
        # Сразу апрувим, применяем эффект и уведомляем
        await repo.mark_payment_status(payment_id, status="approved")
        p = await repo.get_payment(payment_id)
        if p:
            await repo.apply_payment_effect(p)
        await message.answer(t("payments_user_done"))
        await state.clear()
        return

    # Фолбэк: оставляем pending, шлём админу карточку (как и раньше)
    await repo.mark_payment_status(payment_id, status="pending")
    await message.answer(t("payments_user_ok"))

    # Уведомление админа — как было
    admin_id = Settings().admin_id
    p = await repo.get_payment(payment_id)
    user = await repo.get_user_by_id(p.user_id) if p else None
    uname = f"@{user.username}" if user and user.username else "-"
    uid = user.telegram_id if user else "-"
    caption = t("payments_admin_item", pid=p.id, kind=p.kind, amount=p.amount, uname=uname, uid=uid)
    kb = inline_kb.admin_payment_nav_actions_keyboard(t, payment_id=p.id, has_prev=False, has_next=False)

    try:
        if file_type == "photo":
            await message.bot.send_photo(chat_id=admin_id, photo=file_id, caption=caption, parse_mode="HTML", reply_markup=kb)
        else:
            await message.bot.send_document(chat_id=admin_id, document=file_id, caption=caption, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

    await state.clear()
