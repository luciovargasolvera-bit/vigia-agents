"""Acción sensible con aprobación humana por Telegram.
Servidor:  TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... VIGIA_TELEGRAM_ALLOWED_USERS=... VIGIA_API_TOKEN=... vigia serve
Cliente:   VIGIA_URL=http://localhost:8080 VIGIA_TOKEN=... python examples/approvals_telegram.py"""
import os
from vigia import Guard, PolicyEngine, RemoteApprover, ApprovalDenied, ApprovalTimeout

guard = Guard(namespace="tomi-personal", policy=PolicyEngine.from_file("examples/policies.example.yaml"),
              approver=RemoteApprover(os.environ["VIGIA_URL"]))

def borrar(_model): print("🗑️  ejecutando rm …"); return "borrado"

try:
    print(guard.call(borrar, agent="terminal-1", action="rm /tmp/cache", mission_id="m-1"))
except ApprovalTimeout: print("Nadie respondió: no se ejecutó.")
except ApprovalDenied: print("Rechazado por el humano: no se ejecutó.")
