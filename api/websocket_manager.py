# api/websocket_manager.py
from fastapi import WebSocket
from typing import Dict, List
import json

class WebSocketManager:
    def __init__(self):
        self.active_connections: Dict[int, List[WebSocket]] = {}

    async def connect(self, websocket: WebSocket, job_id: int):
        await websocket.accept()
        if job_id not in self.active_connections:
            self.active_connections[job_id] = []    
        self.active_connections[job_id].append(websocket)

    def disconnect(self, websocket: WebSocket, job_id: int):
        if job_id in self.active_connections:
            self.active_connections[job_id].remove(websocket)

    # --- ИСПРАВЛЕНИЕ ЗДЕСЬ: Добавляем sender_websocket, чтобы не отправлять "печатает" самому себе ---
    async def broadcast_to_job(self, message: str, job_id: int, sender_websocket: WebSocket):
        if job_id in self.active_connections:
            for connection in self.active_connections[job_id]:
                # Отправляем всем, КРОМЕ отправителя
                if connection != sender_websocket:
                    await connection.send_text(message)
    
    # Новая функция для отправки сообщения ВСЕМ, включая отправителя
    async def broadcast_to_all_in_job(self, message: str, job_id: int):
        if job_id in self.active_connections:
            for connection in self.active_connections[job_id]:
                await connection.send_text(message)


manager = WebSocketManager()