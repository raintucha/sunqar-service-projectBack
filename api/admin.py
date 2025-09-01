# api/admin.py
from sqladmin import ModelView, action
from db_models import User, Specialist, Job, Resident, IssueLog
from fastapi import Request
from starlette.responses import RedirectResponse
from sqlalchemy import update

class UserAdmin(ModelView, model=User):
    # --- РАЗРЕШАЕМ ДЕЙСТВИЯ ---
    can_create = True
    can_edit = True
    can_delete = True

    column_list = [User.user_id, User.full_name, User.phone_number, User.user_type, User.role]
    name = "Пользователь"
    name_plural = "Пользователи"
    icon = "fa-solid fa-user"

class ResidentAdmin(ModelView, model=Resident):
    column_list = [Resident.resident_id, Resident.chat_id, Resident.full_name, Resident.address, Resident.phone]
    name = "Резидент (из бота)"
    name_plural = "Резиденты (из бота)"
    icon = "fa-solid fa-house-user"

class SpecialistAdmin(ModelView, model=Specialist):
    can_edit = True # Разрешаем редактировать

    column_list = [Specialist.id, Specialist.user, Specialist.specialty, Specialist.status, Specialist.is_approved]
    column_editable_list = [Specialist.is_approved, Specialist.specialty, Specialist.status]
    name = "Специалист"
    name_plural = "Специалисты"
    icon = "fa-solid fa-helmet-safety"

    @action(
        name="approve_specialist",
        label="Одобрить",
        confirmation_message="Вы уверены, что хотите одобрить выбранных специалистов?",
        add_in_detail=True,
        add_in_list=True,
    )
    async def approve_specialist(self, request: Request):
        pks = request.query_params.get("pks", "").split(",")
        if pks:
            specialist_ids = [int(pk) for pk in pks if pk]
            if specialist_ids:
                async with self.session_maker() as session:
                    stmt = (
                        update(Specialist)
                        .where(Specialist.id.in_(specialist_ids))
                        .values(is_approved=True)
                    )
                    await session.execute(stmt)
                    await session.commit()
        return RedirectResponse(request.url_for("admin:list", identity=self.identity))

class JobAdmin(ModelView, model=Job):
    can_edit = True # Разрешаем редактировать

    column_list = [Job.issue_id, Job.client, Job.specialist, Job.status, Job.requested_specialty]
    name = "Заказ"
    name_plural = "Заказы"
    icon = "fa-solid fa-clipboard-list"

class IssueLogAdmin(ModelView, model=IssueLog):
    column_list = [IssueLog.log_id, IssueLog.issue_id, IssueLog.action, IssueLog.user_id, IssueLog.action_time]
    name = "Лог"
    name_plural = "Логи (из бота)"
    icon = "fa-solid fa-history"

# В файле api/admin.py
# Добавьте Announcement в список импортов из db_models
from db_models import User, Specialist, Job, Resident, IssueLog, Announcement

class AnnouncementAdmin(ModelView, model=Announcement):
    # Разрешаем все действия
    can_create = True
    can_edit = True
    can_delete = True

    column_list = [Announcement.id, Announcement.title, Announcement.created_at]
    name = "Новость"
    name_plural = "Новости"
    icon = "fa-solid fa-bullhorn"