import sys
import os
import logging
import uuid
import aiofiles
import json
from fastapi import FastAPI, HTTPException, Depends, File, UploadFile, Form
from typing import List, Dict, Any
from datetime import datetime, timezone, timedelta
from pydantic import BaseModel
from passlib.context import CryptContext
from fastapi.middleware.cors import CORSMiddleware
from jose import JWTError, jwt
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from starlette.staticfiles import StaticFiles
import firebase_admin
from firebase_admin import credentials, messaging
from fastapi import WebSocket, WebSocketDisconnect
from websocket_manager import manager

# --- Импорты для админки и моделей ---
from sqladmin import Admin
from db_models import User, Specialist, Job, Resident, IssueLog, Announcement
from admin import UserAdmin, SpecialistAdmin, JobAdmin, ResidentAdmin, IssueLogAdmin, AnnouncementAdmin

# --- Настройка путей и логирования ---
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from shared.db import engine, get_db_session

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Инициализация Firebase ---
try:
    cred = credentials.Certificate("firebase-credentials.json")
    firebase_admin.initialize_app(cred)
    logger.info("Firebase Admin SDK initialized successfully.")
except Exception as e:
    logger.error(f"Failed to initialize Firebase Admin SDK: {e}. Make sure 'firebase-credentials.json' is in the 'api/' folder.")

# --- Конфигурация ---
UPLOADS_DIR = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)
SECRET_KEY = os.getenv("SECRET_KEY", "a_very_secret_default_key_that_should_be_changed")
DATABASE_URL = os.getenv("DATABASE_URL")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7

app = FastAPI(title="Sunqar Service API", description="API для мобильного приложения", version="1.0.0")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

if DATABASE_URL:
    admin = Admin(app, engine)
    admin.add_view(UserAdmin)
    admin.add_view(ResidentAdmin)
    admin.add_view(SpecialistAdmin)
    admin.add_view(JobAdmin)
    admin.add_view(IssueLogAdmin)
    admin.add_view(AnnouncementAdmin)
else:
    logger.error("DATABASE_URL не установлена. Админ-панель не будет доступна.")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")

# --- Pydantic Модели ---
class TokenData(BaseModel):
    fcm_token: str | None = None

class UserCreate(BaseModel):
    full_name: str
    phone_number: str
    password: str
    role: str
    specialty: str | None = None
    address: str | None = None

class Token(BaseModel):
    access_token: str
    token_type: str

class LoginForm(BaseModel):
    phone_number: str
    password: str

class JobCreate(BaseModel):
    description: str
    requested_specialty: str

class UserUpdate(BaseModel):
    full_name: str
    password: str | None = None
    address: str | None = None

class JobReview(BaseModel):
    rating: int
    review_text: str | None = None

class MessageCreate(BaseModel):
    message_text: str

class JobCompletionData(BaseModel):
    cost: float

# --- Вспомогательные функции ---
def verify_password(p, h):
    return pwd_context.verify(p, h)

def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def send_fcm_notification(token: str, title: str, body: str):
    if not token:
        logger.warning("Attempted to send notification, but FCM token is missing.")
        return
    message = messaging.Message(notification=messaging.Notification(title=title, body=body), token=token)
    try:
        response = messaging.send(message)
        logger.info(f"Successfully sent FCM message: {response}")
    except Exception as e:
        logger.error(f"Error sending FCM message: {e}")

# In api/main.py

