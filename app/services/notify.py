import logging
import threading

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import Application, User
from app.repositories.notification_repository import NotificationRepository
from app.services.email_service import EmailProviderFactory
from app.services.email_templates import EmailContent, render_email

logger = logging.getLogger(__name__)

SIGNATURE = (
    "\n\n—\nПрактика Онлайн\n"
    "info@online-praktikant.ru\n"
    "Telegram: https://t.me/+79935231072 · Канал: https://t.me/praktika_vsem"
)


def _send_email_async(to: str | None, subject: str, text: str, content: EmailContent | None = None) -> None:
    """Отправка письма в фоне: уведомление не должно тормозить или ломать основной запрос."""
    if not to:
        return
    html = render_email(content) if content else None

    def _send() -> None:
        try:
            EmailProviderFactory.create(get_settings()).send(to=to, subject=subject, text=text, html=html)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось отправить email-уведомление на %s", to)

    threading.Thread(target=_send, daemon=True).start()


class EmailNotifier:
    """Простое email-уведомление на произвольный адрес (без записи на сайте)."""

    SUBJECT = "Уведомление — Практика Онлайн"

    def notify_user(self, user: User | None, text: str) -> None:
        if user and user.email:
            self.notify_address(user.email, text)

    def notify_address(self, to: str | None, text: str) -> None:
        _send_email_async(to, self.SUBJECT, text + SIGNATURE, EmailContent(title="Уведомление", paragraphs=[text]))


def _fmt_date(value) -> str:
    return value.strftime("%d.%m.%Y") if value else "—"


def _app_pairs(app: Application) -> list[tuple[str, str]]:
    return [
        ("Тариф", str(app.tariff)),
        ("Период", f"{_fmt_date(app.activated_at)} — {_fmt_date(app.ends_at)} ({app.months} нед.)"),
        ("Стоимость", f"{int(app.total_price or 0)} ₽"),
    ]


def _app_summary(app: Application) -> str:
    return "\n".join(f"{key}: {value}" for key, value in _app_pairs(app))


