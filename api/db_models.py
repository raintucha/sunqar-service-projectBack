# api/db_models.py
from sqlalchemy import (
    Column, Integer, String, DateTime, BigInteger, Float, ForeignKey, Numeric, Boolean
)
from sqlalchemy.orm import declarative_base, relationship
from sqlalchemy.sql import func

Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    user_id = Column(BigInteger, primary_key=True)
    username = Column(String)
    full_name = Column(String, nullable=False)
    role = Column(Integer, nullable=False)
    user_type = Column(String(50))
    registration_date = Column(DateTime, nullable=False)
    phone_number = Column(String(20), unique=True)
    password_hash = Column(String(255))

    # --- ИСПРАВЛЕННЫЕ СВЯЗИ ---
    specialist = relationship("Specialist", back_populates="user", uselist=False, cascade="all, delete-orphan")
    jobs = relationship("Job", back_populates="client", foreign_keys="[Job.user_id]")
    issue_logs = relationship("IssueLog", back_populates="user")

class Resident(Base):
    __tablename__ = "residents"
    resident_id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, unique=True)
    full_name = Column(String, nullable=False)
    address = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    registration_date = Column(DateTime, nullable=False)

class Specialist(Base):
    __tablename__ = "specialists"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.user_id"), unique=True, nullable=False)
    specialty = Column(String(100), nullable=False)
    status = Column(String(50), nullable=False, default="available")
    telegram_id = Column(BigInteger)
    rating = Column(Numeric(3, 2), default=5.0)
    is_approved = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # --- ИСПРАВЛЕННЫЕ СВЯЗИ ---
    user = relationship("User", back_populates="specialist")
    jobs = relationship("Job", back_populates="specialist")

class Job(Base):
    __tablename__ = "jobs"
    issue_id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.user_id"), nullable=False)
    description = Column(String, nullable=False)
    category = Column(String, nullable=False)
    status = Column(String, nullable=False)
    solution = Column(String)
    created_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime)
    closed_by = Column(BigInteger, ForeignKey("users.user_id"))
    media_file_id = Column(String)
    specialist_id = Column(Integer, ForeignKey("specialists.id"))
    requested_specialty = Column(String(100))
    rating = Column(Integer)
    review_text = Column(String)

    # --- ИСПРАВЛЕННЫЕ СВЯЗИ ---
    client = relationship("User", back_populates="jobs", foreign_keys=[user_id])
    specialist = relationship("Specialist", back_populates="jobs")
    issue_logs = relationship("IssueLog", back_populates="job", cascade="all, delete-orphan")
    # В файле api/db_models.py, внутри класса Job
    chat_messages = relationship("ChatMessage", back_populates="job", cascade="all, delete-orphan")
class IssueLog(Base):
    __tablename__ = "issue_logs"
    log_id = Column(Integer, primary_key=True)
    issue_id = Column(Integer, ForeignKey("jobs.issue_id"), nullable=False)
    action = Column(String, nullable=False)
    user_id = Column(BigInteger, ForeignKey("users.user_id"), nullable=False)
    details = Column(String)
    action_time = Column(DateTime, nullable=False)

    user = relationship("User", back_populates="issue_logs")
    job = relationship("Job", back_populates="issue_logs")

# В файле api/db_models.py
class Announcement(Base):
    __tablename__ = "announcements"
    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    content = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    author_id = Column(BigInteger, ForeignKey("users.user_id"))

    author = relationship("User")    


# В файле api/db_models.py
# ... (после класса PollAnswer)

class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("jobs.issue_id"), nullable=False)
    sender_id = Column(BigInteger, ForeignKey("users.user_id"), nullable=False)
    message_text = Column(String, nullable=False)
    sent_at = Column(DateTime(timezone=True), server_default=func.now())

    # Связи
    job = relationship("Job")
    sender = relationship("User")