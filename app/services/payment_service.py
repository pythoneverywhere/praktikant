"""Оплата заявок через ЮKassa (платёжная страница ЮKassa: карты, СБП, SberPay, ЮMoney).

Жизненный цикл:
  заявка «Ожидает оплаты» -> POST /payments (confirmation=redirect) -> клиент платит на странице ЮKassa ->
  уведомление payment.succeeded (или опрос GET /payments/{id}) -> заявка «Ждёт подтверждения» -> уведомления админам.
  Клиент может отложить оплату (pay_later): заявка остаётся «Ожидает оплаты» без срока, админы видят её сразу.
  Не оплачено за PAYMENT_TTL_MINUTES (и оплата не отложена) -> заявка «Не оплачена», платёж помечается отменённым у нас
  (платёж в статусе pending ЮKassa отменить через API не даёт; если клиент всё же заплатит позже,
  заявка восстановится или деньги вернутся автоматически).
  Отклонение / отзыв оплаченной заявки до активации -> полный возврат (POST /refunds).
"""

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.constants import AppStatus
from app.core.domain import now_utc
from app.models.entities import Application, Payment, User
from app.repositories.application_repository import ApplicationRepository
from app.repositories.user_repository import UserRepository
from app.services.notify import NotificationService
from app.services.yookassa_client import YooKassaClient, YooKassaError, money, to_kopecks

logger = logging.getLogger(__name__)

PROVIDER = "yookassa"
# Статусы платежа ЮKassa: pending, waiting_for_capture, succeeded, canceled.
# Свои: creating (ещё не создан в ЮKassa), error, refund_pending, refunded.
PENDING_STATUSES = {"creating", "pending", "waiting_for_capture"}
PAID_STATUS = "succeeded"
REFUND_STATUSES = {"refund_pending", "refunded"}