class NotificationService:
    """Уведомления на сайте (колокольчик) + дублирование на email.

    Методы вызываются ПОСЛЕ основного commit: запись уведомления коммитится отдельно,
    чтобы сбой уведомления не откатил бизнес-операцию.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)
        self.settings = get_settings()

    def _url(self, path: str) -> str:
        return f"{self.settings.app_base_url.rstrip('/')}/{path.lstrip('/')}"

    def _push(self, users: list[User], kind: str, title: str, body: str, link: str) -> None:
        try:
            for user in users:
                self.repo.add(user.id, kind, title, body, link)
            self.db.commit()
        except Exception:  # noqa: BLE001
            self.db.rollback()
            logger.exception("Не удалось сохранить уведомление %s", kind)

    def _admin_recipients(self) -> tuple[list[User], set[str]]:
        admins = self.repo.list_admins()
        emails = {u.email.lower() for u in admins if u.email}
        emails |= self.settings.admin_email_set()
        return admins, emails

    # ---------- клиенту ----------

    def application_created(self, user: User | None, app: Application, paid_amount: int | None = None) -> None:
        if not user:
            return
        title = f"Заявка №{app.id} принята"
        deferred = bool(app.pay_later) and not paid_amount
        paid = f"Оплата {paid_amount} ₽ получена, спасибо!\n" if paid_amount else ""
        later = "Оплатить заявку можно позже в личном кабинете.\n" if deferred else ""
        body = f"{paid}Мы получили вашу заявку и скоро свяжемся с вами.\n{later}Статус: {app.status}\n{_app_summary(app)}"
        self._push([user], "application_created", title, body, "cabinet.html")
        paragraphs = ([f"Оплата {paid_amount} ₽ получена, спасибо!"] if paid_amount else []) + [
            "Мы получили вашу заявку и скоро свяжемся с вами. Следить за статусом можно в личном кабинете."
        ] + (["Оплату вы отложили — оплатить заявку можно в личном кабинете, когда будете готовы."] if deferred else [])
        _send_email_async(
            user.email,
            f"{title} — Практика Онлайн",
            f"Здравствуйте, {user.name}!\n\n{body}\n\n"
            f"Следить за статусом можно в личном кабинете: {self._url('cabinet.html')}" + SIGNATURE,
            EmailContent(
                title=title,
                greeting=f"Здравствуйте, {user.name}!",
                paragraphs=paragraphs,
                details=[("Статус", str(app.status)), *_app_pairs(app)],
                button=("Открыть личный кабинет", self._url("cabinet.html")),
            ),
        )

    def application_status_changed(self, user: User | None, app: Application, old_status: str | None, note: str = "") -> None:
        if not user:
            return
        title = f"Статус заявки №{app.id}: {app.status}"
        lines = [f"Статус вашей заявки изменён: {old_status or '—'} → {app.status}."]
        if note:
            lines.append(note)
        lines.append(_app_summary(app))
        body = "\n".join(lines)
        self._push([user], "application_status", title, body, "cabinet.html")
        _send_email_async(
            user.email,
            f"{title} — Практика Онлайн",
            f"Здравствуйте, {user.name}!\n\n{body}\n\n"
            f"Подробности в личном кабинете: {self._url('cabinet.html')}" + SIGNATURE,
            EmailContent(
                title=f"Заявка №{app.id}: новый статус",
                greeting=f"Здравствуйте, {user.name}!",
                paragraphs=["Статус вашей заявки изменён.", *([note] if note else [])],
                details=[("Было", old_status or "—"), ("Стало", str(app.status)), *_app_pairs(app)],
                button=("Открыть личный кабинет", self._url("cabinet.html")),
            ),
        )

    # ---------- администраторам ----------

    def admin_new_application(self, user: User | None, app: Application, paid_amount: int | None = None) -> None:
        admins, emails = self._admin_recipients()
        client = user.name if user else f"пользователь #{app.user_id}"
        title = f"Новая заявка №{app.id} от {client}"
        details = [
            f"Клиент: {client}",
            f"Email: {user.email if user else '—'}",
            f"Телефон: {(user.phone if user else None) or '—'}",
            f"Связь: {app.socials}",
            f"Учебное заведение: {app.institution or '—'}",
            f"Курс: {app.course or '—'}",
            f"Направление: {app.direction or '—'}",
            _app_summary(app),
        ]
        if app.promo_code:
            details.append(f"Промокод: {app.promo_code}")
        if paid_amount:
            details.append(f"Оплачено онлайн (ЮKassa): {paid_amount} ₽")
        elif app.pay_later:
            details.append("Оплата: отложена клиентом, ещё не оплачено")
        body = "\n".join(details)
        self._push(admins, "admin_new_application", title, body, "admin.html")
        pairs = [tuple(line.split(": ", 1)) if ": " in line else ("", line) for line in "\n".join(details).split("\n")]
        content = EmailContent(title=title, details=pairs, button=("Открыть админ-панель", self._url("admin.html")))
        for email in emails:
            _send_email_async(
                email,
                f"{title} — Практика Онлайн",
                f"{body}\n\nОткрыть админ-панель: {self._url('admin.html')}",
                content,
            )

    def admin_application_cancelled(self, user: User | None, app: Application) -> None:
        admins, emails = self._admin_recipients()
        client = user.name if user else f"пользователь #{app.user_id}"
        title = f"Заявка №{app.id} отозвана клиентом"
        body = f"Клиент {client} отозвал заявку.\n{_app_summary(app)}"
        self._push(admins, "admin_application_cancelled", title, body, "admin.html")
        content = EmailContent(
            title=title,
            paragraphs=[f"Клиент {client} отозвал заявку."],
            details=_app_pairs(app),
            button=("Открыть админ-панель", self._url("admin.html")),
        )
        for email in emails:
            _send_email_async(email, f"{title} — Практика Онлайн", f"{body}\n\nАдмин-панель: {self._url('admin.html')}", content)

    def admin_payment_alert(self, app: Application, text: str) -> None:
        admins, emails = self._admin_recipients()
        title = f"Оплата по заявке №{app.id}: требуется внимание"
        self._push(admins, "admin_payment_alert", title, text, "admin.html")
        content = EmailContent(title=title, paragraphs=[text], button=("Открыть админ-панель", self._url("admin.html")))
        for email in emails:
            _send_email_async(email, f"{title} — Практика Онлайн", f"{text}\n\nАдмин-панель: {self._url('admin.html')}", content)
