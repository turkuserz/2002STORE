import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_NAME = os.getenv("BOT_NAME", "2002store")
BOT_FULL_NAME = os.getenv("BOT_FULL_NAME", "2002store Ticket Tool")

DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "")
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "http://localhost:8000/auth/callback")
SUPPORT_SERVER_INVITE = os.getenv("SUPPORT_SERVER_INVITE", "https://discord.gg/2002store")

WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "8080")))
BASE_URL = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
SESSION_SECRET = os.getenv("SESSION_SECRET", "2002store-change-this-secret-key-in-production")

# Allows previewing the dashboard locally when Discord OAuth is not configured yet
ALLOW_DEV_LOGIN = os.getenv("ALLOW_DEV_LOGIN", "true").lower() in ("1", "true", "yes")

DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "data" / "2002store.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR = DB_PATH.parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