class PaymentService:
    def __init__(self, db: Session, settings: Settings | None = None, client: YooKassaClient | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.client = client or YooKassaClient(self.settings)
        self.apps = ApplicationRepository(db)
        self.users = UserRepository(db)
        self.notifier = NotificationService(db)

    # ---------- чтение ----------

    def latest_for_app(self, application_id: int, lock: bool = False) -> Payment | None:
        stmt = (
            select(Payment)
            .where(Payment.application_id == application_id)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
        )
        if lock:
            stmt = stmt.with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def latest_map(self, application_ids: list[int]) -> dict[int, Payment]:
        if not application_ids:
            return {}
        rows = self.db.execute(
            select(Payment).where(Payment.application_id.in_(application_ids)).order_by(Payment.id.asc())
        ).scalars()
        return {p.application_id: p for p in rows}

    def _paid_payment(self, application_id: int) -> Payment | None:
        stmt = (
            select(Payment)
            .where(Payment.application_id == application_id, Payment.paid_at.is_not(None))
            .order_by(Payment.id.desc())
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self.db.execute(stmt).scalar_one_or_none()

    # ---------- создание платежа ----------

    def _url(self, path: str) -> str:
        return f"{self.settings.app_base_url.rstrip('/')}/{path.lstrip('/')}"

    def _receipt(self, app: Application, email: str, amount: int) -> dict[str, Any] | None:
        """Чек 54-ФЗ (Чеки от ЮKassa или своя касса, подключённая к ЮKassa)."""
        if not self.settings.yookassa_receipt_enabled:
            return None
        receipt: dict[str, Any] = {
            "customer": {"email": email},
            "items": [
                {
                    "description": f"Организация практики, тариф «{app.tariff}», {app.months} нед."[:128],
                    "quantity": "1.00",
                    "amount": money(amount),
                    "vat_code": self.settings.yookassa_vat_code,
                    "payment_mode": "full_prepayment",
                    "payment_subject": "service",
                }
            ],
        }
        if self.settings.yookassa_tax_system_code:
            receipt["tax_system_code"] = self.settings.yookassa_tax_system_code
        return receipt

    def _create_body(self, app: Application, user: User, payment: Payment) -> dict[str, Any]:
        description = f"Практика Онлайн: заявка №{app.id}, тариф «{app.tariff}», {app.months} нед."
        body: dict[str, Any] = {
            "amount": money(payment.amount),
            "capture": True,
            "confirmation": {
                "type": "redirect",
                "locale": "ru_RU",
                "return_url": self._url(f"/cabinet.html?payment=return&app={app.id}"),
            },
            "description": description[:128],
            "metadata": {"application_id": str(app.id), "order_id": payment.order_id},
        }
        receipt = self._receipt(app, user.email, payment.amount)
        if receipt:
            body["receipt"] = receipt
        return body

    def start(self, app: Application, user: User) -> Payment:
        """Создаёт платёж в ЮKassa. Ошибку сохраняет в платеже и пробрасывает YooKassaError."""
        payment = Payment(
            application_id=app.id,
            user_id=user.id,
            provider=PROVIDER,
            order_id=f"tmp-{app.id}-{now_utc().timestamp()}",
            amount=int(app.total_price or 0) * 100,
            status="creating",
        )
        self.db.add(payment)
        self.db.flush()
        payment.order_id = f"{app.id}-{payment.id}"
        self.db.commit()

        try:
            # order_id уникален для каждой попытки — им же защищаемся от двойного создания при повторе запроса.
            data = self.client.create_payment(self._create_body(app, user, payment), idempotence_key=payment.order_id)
        except YooKassaError as exc:
            payment.status = "error"
            payment.error = str(exc)[:1000]
            self.db.commit()
            raise
        payment.provider_payment_id = str(data.get("id") or "")
        payment.payment_url = (data.get("confirmation") or {}).get("confirmation_url")
        payment.status = str(data.get("status") or "pending")
        self.db.commit()
        if not payment.payment_url:
            payment.status = "error"
            payment.error = "ЮKassa не вернула ссылку на оплату"
            self.db.commit()
            raise YooKassaError("Не удалось получить ссылку на оплату, попробуйте ещё раз")
        return payment

    def ensure_for_app(self, app: Application, user: User) -> Payment:
        """Возвращает действующий неоплаченный платёж заявки или создаёт новый."""
        latest = self.latest_for_app(app.id)
        if latest and latest.status in PENDING_STATUSES and latest.provider_payment_id and latest.payment_url:
            self.sync(latest)
            self.db.refresh(latest)
            if latest.status in PENDING_STATUSES or latest.paid_at:
                return latest
        if latest and latest.paid_at:
            return latest
        return self.start(app, user)

    # ---------- статусы ----------

    def sync(self, payment: Payment) -> None:
        """Опрос GET /payments/{id} — на случай, если уведомление задержалось или не дошло."""
        if not payment.provider_payment_id or payment.status not in PENDING_STATUSES:
            return
        try:
            data = self.client.get_payment(payment.provider_payment_id)
        except YooKassaError:
            return
        self._apply_remote(payment, data)

    def _apply_remote(self, payment: Payment, data: dict[str, Any]) -> None:
        """Применяет состояние платежа, полученное напрямую из API ЮKassa."""
        if str(data.get("id") or "") != payment.provider_payment_id:
            return
        status = str(data.get("status") or "")
        if status == PAID_STATUS and (not data.get("paid") or to_kopecks(data.get("amount")) != payment.amount):
            logger.error("Платёж %s: сумма %s от ЮKassa не совпадает с ожидаемой", payment.id, data.get("amount"))
            return
        if status == "canceled":
            reason = (data.get("cancellation_details") or {}).get("reason")
            if reason:
                payment.error = f"Отменён ЮKassa: {reason}"[:1000]
        if status and status != payment.status:
            self.apply_status(payment.id, status)
        else:
            self.db.commit()

    def _by_provider_id(self, provider_id: str) -> Payment | None:
        if not provider_id:
            return None
        return self.db.execute(
            select(Payment).where(Payment.provider_payment_id == provider_id, Payment.provider == PROVIDER)
        ).scalar_one_or_none()

    def handle_notification(self, payload: dict[str, Any]) -> None:
        """Webhook ЮKassa. Тело не подписано, поэтому состояние всегда перечитываем через API.

        Ошибку API пробрасывает (YooKassaError) — тогда отвечаем не 200, и ЮKassa повторит уведомление.
        """
        event = str(payload.get("event") or "")
        obj = payload.get("object") if isinstance(payload.get("object"), dict) else {}
        object_id = str(obj.get("id") or "")
        if not object_id:
            return
        if event.startswith("payment."):
            payment = self._by_provider_id(object_id)
            if not payment:
                logger.warning("Уведомление ЮKassa о неизвестном платеже %s", object_id)
                return
            self._apply_remote(payment, self.client.get_payment(object_id))
        elif event.startswith("refund."):
            refund = self.client.get_refund(object_id)
            payment = self._by_provider_id(str(refund.get("payment_id") or ""))
            if payment and payment.refund_id == object_id:
                self._apply_refund(payment, refund)

    def _apply_refund(self, payment: Payment, refund: dict[str, Any]) -> None:
        status = str(refund.get("status") or "")
        if status == "canceled":
            # Возврат не прошёл: платёж снова считается оплаченным, админам — сигнал вернуть вручную.
            reason = (refund.get("cancellation_details") or {}).get("reason") or "unknown"
            payment.status = PAID_STATUS
            payment.refund_id = None
            payment.error = f"Возврат отклонён ЮKassa: {reason}"[:1000]
            self.db.commit()
            app = self.apps.by_id(payment.application_id)
            if app:
                self.notifier.admin_payment_alert(
                    app,
                    f"Возврат {payment.amount // 100} ₽ по заявке №{app.id} отклонён ЮKassa ({reason}). "
                    "Оформите возврат вручную в личном кабинете ЮKassa.",
                )
            return
        else:
            self._apply_refund_status_only(payment, status)
        self.db.commit()

    def apply_status(self, payment_id: int, status: str) -> None:
        payment = self.db.get(Payment, payment_id)
        if not payment:
            return
        # Порядок блокировок: заявка -> платёж (так же, как при возврате).
        app = self.apps.lock_by_id(payment.application_id)
        payment = self.db.execute(select(Payment)
            .where(Payment.id == payment_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if not app:
            return

        events: list[str] = []
        if status == PAID_STATUS:
            if payment.paid_at:
                self.db.commit()
                return
            payment.status = status
            payment.paid_at = now_utc()
            if app.status == AppStatus.AWAITING_PAYMENT.value:
                self._mark_paid(app)
                events.append("paid")
            elif app.status == AppStatus.UNPAID.value and not self._has_other_open_app(app):
                # Оплата пришла после истечения срока — восстанавливаем заявку.
                self._mark_paid(app, AppStatus.UNPAID.value)
                events.append("paid")
            elif app.status in (AppStatus.UNPAID.value, AppStatus.REJECTED.value):
                events.append("orphan")
        elif not payment.paid_at:
            # pending / waiting_for_capture / canceled. Оплаченный платёж назад не откатываем.
            payment.status = status[:32]
        self.db.commit()

        user = self.users.by_id(app.user_id)
        if "paid" in events:
            self.notifier.application_created(user, app, paid_amount=payment.amount // 100)
            self.notifier.admin_new_application(user, app, paid_amount=payment.amount // 100)
        if "orphan" in events:
            self._refund_orphan(app, payment)

    def _mark_paid(self, app: Application, old: str = AppStatus.AWAITING_PAYMENT.value) -> None:
        self.apps.set_status(app, AppStatus.WAITING.value, app.activated_at, app.ends_at)
        self.apps.add_status_history(
            application_id=app.id,
            old_status=old,
            new_status=AppStatus.WAITING.value,
            changed_by_user_id=None,
            note=f"Оплата получена: {int(app.total_price or 0)} ₽",
        )

    def _has_other_open_app(self, app: Application) -> bool:
        open_statuses = [AppStatus.AWAITING_PAYMENT.value, AppStatus.WAITING.value, AppStatus.ACTIVE.value]
        stmt = select(func.count()).select_from(Application).where(
            Application.user_id == app.user_id, Application.id != app.id, Application.status.in_(open_statuses)
        )
        return bool(self.db.execute(stmt).scalar_one())

    def _refund_orphan(self, app: Application, payment: Payment) -> None:
        """Деньги пришли по заявке, которая уже закрыта, — возвращаем и сообщаем админам."""
        try:
            self._refund(app, payment)
            self.db.commit()
            text = f"Оплата {payment.amount // 100} ₽ пришла по закрытой заявке №{app.id} — автоматически оформлен возврат."
        except YooKassaError as exc:
            self.db.rollback()
            text = (
                f"Оплата {payment.amount // 100} ₽ пришла по закрытой заявке №{app.id}, "
                f"автоматический возврат не удался ({exc}). Оформите возврат в личном кабинете ЮKassa."
            )
        self.notifier.admin_payment_alert(app, text)

    def _refund(self, app: Application, payment: Payment) -> None:
        if not payment.provider_payment_id:
            raise YooKassaError("Платёж не найден в ЮKassa")
        body: dict[str, Any] = {"payment_id": payment.provider_payment_id, "amount": money(payment.amount)}
        user = self.users.by_id(payment.user_id)
        receipt = self._receipt(app, user.email if user else "", payment.amount)
        if receipt and user:
            body["receipt"] = receipt
        data = self.client.create_refund(body, idempotence_key=f"refund-{payment.order_id}")
        if str(data.get("status") or "") == "canceled":
            reason = (data.get("cancellation_details") or {}).get("reason") or "unknown"
            raise YooKassaError(f"возврат отклонён ({reason})")
        payment.refund_id = str(data.get("id") or "") or None
        self._apply_refund_status_only(payment, str(data.get("status") or ""))

    @staticmethod
    def _apply_refund_status_only(payment: Payment, status: str) -> None:
        if status == "succeeded":
            payment.status = "refunded"
            payment.refunded_at = payment.refunded_at or now_utc()
        else:
            payment.status = "refund_pending"

    # ---------- возвраты и отмены (вызываются под блокировкой заявки) ----------

    def refund_locked(self, app: Application) -> bool:
        """Полный возврат оплаченного платежа заявки. True — возврат оформлен, False — оплаты не было.

        Вызывать после lock заявки и ДО commit смены статуса: при ошибке ЮKassa бросает YooKassaError.
        """
        payment = self._paid_payment(app.id)
        if not payment or payment.refunded_at or payment.status in REFUND_STATUSES:
            return False
        self._refund(app, payment)
        return True

    def cancel_pending_locked(self, app: Application) -> None:
        """Закрывает у нас неоплаченные платежи заявки.

        Платёж в статусе pending ЮKassa отменить не позволяет: ссылка истечёт сама. Если клиент всё же
        заплатит, придёт payment.succeeded и сработает apply_status (восстановление заявки или возврат).
        """
        rows = self.db.execute(
            select(Payment)
            .where(Payment.application_id == app.id, Payment.paid_at.is_(None), Payment.status.in_(PENDING_STATUSES))
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().all()
        for payment in rows:
            payment.status = "canceled"

    # ---------- фоновая задача ----------

    def expire_unpaid(self) -> int:
        ttl = timedelta(minutes=max(self.settings.payment_ttl_minutes, 10))
        last_payment_at = (
            select(func.max(Payment.created_at)).where(Payment.application_id == Application.id).scalar_subquery()
        )
        ids = list(
            self.db.execute(
                select(Application.id).where(
                    Application.status == AppStatus.AWAITING_PAYMENT.value,
                    Application.pay_later.is_(False),
                    func.coalesce(last_payment_at, Application.created_at) < func.now() - ttl,
                )
            ).scalars()
        )
        expired = 0
        for app_id in ids:
            latest = self.latest_for_app(app_id)
            if latest:
                self.sync(latest)  # вдруг оплата всё-таки прошла
            app = self.apps.lock_by_id(app_id)
            if not app or app.status != AppStatus.AWAITING_PAYMENT.value:
                self.db.commit()
                continue
            self.cancel_pending_locked(app)
            self.apps.set_status(app, AppStatus.UNPAID.value, app.activated_at, app.ends_at)
            self.apps.add_status_history(
                application_id=app.id,
                old_status=AppStatus.AWAITING_PAYMENT.value,
                new_status=AppStatus.UNPAID.value,
                changed_by_user_id=None,
                note="Время на оплату истекло",
            )
            self.db.commit()
            expired += 1
        return expired
