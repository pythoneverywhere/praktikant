import json
from datetime import datetime, timedelta

from sqlalchemy import case, func, select

from app.core.constants import AppStatus, WithdrawStatus

from app.models.entities import (
    AdminAuditLog,
    Application,
    ApplicationStatusHistory,
    AuthStepUpToken,
    EmailVerificationToken,
    Notification,
    PasswordResetToken,
    Payment,
    ReferralPayout,
    TrustedDevice,
    UserActionLog,
    PromoCodeState,
    User,
    WithdrawalRequest,
)
from app.repositories.base import BaseRepository


class AdminRepository(BaseRepository[AdminAuditLog]):
    def log_action(
        self,
        admin_user_id: int,
        action: str,
        entity_type: str,
        entity_id: int | None,
        meta: dict | None = None,
    ) -> None:
        self.db.add(
            AdminAuditLog(
                admin_user_id=admin_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                meta_json=json.dumps(meta, ensure_ascii=False) if meta else None,
            )
        )

    def list_users(
        self,
        q: str | None,
        role: str | None,
        page: int,
        page_size: int,
        verified: str | None = None,
        sort: str | None = None,
    ) -> tuple[list[User], int]:
        stmt = select(User)
        if q:
            like = f"%{q.strip()}%"
            conds = User.name.ilike(like) | User.email.ilike(like) | User.phone.ilike(like) | User.referral_code.ilike(like)
            if q.strip().isdigit():
                conds = conds | (User.id == int(q.strip()))
            stmt = stmt.where(conds)
        if role in {"user", "admin"}:
            stmt = stmt.where(User.role == role)
        if verified == "yes":
            stmt = stmt.where(User.email_verified.is_(True))
        elif verified == "no":
            stmt = stmt.where(User.email_verified.is_(False))
        total = self.db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        order = {
            "old": (User.created_at.asc(), User.id.asc()),
            "name": (User.name.asc(), User.id.asc()),
        }.get(sort or "", (User.created_at.desc(), User.id.desc()))
        items = self.db.execute(stmt.order_by(*order).offset((page - 1) * page_size).limit(page_size)).scalars().all()
        return list(items), int(total)

    def user_app_counts(self, user_ids: list[int]) -> dict[int, dict]:
        """Число заявок и сумма оплаченных (не отклонённых/не отменённых) заявок по каждому пользователю."""
        if not user_ids:
            return {}
        paid_statuses = [AppStatus.WAITING.value, AppStatus.ACTIVE.value, AppStatus.COMPLETED.value]
        rows = self.db.execute(
            select(
                Application.user_id,
                func.count(Application.id),
                func.coalesce(
                    func.sum(case((Application.status.in_(paid_statuses), Application.total_price), else_=0)), 0
                ),
            )
            .where(Application.user_id.in_(user_ids))
            .group_by(Application.user_id)
        ).all()
        return {uid: {"count": int(cnt), "spent": int(spent or 0)} for uid, cnt, spent in rows}

    def list_withdrawals(self, q: str | None, status: str | None, page: int, page_size: int) -> tuple[list[WithdrawalRequest], int]:
        stmt = select(WithdrawalRequest)
        if q:
            like = f"%{q.strip()}%"
            stmt = stmt.outerjoin(User, User.id == WithdrawalRequest.user_id).where(
                WithdrawalRequest.card_masked.ilike(like)
                | WithdrawalRequest.card_holder.ilike(like)
                | User.name.ilike(like)
                | User.email.ilike(like)
                | User.phone.ilike(like)
            )
        if status:
            stmt = stmt.where(WithdrawalRequest.status == status)
        total = self.db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        items = self.db.execute(
            stmt.order_by(WithdrawalRequest.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return list(items), int(total)

    def delete_user_deep(self, user_id: int) -> None:
        user = self.db.query(User).filter(User.id == user_id).first()
        # Break references where user is a secondary actor in history rows.
        self.db.query(ApplicationStatusHistory).filter(
            ApplicationStatusHistory.changed_by_user_id == user_id
        ).update({ApplicationStatusHistory.changed_by_user_id: None}, synchronize_session=False)
        self.db.query(WithdrawalRequest).filter(
            WithdrawalRequest.processed_by_user_id == user_id
        ).update({WithdrawalRequest.processed_by_user_id: None}, synchronize_session=False)
        self.db.query(Application).filter(Application.referrer_user_id == user_id).update(
            {Application.referrer_user_id: None}, synchronize_session=False
        )
        self.db.query(PromoCodeState).filter(PromoCodeState.frozen_by_user_id == user_id).update(
            {PromoCodeState.frozen_by_user_id: None}, synchronize_session=False
        )
        # Журнал админских действий не удаляем — только отвязываем от удаляемого аккаунта.
        self.db.query(AdminAuditLog).filter(AdminAuditLog.admin_user_id == user_id).update(
            {AdminAuditLog.admin_user_id: None}, synchronize_session=False
        )

        # Delete all direct children linked by FK(user_id).
        self.db.query(EmailVerificationToken).filter(EmailVerificationToken.user_id == user_id).delete(
            synchronize_session=False
        )
        self.db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user_id).delete(synchronize_session=False)
        self.db.query(AuthStepUpToken).filter(AuthStepUpToken.user_id == user_id).delete(synchronize_session=False)
        self.db.query(TrustedDevice).filter(TrustedDevice.user_id == user_id).delete(synchronize_session=False)
        self.db.query(Notification).filter(Notification.user_id == user_id).delete(synchronize_session=False)
        self.db.query(ReferralPayout).filter(ReferralPayout.referrer_user_id == user_id).delete(synchronize_session=False)
        self.db.query(UserActionLog).filter(UserActionLog.user_id == user_id).delete(synchronize_session=False)
        if user and user.referral_code:
            self.db.query(PromoCodeState).filter(PromoCodeState.code == user.referral_code).delete(synchronize_session=False)
        self.db.query(WithdrawalRequest).filter(WithdrawalRequest.user_id == user_id).delete(synchronize_session=False)

        # Delete application history before applications.
        app_ids = select(Application.id).where(Application.user_id == user_id)
        self.db.query(ApplicationStatusHistory).filter(ApplicationStatusHistory.application_id.in_(app_ids)).delete(
            synchronize_session=False
        )
        self.db.query(Application).filter(Application.user_id == user_id).delete(synchronize_session=False)
        self.db.query(User).filter(User.id == user_id).delete(synchronize_session=False)

    # ---------- Дашборд ----------

    def stats(self, days: int | None) -> dict:
        """Сводка для дашборда. days=None — за всё время (график — за последние 90 дней)."""
        now = datetime.now()
        since = now - timedelta(days=days) if days else None
        prev_since = now - timedelta(days=days * 2) if days else None

        def paid_sum(start, end):
            stmt = select(func.coalesce(func.sum(Payment.amount), 0), func.count(Payment.id)).where(
                Payment.paid_at.is_not(None), Payment.refunded_at.is_(None), Payment.status.notin_(["refund_pending", "refunded"])
            )
            if start:
                stmt = stmt.where(Payment.paid_at >= start)
            if end:
                stmt = stmt.where(Payment.paid_at < end)
            amount, cnt = self.db.execute(stmt).one()
            return int(amount or 0) // 100, int(cnt or 0)

        def refunds_sum(start):
            stmt = select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.status.in_(["refund_pending", "refunded"])
            )
            if start:
                stmt = stmt.where(func.coalesce(Payment.refunded_at, Payment.updated_at) >= start)
            return int(self.db.execute(stmt).scalar_one() or 0) // 100

        def count(model, start, end=None, *conds):
            stmt = select(func.count()).select_from(model).where(*conds)
            if start:
                stmt = stmt.where(model.created_at >= start)
            if end:
                stmt = stmt.where(model.created_at < end)
            return int(self.db.execute(stmt).scalar_one())

        revenue, paid_count = paid_sum(since, None)
        prev_revenue, _ = paid_sum(prev_since, since) if days else (None, None)
        apps_new = count(Application, since)
        prev_apps = count(Application, prev_since, since) if days else None
        users_new = count(User, since)
        prev_users = count(User, prev_since, since) if days else None

        status_rows = self.db.execute(
            select(Application.status, func.count()).group_by(Application.status)
        ).all()
        by_status = {s: int(c) for s, c in status_rows}

        tariff_stmt = select(
            Application.tariff,
            func.count(),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Application.status.in_(
                                [AppStatus.WAITING.value, AppStatus.ACTIVE.value, AppStatus.COMPLETED.value]
                            ),
                            Application.total_price,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        ).group_by(Application.tariff)
        if since:
            tariff_stmt = tariff_stmt.where(Application.created_at >= since)
        by_tariff = [
            {"tariff": t, "count": int(c), "revenue": int(r or 0)}
            for t, c, r in self.db.execute(tariff_stmt.order_by(func.count().desc())).all()
        ]

        chart_days = min(days or 90, 90)
        chart_since = (now - timedelta(days=chart_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        rev_rows = self.db.execute(
            select(func.date(Payment.paid_at), func.coalesce(func.sum(Payment.amount), 0))
            .where(
                Payment.paid_at.is_not(None),
                Payment.paid_at >= chart_since,
                Payment.status.notin_(["refund_pending", "refunded"]),
            )
            .group_by(func.date(Payment.paid_at))
        ).all()
        app_rows = self.db.execute(
            select(func.date(Application.created_at), func.count())
            .where(Application.created_at >= chart_since)
            .group_by(func.date(Application.created_at))
        ).all()
        user_rows = self.db.execute(
            select(func.date(User.created_at), func.count())
            .where(User.created_at >= chart_since)
            .group_by(func.date(User.created_at))
        ).all()
        rev_map = {str(d): int(v or 0) // 100 for d, v in rev_rows}
        app_map = {str(d): int(v) for d, v in app_rows}
        user_map = {str(d): int(v) for d, v in user_rows}
        series = []
        for i in range(chart_days):
            d = (chart_since + timedelta(days=i)).date().isoformat()
            series.append({"date": d, "revenue": rev_map.get(d, 0), "applications": app_map.get(d, 0), "users": user_map.get(d, 0)})

        pending_w = self.db.execute(
            select(func.count(), func.coalesce(func.sum(WithdrawalRequest.amount), 0)).where(
                WithdrawalRequest.status == WithdrawStatus.PENDING.value
            )
        ).one()
        pay_later = int(
            self.db.execute(
                select(func.count()).select_from(Application).where(
                    Application.status == AppStatus.AWAITING_PAYMENT.value, Application.pay_later.is_(True)
                )
            ).scalar_one()
        )
        payment_errors = int(
            self.db.execute(
                select(func.count()).select_from(Payment).where(
                    Payment.error.is_not(None), Payment.paid_at.is_not(None), Payment.refunded_at.is_(None)
                )
            ).scalar_one()
        )
        ending_soon = int(
            self.db.execute(
                select(func.count()).select_from(Application).where(
                    Application.status == AppStatus.ACTIVE.value,
                    Application.ends_at.is_not(None),
                    Application.ends_at <= now + timedelta(days=3),
                )
            ).scalar_one()
        )
        promo_uses = count(Application, since, None, Application.promo_code.is_not(None))
        orders_stmt = select(func.coalesce(func.sum(Application.total_price), 0)).where(
            Application.status.in_([AppStatus.WAITING.value, AppStatus.ACTIVE.value, AppStatus.COMPLETED.value])
        )
        if since:
            orders_stmt = orders_stmt.where(Application.created_at >= since)
        orders_amount = int(self.db.execute(orders_stmt).scalar_one() or 0)
        total_users = int(self.db.execute(select(func.count()).select_from(User)).scalar_one())
        paid_apps = by_status.get(AppStatus.WAITING.value, 0) + by_status.get(AppStatus.ACTIVE.value, 0) + by_status.get(
            AppStatus.COMPLETED.value, 0
        )
        total_apps = sum(by_status.values())

        return {
            "periodDays": days,
            "revenue": revenue,
            "prevRevenue": prev_revenue,
            "paidCount": paid_count,
            "avgCheck": (revenue // paid_count) if paid_count else 0,
            "refunds": refunds_sum(since),
            "applications": apps_new,
            "prevApplications": prev_apps,
            "users": users_new,
            "prevUsers": prev_users,
            "totalUsers": total_users,
            "promoUses": promo_uses,
            "ordersAmount": orders_amount,
            "conversion": round(paid_apps * 100 / total_apps, 1) if total_apps else 0,
            "byStatus": by_status,
            "byTariff": by_tariff,
            "series": series,
            "attention": {
                "waiting": by_status.get(AppStatus.WAITING.value, 0),
                "payLater": pay_later,
                "withdrawals": int(pending_w[0]),
                "withdrawalsAmount": int(pending_w[1] or 0),
                "paymentErrors": payment_errors,
                "endingSoon": ending_soon,
                "active": by_status.get(AppStatus.ACTIVE.value, 0),
            },
        }

    # ---------- Платежи ----------

    def list_payments(
        self, q: str | None, status: str | None, page: int, page_size: int
    ) -> tuple[list[Payment], int]:
        stmt = select(Payment)
        if q:
            raw = q.strip()
            like = f"%{raw}%"
            conds = (
                Payment.order_id.ilike(like)
                | Payment.provider_payment_id.ilike(like)
                | User.name.ilike(like)
                | User.email.ilike(like)
                | User.phone.ilike(like)
            )
            if raw.isdigit():
                conds = conds | (Payment.application_id == int(raw))
            stmt = stmt.outerjoin(User, User.id == Payment.user_id).where(conds)
        if status == "paid":
            stmt = stmt.where(Payment.paid_at.is_not(None), Payment.status.notin_(["refund_pending", "refunded"]))
        elif status == "refund":
            stmt = stmt.where(Payment.status.in_(["refund_pending", "refunded"]))
        elif status == "pending":
            stmt = stmt.where(Payment.paid_at.is_(None), Payment.status.in_(["creating", "pending", "waiting_for_capture"]))
        elif status == "failed":
            stmt = stmt.where(Payment.paid_at.is_(None), Payment.status.in_(["canceled", "error"]))
        elif status == "problem":
            stmt = stmt.where(Payment.error.is_not(None))
        total = self.db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = self.db.execute(
            stmt.order_by(Payment.created_at.desc(), Payment.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return list(rows), int(total)

    # ---------- Журнал ----------

    def list_audit(
        self, q: str | None, entity_type: str | None, page: int, page_size: int
    ) -> tuple[list[AdminAuditLog], int]:
        stmt = select(AdminAuditLog)
        if entity_type:
            stmt = stmt.where(AdminAuditLog.entity_type == entity_type)
        if q:
            raw = q.strip()
            like = f"%{raw}%"
            conds = AdminAuditLog.action.ilike(like) | AdminAuditLog.meta_json.ilike(like) | User.name.ilike(like)
            if raw.isdigit():
                conds = conds | (AdminAuditLog.entity_id == int(raw))
            stmt = stmt.outerjoin(User, User.id == AdminAuditLog.admin_user_id).where(conds)
        total = self.db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = self.db.execute(
            stmt.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).scalars().all()
        return list(rows), int(total)

    def entity_log(self, entity_type: str, entity_id: int, limit: int = 50) -> list[AdminAuditLog]:
        stmt = (
            select(AdminAuditLog)
            .where(AdminAuditLog.entity_type == entity_type, AdminAuditLog.entity_id == entity_id)
            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars().all())
