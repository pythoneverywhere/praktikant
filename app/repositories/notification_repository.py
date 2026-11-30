from sqlalchemy import func, select, update

from app.models.entities import Notification, User
from app.repositories.base import BaseRepository


class NotificationRepository(BaseRepository[Notification]):
    def add(self, user_id: int, kind: str, title: str, body: str, link: str | None) -> Notification:
        row = Notification(user_id=user_id, kind=kind, title=title[:255], body=body, link=link, is_read=False)
        self.db.add(row)
        return row

    def list_by_user(self, user_id: int, limit: int = 30) -> list[Notification]:
        stmt = (
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars().all())

    def unread_count(self, user_id: int) -> int:
        stmt = select(func.count(Notification.id)).where(
            Notification.user_id == user_id, Notification.is_read.is_(False)
        )
        return int(self.db.execute(stmt).scalar_one() or 0)

    def mark_read(self, user_id: int, notification_id: int) -> bool:
        res = self.db.execute(
            update(Notification)
            .where(Notification.id == notification_id, Notification.user_id == user_id)
            .values(is_read=True)
        )
        return bool(res.rowcount)

    def mark_all_read(self, user_id: int) -> int:
        res = self.db.execute(
            update(Notification)
            .where(Notification.user_id == user_id, Notification.is_read.is_(False))
            .values(is_read=True)
        )
        return int(res.rowcount or 0)

    def list_admins(self) -> list[User]:
        return list(self.db.execute(select(User).where(User.role == "admin")).scalars().all())
