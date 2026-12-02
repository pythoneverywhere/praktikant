"""Оплата заявок через интернет-эквайринг Т-Банка (СБП + платёжная форма банка).

Жизненный цикл:
  заявка «Ожидает оплаты» -> Init + GetQr (QR СБП) -> клиент платит ->
  уведомление CONFIRMED (или опрос GetState) -> заявка «Ждёт подтверждения» -> уведомления админам.
  Не оплачено за PAYMENT_TTL_MINUTES -> платёж отменяется в банке, заявка «Не оплачена».
  Отклонение / отзыв оплаченной заявки до активации -> полный возврат (Cancel).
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
from app.services.tbank_client import TBankClient, TBankError

logger = logging.getLogger(__name__)

PENDING_STATUSES = {
    "CREATING", "NEW", "FORM_SHOWED", "AUTHORIZING", "3DS_CHECKING", "3DS_CHECKED", "AUTHORIZED", "CONFIRMING",
}
PAID_STATUS = "CONFIRMED"
REFUND_STATUSES = {"REFUNDING", "ASYNC_REFUNDING", "PARTIAL_REFUNDED", "REFUNDED", "REVERSING", "REVERSED"}
FAILED_STATUSES = {"REJECTED", "AUTH_FAIL", "DEADLINE_EXPIRED", "CANCELED", "ERROR"}


class PaymentService:
    def __init__(self, db: Session, settings: Settings | None = None, client: TBankClient | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.client = client or TBankClient(self.settings)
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

    def _init_params(self, app: Application, user: User, payment: Payment) -> dict[str, Any]:
        description = f"Практика Онлайн: заявка №{app.id}, тариф «{app.tariff}», {app.months} нед."
        due = now_utc() + timedelta(minutes=max(self.settings.payment_ttl_minutes, 10))
        params: dict[str, Any] = {
            "Amount": payment.amount,
            "OrderId": payment.order_id,
            "Description": description[:140],
            "PayType": "O",
            "Language": "ru",
            "NotificationURL": self._url("/api/payments/tbank/notify"),
            "SuccessURL": self._url(f"/cabinet.html?payment=success&app={app.id}"),
            "FailURL": self._url(f"/cabinet.html?payment=fail&app={app.id}"),
            "RedirectDueDate": due.replace(microsecond=0).isoformat(),
        }
        if self.settings.tbank_receipt_enabled:
            params["Receipt"] = {
                "Email": user.email,
                "Taxation": self.settings.tbank_taxation,
                "Items": [
                    {
                        "Name": f"Организация практики, тариф «{app.tariff}», {app.months} нед."[:128],
                        "Price": payment.amount,
                        "Quantity": 1,
                        "Amount": payment.amount,
                        "Tax": self.settings.tbank_vat,
                        "PaymentMethod": "full_prepayment",
                        "PaymentObject": "service",
                    }
                ],
            }
        return params

    def start(self, app: Application, user: User) -> Payment:
        """Создаёт платёж в Т-Банке. Ошибку банка сохраняет в платеже и пробрасывает TBankError."""
        payment = Payment(
            application_id=app.id,
            user_id=user.id,
            provider="tbank",
            order_id=f"tmp-{app.id}-{now_utc().timestamp()}",
            amount=int(app.total_price or 0) * 100,
            status="CREATING",
        )
        self.db.add(payment)
        self.db.flush()
        payment.order_id = f"{app.id}-{payment.id}"
        self.db.commit()

        try:
            data = self.client.init(**self._init_params(app, user, payment))
        except TBankError as exc:
            payment.status = "ERROR"
            payment.error = str(exc)[:1000]
            self.db.commit()
            raise
        payment.provider_payment_id = str(data.get("PaymentId") or "")
        payment.payment_url = data.get("PaymentURL")
        payment.status = str(data.get("Status") or "NEW")
        self.db.commit()

        # QR СБП. Если СБП на терминале не подключён — остаётся платёжная форма банка (PaymentURL).
        try:
            payment.sbp_payload = self.client.get_qr(payment.provider_payment_id, "PAYLOAD")
            payment.sbp_qr_svg = self.client.get_qr(payment.provider_payment_id, "IMAGE")
        except TBankError as exc:
            payment.error = f"GetQr: {exc}"[:1000]
            logger.warning("GetQr не удался для платежа %s: %s", payment.id, exc)
        self.db.commit()
        return payment

    def ensure_for_app(self, app: Application, user: User) -> Payment:
        """Возвращает действующий неоплаченный платёж заявки или создаёт новый."""
        latest = self.latest_for_app(app.id)
        if latest and latest.status in PENDING_STATUSES and latest.provider_payment_id:
            self.sync(latest)
            self.db.refresh(latest)
            if latest.status in PENDING_STATUSES or latest.paid_at:
                return latest
        if latest and latest.paid_at:
            return latest
        return self.start(app, user)

    # ---------- статусы ----------

    def sync(self, payment: Payment) -> None:
        """Опрос GetState — на случай, если уведомление от банка задержалось или не дошло."""
        if not payment.provider_payment_id or payment.status not in PENDING_STATUSES:
            return
        try:
            status = self.client.get_state(payment.provider_payment_id)
        except TBankError:
            return
        if status and status != payment.status:
            self.apply_status(payment.id, status)

    def handle_notification(self, payload: dict[str, Any]) -> bool:
        if not self.client.verify_notification(payload):
            return False
        provider_id = str(payload.get("PaymentId") or "")
        payment = self.db.execute(
            select(Payment).where(Payment.provider_payment_id == provider_id, Payment.provider == "tbank")
        ).scalar_one_or_none()
        if not payment:
            logger.warning("Уведомление Т-Банка о неизвестном платеже %s (OrderId=%s)", provider_id, payload.get("OrderId"))
            return True
        status = str(payload.get("Status") or "")
        if status == PAID_STATUS and int(payload.get("Amount") or 0) != payment.amount:
            logger.error("Сумма в уведомлении %s не совпадает с платежом %s", payload.get("Amount"), payment.id)
            return True
        if status:
            self.apply_status(payment.id, status)
        return True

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
        elif status in REFUND_STATUSES:
            payment.status = status
            if status in {"REFUNDED", "REVERSED"} and not payment.refunded_at:
                payment.refunded_at = now_utc()
        elif status in FAILED_STATUSES or status in PENDING_STATUSES:
            if not payment.paid_at:
                payment.status = status
        else:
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
            status = self.client.cancel(payment.provider_payment_id or "")
            payment.status = status or payment.status
            self.db.commit()
            text = f"Оплата {payment.amount // 100} ₽ пришла по закрытой заявке №{app.id} — автоматически оформлен возврат."
        except TBankError as exc:
            text = (
                f"Оплата {payment.amount // 100} ₽ пришла по закрытой заявке №{app.id}, "
                f"автоматический возврат не удался ({exc}). Оформите возврат в личном кабинете Т-Банка."
            )
        self.notifier.admin_payment_alert(app, text)

    # ---------- возвраты и отмены (вызываются под блокировкой заявки) ----------

    def refund_locked(self, app: Application) -> bool:
        """Полный возврат оплаченного платежа заявки. True — возврат оформлен, False — оплаты не было.

        Вызывать после lock заявки и ДО commit смены статуса: при ошибке банка бросает TBankError.
        """
        payment = self._paid_payment(app.id)
        if not payment or payment.refunded_at or payment.status in REFUND_STATUSES:
            return False
        status = self.client.cancel(payment.provider_payment_id or "")
        payment.status = status or "REFUNDING"
        if payment.status in {"REFUNDED", "REVERSED"}:
            payment.refunded_at = now_utc()
        return True

    def cancel_pending_locked(self, app: Application) -> None:
        """Отменяет в банке неоплаченные платежи заявки, чтобы по ним нельзя было заплатить."""
        rows = self.db.execute(
            select(Payment)
            .where(Payment.application_id == app.id, Payment.paid_at.is_(None), Payment.status.in_(PENDING_STATUSES))
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().all()
        for payment in rows:
            if not payment.provider_payment_id:
                payment.status = "CANCELED"
                continue
            try:
                payment.status = self.client.cancel(payment.provider_payment_id) or "CANCELED"
            except TBankError as exc:
                logger.warning("Не удалось отменить платёж %s: %s", payment.id, exc)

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
