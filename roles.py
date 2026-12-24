from enum import StrEnum

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message


class Role(StrEnum):
    STUDENT = "student"
    ADMIN = "admin"
    ADMINISTRATION = "administration"


def role_of(user_id: int, admin_ids: set[int], administration_ids: set[int] | None = None) -> Role:
    if administration_ids is not None and user_id in administration_ids:
        return Role.ADMINISTRATION
    if user_id in admin_ids:
        return Role.ADMIN
    return Role.STUDENT


def configured_roles(config: dict) -> dict[str, set[int]]:
    roles = {}
    for field in ("admin_ids", "administration_ids"):
        ids = config.get(field, [])
        if not isinstance(ids, list) or any(type(value) is not int or not 0 < value < 2**53 for value in ids):
            raise ValueError(f"Поле {field} должно содержать список числовых Telegram ID.")
        roles[field] = set(ids)
    if roles["admin_ids"] & roles["administration_ids"]:
        raise ValueError("Каждый Telegram ID должен быть только в одном списке — admin_ids или administration_ids.")
    return roles


class HasRole(BaseFilter):
    def __init__(self, *allowed: Role) -> None:
        self.allowed = allowed

    async def __call__(
        self, event: Message | CallbackQuery, admin_ids: set[int], administration_ids: set[int] | None = None,
    ) -> bool | dict[str, set[int]]:
        user = event.from_user
        if user is None or role_of(user.id, admin_ids, administration_ids) not in self.allowed:
            return False
        return {"staff_ids": admin_ids | (administration_ids or set())}
