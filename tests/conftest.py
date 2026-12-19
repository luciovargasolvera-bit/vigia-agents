import os, tempfile, sys
sys.path.insert(0, os.path.dirname(__file__))
import fake_telegram

# httpx (trust_env) puede explotar con NO_PROXY/proxies del entorno (ej. [::1]);
# los tests hablan solo con 127.0.0.1: fuera proxies.
for _k in ("http_proxy","https_proxy","HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","all_proxy","NO_PROXY","no_proxy"):
    os.environ.pop(_k, None)
os.environ["VIGIA_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["VIGIA_ENABLED"] = "1"
_tg_port = fake_telegram.free_port(); fake_telegram.serve(fake_telegram.app, _tg_port)
os.environ.update(VIGIA_TELEGRAM_API=f"http://127.0.0.1:{_tg_port}", TELEGRAM_BOT_TOKEN="TESTTOKEN",
                  TELEGRAM_CHAT_ID="111", VIGIA_TELEGRAM_ALLOWED_USERS="111,222", VIGIA_TELEGRAM_POLL_TIMEOUT="1")
