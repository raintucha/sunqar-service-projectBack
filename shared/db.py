import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from typing import AsyncGenerator
from dotenv import load_dotenv

# Загружаем переменные окружения
load_dotenv()

# Получаем ссылку на базу данных из .env файла
DATABASE_URL = os.getenv("DATABASE_URL")

# Проверяем, что ссылка существует
if not DATABASE_URL:
    raise ValueError("DATABASE_URL environment variable is not set")

# SQLAlchemy требует, чтобы ссылка начиналась с postgresql://
# Мы заменяем её на postgresql+asyncpg://, чтобы указать на асинхронный драйвер
ASYNC_DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://")

# Создаем "движок" для асинхронной работы с базой данных
engine = create_async_engine(ASYNC_DATABASE_URL)

# Создаем "фабрику" сессий, которая будет выдавать нам подключения
SessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# Функция-зависимость, которую будут использовать наши API-функции
# для получения сессии (подключения) к базе данных.
async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session