"""Telegram Bot API falso (suficiente para probar aprobaciones sin red)."""
import asyncio, socket, threading, time
import uvicorn
from fastapi import FastAPI, Request

state = {"sent": [], "updates": [], "answers": [], "edits": []}
app = FastAPI()

@app.post("/bot{token}/{method}")
async def api(token: str, method: str, request: Request):
    body = await request.json()
    if method == "sendMessage":
        mid = len(state["sent"]) + 1; state["sent"].append({**body, "message_id": mid})
        return {"ok": True, "result": {"message_id": mid, "chat": {"id": int(body["chat_id"])}}}
    if method == "getUpdates":
        for _ in range(8):
            ups = [u for u in state["updates"] if u["update_id"] >= (body.get("offset") or 0)]
            if ups: return {"ok": True, "result": ups}
            await asyncio.sleep(0.1)
        return {"ok": True, "result": []}
    if method == "getMe": return {"ok": True, "result": {"id": 1, "username": "vigia_test_bot"}}
    if method == "answerCallbackQuery": state["answers"].append(body)
    if method == "editMessageText": state["edits"].append(body)
    return {"ok": True, "result": True}

def click(data: str, user_id: int, username: str = "ana"):
    n = len(state["updates"]) + 1
    state["updates"].append({"update_id": n, "callback_query": {"id": str(n), "data": data, "from": {"id": user_id, "username": username}}})

def cards():           # mensajes de aprobación (los que llevan botones)
    return [m for m in state["sent"] if m.get("reply_markup")]

def buttons(card):
    row = card["reply_markup"]["inline_keyboard"][0]
    return {"approve": row[0]["callback_data"], "deny": row[1]["callback_data"]}

def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def serve(asgi_app, port):
    srv = uvicorn.Server(uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started: time.sleep(0.05)
    return srv