async def get_current_user(token: str = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db_session)):
    credentials_exception = HTTPException(status_code=401, detail="Could not validate credentials", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None: raise credentials_exception
    except JWTError:
        raise credentials_exception

    # --- ИСПРАВЛЕННЫЙ ЗАПРОС ---
    # Этот запрос теперь правильно обрабатывает и резидентов, и специалистов
    # --- ИЗМЕНЕНИЕ: Добавляем s.id as specialist_id ---
    result = await db.execute(
        text("""
            SELECT 
                u.user_id, u.full_name, u.user_type, u.phone_number, 
                u.avatar_url, u.address, u.registration_date, s.is_approved, s.id as specialist_id
            FROM users u 
            LEFT JOIN specialists s ON u.user_id = s.user_id
            WHERE u.user_id = :id
        """), 
        {"id": int(user_id)}
    )
    user = result.fetchone()
    if user is None: raise credentials_exception

    return {
        "user_id": user.user_id, 
        "full_name": user.full_name, 
        "user_type": user.user_type, 
        "phone_number": user.phone_number, 
        "avatar_url": user.avatar_url,
        "address": user.address,
        "registration_date": user.registration_date.isoformat(), # <<<--- НОВОЕ ПОЛЕ
        "is_approved": user.is_approved,
        "specialist_id": user.specialist_id
    }


# --- API Эндпоинты ---
@app.post("/users/me/fcm-token", tags=["Users"])
async def update_fcm_token(token_data: TokenData, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    try:
        await db.execute(text("UPDATE users SET fcm_token = :token WHERE user_id = :id"), {"token": token_data.fcm_token, "id": user_id})
        await db.commit()
        return {"message": "FCM token updated successfully."}
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update FCM token.")

@app.patch("/jobs/{job_id}/accept", tags=["Specialist"])
async def accept_job(job_id: int, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    try:
        result = await db.execute(text("SELECT id FROM specialists WHERE user_id = :id"), {"id": user_id})
        specialist_record = result.fetchone()
        if not specialist_record:
            raise HTTPException(status_code=403, detail="Вы не являетесь специалистом.")
        specialist_id = specialist_record[0]
        update_result = await db.execute(text("UPDATE jobs SET specialist_id = :spec_id, status = 'in_progress' WHERE issue_id = :job_id AND status = 'new' RETURNING user_id;"), {"spec_id": specialist_id, "job_id": job_id})
        if update_result.rowcount == 0:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Заказ уже был принят или отменен.")
        client_user_id = update_result.fetchone()[0]
        client_result = await db.execute(text("SELECT fcm_token FROM users WHERE user_id = :id"), {"id": client_user_id})
        client_token_record = client_result.fetchone()
        if client_token_record and client_token_record[0]:
            await send_fcm_notification(token=client_token_record[0], title="Ваш заказ принят!", body=f"Специалист {current_user['full_name']} взял ваш заказ №{job_id} в работу.")
        await db.commit()
        return {"message": "Job accepted successfully", "job_id": job_id, "specialist_id": specialist_id}
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to accept job {job_id} for specialist {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Не удалось принять заказ.")

@app.get("/services", tags=["Services"])
def get_services():
    return [
        {"specialty_id": "plumber", "name": "Сантехник", "description": "Все виды сантехнических работ", "icon": "plumbing"},
        {"specialty_id": "electrician", "name": "Электрик", "description": "Электромонтажные работы любой сложности", "icon": "electrical_services"},
        {"specialty_id": "general", "name": "Мастер на час", "description": "Мелкий бытовой ремонт", "icon": "handyman"}
    ]

@app.post("/auth/login", response_model=Token, tags=["Authentication"])
async def login_for_access_token(form_data: LoginForm, db: AsyncSession = Depends(get_db_session)):
    result = await db.execute(text("SELECT user_id, password_hash FROM users WHERE phone_number = :phone"), {"phone": form_data.phone_number})
    user_record = result.fetchone()
    if not user_record or not verify_password(form_data.password, user_record[1]):
        raise HTTPException(status_code=401, detail="Неверный номер телефона или пароль")
    user_id = user_record[0]
    access_token = create_access_token(data={"sub": str(user_id)})
    return {"access_token": access_token, "token_type": "bearer"}

# В файле api/main.py

# В файле api/main.py

@app.post("/auth/register", response_model=Token, tags=["Authentication"])
async def register_user(user: UserCreate, db: AsyncSession = Depends(get_db_session)):
    hashed_password = pwd_context.hash(user.password)
    numeric_role = 2 if user.role == 'specialist' else 4
    
    try:
        reg_date = datetime.utcnow()
        
        result = await db.execute(
            text("""
                INSERT INTO users (full_name, phone_number, password_hash, role, user_type, registration_date, address)
                VALUES (:full_name, :phone_number, :password_hash, :role, :user_type, :reg_date, :address) 
                RETURNING user_id;
            """),
            {
                "full_name": user.full_name, "phone_number": user.phone_number, 
                "password_hash": hashed_password, "role": numeric_role, 
                "user_type": user.role, "reg_date": reg_date, "address": user.address
            }
        )
        new_user_id = result.fetchone()[0]

        if user.role == 'specialist':
            if not user.specialty:
                raise HTTPException(status_code=400, detail="Специалист должен выбрать специальность.")
            
            await db.execute(
                text("INSERT INTO specialists (user_id, specialty, created_at) VALUES (:user_id, :specialty, :created_at)"),
                {"user_id": new_user_id, "specialty": user.specialty, "created_at": reg_date}
            )

        await db.commit()

        # --- ИСПРАВЛЕНИЕ: Создаем и возвращаем токен ПОСЛЕ всех операций ---
        access_token = create_access_token(data={"sub": str(new_user_id)})
        return {"access_token": access_token, "token_type": "bearer"}

    except Exception as e:
        await db.rollback()
        logger.error(f"ОШИБКА РЕГИСТРАЦИИ для {user.phone_number}: {e}", exc_info=True)
        if "users_phone_number_key" in str(e):
            raise HTTPException(status_code=400, detail="Пользователь с таким номером телефона уже существует.")
        raise HTTPException(status_code=500, detail="Ошибка на стороне сервера.")

@app.get("/users/me", tags=["Users"])
async def read_users_me(current_user: dict = Depends(get_current_user)):
    return current_user

@app.post("/jobs", tags=["Jobs"])
async def create_job(job_data: JobCreate, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    try:
        result = await db.execute(
            text("""INSERT INTO jobs (user_id, description, category, status, created_at, requested_specialty)
                    VALUES (:user_id, :desc, 'normal', 'new', :created_at, :spec) RETURNING issue_id;"""),
            {"user_id": user_id, "desc": job_data.description, "created_at": datetime.utcnow(), "spec": job_data.requested_specialty}
        )
        job_id = result.fetchone()[0]
        await db.commit()
        return {"job_id": job_id, "message": "Job created successfully"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to create job for user {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create job")

@app.get("/specialists/me/jobs", tags=["Specialist"])
async def get_available_jobs(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    result = await db.execute(text("SELECT specialty, is_approved FROM specialists WHERE user_id = :id"), {"id": user_id})
    specialist_record = result.fetchone()
    if not specialist_record:
        raise HTTPException(status_code=403, detail="Вы не являетесь специалистом.")
    if not specialist_record[1]:
        raise HTTPException(status_code=403, detail="Ваш аккаунт ожидает подтверждения администратором.")
    specialty = specialist_record[0]
    if specialty == 'general':
        query = text("""
            SELECT j.issue_id, j.description, j.created_at, u.full_name, u.phone_number
            FROM jobs j JOIN users u ON j.user_id = u.user_id
            WHERE j.status = 'new'
            ORDER BY j.created_at ASC
        """)
        params = {}
    else:
        query = text("""
            SELECT j.issue_id, j.description, j.created_at, u.full_name, u.phone_number
            FROM jobs j JOIN users u ON j.user_id = u.user_id
            WHERE j.status = 'new' AND j.requested_specialty = :spec
            ORDER BY j.created_at ASC
        """)
        params = {"spec": specialty}
    jobs_result = await db.execute(query, params)
    jobs = jobs_result.fetchall()
    return [{"job_id": j[0], "description": j[1], "created_at": j[2], "client_name": j[3], "client_phone": j[4]} for j in jobs]

@app.get("/specialists/me/active-jobs", tags=["Specialist"])
async def get_my_active_jobs(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    result = await db.execute(text("SELECT id FROM specialists WHERE user_id = :id"), {"id": user_id})
    specialist_record = result.fetchone()
    if not specialist_record:
        raise HTTPException(status_code=403, detail="Вы не являетесь специалистом.")
    specialist_id = specialist_record[0]
    jobs_result = await db.execute(
        text("""
            SELECT DISTINCT j.issue_id, j.description, j.created_at, u.full_name, u.phone_number
            FROM jobs j JOIN users u ON j.user_id = u.user_id
            WHERE j.status = 'in_progress' AND j.specialist_id = :spec_id
            ORDER BY j.created_at ASC
        """),
        {"spec_id": specialist_id}
    )
    jobs = jobs_result.fetchall()
    return [{"job_id": j[0], "description": j[1], "created_at": j[2], "client_name": j[3], "client_phone": j[4]} for j in jobs]

# В файле api/main.py

@app.patch("/jobs/{job_id}/complete", tags=["Specialist"])
async def complete_job(
    job_id: int, 
    completion_data: JobCompletionData, # <<<--- Принимаем стоимость из запроса
    current_user: dict = Depends(get_current_user), 
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    try:
        # Проверяем, что текущий пользователь - это назначенный специалист
        res = await db.execute(
            text("SELECT s.id FROM specialists s JOIN jobs j ON s.id = j.specialist_id WHERE j.issue_id = :job_id AND s.user_id = :user_id"),
            {"job_id": job_id, "user_id": user_id}
        )
        specialist = res.fetchone()

        if not specialist:
            raise HTTPException(status_code=403, detail="Вы не можете завершить этот заказ.")

        # Обновляем заказ, добавляя статус, дату и СТОИМОСТЬ
        update_result = await db.execute(
            text("""
                UPDATE jobs 
                SET status = 'completed', completed_at = :now, cost = :cost
                WHERE issue_id = :job_id AND status = 'in_progress';
            """),
            {"now": datetime.utcnow(), "cost": completion_data.cost, "job_id": job_id}
        )
        
        if update_result.rowcount == 0:
            await db.rollback()
            raise HTTPException(status_code=404, detail="Заказ не найден или уже был завершен.")
        
        await db.commit()
        return {"message": f"Заказ #{job_id} успешно завершен со стоимостью {completion_data.cost}."}

    except Exception as e:
        await db.rollback()
        logger.error(f"Ошибка при завершении заказа #{job_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Не удалось завершить заказ.")

@app.post("/jobs/{job_id}/review", tags=["Users"])
async def submit_job_review(
    job_id: int, 
    review: JobReview,
    current_user: dict = Depends(get_current_user), 
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    try:
        # Проверяем, что заказ принадлежит пользователю, завершен и ещё не имеет отзыва
        job_check_res = await db.execute(
            text("SELECT user_id, rating FROM jobs WHERE issue_id = :job_id AND status = 'completed'"),
            {"job_id": job_id}
        )
        job = job_check_res.fetchone()
        if not job or job.user_id != user_id:
            raise HTTPException(
                status_code=403, 
                detail="Вы можете оставить отзыв только на свой завершенный заказ."
            )
        if job.rating is not None:
            raise HTTPException(
                status_code=400, 
                detail="Отзыв для этого заказа уже оставлен."
            )
        # Обновляем заказ, добавляя оценку и отзыв
        await db.execute(
            text("UPDATE jobs SET rating = :rating, review_text = :review WHERE issue_id = :job_id"),
            {"rating": review.rating, "review": review.review_text, "job_id": job_id}
        )
        await db.commit()
        return {"message": "Спасибо за ваш отзыв!"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Ошибка при добавлении отзыва для заказа {job_id} от пользователя {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Не удалось оставить отзыв.")

# В файле api/main.py
@app.put("/users/me", tags=["Users"])
async def update_user_profile(user_data: UserUpdate, current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']

    update_fields = {"full_name": user_data.full_name, "address": user_data.address}
    if user_data.password:
        update_fields["password_hash"] = pwd_context.hash(user_data.password)

    # Убираем поля, которые не были переданы
    params_to_update = {k: v for k, v in update_fields.items() if v is not None}

    set_clauses = ", ".join([f"{key} = :{key}" for key in params_to_update.keys()])

    if not set_clauses: # Если обновлять нечего
        return {"message": "Нет данных для обновления."}

    query = text(f"UPDATE users SET {set_clauses} WHERE user_id = :user_id")

    params = {"user_id": user_id, **params_to_update}

    try:
        await db.execute(query, params)
        await db.commit()
        return {"message": "Профиль успешно обновлен"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Не удалось обновить профиль для пользователя {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Не удалось обновить профиль.")

# В файле api/main.py

@app.get("/users/me/jobs", tags=["Users"])
async def get_my_jobs(
    status: str | None = None,
    current_user: dict = Depends(get_current_user), 
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    
    # --- ФИНАЛЬНЫЙ, ИСПРАВЛЕННЫЙ SQL-ЗАПРОС ---
    # Этот запрос использует правильную цепочку соединений (JOIN),
    # чтобы найти имя специалиста, а не клиента.
    base_query = """
        SELECT 
            j.issue_id, 
            j.description, 
            j.status, 
            j.created_at, 
            s_user.full_name as specialist_name, 
            j.rating,
            j.cost,
            (SELECT file_path 
             FROM job_photos jp 
             WHERE jp.job_id = j.issue_id 
             ORDER BY jp.uploaded_at ASC 
             LIMIT 1) as first_photo_url
        FROM jobs j
        LEFT JOIN specialists s ON j.specialist_id = s.id
        LEFT JOIN users s_user ON s.user_id = s_user.user_id -- Правильное соединение для имени специалиста
        WHERE j.user_id = :user_id
    """
    params = {"user_id": user_id}

    if status:
        base_query += " AND j.status = :status"
        params["status"] = status
        
    base_query += " ORDER BY j.created_at DESC;"
    
    result = await db.execute(text(base_query), params)
    jobs = result.fetchall()
    
    # Формируем ответ, который теперь будет содержать правильные данные
    return [
        {
            "job_id": job.issue_id,
            "description": job.description,
            "status": job.status,
            "created_at": job.created_at,
            "specialist_name": job.specialist_name or "Не назначен",
            "rating": job.rating,
            "cost": job.cost,
            "first_photo_url": job.first_photo_url
        } 
        for job in jobs
    ]

@app.post("/jobs/{job_id}/upload-photo", tags=["Jobs"])
async def upload_photo_for_job(
    job_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session)
):
    logger.info(f"Начало загрузки фото для заказа #{job_id}")
    res = await db.execute(text("SELECT user_id FROM jobs WHERE issue_id = :job_id"), {"job_id": job_id})
    job_owner = res.fetchone()
    if not job_owner or job_owner[0] != current_user['user_id']:
        raise HTTPException(status_code=403, detail="У вас нет прав для загрузки фото к этому заказу.")
    file_extension = file.filename.split('.')[-1] if '.' in file.filename else 'jpg'
    unique_filename = f"job_{job_id}_{uuid.uuid4()}.{file_extension}"
    file_path_for_saving = os.path.join("uploads", unique_filename)
    BASE_URL = "http://127.0.0.1:8000"
    file_path_for_db = f"/uploads/{unique_filename}"
    try:
        async with aiofiles.open(file_path_for_saving, 'wb') as out_file:
            content = await file.read()
            await out_file.write(content)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить файл на сервере.")
    try:
        await db.execute(
            text("INSERT INTO job_photos (job_id, file_path) VALUES (:job_id, :path)"),
            {"job_id": job_id, "path": file_path_for_db}
        )
        await db.commit()
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Не удалось обновить запись в базе данных.")
    return {"filename": unique_filename, "path": file_path_for_db}

# В файле api/main.py

# В файле api/main.py

@app.get("/jobs/{job_id}", tags=["Jobs"])
async def get_job_details(
    job_id: int, 
    current_user: dict = Depends(get_current_user), 
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    user_type = current_user.get('user_type')
    
    result = await db.execute(
        text("""
            SELECT 
                j.issue_id, j.description, j.status, j.created_at, j.cost,
                j.user_id as client_user_id, 
                c.full_name as client_name, c.phone_number as client_phone, c.address as client_address,
                s.id as specialist_id,
                s_user.full_name as specialist_name,
                s_user.avatar_url as specialist_avatar_url
            FROM jobs j
            JOIN users c ON j.user_id = c.user_id
            LEFT JOIN specialists s ON j.specialist_id = s.id
            LEFT JOIN users s_user ON s.user_id = s_user.user_id
            WHERE j.issue_id = :job_id;
        """),
        {"job_id": job_id}
    )
    job = result.fetchone()

    if not job:
        raise HTTPException(status_code=404, detail="Заказ не найден.")

    # --- ИСПРАВЛЕННАЯ ЛОГИКА ПРОВЕРКИ ДОСТУПА ---
    # Мы проверяем права доступа ДО того, как пытаемся прочитать данные специалиста
    is_owner = (user_id == job.client_user_id)
    is_assigned_specialist = (job.specialist_id is not None and user_type == 'specialist')
    is_specialist_viewing_new_job = (user_type == 'specialist' and job.status == 'new')

    if not (is_owner or is_assigned_specialist or is_specialist_viewing_new_job):
        raise HTTPException(status_code=403, detail="У вас нет доступа к этому заказу.")
        
    photos_res = await db.execute(
        text("SELECT id, file_path FROM job_photos WHERE job_id = :job_id"),
        {"job_id": job_id}
    )
    photos = [{"id": p[0], "url": p[1]} for p in photos_res.fetchall()]

    return {
        "job_id": job.issue_id,
        "description": job.description,
        "status": job.status,
        "created_at": job.created_at.isoformat(),
        "cost": job.cost,
        "client_name": job.client_name,
        "client_phone": job.client_phone,
        "client_address": job.client_address,
        # --- ИСПРАВЛЕНИЕ: Проверяем, есть ли специалист, перед тем как отдавать его данные ---
        "specialist_id": job.specialist_id,
        "specialist_name": job.specialist_name or "Не назначен",
        "specialist_avatar_url": job.specialist_avatar_url,
        "photos": photos
    }

@app.get("/announcements", tags=["Announcements"])
async def get_announcements(db: AsyncSession = Depends(get_db_session)):
    result = await db.execute(
        text("""
            SELECT a.id, a.title, a.content, a.created_at, u.full_name as author_name
            FROM announcements a
            LEFT JOIN users u ON a.author_id = u.user_id
            ORDER BY a.created_at DESC;
        """)
    )
    announcements = result.fetchall()
    return [
        {
            "id": row[0],
            "title": row[1],
            "content": row[2],
            "created_at": row[3],
            "author_name": row[4] or "Администрация"
        }
        for row in announcements
    ]

UPLOADS_DIR = "uploads/chat_media"
os.makedirs(UPLOADS_DIR, exist_ok=True)

@app.post("/users/me/avatar", tags=["Users"])
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    logger.info(f"--- Начало загрузки аватара для пользователя {user_id} ---")
    file_extension = file.filename.split('.')[-1] if '.' in file.filename else 'jpg'
    unique_filename = f"avatar_{user_id}_{uuid.uuid4()}.{file_extension}"
    file_path_for_saving = os.path.join(UPLOADS_DIR, unique_filename)
    file_path_for_db = file_path_for_saving.replace(os.path.sep, '/')
    logger.info(f"Имя файла: {unique_filename}, Путь для сохранения: {file_path_for_saving}, Путь для БД: {file_path_for_db}")
    try:
        async with aiofiles.open(file_path_for_saving, 'wb') as out_file:
            content = await file.read()
            await out_file.write(content)
        logger.info(f"Файл успешно сохранен по пути: {file_path_for_saving}")
    except Exception as e:
        logger.error(f"ОШИБКА СОХРАНЕНИЯ ФАЙЛА: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить файл на сервере.")
    try:
        await db.execute(
            text("UPDATE users SET avatar_url = :avatar_url WHERE user_id = :user_id"),
            {"avatar_url": file_path_for_db, "user_id": user_id}
        )
        await db.commit()
        logger.info(f"База данных успешно обновлена для пользователя {user_id} с путем {file_path_for_db}")
    except Exception as e:
        await db.rollback()
        logger.error(f"ОШИБКА ОБНОВЛЕНИЯ БД: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Не удалось обновить запись в базе данных.")
    logger.info(f"--- Загрузка аватара для пользователя {user_id} завершена успешно ---")
    return {"avatar_url": file_path_for_db}

# В файле api/main.py

# В файле api/main.py

@app.get("/jobs/{job_id}/chat", tags=["Chat"])
async def get_chat_messages(
    job_id: int, 
    current_user: dict = Depends(get_current_user), 
    db: AsyncSession = Depends(get_db_session)
):
    user_id = current_user['user_id']
    user_type = current_user.get('user_type')

    # Проверка прав доступа
    res = await db.execute(
        text("""
            SELECT j.user_id as client_user_id, s.user_id as specialist_user_id, j.status, j.requested_specialty
            FROM jobs j
            LEFT JOIN specialists s ON j.specialist_id = s.id
            WHERE j.issue_id = :job_id
        """),
        {"job_id": job_id}
    )
    job_participants = res.fetchone()
    
    if not job_participants:
        raise HTTPException(status_code=404, detail="Заказ не найден.")

    # Разрешить доступ: 1) владельцу заказа, 2) назначенному специалисту, 3) специалисту с подходящей специальностью для нового заказа
    is_owner = user_id == job_participants.client_user_id
    is_assigned_specialist = job_participants.specialist_user_id is not None and user_id == job_participants.specialist_user_id
    is_specialist_viewing_new_job = False
    if user_type == 'specialist' and job_participants.status == 'new':
        specialist_res = await db.execute(
            text("SELECT specialty FROM specialists WHERE user_id = :user_id"),
            {"user_id": user_id}
        )
        specialist = specialist_res.fetchone()
        if specialist and (specialist.specialty == job_participants.requested_specialty or specialist.specialty == 'general'):
            is_specialist_viewing_new_job = True

    if not (is_owner or is_assigned_specialist or is_specialist_viewing_new_job):
        raise HTTPException(status_code=403, detail="У вас нет доступа к этому чату.")

    result = await db.execute(
        text("""
            SELECT m.id, m.message_text, m.sent_at, u.full_name as sender_name, m.sender_id
            FROM chat_messages m
            JOIN users u ON m.sender_id = u.user_id
            WHERE m.job_id = :job_id
            ORDER BY m.sent_at ASC;
        """),
        {"job_id": job_id}
    )
    messages = result.fetchall()
    return [
        {"id": row[0], "text": row[1], "sent_at": row[2], "sender_name": row[3], "sender_id": row[4]}
        for row in messages
    ]

@app.post("/jobs/{job_id}/chat", tags=["Chat"])
async def send_chat_message(
    job_id: int,
    message: MessageCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session)
):
    sender_id = current_user['user_id']
    user_type = current_user.get('user_type')

    # Проверка прав доступа
    res = await db.execute(
        text("""
            SELECT j.user_id as client_user_id, s.user_id as specialist_user_id, j.status, j.requested_specialty
            FROM jobs j
            LEFT JOIN specialists s ON j.specialist_id = s.id
            WHERE j.issue_id = :job_id
        """),
        {"job_id": job_id}
    )
    job_participants = res.fetchone()
    
    if not job_participants:
        raise HTTPException(status_code=404, detail="Заказ не найден.")

    # Разрешить доступ: 1) владельцу заказа, 2) назначенному специалисту, 3) специалисту с подходящей специальностью для нового заказа
    is_owner = sender_id == job_participants.client_user_id
    is_assigned_specialist = job_participants.specialist_user_id is not None and sender_id == job_participants.specialist_user_id
    is_specialist_viewing_new_job = False
    if user_type == 'specialist' and job_participants.status == 'new':
        specialist_res = await db.execute(
            text("SELECT specialty FROM specialists WHERE user_id = :user_id"),
            {"user_id": sender_id}
        )
        specialist = specialist_res.fetchone()
        if specialist and (specialist.specialty == job_participants.requested_specialty or specialist.specialty == 'general'):
            is_specialist_viewing_new_job = True

    if not (is_owner or is_assigned_specialist or is_specialist_viewing_new_job):
        raise HTTPException(status_code=403, detail="У вас нет доступа к этому чату.")

    try:
        await db.execute(
            text("INSERT INTO chat_messages (job_id, sender_id, message_text) VALUES (:job_id, :sender_id, :text)"),
            {"job_id": job_id, "sender_id": sender_id, "text": message.message_text}
        )
        await db.commit()
        return {"status": "success", "message": "Сообщение отправлено"}
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Не удалось отправить сообщение.")

@app.websocket("/ws/chat/{job_id}/{token}")
async def websocket_endpoint(websocket: WebSocket, job_id: int, token: str, db: AsyncSession = Depends(get_db_session)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: int = int(payload.get("sub"))
    except (JWTError, ValueError):
        await websocket.close(code=1008)
        return

    # Проверка прав доступа
    res = await db.execute(
        text("""
            SELECT j.user_id as client_user_id, s.user_id as specialist_user_id, j.status, j.requested_specialty
            FROM jobs j
            LEFT JOIN specialists s ON j.specialist_id = s.id
            WHERE j.issue_id = :job_id
        """),
        {"job_id": job_id}
    )
    job_participants = res.fetchone()
    
    if not job_participants:
        await websocket.close(code=1008)
        return

    # Разрешить доступ: 1) владельцу заказа, 2) назначенному специалисту, 3) специалисту с подходящей специальностью для нового заказа
    is_owner = user_id == job_participants.client_user_id
    is_assigned_specialist = job_participants.specialist_user_id is not None and user_id == job_participants.specialist_user_id
    is_specialist_viewing_new_job = False
    if not (is_owner or is_assigned_specialist):
        user_res = await db.execute(
            text("SELECT user_type FROM users WHERE user_id = :user_id"),
            {"user_id": user_id}
        )
        user = user_res.fetchone()
        if user and user.user_type == 'specialist' and job_participants.status == 'new':
            specialist_res = await db.execute(
                text("SELECT specialty FROM specialists WHERE user_id = :user_id"),
                {"user_id": user_id}
            )
            specialist = specialist_res.fetchone()
            if specialist and (specialist.specialty == job_participants.requested_specialty or specialist.specialty == 'general'):
                is_specialist_viewing_new_job = True

    if not (is_owner or is_assigned_specialist or is_specialist_viewing_new_job):
        await websocket.close(code=1008)
        return

    await manager.connect(websocket, job_id)
    try:
        while True:
            data_str = await websocket.receive_text()
            data_json = json.loads(data_str)
            if data_json.get("type") == "chat_message":
                await db.execute(
                    text("INSERT INTO chat_messages (job_id, sender_id, message_text) VALUES (:job_id, :sender_id, :text)"),
                    {"job_id": job_id, "sender_id": user_id, "text": data_json["text"]}
                )
                await db.commit()
                await manager.broadcast_to_all_in_job(data_str, job_id)
            elif data_json.get("type") == "typing_status":
                await manager.broadcast_to_job(data_str, job_id, websocket)
    except WebSocketDisconnect:
        manager.disconnect(websocket, job_id)
    except Exception as e:
        logger.error(f"Ошибка в WebSocket для заказа #{job_id}: {e}")
        manager.disconnect(websocket, job_id)

# В файле api/main.py

# В файле api/main.py

@app.get("/specialists/{specialist_id}/profile", tags=["Specialist"])
async def get_specialist_profile(specialist_id: int, db: AsyncSession = Depends(get_db_session)):
    """
    Возвращает публичный профиль специалиста и его средний рейтинг.
    """
    # --- ИЗМЕНЕНИЕ ЗДЕСЬ: Ищем специалиста по его ID в таблице specialists ---
    spec_res = await db.execute(
        text("""
            SELECT u.full_name, s.specialty, u.avatar_url
            FROM specialists s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.id = :specialist_id
        """),
        {"specialist_id": specialist_id}
    )
    specialist = spec_res.fetchone()

    if not specialist:
        raise HTTPException(status_code=404, detail="Специалист не найден.")

    # Считаем средний рейтинг и количество отзывов
    rating_res = await db.execute(
        text("""
            SELECT AVG(rating), COUNT(rating)
            FROM jobs
            WHERE specialist_id = :specialist_id AND rating IS NOT NULL
        """),
        {"specialist_id": specialist_id}
    )
    rating_data = rating_res.fetchone()
    
    return {
        "full_name": specialist.full_name,
        "specialty": specialist.specialty,
        "avatar_url": specialist.avatar_url,
        "average_rating": float(rating_data[0]) if rating_data[0] is not None else 0.0,
        "reviews_count": rating_data[1] or 0
    }

# В файле api/main.py

@app.get("/specialists/{specialist_id}/reviews", tags=["Specialist"])
async def get_specialist_reviews(specialist_id: int, db: AsyncSession = Depends(get_db_session)):
    """
    Возвращает список всех отзывов для конкретного специалиста.
    """
    result = await db.execute(
        text("""
            SELECT 
                j.rating, 
                j.review_text, 
                j.completed_at,
                c.full_name as client_name
            FROM jobs j
            JOIN users c ON j.user_id = c.user_id
            WHERE j.specialist_id = :specialist_id 
              AND j.rating IS NOT NULL -- Показываем только заказы с оценкой
            ORDER BY j.completed_at DESC;
        """),
        {"specialist_id": specialist_id}
    )
    reviews = result.fetchall()

    return [
        {
            "rating": row.rating,
            "review_text": row.review_text,
            "date": row.completed_at.isoformat() if row.completed_at else None,
            "client_name": row.client_name
        }
        for row in reviews
    ]

# В файле api/main.py

    # В файле api/main.py

@app.get("/specialists/me/completed-jobs", tags=["Specialist"])
async def get_my_completed_jobs(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    spec_res = await db.execute(text("SELECT id FROM specialists WHERE user_id = :user_id"), {"user_id": user_id})
    specialist_record = spec_res.fetchone()
    if not specialist_record: raise HTTPException(status_code=403, detail="Вы не являетесь специалистом.")
    specialist_id = specialist_record.id

    result = await db.execute(
        text("""
            SELECT j.issue_id, j.description, j.completed_at, u.full_name as client_name, j.rating, j.cost
            FROM jobs j JOIN users u ON j.user_id = u.user_id
            WHERE j.specialist_id = :specialist_id AND j.status = 'completed'
            ORDER BY j.completed_at DESC;
        """),
        {"specialist_id": specialist_id}
    )
    jobs = result.fetchall()
    return [
        {"job_id": job.issue_id, "description": job.description, "completed_at": job.completed_at,
         "client_name": job.client_name, "rating": job.rating, "cost": job.cost}
        for job in jobs
    ]


@app.get("/specialists/me/stats", tags=["Specialist"])
async def get_specialist_stats(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db_session)):
    user_id = current_user['user_id']
    res = await db.execute(
        text("SELECT SUM(j.cost) FROM jobs j JOIN specialists s ON j.specialist_id = s.id WHERE s.user_id = :user_id AND j.status = 'completed'"),
        {"user_id": user_id}
    )
    total_earned = res.scalar_one_or_none() or 0
    return {"total_earned": total_earned}


