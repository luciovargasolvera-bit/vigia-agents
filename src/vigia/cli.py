import argparse, os, socket, sys

def _default_host() -> str:
    """'::' (IPv4+IPv6, necesario en la red privada de Railway) si el host lo soporta; si no, 0.0.0.0."""
    if os.getenv("VIGIA_HOST"): return os.environ["VIGIA_HOST"]
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as t: t.bind(("::", 0))
        return "::"
    except OSError:
        return "0.0.0.0"

def main(argv=None):
    ap = argparse.ArgumentParser(prog="vigia", description="Vigía: plano de control para agentes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="levanta el plano de control (API + dashboard)")
    s.add_argument("--host", default=_default_host()); s.add_argument("--port", type=int, default=int(os.getenv("PORT", "8080")))
    p = sub.add_parser("policies", help="valida un archivo de políticas (.yaml/.json)"); p.add_argument("file")
    sub.add_parser("doctor", help="diagnostica configuración y conectividad")
    t = sub.add_parser("telegram", help="ayudas para configurar aprobaciones por Telegram")
    t.add_argument("what", choices=["whoami", "test"], help="whoami: muestra chat_id/user_id de quien escribió al bot; test: envía un mensaje de prueba")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        try: import uvicorn
        except ImportError: sys.exit("Falta el extra del servidor: pip install 'vigia-agents[server]'")
        uvicorn.run("vigia.server.main:app", host=a.host, port=a.port)
    elif a.cmd == "policies":
        from .policy import PolicyEngine
        try: e = PolicyEngine.from_file(a.file)
        except Exception as ex: sys.exit(f"✗ {ex}")
        print(f"✓ {len(e.rules)} reglas válidas: " + ", ".join(r["name"] for r in e.rules))
    elif a.cmd == "telegram":
        import httpx
        api, tok = os.getenv("VIGIA_TELEGRAM_API", "https://api.telegram.org"), os.getenv("TELEGRAM_BOT_TOKEN")
        if not tok: sys.exit("Define TELEGRAM_BOT_TOKEN (créalo con @BotFather).")
        call = lambda m, **kw: httpx.post(f"{api}/bot{tok}/{m}", json=kw, timeout=15).json()
        if a.what == "whoami":
            me = call("getMe")
            if not me.get("ok"): sys.exit(f"✗ Telegram rechazó el token: {me.get('description')}")
            print("bot:", me["result"].get("username"))
            seen = {}
            for u in (call("getUpdates", timeout=0).get("result") or []):   # solo mensajes recientes (Telegram los guarda 24 h)
                m = u.get("message") or (u.get("callback_query") or {}).get("message") or {}
                f = (u.get("message") or u.get("callback_query") or {}).get("from") or {}
                if m.get("chat"): seen[(m["chat"]["id"], f.get("id"))] = f.get("username") or f.get("first_name")
            if not seen: sys.exit("Sin mensajes: escríbele cualquier cosa a tu bot en Telegram y repite el comando.")
            for (chat, user), name in seen.items():
                print(f"chat_id={chat}  user_id={user}  ({name})")
            print("\nUsa: TELEGRAM_CHAT_ID=<chat_id>  VIGIA_TELEGRAM_ALLOWED_USERS=<user_id>")
        else:
            chat = os.getenv("TELEGRAM_CHAT_ID") or sys.exit("Define TELEGRAM_CHAT_ID")
            print(call("sendMessage", chat_id=chat, text="✅ Vigía: prueba de conexión").get("ok") and "✓ mensaje enviado" or "✗ falló")
    elif a.cmd == "doctor":
        import httpx
        from . import __version__, costs
        print(f"vigia {__version__} | modelos con precio: {len(costs._P['models'])}")
        url = os.getenv("VIGIA_URL")
        if not url: print("• VIGIA_URL no definida: trazas solo en memoria local")
        else:
            try: print(f"✓ plano de control {url}: HTTP {httpx.get(url + '/alerts?limit=1', timeout=3).status_code}")
            except Exception as ex: print(f"✗ plano de control inalcanzable: {ex}")
        if os.getenv("TELEGRAM_BOT_TOKEN"):
            from .server import approvals
            u = approvals.allowed_users()
            print(f"✓ aprobaciones por Telegram: {len(u)} usuario(s) autorizado(s)" if u else "✗ sin usuarios autorizados: configura VIGIA_TELEGRAM_ALLOWED_USERS (nadie podría aprobar)")
        if not os.getenv("VIGIA_API_TOKEN"): print("• VIGIA_API_TOKEN no definido: las escrituras al plano de control no exigen token (ok solo en red privada)")
        for k in ("TELEGRAM_BOT_TOKEN", "OBS_WEBHOOK_URL", "VIGIA_WEBHOOK_URL", "SMTP_HOST"):
            if os.getenv(k): print(f"✓ canal de alertas: {k}")

if __name__ == "__main__": main()
