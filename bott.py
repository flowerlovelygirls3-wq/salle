import telebot
from telebot import types
import json
import os
import random
import string
import uuid
import requests
from datetime import datetime
import pytz
import urllib3
import time
import re
import traceback
import html
import shutil
import threading

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- Configuration ---
API_TOKEN = "8684402273:AAGM1H3ljAllicvHuoRyTBSuh7aN85hohrU"  # server ပေါ်မှာပဲ token ထည့်ပါ  # server ပေါ်မှာပဲ token ထည့်ပါ  # BotFather token အသစ်ကို server ပေါ်မှာပဲ ထည့်ပါ
ADMIN_IDS = {5432748871, 7413757844}  # both admins can manage the bot
ADMIN_ID = 7413757844  # primary admin (fallback for single-recipient notices)

def is_admin(uid):
    return uid in ADMIN_IDS

def notify_admins(text, **kwargs):
    """Send a notice to every admin; one failing admin does not block others."""
    for admin_id in ADMIN_IDS:
        try:
            bot.send_message(admin_id, text, **kwargs)
        except Exception as error:
            print(f"[admin] notice to {admin_id} failed: {error}")
bot = telebot.TeleBot(API_TOKEN, threaded=False)  # one update at a time: protects balance/stock data

# --- Telegram group gate + purchase posts ---
# Fill these in on your own server, and add this bot to the group as ADMIN
# (needed to check members and to post purchases).
GROUP_USERNAME = "nikodigitalsalemanagement"   # group username WITHOUT @
GROUP_CHAT_ID = -1005626993924     # group chat id as a number (or "@groupusername")
PURCHASE_EMOJI_ID = "5447410659077661506"    # premium emoji shown beside purchase post lines

# --- Persistent data -------------------------------------------------------
# All bot data (balances, purchase history, stock, users, pending orders)
# lives in a "bot_data" folder NEXT TO this .py file, no matter which
# folder the bot is started from. Replacing/updating this .py file and
# re-running it does NOT erase the data. Never delete the bot_data folder.
# Optional: set BOT_DATA_DIR to keep data in a fixed place instead.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("BOT_DATA_DIR") or os.path.join(BASE_DIR, "bot_data")
os.makedirs(DATA_DIR, exist_ok=True)

_DATA_FILENAMES = {
    "PENDING_FILE": "formula_x_pending.json",
    "USAGE_FILE": "formula_x_usage.json",
    "STOCK_FILE": "formula_x_stock.json",
    "USERS_FILE": "formula_x_users.json",
    "HISTORY_FILE": "formula_x_history.json",
    "SETTINGS_FILE": "formula_x_settings.json",
    "KEYS_FILE": "formula_x_keys.json",
    "BALANCE_FILE": "formula_x_balances.json",
}

def _migrate_legacy_data():
    """First run only: copy old formula_x_*.json files (beside the .py or in
    the start folder) into bot_data, so existing balances/history/stock
    carry over. Originals are left untouched as an extra backup."""
    for filename in _DATA_FILENAMES.values():
        target = os.path.join(DATA_DIR, filename)
        if os.path.exists(target):
            continue
        candidates = []
        for folder in {BASE_DIR, os.getcwd()}:
            path = os.path.join(folder, filename)
            if os.path.isfile(path) and os.path.abspath(path) != os.path.abspath(target):
                candidates.append(path)
        if candidates:
            newest = max(candidates, key=os.path.getmtime)
            try:
                shutil.copyfile(newest, target)
                print(f"[data] migrated {filename} -> {target}")
            except Exception as error:
                print(f"[data] could not migrate {filename}: {error}")

_migrate_legacy_data()

PENDING_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["PENDING_FILE"])
USAGE_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["USAGE_FILE"])
STOCK_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["STOCK_FILE"])
USERS_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["USERS_FILE"])
HISTORY_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["HISTORY_FILE"])
SETTINGS_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["SETTINGS_FILE"])
KEYS_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["KEYS_FILE"])
BALANCE_FILE = os.path.join(DATA_DIR, _DATA_FILENAMES["BALANCE_FILE"])
MAX_LIMIT_GB = 3000

# --- Database Management ---
_DB_LOCK = threading.RLock()

def _read_json_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def backup_db_file(file, label):
    """Copy a data file into bot_data/backups with a timestamp. Returns path or None."""
    if not os.path.isfile(file):
        return None
    backup_dir = os.path.join(DATA_DIR, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{label}-{stamp}.json"
    target = os.path.join(backup_dir, name)
    counter = 1
    while os.path.exists(target):
        counter += 1
        target = os.path.join(backup_dir, f"{label}-{stamp}-{counter}.json")
    shutil.copyfile(file, target)
    return target

def save_db(file, data):
    """Atomic save: write a temp file, keep the previous good copy as .bak,
    then replace. A crash mid-save cannot wipe balances/history/stock."""
    with _DB_LOCK:
        os.makedirs(os.path.dirname(file) or ".", exist_ok=True)
        tmp_file = file + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
            f.flush()
            os.fsync(f.fileno())
        if os.path.isfile(file):
            try:
                _read_json_file(file)  # only back up a valid previous copy
                shutil.copyfile(file, file + ".bak")
            except Exception:
                pass
        os.replace(tmp_file, file)

def load_db(file):
    """Load data; if the main file is damaged, restore the .bak copy instead
    of silently starting from empty."""
    with _DB_LOCK:
        if not os.path.exists(file):
            if os.path.isfile(file + ".bak"):
                try:
                    shutil.copyfile(file + ".bak", file)
                    print(f"[data] restored missing {os.path.basename(file)} from backup")
                except Exception:
                    return {}
            else:
                return {}
        try:
            return _read_json_file(file)
        except Exception:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                shutil.copyfile(file, f"{file}.corrupt-{stamp}")
            except Exception:
                pass
            if os.path.isfile(file + ".bak"):
                try:
                    data = _read_json_file(file + ".bak")
                    shutil.copyfile(file + ".bak", file)
                    print(f"[data] {os.path.basename(file)} was damaged; restored from .bak")
                    return data
                except Exception:
                    pass
            print(f"[data] WARNING: {os.path.basename(file)} is damaged and no valid backup exists")
            return {}

# --- Group membership gate ---
_member_cache = {}  # uid -> (is_member, checked_at)

def _group_username():
    name = str(GROUP_USERNAME).strip()
    name = re.sub(r"^https?://t\.me/", "", name)
    return name.lstrip("@").strip("/")

def _group_chat_id():
    value = GROUP_CHAT_ID
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return value

def _group_configured():
    return ("PUT_" not in str(GROUP_USERNAME) and "PUT_" not in str(GROUP_CHAT_ID)
            and bool(_group_username()))

def is_group_member(uid, force=False):
    if is_admin(uid):
        return True
    if not _group_configured():
        return False
    now = time.time()
    cached = _member_cache.get(uid)
    if cached and not force and now - cached[1] < 300:
        return cached[0]
    try:
        member = bot.get_chat_member(_group_chat_id(), uid)
        status = getattr(member, "status", "")
        is_member = status in ("member", "administrator", "creator") or (
            status == "restricted" and getattr(member, "is_member", False))
    except Exception as error:
        print(f"[group] membership check failed for {uid}: {error}")
        is_member = False
    _member_cache[uid] = (is_member, now)
    return is_member

def check_access(uid):
    """Only group members (and the admin) may use bot features."""
    return is_group_member(uid)

def send_join_gate(chat_id, message_id=None, not_joined_yet=False):
    if not _group_configured():
        text = "⚠️ <b>Group မသတ်မှတ်ရသေးပါ။</b>\nAdmin ကို ဆက်သွယ်ပါ။"
        kb = {"inline_keyboard": []}
    else:
        text = "🔒 <b>Bot ကို အသုံးပြုရန် group အရင် join ပါ။</b>\n\n"
        if not_joined_yet:
            text += "❌ Group join ထားတာ မတွေ့သေးပါ။ Join ပြီးမှ Verify ကို ထပ်နှိပ်ပါ။\n\n"
        text += "1. <b>Join Group</b> ကို နှိပ်ပြီး group ဝင်ပါ။\n2. ပြီးရင် <b>Verify</b> ကို နှိပ်ပါ။"
        kb = {"inline_keyboard": [
            [{"text": "Join Group", "url": f"https://t.me/{_group_username()}"}],
            [{"text": "✅ Verify", "callback_data": "verify_join"}],
        ]}
    send_styled(chat_id, text, kb, message_id)

# --- Custom Settings & Stock Logic ---
def toggle_visibility(prod):
    db = load_db(SETTINGS_FILE)
    hidden = db.get("hidden_prods", [])
    # Clean up the old bug that stored "japan" instead of "japan_tiktok".
    if prod == "japan_tiktok" and "japan" in hidden:
        hidden.remove("japan")
        if "japan_tiktok" not in hidden:
            hidden.append("japan_tiktok")
        db["hidden_prods"] = hidden
        save_db(SETTINGS_FILE, db)
        return
    if prod in hidden: hidden.remove(prod)
    else: hidden.append(prod)
    db["hidden_prods"] = hidden
    save_db(SETTINGS_FILE, db)

def is_hidden(prod):
    hidden = load_db(SETTINGS_FILE).get("hidden_prods", [])
    if prod in hidden:
        return True
    # Old buggy toggle stored "japan"; treat it as japan_tiktok hidden.
    return prod == "japan_tiktok" and "japan" in hidden

def _visibility_key_for_callback(data):
    """Map a product callback to its visibility key, or None."""
    if data.startswith("prod_"):
        return data[5:]
    if data.startswith(("srv_out_", "plan_out_")):
        return "out"
    if data.startswith(("srv_hid_", "plan_hid_")):
        return "hid"
    if data.startswith("buy_tgacc_"):
        return "tgacc"
    if data.startswith("buy_acc_"):
        prod = data[8:].rsplit("_", 1)[0]
        for parent in ("chatgpt", "spotify", "grok", "gemini"):
            if prod == parent or prod.startswith(parent + "_"):
                return parent
        return prod
    return None

def get_stock(prod):
    return load_db(STOCK_FILE).get(prod, [])

def pop_stock(prod):
    db = load_db(STOCK_FILE)
    if prod not in db or len(db[prod]) == 0: return None
    acc = db[prod].pop(0) 
    save_db(STOCK_FILE, db)
    return acc

def pop_stock_many(prod, qty):
    """Pop qty stock items, or None (popping nothing) if stock is short."""
    db = load_db(STOCK_FILE)
    items = db.get(prod, [])
    if len(items) < qty:
        return None
    taken = items[:qty]
    db[prod] = items[qty:]
    save_db(STOCK_FILE, db)
    return taken

def restore_stock_many(prod, items):
    db = load_db(STOCK_FILE)
    db[prod] = list(items) + db.get(prod, [])
    save_db(STOCK_FILE, db)

def add_user(uid, name):
    db = load_db(USERS_FILE)
    if str(uid) not in db:
        db[str(uid)] = {
            "name": name, 
            "joined": datetime.now(pytz.timezone('Asia/Yangon')).strftime("%Y-%m-%d %H:%M"),
            "is_authorized": True
        }
        save_db(USERS_FILE, db)

def add_order_history(uid, oid, prod_desc, status, date_str):
    db = load_db(HISTORY_FILE)
    if str(uid) not in db: db[str(uid)] = []
    db[str(uid)].append({"oid": oid, "desc": prod_desc, "status": status, "date": date_str})
    save_db(HISTORY_FILE, db)

def update_order_history(uid, oid, new_status):
    db = load_db(HISTORY_FILE)
    if str(uid) in db:
        for item in db[str(uid)]:
            if isinstance(item, dict) and item.get("oid") == oid:
                item["status"] = new_status
        save_db(HISTORY_FILE, db)

def get_server_usage(server_id):
    data = load_db(USAGE_FILE)
    return data.get(server_id, 0)

def add_server_usage(server_id, gb):
    data = load_db(USAGE_FILE)
    data[server_id] = data.get(server_id, 0) + gb
    save_db(USAGE_FILE, data)

# --- Balance Management ---
def get_balance_data(uid):
    data = load_db(BALANCE_FILE)
    record = data.get(str(uid), {})
    return {
        "balance": int(record.get("balance", 0)),
        "total_usage": int(record.get("total_usage", 0))
    }

def add_balance(uid, amount):
    data = load_db(BALANCE_FILE)
    record = data.get(str(uid), {"balance": 0, "total_usage": 0})
    record["balance"] = int(record.get("balance", 0)) + amount
    record["total_usage"] = int(record.get("total_usage", 0)) + amount
    record["updated_at"] = datetime.now(pytz.timezone('Asia/Yangon')).strftime("%Y-%m-%d %H:%M")
    data[str(uid)] = record
    save_db(BALANCE_FILE, data)
    return record

def deduct_balance(uid, amount):
    """Deduct a purchase amount only when the user has sufficient balance."""
    data = load_db(BALANCE_FILE)
    record = data.get(str(uid), {"balance": 0, "total_usage": 0})
    current_balance = int(record.get("balance", 0))
    if amount <= 0 or current_balance < amount:
        return None

    record["balance"] = current_balance - amount
    record["updated_at"] = datetime.now(pytz.timezone('Asia/Yangon')).strftime("%Y-%m-%d %H:%M")
    data[str(uid)] = record
    save_db(BALANCE_FILE, data)
    return record

def refund_balance(uid, amount):
    """Return a balance payment if automatic delivery cannot be completed."""
    data = load_db(BALANCE_FILE)
    record = data.get(str(uid), {"balance": 0, "total_usage": 0})
    record["balance"] = int(record.get("balance", 0)) + amount
    record["updated_at"] = datetime.now(pytz.timezone('Asia/Yangon')).strftime("%Y-%m-%d %H:%M")
    data[str(uid)] = record
    save_db(BALANCE_FILE, data)
    return record

# --- Emoji IDs ---
def tg_emoji(emoji_id, fallback):
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'

# Premium Emojis
E_CHATGPT_ID = "6242255100924924923"
E_ALIGHT_ID = "6239810925231084514"
E_BACK_ID = "6084482488078437565"
E_GEMINI_ID = "5796314805564346672"
E_ZOOM_ID = "6239869452750428117"
E_KPAY_ID = "6201684659458280710"
E_WAVE_ID = "6201616575636704005"
E_AYA_ID = "6163736536044016964"
E_SPOTIFY_ID = "5352614520332240585"
E_GROK_ID = "5454065032298009119"
E_YOUTUBE_ID = "5934029049260150525"
E_STOCK_ADD_ID = "5370604433233177619"
E_HIDE_ID = "5872988737826197458" 
E_PLUS_ID = "5274008024585871702"
E_LINK_ID = "5271604874419647061"
E_BULB_ID = "5422439311196834318"
E_OUTLINE_ID = "5866384714507491897"
E_HIDDIFY_ID = "5940644462832127906"
E_MYINFO_ID = "5258011929993026890"
E_VERIFIED_ID = "5206607081334906820"
E_CONTACT_ID = "5458603043203327669"
E_CAPCUT_ID = "5364339557712020484"
E_DAYS_ID = "5382194935057372936"
E_SUMMARY_ID = "4960766907113276588"
E_QTY_ID = "5823347218056221496"
E_STORE_ID = "5229064374403998351" 
E_ORDER_ID = "5841276284155467413" 
E_HELP_ID = "5461117441612462242"   
E_MENU_ID = "5427168083074628963"   
E_QUESTION_ID = "5436113877181941026"
E_DOWN_ID = "5406745015365943482"
E_EMAIL_PREM_ID = "5253742260054409879"
E_PASS_PREM_ID = "5307843983102204243"
E_ACCESS_ID = "5296369303661067030"
E_WELCOME_ID = "5461151367559141950"
E_TOTAL_ID = "5409048419211682843"
E_TGACC_ID = "6163441050883987508"
E_TGACC_PLAN_ID = "5282843764451195532"
E_WAVE_TG_ID = E_WAVE_ID
E_NOTICE_ID = "5424818078833715060"
E_GMAIL_ID = "6161275159006156680"
E_JAPAN_TIKTOK_ID = "6163363651278347058"
E_FACEBOOK_ID = "6210532601325687713"
E_GMAIL_BUY_ID = "5206607081334906820"
E_JAPAN_TIKTOK_BUY_ID = "5409048419211682843"
E_TOPUP_BUTTON_ID = "5409048419211682843"
E_TOPUP_PROMPT_ID = "5458603043203327669"
E_BALANCE_USER_ID = "6334554845764131634"
E_BALANCE_AMOUNT_ID = "5233326571099534068"
E_TOTAL_USAGE_ID = "5231200819986047254"
E_TOPUP_SUCCESS_ID = "5337080053119336309"

# Tags
E_TIP = tg_emoji("5841359499146825803", "⌨️")
E_STORE = tg_emoji(E_STORE_ID, "🛍️")
E_OUTLINE = tg_emoji(E_OUTLINE_ID, "📱")
E_HIDDIFY = tg_emoji(E_HIDDIFY_ID, "🔑")
E_CAPCUT = tg_emoji(E_CAPCUT_ID, "✂️")
E_ALIGHT = tg_emoji(E_ALIGHT_ID, "🌀")
E_CHATGPT = tg_emoji(E_CHATGPT_ID, "🤖")
E_SPOTIFY = tg_emoji(E_SPOTIFY_ID, "🎵")
E_GEMINI = tg_emoji(E_GEMINI_ID, "✨")
E_ZOOM = tg_emoji(E_ZOOM_ID, "📹")
E_GROK = tg_emoji(E_GROK_ID, "👁")
E_YOUTUBE = tg_emoji(E_YOUTUBE_ID, "▶️")
E_ORDER = tg_emoji(E_ORDER_ID, "🆔") 
E_PRICE = tg_emoji("5197434882321567830", "💲")
E_LINK = tg_emoji(E_LINK_ID, "🔗")
E_BULB = tg_emoji(E_BULB_ID, "💡")
E_PLUS = tg_emoji(E_PLUS_ID, "➕")
E_WAVE = tg_emoji(E_WAVE_ID, "🌊")
E_KPAY = tg_emoji(E_KPAY_ID, "🔵")
E_AYA = tg_emoji(E_AYA_ID, "🏦")
E_MYINFO = tg_emoji(E_MYINFO_ID, "👤") 
E_VERIFIED = tg_emoji(E_VERIFIED_ID, "✅")
E_DAYS = tg_emoji(E_DAYS_ID, "⏳")
E_SUMMARY = tg_emoji(E_SUMMARY_ID, "📦") 
E_QTY = tg_emoji(E_QTY_ID, "📦")
E_QUESTION = tg_emoji(E_QUESTION_ID, "❓")
E_DOWN = tg_emoji(E_DOWN_ID, "⬇️")
E_EMAIL_PREM = tg_emoji(E_EMAIL_PREM_ID, "📧")
E_PASS_PREM = tg_emoji(E_PASS_PREM_ID, "🔑")
E_ACCESS = tg_emoji(E_ACCESS_ID, "🔒")
E_WELCOME = tg_emoji(E_WELCOME_ID, "🎉")
E_TOTAL = tg_emoji(E_TOTAL_ID, "💰") 
E_TGACC = tg_emoji(E_TGACC_ID, "📱")
E_WAVE_TG = tg_emoji(E_WAVE_TG_ID, "🌊")
E_NOTICE = tg_emoji(E_NOTICE_ID, "📢")
E_GMAIL = tg_emoji(E_GMAIL_ID, "📧")
E_JAPAN_TIKTOK = tg_emoji(E_JAPAN_TIKTOK_ID, "🎵")
E_FACEBOOK = tg_emoji(E_FACEBOOK_ID, "📘")
E_PHONE = tg_emoji(E_TGACC_ID, "📱")
E_TOPUP = tg_emoji(E_TOPUP_BUTTON_ID, "💳")
E_TOPUP_PROMPT = tg_emoji(E_TOPUP_PROMPT_ID, "💬")
E_BALANCE = tg_emoji(E_TOPUP_BUTTON_ID, "💰")
E_BALANCE_USER = tg_emoji(E_BALANCE_USER_ID, "🆔")
E_BALANCE_AMOUNT = tg_emoji(E_BALANCE_AMOUNT_ID, "💰")
E_TOTAL_USAGE = tg_emoji(E_TOTAL_USAGE_ID, "📊")
E_TOPUP_SUCCESS = tg_emoji(E_TOPUP_SUCCESS_ID, "✅")

PROD_INFO = {
    "capcut": (E_CAPCUT, "CapCut Pro", "30 Days"),
    "alight": (E_ALIGHT, "Alight Motion", "Private - 1 Year"),
    "gemini_pro": (E_GEMINI, "Gemini Pro", "1 Year"),
    "gemini_veo": (E_GEMINI, "Veo3 Ultra", "25K Credit"),
    "zoom": (E_ZOOM, "Zoom Premium", "100p | 28 Days"),
    "grok_7": (E_GROK, "Grok", "Super 7 Days"),
    "grok_15": (E_GROK, "Grok", "Super 15 Days"),
    "youtube": (E_YOUTUBE, "YouTube Premium", "Individual 1 Month"),
    "chatgpt_plus": (E_CHATGPT, "ChatGPT Plus", "1 Month"),
    "chatgpt_renew": (E_CHATGPT, "ChatGPT Plus Renew", "1 Month"),
    "chatgpt_biz": (E_CHATGPT, "ChatGPT Business", "1 Month"),
    "spotify_2": (E_SPOTIFY, "Spotify", "2 Months Individual"),
    "spotify_3": (E_SPOTIFY, "Spotify", "3 Months Individual"),
    "gmail": (E_GMAIL, "Gmail", "1 Account"),
    "japan_tiktok": (E_JAPAN_TIKTOK, "Japan TikTok", "1 Account"),
    "facebook": (E_FACEBOOK, "Facebook", "1 Account"),
    "tgacc_3": (E_TGACC, "Telegram Account", "3 Account"),
    "tgacc_5": (E_TGACC, "Telegram Account", "5 Account"),
    "tgacc_10": (E_TGACC, "Telegram Account", "10 Account"),
    "tgacc_20": (E_TGACC, "Telegram Account", "20 Account")
}

# --- Outline VPN: stock-based (admin fills ss:// keys, no Outline API) ---
OUTLINE_SERVERS = {
    "sg": ("🇸🇬", "Singapore"),
    "jp": ("🇯🇵", "Japan"),
}
# Same prices for Singapore and Japan. 1 Month plans: GB -> MMK
OUTLINE_PLANS = {50: 2000, 100: 3000, 300: 3500, 500: 8000}

def outline_stock_key(server, gb):
    return f"outline_{server}_{gb}"

for _srv, (_flag, _srv_name) in OUTLINE_SERVERS.items():
    for _gb in OUTLINE_PLANS:
        PROD_INFO[outline_stock_key(_srv, _gb)] = (
            E_OUTLINE, f"Outline VPN {_flag} {_srv_name}", f"{_gb} GB | 1 Month"
        )

# Telegram Account packages are stored and delivered independently.
TGACC_PACKAGES = {
    3: {"stock_key": "tgacc_3", "price": 3750},
    5: {"stock_key": "tgacc_5", "price": 6250},
    10: {"stock_key": "tgacc_10", "price": 12000},
    20: {"stock_key": "tgacc_20", "price": 24000},
}

# --- Beautiful Account Formatting ---
def format_acc_details(raw_data):
    raw = str(raw_data).strip()
    email = ""
    pwd = ""
    
    if ":" in raw:
        parts = raw.split(":", 1)
        email, pwd = parts[0].strip(), parts[1].strip()
    elif "\n" in raw:
        parts = raw.split("\n", 1)
        email, pwd = parts[0].strip(), parts[1].strip()
    else:
        return f"<code>{raw}</code>"
        
    formatted = f"{E_EMAIL_PREM} <b>Email:</b>\n<code>{email}</code>\n\n"
    formatted += f"{E_PASS_PREM} <b>Password:</b>\n<code>{pwd}</code>"
    return formatted

def format_phone_acc_details(raw_data):
    raw = str(raw_data).strip()
    if ":" in raw:
        phone, pwd = [part.strip() for part in raw.split(":", 1)]
    elif "\n" in raw:
        phone, pwd = [part.strip() for part in raw.split("\n", 1)]
    else:
        return f"<code>{raw}</code>"

    formatted = f"{E_PHONE} <b>Phone:</b>\n<code>{phone}</code>\n\n"
    formatted += f"{E_PASS_PREM} <b>Password:</b>\n<code>{pwd}</code>"
    return formatted

# --- Raw API Requests ---
def send_styled(chat_id, text, kb_json, mid=None):
    payload = {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML", 
        "reply_markup": kb_json, "link_preview_options": {"is_disabled": True}
    }
    if mid:
        payload["message_id"] = mid
        res = requests.post(f"https://api.telegram.org/bot{API_TOKEN}/editMessageText", json=payload)
        if not res.json().get('ok'):
            requests.post(f"https://api.telegram.org/bot{API_TOKEN}/deleteMessage", json={"chat_id": chat_id, "message_id": mid})
            del payload["message_id"]
            return requests.post(f"https://api.telegram.org/bot{API_TOKEN}/sendMessage", json=payload)
        return res
    else:
        return requests.post(f"https://api.telegram.org/bot{API_TOKEN}/sendMessage", json=payload)

def send_photo_with_raw_keyboard(chat_id, photo_url, caption, reply_markup=None):
    payload = {"chat_id": chat_id, "photo": photo_url, "caption": caption, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup)
    res = requests.post(f"https://api.telegram.org/bot{API_TOKEN}/sendPhoto", data=payload)
    if not res.json().get('ok'):
        payload_text = {"chat_id": chat_id, "text": caption, "parse_mode": "HTML"}
        if reply_markup:
            payload_text["reply_markup"] = json.dumps(reply_markup)
        requests.post(f"https://api.telegram.org/bot{API_TOKEN}/sendMessage", data=payload_text)

# --- Reply Keyboard ---
def get_reply_keyboard():
    return {
        "keyboard": [
            [{"text": "Discover Products", "icon_custom_emoji_id": "5229064374403998351"}],
            [{"text": "ငွေဖြည့်ထားရန်", "icon_custom_emoji_id": E_TOPUP_BUTTON_ID}],
            [{"text": "လက်ကျန်ငွေ", "icon_custom_emoji_id": E_TOPUP_BUTTON_ID}],
            [
                {"text": "Contact Admin", "icon_custom_emoji_id": "5458603043203327669"},
                {"text": "My Info", "icon_custom_emoji_id": "5258011929993026890"}
            ],
            [{"text": "Order History", "icon_custom_emoji_id": "5841276284155467413"}],
            [{"text": "Help", "icon_custom_emoji_id": "5461117441612462242"}],
            [{"text": "Main Menu", "icon_custom_emoji_id": "5427168083074628963"}]
        ],
        "resize_keyboard": True
    }

def refresh_reply_keyboard(chat_id):
    payload = {
        "chat_id": chat_id,
        "text": f"{E_STORE} <b>Menu updated.</b>",
        "parse_mode": "HTML",
        "reply_markup": json.dumps(get_reply_keyboard())
    }
    return requests.post(f"https://api.telegram.org/bot{API_TOKEN}/sendMessage", json=payload)

# --- Keyboards ---
def get_main_menu(uid):
    rows = []
    if not is_hidden("out"): rows.append([{"text": "Outline VPN", "callback_data": "prod_out", "icon_custom_emoji_id": E_OUTLINE_ID, "style": "success"}])
    if not is_hidden("hid"): rows.append([{"text": "Hiddify / V2Ray", "callback_data": "prod_hid", "icon_custom_emoji_id": E_HIDDIFY_ID, "style": "primary"}])
    
    all_prods = [
        ("CapCut", "capcut", "5364339557712020484"), ("Alight Motion", "alight", E_ALIGHT_ID),
        ("ChatGPT", "chatgpt", E_CHATGPT_ID), ("Spotify", "spotify", E_SPOTIFY_ID),
        ("Grok", "grok", E_GROK_ID), ("Gemini", "gemini", E_GEMINI_ID),
        ("YouTube", "youtube", E_YOUTUBE_ID), ("Zoom", "zoom", E_ZOOM_ID),
        ("Gmail", "gmail", E_GMAIL_ID), ("Japan TikTok", "japan_tiktok", E_JAPAN_TIKTOK_ID),
        ("Facebook", "facebook", E_FACEBOOK_ID), ("Telegram Account", "tgacc", E_TGACC_ID)
    ]
    
    visible_prods = [p for p in all_prods if not is_hidden(p[1])]
    for i in range(0, len(visible_prods), 2):
        row = []
        for p in visible_prods[i:i+2]:
            row.append({"text": p[0], "callback_data": f"prod_{p[1]}", "icon_custom_emoji_id": p[2]})
        rows.append(row)
        
    if is_admin(uid):
        rows.append([
            {"text": "Add Stock", "callback_data": "admin_stock_btn", "icon_custom_emoji_id": E_STOCK_ADD_ID, "style": "primary"},
            {"text": "Visibility", "callback_data": "admin_vis_btn", "icon_custom_emoji_id": E_HIDE_ID}
        ])
    return {"inline_keyboard": rows}

def contact_admin_kb(back_data="back_home"):
    return {"inline_keyboard": [
        [{"text": "Contact Admin", "url": "https://t.me/Cutie_Pookie4k", "icon_custom_emoji_id": "5458603043203327669"}],
        [{"text": "Back", "callback_data": back_data, "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
    ]}

# --- Payment Details ---
PAYMENT_ACCOUNT_NAME = "Thant Zin Maung"
PAYMENT_METHODS = {
    "kpy": (E_KPAY, "KPay", "09682764695", E_KPAY_ID),
    "wav": (E_WAVE, "Wave", "09682764695", E_WAVE_ID),
    "aya": (E_AYA, "Aya", "09682764695", E_AYA_ID),
}

def payment_details_text():
    lines = [
        f"{logo} <b>{name}</b> - <code>{number}</code>"
        for logo, name, number, _emoji_id in PAYMENT_METHODS.values()
    ]
    lines.append(f"{E_MYINFO} <b>Account Name</b> - {PAYMENT_ACCOUNT_NAME}")
    lines.append(f"{E_NOTICE} <b>Notice</b> - ငွေလွှဲပြီးပါက Screenshot ပို့ပါ")
    return "\n".join(lines)

def payment_method_keyboard(oid):
    rows = [
        [{"text": name, "callback_data": f"pay_{code}_{oid}", "icon_custom_emoji_id": emoji_id}]
        for code, (_logo, name, _number, emoji_id) in PAYMENT_METHODS.items()
    ]
    rows.append([{"text": "Cancel Order", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}])
    return {"inline_keyboard": rows}

def order_item_name(order):
    prod_type = order.get("product", "")
    if prod_type == "hid":
        name = f"Hiddify / V2Ray - {order.get('gb', '')} GB | 1 Month"
    else:
        info = PROD_INFO.get(prod_type)
        name = f"{info[1]} — {info[2]}" if info else str(prod_type)
    qty = int(order.get("qty", 1) or 1)
    return f"{qty}x {name}" if qty > 1 else name

def post_purchase_to_group(order, pay_method):
    """Auto-post every completed purchase to the group (bold + premium emoji)."""
    if order.get("product") == "balance_topup":
        return
    if not _group_configured():
        print("[group] purchase post skipped: group not configured")
        return
    emoji = tg_emoji(PURCHASE_EMOJI_ID, "🛒")
    text = f"{emoji} <b>New Purchase!</b>\n"
    text += f"{emoji} <b>User ID - {order.get('uid')}</b>\n"
    text += f"{emoji} <b>Item Name - {html.escape(order_item_name(order))}</b>\n"
    text += f"{emoji} <b>Pay Method - {html.escape(str(pay_method))}</b>\n"
    text += f"{emoji} <b>Pay Amount - {int(order.get('total', 0)):,} MMK</b>"
    try:
        bot.send_message(_group_chat_id(), text, parse_mode="HTML")
    except Exception as error:
        print(f"[group] purchase post failed ({error}); retrying without premium emoji")
        try:
            bot.send_message(_group_chat_id(), text.replace(emoji, "🛒"), parse_mode="HTML")
        except Exception as retry_error:
            print(f"[group] purchase post retry failed: {retry_error}")

# --- Automatic Balance Payment and Delivery ---
def deliver_balance_paid_order(oid, order):
    """Deliver a fully paid order without requiring an admin payment confirmation."""
    prod_type = order.get("product", "")
    uid = order["uid"]

    if isinstance(prod_type, str) and prod_type.startswith("outline_"):
        return deliver_outline_stock(oid, order, "Balance payment successful!")

    if prod_type == "hid":
        srv_key = f"{prod_type}_{order.get('server', 'sg')}"
        links = generate_3xui_keys(30, order["gb"], uid, order["qty"])
        if len(links) != order["qty"]:
            return False, "VPN key generation failed"
        links_text = "\n\n".join([f"{E_LINK} Link {i + 1}:\n<code>{link}</code>" for i, link in enumerate(links)])
        message = f"{E_VERIFIED} <b>Balance payment successful!</b>\n\nHere are your Hiddify/V2Ray links:\n{links_text}\n\n{E_BULB} <b>How to use:</b>\n1. Copy link.\n2. Open Hiddify App.\n3. Click {E_PLUS} and Add from Clipboard."
        bot.send_message(uid, message, parse_mode="HTML")
        add_server_usage(srv_key, order["gb"] * order["qty"])
        return True, "VPN keys sent"

    if isinstance(prod_type, str) and prod_type.startswith("tgacc_"):
        account_file = pop_stock(prod_type)
        package_info = PROD_INFO.get(prod_type, (E_TGACC, "Telegram Account", f"{order.get('tgacc_qty', '')} Account"))
        package_name = package_info[2]
        if not account_file or "file_id" not in account_file:
            return False, f"{package_name} is out of stock"

        caption = f"{E_VERIFIED} <b>Balance payment successful!</b>\n\n"
        caption += f"{E_TGACC} <b>Telegram Account - {package_name}</b>\n"
        caption += f"{E_ORDER} Order ID: #{oid}\n\n"
        caption += "Your account file is attached above.\n⚠️ <b>Do not share this file with anyone.</b>"
        bot.send_document(uid, account_file["file_id"], caption=caption, parse_mode="HTML")
        return True, f"Telegram Account {package_name} file sent"

    account = pop_stock(prod_type)
    if not account:
        return False, f"{prod_type} is out of stock"

    icon, product_name, plan_desc = PROD_INFO.get(prod_type, (E_STORE, prod_type.replace('_', ' ').title(), ""))
    if prod_type == "facebook":
        account_details = format_phone_acc_details(account["data"])
    else:
        account_details = format_acc_details(account["data"])

    message = f"{E_VERIFIED} <b>Balance payment successful!</b>\n\n"
    message += f"{icon} <b>{product_name} — {plan_desc}</b>\n"
    message += f"{E_ORDER} Order ID: #{oid}\n\n"
    message += f"<b>Your account:</b>\n{account_details}\n\n"
    markup = {"inline_keyboard": []}

    if prod_type == "capcut":
        message += "<b>Instructions:</b>\n• Sign in to CapCut with Email & Password.\n• Allowed: 2/3 Devices 📱\n• ⚠️ <b>Do NOT change Password</b>"
    elif prod_type == "alight":
        message += "<b>Instructions:</b>\n• Open Alight Motion ➔ Sign in.\n• Choose 'Sign in with email' & enter the Email.\n• Open Inbox via button below for the login link."
        email_match = re.search(r'[\w\.-]+@[\w\.-]+', account["data"])
        if email_match:
            markup["inline_keyboard"].append([{"text": "Mail Access 📥", "url": f"https://generator.email/{email_match.group(0)}"}])
    elif "spotify" in prod_type:
        message += "<b>Instructions:</b>\n• Open Spotify App.\n• Sign in with the credentials above.\n• ⚠️ Keep credentials private. Do not change password."
    elif "chatgpt" in prod_type:
        message += "<b>Instructions:</b>\n• Go to chatgpt.com or use the App.\n• Login using the provided details.\n• ⚠️ Do not change any settings."
    elif "grok" in prod_type:
        message += "<b>Instructions:</b>\n• Sign in with the credentials above.\n• ⚠️ <b>Do NOT change Mail & Password</b>."
    else:
        message += "<b>Instructions:</b>\n• Sign in with the credentials above.\n• Use within agreed terms."

    markup["inline_keyboard"].append([{"text": "Contact Admin (if problem)", "url": "https://t.me/Cutie_Pookie4k", "icon_custom_emoji_id": E_CONTACT_ID}])
    bot.send_message(uid, message, reply_markup=json.dumps(markup), parse_mode="HTML")
    return True, f"{product_name} details sent"

def attempt_balance_payment(oid):
    """Return status, detail, balance_record. Status is paid, insufficient, or failed."""
    pending = load_db(PENDING_FILE)
    order = pending.get(oid)
    if not order:
        return "failed", "Order not found", None

    balance_record = deduct_balance(order["uid"], int(order["total"]))
    if balance_record is None:
        return "insufficient", "Insufficient balance", None

    try:
        delivered, detail = deliver_balance_paid_order(oid, order)
    except Exception as error:
        delivered, detail = False, str(error)

    if not delivered:
        refunded = refund_balance(order["uid"], int(order["total"]))
        pending.pop(oid, None)
        save_db(PENDING_FILE, pending)
        bot.send_message(
            order["uid"],
            f"⚠️ <b>Automatic delivery failed.</b>\nYour {order['total']:,} MMK balance has been refunded. Please contact admin.",
            parse_mode="HTML"
        )
        return "failed", detail, refunded

    pending.pop(oid, None)
    save_db(PENDING_FILE, pending)
    tz = pytz.timezone('Asia/Yangon')
    date_str = datetime.now(tz).strftime('%Y-%m-%d')
    product_info = PROD_INFO.get(order.get("product"), (E_STORE, order.get("product", "Product"), ""))
    add_order_history(order["uid"], oid, f"{product_info[1]} — Balance payment {order['total']:,} MMK", "confirmed", date_str)
    post_purchase_to_group(order, "Balance")
    bot.send_message(
        order["uid"],
        f"{E_BALANCE} <b>Balance payment completed.</b>\n\n{E_PRICE} Used: <b>{order['total']:,} MMK</b>\n{E_BALANCE_AMOUNT} Remaining Balance: <b>{balance_record['balance']:,} MMK</b>",
        parse_mode="HTML"
    )

    product_label = product_info[1]
    if product_info[2]:
        product_label += f" - {product_info[2]}"
    admin_notice = f"{E_NOTICE} <b>Balance Purchase Auto-Approved</b>\n\n"
    admin_notice += f"{E_BALANCE_USER} <b>User ID:</b> <code>{order['uid']}</code>\n"
    admin_notice += f"{E_BALANCE} <b>Payment Method:</b> Balance\n"
    admin_notice += f"{E_STORE} <b>Product Name:</b> {product_label}\n"
    admin_notice += f"{E_PRICE} <b>Price:</b> {order['total']:,} MMK"
    try:
        notify_admins(admin_notice, parse_mode="HTML")
    except Exception:
        pass

    return "paid", detail, balance_record

def try_auto_balance_checkout(oid, chat_id, message_id=None):
    """Attempt balance payment; return True only when the order has been completed or safely refunded."""
    status, detail, balance_record = attempt_balance_payment(oid)
    if status == "paid":
        message = f"{E_VERIFIED} <b>Order Auto-Approved!</b>\n\n"
        message += f"{E_BALANCE} Your balance was used successfully.\n"
        message += f"{E_BALANCE_AMOUNT} Remaining Balance: <b>{balance_record['balance']:,} MMK</b>\n\n"
        message += f"{E_NOTICE} Product information has been sent to you."
        send_styled(chat_id, message, get_main_menu(chat_id), message_id)
        return True

    if status == "failed":
        message = f"⚠️ <b>Automatic delivery could not be completed.</b>\n\n{detail}\nYour balance has been refunded. Please contact admin or try again later."
        send_styled(chat_id, message, contact_admin_kb("back_home"), message_id)
        return True

    return False

# --- VPN API Logic ---


# Outline keys come from admin-filled stock (ss:// links). No Outline API is used.
def outline_server_label(server):
    info = OUTLINE_SERVERS.get(server)
    return f"{info[0]} {info[1]}" if info else "Unknown server"

def _stock_item_text(item):
    if isinstance(item, dict):
        return str(item.get("data", "")).strip()
    return str(item).strip()

def deliver_outline_stock(oid, order, heading):
    """Send qty Outline keys from stock. Returns (delivered, detail)."""
    prod_type = order.get("product", "")
    qty = int(order.get("qty", 1))
    items = pop_stock_many(prod_type, qty)
    if items is None:
        return False, "Outline key is out of stock"
    keys = [_stock_item_text(item) for item in items]
    if any(not key.startswith("ss://") for key in keys):
        restore_stock_many(prod_type, items)
        return False, "Outline stock format is invalid. Please contact admin."
    icon, product_name, plan_desc = PROD_INFO.get(
        prod_type, (E_OUTLINE, "Outline VPN", f"{order.get('gb', '')} GB | 1 Month"))
    links_text = "\n\n".join(
        f"{E_LINK} Key {i + 1}:\n<code>{html.escape(key)}</code>"
        for i, key in enumerate(keys))
    message = f"{E_VERIFIED} <b>{heading}</b>\n\n"
    message += f"{icon} <b>{product_name} — {plan_desc}</b>\n"
    message += f"{E_ORDER} Order ID: #{oid}\n\n"
    message += f"Here are your Outline VPN keys:\n\n{links_text}\n\n"
    message += f"{E_BULB} <b>How to use:</b>\n1. Copy key.\n2. Open Outline App.\n3. Click {E_PLUS} to add server."
    try:
        bot.send_message(order["uid"], message, parse_mode="HTML")
    except Exception:
        restore_stock_many(prod_type, items)
        raise
    return True, "Outline keys sent"

def generate_3xui_keys(days, gb, user_id, qty):
    session = requests.Session()
    try:
        login_res = session.post(f"{XUI_URL}/login", data={"username": XUI_USERNAME, "password": XUI_PASSWORD}, verify=False, timeout=10)
        if not login_res.json().get('success'): return []
        sub_links = []
        add_client_url = f"{XUI_URL}/panel/api/inbounds/addClient"
        total_bytes = int(gb) * 1024 * 1024 * 1024
        expiry_time = int((time.time() + (days * 86400)) * 1000)
        for _ in range(qty):
            client_uuid = str(uuid.uuid4())
            sub_id = ''.join(random.choices(string.ascii_lowercase + string.digits, k=16))
            payload = {"id": INBOUND_ID, "settings": json.dumps({"clients": [{"id": client_uuid, "flow": "xtls-rprx-vision", "email": f"FX-{user_id}-{uuid.uuid4().hex[:8]}", "totalGB": total_bytes, "expiryTime": expiry_time, "enable": True, "tgId": "", "subId": sub_id}]})}
            res = session.post(add_client_url, json=payload, headers={"Accept": "application/json", "Content-Type": "application/json"}, verify=False, timeout=15)
            if res.json().get('success'): sub_links.append(f"{SUB_URL_BASE}{sub_id}")
            time.sleep(0.5)
        return sub_links
    except: return []

# --- Handlers ---

@bot.message_handler(commands=['alert'])
def alert_cmd(m):
    if not is_admin(m.from_user.id):
        return

    sent = bot.reply_to(
        m,
        "<b>Alert message ကို ယခုပို့ပါ။</b>\n\nPremium custom emoji၊ text formatting၊ photo၊ video သို့မဟုတ် document ပါပါကလည်း original အတိုင်း user များထံပို့ပေးပါမည်.",
        parse_mode="HTML"
    )
    bot.register_next_step_handler(sent, broadcast_alert)

def broadcast_alert(message):
    if not is_admin(message.from_user.id):
        return

    users = load_db(USERS_FILE)
    sent_count = 0
    failed_count = 0

    for uid_text in users:
        try:
            target_uid = int(uid_text)
            # copyMessage preserves the original message entities, including custom premium emojis.
            response = requests.post(
                f"https://api.telegram.org/bot{API_TOKEN}/copyMessage",
                json={
                    "chat_id": target_uid,
                    "from_chat_id": message.chat.id,
                    "message_id": message.message_id
                },
                timeout=20
            )
            if response.json().get("ok"):
                sent_count += 1
            else:
                failed_count += 1
        except Exception:
            failed_count += 1

    bot.send_message(
        message.from_user.id,
        f"{E_NOTICE} <b>Alert Broadcast Complete</b>\n\n"
        f"✅ Sent: <b>{sent_count}</b>\n"
        f"⚠️ Failed: <b>{failed_count}</b>",
        parse_mode="HTML"
    )

@bot.message_handler(commands=['clearstock'])
def clear_stock_cmd(m):
    if not is_admin(m.from_user.id):
        return
    if "CONFIRM" not in (m.text or ""):
        bot.reply_to(m, "⚠️ This deletes ALL stock. A backup is saved first.\nSend <code>/clearstock CONFIRM</code> to continue.", parse_mode="HTML")
        return
    backup_path = backup_db_file(STOCK_FILE, "stock-before-clear")
    save_db(STOCK_FILE, {})
    note = f"\nBackup saved: <code>{os.path.basename(backup_path)}</code>" if backup_path else ""
    bot.reply_to(m, f"✅ <b>All stock has been successfully cleared.</b>{note}", parse_mode="HTML")

@bot.message_handler(commands=['datastatus'])
def data_status_cmd(m):
    """Admin check after a restart: confirm balances/history/stock survived."""
    if not is_admin(m.from_user.id):
        return
    balances = load_db(BALANCE_FILE)
    total_balance = 0
    for record in balances.values():
        try:
            total_balance += int(record.get("balance", 0)) if isinstance(record, dict) else int(record)
        except Exception:
            pass
    stock = load_db(STOCK_FILE)
    stock_lines = [f"• {name}: {len(items)}" for name, items in sorted(stock.items()) if items]
    history = load_db(HISTORY_FILE)
    history_count = sum(len(v) for v in history.values() if isinstance(v, list))
    users = load_db(USERS_FILE)
    text = "<b>Bot data status</b>\n"
    text += f"Data folder: <code>{html.escape(DATA_DIR)}</code>\n"
    text += f"Users: <b>{len(users)}</b>\n"
    text += f"Balance accounts: <b>{len(balances)}</b> (total {total_balance:,} MMK)\n"
    text += f"Purchase history records: <b>{history_count}</b>\n"
    text += "<b>Stock:</b>\n" + ("\n".join(stock_lines) if stock_lines else "• (empty)")
    bot.reply_to(m, text, parse_mode="HTML")

# --- Access Generation for Admin ---
@bot.message_handler(commands=['genkey'])
def genkey_cmd(m):
    if not is_admin(m.from_user.id): return
    try:
        qty = int(m.text.split()[1])
    except:
        qty = 1
        
    db = load_db(KEYS_FILE)
    if "keys" not in db: db["keys"] = []
    
    new_keys = []
    for _ in range(qty):
        k = f"FX-{uuid.uuid4().hex[:6].upper()}"
        db["keys"].append(k)
        new_keys.append(k)
        
    save_db(KEYS_FILE, db)
    keys_str = "\n".join([f"<code>{k}</code>" for k in new_keys])
    bot.reply_to(m, f"✅ <b>Generated {qty} Keys:</b>\n\n{keys_str}", parse_mode="HTML")

@bot.message_handler(commands=['add'])
def add_balance_cmd(m):
    if not is_admin(m.from_user.id):
        return

    try:
        _, target_uid_text, amount_text = m.text.split(maxsplit=2)
        target_uid = int(target_uid_text)
        amount = int(amount_text.replace(',', ''))
        if amount <= 0:
            raise ValueError
    except (ValueError, IndexError):
        bot.reply_to(m, "⚠️ Format: <code>/add USER_ID AMOUNT</code>\nExample: <code>/add 123456789 5000</code>", parse_mode="HTML")
        return

    record = add_balance(target_uid, amount)

    # A manual admin credit completes any outstanding top-up request for this user.
    pending = load_db(PENDING_FILE)
    completed_order_ids = [
        oid for oid, order in pending.items()
        if order.get('uid') == target_uid and order.get('product') == 'balance_topup' and order.get('total') == amount
    ]
    for oid in completed_order_ids:
        del pending[oid]
    save_db(PENDING_FILE, pending)

    tz = pytz.timezone('Asia/Yangon')
    date_str = datetime.now(tz).strftime('%Y-%m-%d')
    add_order_history(target_uid, f"TOPUP-{int(time.time())}", f"Balance top-up {amount:,} MMK", "confirmed", date_str)

    success_text = f"{E_TOPUP_SUCCESS} <b>ငွေဖြည့်သွင်းမှု အောင်မြင်ပါသည်</b>\n\n"
    success_text += f"{E_BALANCE_AMOUNT} <b>Amount:</b> {amount:,} MMK\n"
    success_text += f"{E_BALANCE_AMOUNT} <b>Balance:</b> {record['balance']:,} MMK"
    try:
        bot.send_message(target_uid, success_text, parse_mode="HTML")
    except Exception as error:
        bot.reply_to(m, f"⚠️ Balance added, but user notification could not be sent: {error}", parse_mode="HTML")
        return

    bot.reply_to(m, f"✅ <b>{amount:,} MMK added successfully.</b>\nUser ID: <code>{target_uid}</code>\nNew Balance: <b>{record['balance']:,} MMK</b>", parse_mode="HTML")

# --- User Access System ---
@bot.message_handler(commands=['access'])
def access_cmd(m):
    if check_access(m.from_user.id):
        bot.reply_to(m, "✅ You already have access to the bot!")
    else:
        send_join_gate(m.chat.id)

@bot.message_handler(commands=['start'])
def start_cmd(m):
    uid = m.from_user.id
    add_user(uid, m.from_user.first_name)
    if not check_access(uid):
        send_join_gate(m.chat.id)
        return
    
    img_url = ""
    
    tz = pytz.timezone('Asia/Yangon')
    now = datetime.now(tz).strftime("%A, %B %d")
    
    reply_markup = get_reply_keyboard()
    
    caption = f"{m.from_user.first_name} — Hope your day is going smoothly\nTime: <i>{now}</i>.\n\n{E_TIP} <b>Tip:</b> Use the menu below your message box."
    send_photo_with_raw_keyboard(m.chat.id, img_url, caption, reply_markup)
    send_styled(m.chat.id, f"{E_STORE} <b>Discover our products:</b>", get_main_menu(uid))

def process_topup_amount(message):
    if not check_access(message.from_user.id):
        return

    try:
        amount = int(message.text.strip().replace(',', ''))
        if amount <= 0:
            raise ValueError
    except (ValueError, AttributeError):
        sent = bot.send_message(
            message.chat.id,
            f"{E_TOPUP_PROMPT} <b>မှန်ကန်သော ငွေပမာဏကို ရိုက်ပို့ပါ</b>",
            parse_mode="HTML"
        )
        bot.register_next_step_handler(sent, process_topup_amount)
        return

    oid = ''.join(random.choices(string.digits, k=5))
    pending = load_db(PENDING_FILE)
    pending[oid] = {
        "uid": message.from_user.id,
        "username": message.from_user.username or message.from_user.first_name or "No username",
        "product": "balance_topup",
        "total": amount,
        "qty": 1,
        "gb": 0,
        "server": "none",
        "payment_method": "Not selected"
    }
    save_db(PENDING_FILE, pending)

    summary = f"{E_TOPUP} <b>ငွေဖြည့်ထားရန်</b>\n\n"
    summary += f"{E_PRICE} <b>Amount:</b> {amount:,} MMK\n"
    summary += f"{E_ORDER} <b>Order ID:</b> #{oid}\n\n"
    summary += "Select Payment Method:"
    send_styled(message.chat.id, summary, payment_method_keyboard(oid))

@bot.message_handler(func=lambda m: m.text and any(btn in m.text for btn in ["Discover", "Contact", "My Info", "History", "Help", "Main Menu", "ငွေဖြည့်ထားရန်", "လက်ကျန်ငွေ"]))
def text_reply(m):
    uid = m.from_user.id
    text = m.text
    if not check_access(uid):
        send_join_gate(m.chat.id)
        return
    if "ငွေဖြည့်ထားရန်" in text:
        sent = bot.send_message(
            m.chat.id,
            f"{E_TOPUP_PROMPT} <b>ဖြည့်သွင်းလိုသည့် ငွေပမာဏ ရိုက်ပို့ပါ</b>",
            parse_mode="HTML"
        )
        bot.register_next_step_handler(sent, process_topup_amount)

    elif "လက်ကျန်ငွေ" in text:
        balance_data = get_balance_data(uid)
        msg = f"{E_BALANCE} <b>လက်ကျန်ငွေ</b>\n\n"
        msg += f"{E_BALANCE_USER} <b>User ID:</b> <code>{uid}</code>\n"
        msg += f"{E_BALANCE_AMOUNT} <b>Balance:</b> <b>{balance_data['balance']:,} MMK</b>\n"
        msg += f"{E_TOTAL_USAGE} <b>Total Usage:</b> <b>{balance_data['total_usage']:,} MMK</b>"
        send_styled(m.chat.id, msg, contact_admin_kb())

    elif "Discover" in text or "Main Menu" in text:
        # Refresh the persistent lower keyboard, including the new balance buttons.
        refresh_reply_keyboard(m.chat.id)
        msg = f"{E_WELCOME} <b>Welcome to pookie  Bot!</b>\n\n"
        msg += f"{E_OUTLINE} <b>Outline VPN</b> – Instant keys for lightweight, reliable VPN access.\n"
        msg += f"{E_HIDDIFY} <b>Hiddify / V2Ray</b> – Vless configs for unlimited devices.\n"
        msg += f"{E_CAPCUT} <b>CapCut Pro</b> – 30 days plan.\n"
        msg += f"{E_ALIGHT} <b>Alight Motion</b> – Private 1 year (email + inbox link).\n"
        msg += f"{E_CHATGPT} <b>ChatGPT</b> – 1 month account upgrade.\n"
        msg += f"{E_GROK} <b>Grok</b> – Super 7 days plan.\n"
        msg += f"{E_YOUTUBE} <b>YouTube</b> – Premium Individual 1 month.\n"
        msg += f"{E_ZOOM} <b>Zoom</b> – 100 participants | 28 days.\n\n"
        msg += f"Choose an option below {E_DOWN}"
        send_styled(m.chat.id, msg, get_main_menu(uid))
        
    elif "Contact" in text:
        msg = "<b>Contact Admin</b>\nNeed help? Reach out anytime:\n@Cutie_Pookie4k"
        send_styled(m.chat.id, msg, contact_admin_kb())
        
    elif "My Info" in text:
        db = load_db(USERS_FILE)
        joined = db.get(str(uid), {}).get("joined", "Unknown")
        history = load_db(HISTORY_FILE).get(str(uid), [])
        recent_lines = []
        for item in history:
            if isinstance(item, dict) and item.get("status") == "confirmed":
                recent_lines.append(f"• {item.get('desc', 'Unknown Item')} - confirmed")
            elif isinstance(item, str) and "confirmed" in item.lower():
                recent_lines.append(item)
                
        history_text = "\n".join(recent_lines[-10:]) if recent_lines else "No recent orders."
        msg = f"{E_MYINFO} <b>My Info</b>\n\n<b>Name:</b> {m.from_user.first_name}\n<b>ID:</b> <code>{uid}</code>\n<b>Joined at:</b> {joined}\n\n<b>Recent Orders:</b>\n{history_text}"
        send_styled(m.chat.id, msg, contact_admin_kb())
        
    elif "History" in text:
        history = load_db(HISTORY_FILE).get(str(uid), [])
        history_lines = []
        for item in reversed(history): 
            if isinstance(item, dict):
                history_lines.append(f"• #{item.get('oid', 'N/A')} {item.get('desc', 'Unknown')} – {item.get('status', 'unknown')} – {item.get('date', '')}")
            else:
                history_lines.append(str(item))
                
        history_text = "\n".join(history_lines[:15]) if history_lines else "No orders found yet."
        msg = f"{E_ORDER} <b>Order History</b>\n\n{history_text}"
        send_styled(m.chat.id, msg, contact_admin_kb())
        
    elif "Help" in text:
        msg = f"{E_QUESTION} <b>Help</b>\n\n"
        msg += f"{E_OUTLINE} <b>Outline VPN</b> – Instant keys for lightweight, reliable VPN access.\n"
        msg += f"{E_HIDDIFY} <b>Hiddify / V2Ray</b> – Vless configs for unlimited devices.\n"
        msg += f"{E_CAPCUT} <b>CapCut Pro</b> – 30 days plan (pay → screenshot)\n"
        msg += f"{E_ALIGHT} <b>Alight Motion</b> – Private 1 year (pay → screenshot)\n"
        msg += f"{E_CHATGPT} <b>ChatGPT</b> – 1 month account upgrade\n"
        msg += f"{E_GROK} <b>Grok</b> – Super 7 days (pay → screenshot)\n"
        msg += f"{E_YOUTUBE} <b>YouTube</b> – Premium Individual 1 month (pay → screenshot)\n"
        msg += f"{E_ZOOM} <b>Zoom</b> – 100p | 28 days (pay → screenshot)\n\n"
        msg += "Choose a product → Select plan → Pay → Send payment screenshot.\n\n"
        msg += "<b>Payment:</b> Transfer to the Wave Pay or KPay account shown. Then send a screenshot of the payment confirmation. Your order is verified automatically.\n\n"
        msg += "<b>Support:</b> Contact @Cutie_Pookie4k if you have questions."
        send_styled(m.chat.id, msg, contact_admin_kb())

@bot.callback_query_handler(func=lambda call: True)
def query_handler(call):
    try: bot.answer_callback_query(call.id)
    except: pass
    
    uid, cid, mid = call.from_user.id, call.message.chat.id, call.message.message_id
    data = call.data

    if data == "verify_join":
        if is_group_member(uid, force=True):
            send_styled(cid, "✅ <b>Verified!</b>\n\n" + f"{E_STORE} <b>Discover our products:</b>", get_main_menu(uid), mid)
        else:
            send_join_gate(cid, mid, not_joined_yet=True)
        return

    if not check_access(uid):
        send_join_gate(cid, mid)
        return

    _vkey = _visibility_key_for_callback(data)
    if _vkey and is_hidden(_vkey) and not data.startswith(("admin_", "tvis_", "astk_")):
        send_styled(cid, "⚠️ <b>This item is currently unavailable.</b>", get_main_menu(uid), mid)
        return

    if data.startswith("prod_") and data not in ["prod_out", "prod_hid"]:
        stock_map = {
            "prod_capcut": ["capcut"],
            "prod_alight": ["alight"],
            "prod_youtube": ["youtube"],
            "prod_zoom": ["zoom"],
            "prod_chatgpt": ["chatgpt_plus", "chatgpt_renew", "chatgpt_biz"],
            "prod_spotify": ["spotify_2", "spotify_3"],
            "prod_grok": ["grok_7", "grok_15"],
            "prod_gemini": ["gemini_pro", "gemini_veo"],
            "prod_gmail": ["gmail"],
            "prod_japan_tiktok": ["japan_tiktok"],
            "prod_facebook": ["facebook"],
            "prod_tgacc": [package["stock_key"] for package in TGACC_PACKAGES.values()]
        }
        if data in stock_map:
            keys = stock_map[data]
            db = load_db(STOCK_FILE)
            if all(len(db.get(k, [])) == 0 for k in keys):
                text = f"⚠️ <b>Out of Stock!</b>\nThis item is currently out of stock.\n\nPlease contact admin to purchase."
                send_styled(cid, text, contact_admin_kb("back_home"), mid)
                return

    if data == "back_home":
        send_styled(cid, f"{E_STORE} <b>Discover our products:</b>", get_main_menu(uid), mid)
        
    elif data == "out_of_stock":
        text = f"⚠️ <b>Out of Stock!</b>\nThis item is currently out of stock.\n\nPlease contact admin to purchase."
        send_styled(cid, text, contact_admin_kb("back_home"), mid)

    elif data == "prod_out":
        kb = {"inline_keyboard": [[{"text": "🇸🇬 Singapore", "callback_data": "srv_out_sg"}], [{"text": "🇯🇵 Japan", "callback_data": "srv_out_jp"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_OUTLINE} <b>Select Outline VPN Server:</b>", kb, mid)

    elif data == "prod_hid":
        kb = {"inline_keyboard": [[{"text": "🇸🇬 Singapore", "callback_data": "srv_hid_sg"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_HIDDIFY} <b>Select Hiddify Server:</b>", kb, mid)

    elif data == "prod_capcut":
        kb = {"inline_keyboard": [[{"text": "Pro | 30 Days | 6000 MMK", "callback_data": "buy_acc_capcut_6000"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_CAPCUT} <b>CapCut Pro:</b>", kb, mid)

    elif data == "prod_alight":
        kb = {"inline_keyboard": [[{"text": "Private - 1 Year | 5,000 MMK", "callback_data": "buy_acc_alight_5000"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_ALIGHT} <b>Alight Motion:</b>", kb, mid)

    elif data == "prod_chatgpt":
        kb = {"inline_keyboard": [
            [{"text": "Plus 1 Month | 20000 MMK", "callback_data": "buy_acc_chatgpt_plus_20000"}],
            [{"text": "Plus Renew 1 Month | 35000 MMK", "callback_data": "buy_acc_chatgpt_renew_35000"}],
            [{"text": "BUSINESS 1 Month | 25000 MMK", "callback_data": "buy_acc_chatgpt_biz_25000"}],
            [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        text = f"{E_CHATGPT} <b>Select a plan:</b>\n\n• <b>Plus & Plus Renew:</b> Private, Full Warranty.\n• <b>Business:</b> Private, 1 Time Replacement."
        send_styled(cid, text, kb, mid)
        
    elif data == "prod_spotify":
        kb = {"inline_keyboard": []}
        db = load_db(STOCK_FILE)
        text = f"{E_SPOTIFY} <b>Select a Spotify plan:</b>\n\n"
        for prod, duration, price, title in [("spotify_2", 60, 9000, "2 Months Individual"), ("spotify_3", 90, 13500, "3 Months Individual")]:
            stock = db.get(prod, [])
            if stock:
                acc = stock[0]
                ts = acc.get("timestamp", time.time())
                days_passed = int((time.time() - ts) / 86400)
                days_left = max(0, duration - days_passed)
                text += f"• <b>{title}</b>\n  {E_PRICE} {price:,} MMK • {E_DAYS} {days_left} days left\n\n"
                kb["inline_keyboard"].append([{"text": f"Buy {title} - {price:,} MMK", "callback_data": f"buy_acc_{prod}_{price}"}])
            else:
                text += f"• <b>{title}</b>\n  ❌ Out of Stock\n\n"
                kb["inline_keyboard"].append([{"text": f"{title} | Out of Stock", "callback_data": f"out_of_stock"}])
                
        kb["inline_keyboard"].append([{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}])
        send_styled(cid, text, kb, mid)

    elif data == "prod_gemini":
        kb = {"inline_keyboard": [
            [{"text": "Gemini Pro | 1 Year | 10,000 MMK", "callback_data": "buy_acc_gemini_pro_10000"}],
            [{"text": "Veo3 Ultra | 25K Credit | 16,000 MMK", "callback_data": "buy_acc_gemini_veo_16000"}],
            [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        send_styled(cid, f"{E_GEMINI} <b>Select Gemini Plan:</b>", kb, mid)

    elif data == "prod_zoom":
        kb = {"inline_keyboard": [[{"text": "100p | 28 Days | 8,000 MMK", "callback_data": "buy_acc_zoom_8000"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_ZOOM} <b>Zoom Premium:</b>", kb, mid)

    elif data == "prod_grok":
        kb = {"inline_keyboard": [[{"text": "Super 7 Days | 4,000 MMK", "callback_data": "buy_acc_grok_7_4000"}], [{"text": "Super 15 Days | 8,000 MMK", "callback_data": "buy_acc_grok_15_8000"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_GROK} <b>Grok Select Plan:</b>", kb, mid)

    elif data == "prod_youtube":
        kb = {"inline_keyboard": [[{"text": "Premium Individual 1 Month | 8,000 MMK", "callback_data": "buy_acc_youtube_8000"}], [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, f"{E_YOUTUBE} <b>YouTube Premium:</b>", kb, mid)

    elif data == "prod_gmail":
        kb = {"inline_keyboard": [
            [{"text": "Buy - 2000ks", "callback_data": "buy_acc_gmail_2000", "icon_custom_emoji_id": E_GMAIL_BUY_ID}],
            [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        send_styled(cid, f"{E_GMAIL} <b>Gmail:</b>\n\nSelect a purchase option.", kb, mid)

    elif data == "prod_japan_tiktok":
        kb = {"inline_keyboard": [
            [{"text": "Buy - 5000ks", "callback_data": "buy_acc_japan_tiktok_5000", "icon_custom_emoji_id": E_JAPAN_TIKTOK_BUY_ID}],
            [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        send_styled(cid, f"{E_JAPAN_TIKTOK} <b>Japan TikTok:</b>\n\nSelect a purchase option.", kb, mid)

    elif data == "prod_facebook":
        kb = {"inline_keyboard": [
            [{"text": "Buy - 2000ks", "callback_data": "buy_acc_facebook_2000", "icon_custom_emoji_id": E_GMAIL_BUY_ID}],
            [{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        send_styled(cid, f"{E_FACEBOOK} <b>Facebook:</b>\n\nSelect a purchase option.", kb, mid)

    elif data == "prod_tgacc":
        kb = {"inline_keyboard": []}
        for qty, package in TGACC_PACKAGES.items():
            stock_key = package["stock_key"]
            price = package["price"]
            if get_stock(stock_key):
                kb["inline_keyboard"].append([{
                    "text": f"{qty} Account - {price:,} MMK",
                    "callback_data": f"buy_tgacc_{qty}",
                    "icon_custom_emoji_id": E_TGACC_PLAN_ID
                }])
            else:
                kb["inline_keyboard"].append([{
                    "text": f"{qty} Account - Out of Stock",
                    "callback_data": "out_of_stock",
                    "icon_custom_emoji_id": E_TGACC_PLAN_ID
                }])
        kb["inline_keyboard"].append([{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}])
        send_styled(cid, f"{E_TGACC} <b>Telegram Account:</b>\n\nSelect an available package.", kb, mid)

    elif data.startswith("buy_tgacc_"):
        try:
            qty = int(data.split("_")[-1])
        except ValueError:
            return

        package = TGACC_PACKAGES.get(qty)
        if not package:
            return

        stock_key = package["stock_key"]
        total = package["price"]
        if not get_stock(stock_key):
            text = f"⚠️ <b>Out of Stock!</b>\nThe {qty} Account package is currently out of stock.\n\nPlease contact admin to purchase."
            send_styled(cid, text, contact_admin_kb("prod_tgacc"), mid)
            return

        oid = ''.join(random.choices(string.digits, k=5))
        pending = load_db(PENDING_FILE)
        pending[oid] = {
            "uid": uid,
            "product": stock_key,
            "total": total,
            "qty": 1,
            "tgacc_qty": qty,
            "gb": 0,
            "server": "none"
        }
        save_db(PENDING_FILE, pending)

        if try_auto_balance_checkout(oid, cid, mid):
            return

        text = f"{E_TGACC} <b>Telegram Account</b> - {qty} Account\n"
        text += f"{E_ORDER} Order ID: #{oid}\n"
        text += f"{E_PRICE} Total: <b>{total:,} MMK</b>\n\n"
        text += "Select Payment Method:"
        send_styled(cid, text, payment_method_keyboard(oid), mid)

    elif data == "admin_stock_btn" and is_admin(uid):
        prods = [
            (f"Outline {flag} {srv_name} {gb}GB", outline_stock_key(srv, gb), E_OUTLINE_ID)
            for srv, (flag, srv_name) in OUTLINE_SERVERS.items()
            for gb in OUTLINE_PLANS
        ] + [
            ("CapCut", "capcut", "5364339557712020484"), ("Alight Motion", "alight", E_ALIGHT_ID), 
            ("Gemini Pro", "gemini_pro", E_GEMINI_ID), ("Gemini Veo", "gemini_veo", E_GEMINI_ID), 
            ("Zoom", "zoom", E_ZOOM_ID), ("Grok 7D", "grok_7", E_GROK_ID), 
            ("Grok 15D", "grok_15", E_GROK_ID), ("YouTube", "youtube", E_YOUTUBE_ID),
            ("CGPT Plus", "chatgpt_plus", E_CHATGPT_ID), ("CGPT Renew", "chatgpt_renew", E_CHATGPT_ID),
            ("CGPT Biz", "chatgpt_biz", E_CHATGPT_ID), ("Spotify 2M", "spotify_2", E_SPOTIFY_ID),
            ("Spotify 3M", "spotify_3", E_SPOTIFY_ID), ("Gmail", "gmail", E_GMAIL_ID),
            ("Japan TikTok", "japan_tiktok", E_JAPAN_TIKTOK_ID), ("Facebook", "facebook", E_FACEBOOK_ID),
            ("3 Account", "tgacc_3", E_TGACC_ID),
            ("5 Account", "tgacc_5", E_TGACC_ID), ("10 Account", "tgacc_10", E_TGACC_ID),
            ("20 Account", "tgacc_20", E_TGACC_ID)
        ]
        kb = {"inline_keyboard": [[{"text": n, "callback_data": f"astk_{p}", "icon_custom_emoji_id": e}] for n, p, e in prods] + [[{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, "<b>Admin: Select product to add stock:</b>", kb, mid)

    elif data == "admin_vis_btn" and is_admin(uid):
        prods = [
            ("Outline", "out", E_OUTLINE_ID), ("Hiddify", "hid", E_HIDDIFY_ID), 
            ("CapCut", "capcut", "5364339557712020484"), ("Alight", "alight", E_ALIGHT_ID), 
            ("ChatGPT", "chatgpt", E_CHATGPT_ID), ("Spotify", "spotify", E_SPOTIFY_ID), 
            ("Grok", "grok", E_GROK_ID), ("Gemini", "gemini", E_GEMINI_ID), 
            ("YouTube", "youtube", E_YOUTUBE_ID), ("Zoom", "zoom", E_ZOOM_ID),
            ("Gmail", "gmail", E_GMAIL_ID), ("Japan TikTok", "japan_tiktok", E_JAPAN_TIKTOK_ID),
            ("Facebook", "facebook", E_FACEBOOK_ID), ("Telegram Account", "tgacc", E_TGACC_ID)
        ]
        kb = {"inline_keyboard": []}
        for n, p, e in prods:
            status = "🔴 Hidden" if is_hidden(p) else "🟢 Visible"
            kb["inline_keyboard"].append([{"text": f"{n} [{status}]", "callback_data": f"tvis_{p}", "icon_custom_emoji_id": e}])
        kb["inline_keyboard"].append([{"text": "Back", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}])
        send_styled(cid, f"{tg_emoji(E_HIDE_ID, '👁‍🗨')} <b>Manage Visibility:</b>\nClick to toggle Hide/Show", kb, mid)

    elif data.startswith("tvis_") and is_admin(uid):
        p = data.split("_", 1)[1]  # keep full key, e.g. japan_tiktok
        toggle_visibility(p)
        query_handler(types.CallbackQuery(id=call.id, from_user=call.from_user, data="admin_vis_btn", chat_instance=call.chat_instance, message=call.message, json_string=""))

    elif data.startswith("astk_") and is_admin(uid):
        p = data.split("_", 1)[1]
        if p.startswith("outline_"):
            product_name = PROD_INFO.get(p, (E_OUTLINE, p.upper(), ""))[1]
            plan_desc = PROD_INFO.get(p, (E_OUTLINE, "", ""))[2]
            sent = bot.send_message(
                cid,
                f"✍️ Send <b>{product_name} — {plan_desc}</b> Outline key(s):\n"
                f"<code>ss://...</code>\n\n"
                f"One key per line. You can send many keys in one message.",
                parse_mode="HTML"
            )
            bot.register_next_step_handler(sent, process_outline_stock, p)
        elif p.startswith("tgacc_"):
            package_info = PROD_INFO.get(p, (E_TGACC, "Telegram Account", p.replace("tgacc_", "") + " Account"))
            package_name = package_info[2]
            sent = bot.send_message(
                cid,
                f"📎 Send the <b>{package_name}</b> account file as a <b>Document/File</b> (not text or photo):",
                parse_mode="HTML"
            )
            bot.register_next_step_handler(sent, process_stock_file, p)
        elif p in ["gmail", "japan_tiktok"]:
            product_name = PROD_INFO[p][1]
            sent = bot.send_message(
                cid,
                f"✍️ Send <b>{product_name}</b> stock in this format:\n<code>Email:Password</code>\n\nYou can also send Email and Password on separate lines.",
                parse_mode="HTML"
            )
            bot.register_next_step_handler(sent, process_stock, p)
        elif p == "facebook":
            sent = bot.send_message(
                cid,
                "✍️ Send <b>Facebook</b> stock in this format:\n<code>Phone:Password</code>\n\nYou can also send Phone and Password on separate lines.",
                parse_mode="HTML"
            )
            bot.register_next_step_handler(sent, process_stock, p)
        else:
            sent = bot.send_message(
                cid,
                f"✍️ Send account details for <b>{p.upper()}</b>\n(Email and Password will be auto-formatted beautifully):",
                parse_mode="HTML"
            )
            bot.register_next_step_handler(sent, process_stock, p)

    elif data.startswith("srv_"):
        parts = data.split("_")
        prod_type = parts[1]
        server = parts[2]

        if prod_type == "out":
            if server not in OUTLINE_SERVERS:
                return
            flag, srv_name = OUTLINE_SERVERS[server]
            text = f"{E_OUTLINE} <b>Outline VPN - {flag} {srv_name}</b>\n\nSelect a plan:"
            rows = []
            for gb, price in OUTLINE_PLANS.items():
                stock_count = len(get_stock(outline_stock_key(server, gb)))
                if stock_count:
                    rows.append([{"text": f"{gb} GB | {price:,} MMK | 1 Month (Stock: {stock_count})",
                                  "callback_data": f"plan_out_{server}_{gb}"}])
                else:
                    rows.append([{"text": f"{gb} GB | {price:,} MMK | 1 Month | Out of Stock",
                                  "callback_data": "out_of_stock"}])
            rows.append([{"text": "Back", "callback_data": "prod_out", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}])
            send_styled(cid, text, {"inline_keyboard": rows}, mid)
            return

        if prod_type != "hid" or server != "sg":
            return
        text = f"{E_HIDDIFY} <b>Hiddify / V2Ray - 🇸🇬 Singapore</b>\n\nSelect a plan:"
        kb = {"inline_keyboard": [
            [{"text": "50 GB | 1,500 MMK | 1 Month", "callback_data": f"plan_{prod_type}_{server}_50"}],
            [{"text": "100 GB | 3,000 MMK | 1 Month", "callback_data": f"plan_{prod_type}_{server}_100"}],
            [{"text": "150 GB | 4,000 MMK | 1 Month", "callback_data": f"plan_{prod_type}_{server}_150"}],
            [{"text": "200 GB | 5,000 MMK | 1 Month", "callback_data": f"plan_{prod_type}_{server}_200"}],
            [{"text": "Back", "callback_data": "prod_hid", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]
        ]}
        send_styled(cid, text, kb, mid)

    elif data.startswith("plan_"):
        parts = data.split("_")
        prod_type = parts[1]
        server = parts[2]
        gb_val = int(parts[3])
        if prod_type == "out" and (server not in OUTLINE_SERVERS or gb_val not in OUTLINE_PLANS):
            return
        if prod_type == "hid" and gb_val not in (50, 100, 150, 200):
            return
        if prod_type not in ("out", "hid"):
            return
        sent = bot.send_message(cid, "✍️ <b>Please type the quantity you want to buy (e.g., 5):</b>", parse_mode="HTML")
        bot.register_next_step_handler(sent, process_vpn_qty, prod_type, server, gb_val)

    elif data.startswith("buy_acc_"):
        stripped = data[8:]
        last_us_idx = stripped.rfind('_')
        prod = stripped[:last_us_idx]
        price = int(stripped[last_us_idx+1:])
        
        if not get_stock(prod):
            text = f"⚠️ <b>Out of Stock!</b>\nThis item is currently out of stock.\n\nPlease contact admin to purchase."
            send_styled(cid, text, contact_admin_kb("back_home"), mid)
            return

        oid = ''.join(random.choices(string.digits, k=5))
        pending = load_db(PENDING_FILE)
        pending[oid] = {"uid": uid, "product": prod, "total": price, "qty": 1, "gb": 0, "server": "none"}
        save_db(PENDING_FILE, pending)

        if try_auto_balance_checkout(oid, cid, mid):
            return
        
        kb = payment_method_keyboard(oid)
        
        icon = PROD_INFO.get(prod, (E_STORE, "Product", ""))[0]
        prod_name = PROD_INFO.get(prod, (E_STORE, prod.replace('_', ' ').title(), ""))[1]
        plan_desc = PROD_INFO.get(prod, (E_STORE, "", ""))[2]
        
        summary = f"{tg_emoji('4960766907113276588', '📦')} <b>Order Summary</b>\n\n"
        if plan_desc:
            summary += f"{icon} {prod_name} - {plan_desc}\n"
        else:
            summary += f"{icon} {prod_name}\n"
        summary += f"{tg_emoji('5823347218056221496', '📦')} Quantity: 1\n"
        summary += f"{E_PRICE} Total: <b>{price:,} MMK</b>\n"
        summary += f"{tg_emoji('5841276284155467413', '🆔')} Order ID: #{oid}\n\n"
        summary += f"Select Payment Method:"
        
        send_styled(cid, summary, kb, mid)

    elif data.startswith("pay_"):
        parts = data.split("_")
        method = parts[1]
        oid = parts[-1]
        
        pending = load_db(PENDING_FILE)
        if oid not in pending: return
        order = pending[oid]
        prod_type = order['product']
        total = order['total']

        payment_method = PAYMENT_METHODS.get(method)
        if not payment_method:
            return
        bank_logo, bank_name, _, _ = payment_method
        order["payment_method"] = bank_name
        pending[oid] = order
        save_db(PENDING_FILE, pending)

        if prod_type == "hid": 
            icon, prod_name, plan_desc = E_HIDDIFY, "Hiddify / V2Ray", f"{order['gb']} GB | 1 Month"
        else:
            info = PROD_INFO.get(prod_type, (E_STORE, prod_type.replace('_', ' ').title(), ""))
            icon, prod_name, plan_desc = info[0], info[1], info[2]
            
        summary = f"{icon} {order['qty']}x {prod_name}"
        if plan_desc:
            summary += f" - {plan_desc}"
        summary += f"\n{E_PRICE} Price: <b>{total:,} MMK</b>\n"
        summary += f"{tg_emoji('5841276284155467413', '🆔')} Order ID: #{oid}\n\n"
        summary += f"{bank_logo} <b>{bank_name}</b> payment selected.\n\n"
        summary += payment_details_text()
        
        kb = {"inline_keyboard": [[{"text": "Cancel Order", "callback_data": "back_home", "icon_custom_emoji_id": E_BACK_ID, "style": "danger"}]]}
        send_styled(cid, summary, kb, mid)

    elif data.startswith("approve_"):
        if not is_admin(uid):
            return
        bot.edit_message_reply_markup(cid, mid, reply_markup=None)
        oid = call.data.split("_")[1]
        pending = load_db(PENDING_FILE)
        if oid not in pending:
            try:
                bot.edit_message_caption(f"✅ <b>Order #{oid} already processed by another admin.</b>", cid, mid, parse_mode="HTML")
            except Exception:
                pass
            return
        
        order = pending[oid]
        bot.edit_message_caption(f"⌛ <b>Processing Order #{oid}...</b>", cid, mid, parse_mode="HTML")
        
        prod_type = order.get('product')
        tz = pytz.timezone('Asia/Yangon')
        date_str = datetime.now(tz).strftime('%Y-%m-%d')
        
        if isinstance(prod_type, str) and prod_type.startswith("outline_"):
            delivered, detail = deliver_outline_stock(oid, order, "Order confirmed!")
            if not delivered:
                notify_admins( f"❌ <b>OUT OF STOCK!</b>\nCannot deliver Outline key for Order #{oid}. Add stock, then press Approve again.", parse_mode="HTML")
                retry_markup = {"inline_keyboard": [[
                    {"text": "Approve", "callback_data": f"approve_{oid}", "icon_custom_emoji_id": E_VERIFIED_ID, "style": "success"},
                    {"text": "Reject", "callback_data": f"reject_{oid}", "icon_custom_emoji_id": E_VERIFIED_ID, "style": "danger"}
                ]]}
                bot.edit_message_caption(f"❌ <b>FAILED:</b> Out of Stock for Order #{oid}. Add stock and approve again.", cid, mid, parse_mode="HTML", reply_markup=json.dumps(retry_markup))
                return
            bot.send_message(order['uid'], f"{tg_emoji('5206607081334906820', '✅')} <b>Payment Verified!</b>\nPlease check the above message for your keys.", parse_mode="HTML")
            bot.edit_message_caption(f"{tg_emoji('5206607081334906820', '✅')} <b>DELIVERED:</b> Order #{oid}\nOutline keys sent.", cid, mid, parse_mode="HTML")
            update_order_history(order['uid'], oid, "confirmed")
            post_purchase_to_group(order, order.get('payment_method', 'Screenshot'))
            del pending[oid]

        elif prod_type == "hid":
            srv_key = f"{prod_type}_{order.get('server', 'sg')}"
            links = generate_3xui_keys(30, order['gb'], order['uid'], order['qty'])
            if len(links) == order['qty']:
                links_text = "\n\n".join([f"{E_LINK} Link {i+1}:\n<code>{l}</code>" for i, l in enumerate(links)])
                success_msg = f"{tg_emoji('5206607081334906820', '✅')} <b>Order confirmed!</b>\n\nHere are your Hiddify/V2Ray links:\n\n{links_text}\n\n{E_BULB} <b>How to use:</b>\n1. Copy link.\n2. Open Hiddify App.\n3. Click {E_PLUS} and Add from Clipboard."
                bot.send_message(order['uid'], success_msg, parse_mode="HTML")
                bot.send_message(order['uid'], f"{tg_emoji('5206607081334906820', '✅')} <b>Payment Verified!</b>\nPlease check the above message for your links.", parse_mode="HTML")
                bot.edit_message_caption(f"{tg_emoji('5206607081334906820', '✅')} <b>DELIVERED:</b> Order #{oid}\nHiddify keys sent.", cid, mid, parse_mode="HTML")
                add_server_usage(srv_key, order['gb'] * order['qty'])
                update_order_history(order['uid'], oid, "confirmed")
                post_purchase_to_group(order, order.get('payment_method', 'Screenshot'))
                del pending[oid]
            else:
                notify_admins( f"⚠️ Error: API failed for Order #{oid}.")

        elif isinstance(prod_type, str) and prod_type.startswith("tgacc_"):
            acc = pop_stock(prod_type)
            package_info = PROD_INFO.get(
                prod_type,
                (E_TGACC, "Telegram Account", f"{order.get('tgacc_qty', '')} Account")
            )
            package_name = package_info[2]
            if not acc or "file_id" not in acc:
                notify_admins( f"❌ <b>OUT OF STOCK!</b>\nCannot deliver {package_name} for Order #{oid}. Please manually send to user <code>{order['uid']}</code>.", parse_mode="HTML")
                bot.edit_message_caption(f"❌ <b>FAILED:</b> Out of Stock for Order #{oid}.", cid, mid, parse_mode="HTML")
                return

            doc_caption = f"{tg_emoji(E_VERIFIED_ID, '✅')} <b>Order confirmed!</b>\n\n"
            doc_caption += f"{E_TGACC} <b>Telegram Account - {package_name}</b>\n"
            doc_caption += f"{tg_emoji('5841276284155467413', '🆔')} Order ID: #{oid}\n\n"
            doc_caption += f"Your account file is attached above.\n⚠️ <b>Do not share this file with anyone.</b>"

            bot.send_document(order['uid'], acc['file_id'], caption=doc_caption, parse_mode="HTML")
            bot.send_message(order['uid'], f"{tg_emoji(E_VERIFIED_ID, '✅')} <b>Payment Verified!</b>\nPlease check the above file for your {package_name}.", parse_mode="HTML")
            bot.edit_message_caption(f"{tg_emoji(E_VERIFIED_ID, '✅')} <b>DELIVERED:</b> Order #{oid}\nTelegram Account {package_name} file sent.", cid, mid, parse_mode="HTML")
            update_order_history(order['uid'], oid, "confirmed")
            post_purchase_to_group(order, order.get('payment_method', 'Screenshot'))
            del pending[oid]

        else:
            acc = pop_stock(prod_type)
            if not acc:
                notify_admins( f"❌ <b>OUT OF STOCK!</b>\nCannot deliver {prod_type} for Order #{oid}. Please manually send to user <code>{order['uid']}</code>.", parse_mode="HTML")
                bot.edit_message_caption(f"❌ <b>FAILED:</b> Out of Stock for Order #{oid}.", cid, mid, parse_mode="HTML")
                return
            
            info = PROD_INFO.get(prod_type, (E_STORE, prod_type.replace('_', ' ').title(), ""))
            icon, prod_name, plan_desc = info[0], info[1], info[2]
            
            if prod_type == "facebook":
                acc_formatted = format_phone_acc_details(acc['data'])
            else:
                acc_formatted = format_acc_details(acc['data'])
            text = f"{tg_emoji('5206607081334906820', '✅')} <b>Order confirmed!</b>\n\n"
            text += f"{icon} <b>{prod_name} — {plan_desc}</b>\n"
            text += f"{tg_emoji('5841276284155467413', '🆔')} Order ID: #{oid}\n\n"
            text += f"<b>Your account:</b>\n{acc_formatted}\n\n"
            
            markup = {"inline_keyboard": []}

            if prod_type == "capcut":
                text += f"<b>Instructions:</b>\n• Sign in to CapCut with Email & Password.\n• Allowed: 2/3 Devices 📱\n• ⚠️ <b>Do NOT change Password</b>"
            elif prod_type == "alight":
                text += f"<b>Instructions:</b>\n• Open Alight Motion ➔ Sign in.\n• Choose 'Sign in with email' & enter the Email.\n• Open Inbox via button below for the login link."
                email_match = re.search(r'[\w\.-]+@[\w\.-]+', acc['data'])
                if email_match:
                    markup["inline_keyboard"].append([{"text": "Mail Access 📥", "url": f"https://generator.email/{email_match.group(0)}"}])
            elif "spotify" in prod_type:
                text += f"<b>Instructions:</b>\n• Open Spotify App.\n• Sign in with the credentials above.\n• ⚠️ Keep credentials private. Do not change password."
            elif "chatgpt" in prod_type:
                text += f"<b>Instructions:</b>\n• Go to chatgpt.com or use the App.\n• Login using the provided details.\n• ⚠️ Do not change any settings."
            elif "grok" in prod_type:
                text += f"<b>Instructions:</b>\n• Sign in with the credentials above.\n• ⚠️ <b>Do NOT change Mail & Password</b>."
            else:
                text += f"<b>Instructions:</b>\n• Sign in with the credentials above.\n• Use within agreed terms."

            markup["inline_keyboard"].append([{"text": "Contact Admin (if problem)", "url": "https://t.me/Cutie_Pookie4k", "icon_custom_emoji_id": "5458603043203327669"}])
            
            bot.send_message(order['uid'], text, reply_markup=json.dumps(markup), parse_mode="HTML")
            bot.send_message(order['uid'], f"{tg_emoji('5206607081334906820', '✅')} <b>Payment Verified!</b>\nPlease check the above message for your account details.", parse_mode="HTML")
            
            bot.edit_message_caption(f"{tg_emoji('5206607081334906820', '✅')} <b>DELIVERED:</b> Order #{oid}\n{prod_name} details sent.", cid, mid, parse_mode="HTML")
            update_order_history(order['uid'], oid, "confirmed")
            post_purchase_to_group(order, order.get('payment_method', 'Screenshot'))
            del pending[oid]

        save_db(PENDING_FILE, pending)

    elif data.startswith("reject_") or data.startswith("rjw_"):
        if not is_admin(uid):
            return
        bot.edit_message_reply_markup(cid, mid, reply_markup=None)
        if data.startswith("reject_"):
            oid = data.split("_")[1]
            pending = load_db(PENDING_FILE)
            if oid in pending:
                uid_to_notify = pending[oid]['uid']
                del pending[oid]
                save_db(PENDING_FILE, pending)
                bot.send_message(uid_to_notify, "❌ <b>Payment Rejected</b>\n\nYour payment slip was invalid or incomplete. Please contact the admin for support.", parse_mode="HTML")
                update_order_history(uid_to_notify, oid, "cancelled")
        else:
            uid_to_notify = data.split("_")[1]
            bot.send_message(uid_to_notify, "❌ <b>Payment Rejected</b>\n\nYour web order payment slip was invalid or incomplete. Please contact the admin for support.", parse_mode="HTML")
        
        caption = call.message.caption or ""
        new_caption = caption + "\n\n❌ <b>ORDER REJECTED</b>"
        bot.edit_message_caption(new_caption, cid, mid, parse_mode="HTML")

def process_vpn_qty(message, prod_type, server, gb_val):
    if not check_access(message.from_user.id):
        send_join_gate(message.chat.id)
        return
    try:
        qty_str = message.text.strip()
        if not qty_str.isdigit():
            sent = bot.send_message(message.chat.id, "⚠️ Invalid input. Enter a number:", parse_mode="HTML")
            bot.register_next_step_handler(sent, process_vpn_qty, prod_type, server, gb_val)
            return

        qty = int(qty_str)
        if qty <= 0: raise ValueError
        uid = message.from_user.id

        if prod_type == "out":
            if server not in OUTLINE_SERVERS or gb_val not in OUTLINE_PLANS:
                bot.send_message(message.chat.id, "⚠️ Invalid plan.", parse_mode="HTML")
                return
            stock_key = outline_stock_key(server, gb_val)
            available = len(get_stock(stock_key))
            if available < qty:
                bot.send_message(message.chat.id, f"⚠️ <b>Out of Stock!</b>\nOnly {available} key(s) available for this plan. Please choose a smaller quantity or contact admin.", parse_mode="HTML")
                return
            total = OUTLINE_PLANS[gb_val] * qty
            product = stock_key
        else:
            srv_key = f"{prod_type}_{server}"
            current_usage = get_server_usage(srv_key)
            if (current_usage + (gb_val * qty)) > MAX_LIMIT_GB:
                remaining = MAX_LIMIT_GB - current_usage
                bot.send_message(message.chat.id, f"⚠️ <b>Out of Stock!</b>\nServer limit reached. Remaining: {remaining} GB.", parse_mode="HTML")
                return
            prices = {50: 1500, 100: 3000, 150: 4000, 200: 5000}
            total = prices[gb_val] * qty
            product = prod_type

        oid = ''.join(random.choices(string.digits, k=5))
        pending = load_db(PENDING_FILE)
        while oid in pending:
            oid = ''.join(random.choices(string.digits, k=5))
        pending[oid] = {"uid": uid, "product": product, "server": server, "gb": gb_val, "qty": qty, "total": total}
        save_db(PENDING_FILE, pending)

        if try_auto_balance_checkout(oid, message.chat.id):
            return

        kb = payment_method_keyboard(oid)
        if prod_type == "out":
            icon, prod_name, plan_desc = PROD_INFO[product]
            summary_line = f"{icon} {prod_name} - {plan_desc}"
        else:
            summary_line = f"{E_HIDDIFY} Hiddify / V2Ray - {gb_val} GB | 1 Month"

        summary = f"{tg_emoji('4960766907113276588', '📦')} <b>Order Summary</b>\n\n"
        summary += f"{summary_line}\n"
        summary += f"{tg_emoji('5823347218056221496', '📦')} Quantity: {qty}\n"
        summary += f"{E_PRICE} Total: <b>{total:,} MMK</b>\n"
        summary += f"{tg_emoji('5841276284155467413', '🆔')} Order ID: #{oid}\n\n"
        summary += f"Select Payment Method:"

        send_styled(message.chat.id, summary, kb)
    except Exception:
        bot.send_message(message.chat.id, "⚠️ Invalid quantity.", parse_mode="HTML")

def process_outline_stock(m, p):
    if not is_admin(m.from_user.id):
        return
    lines = [line.strip() for line in (m.text or "").splitlines() if line.strip()]
    keys = [line for line in lines if line.startswith("ss://")]
    invalid = len(lines) - len(keys)
    if not keys:
        sent = bot.reply_to(m, "⚠️ No valid Outline key found. Send key(s) starting with <code>ss://</code>, one per line:", parse_mode="HTML")
        bot.register_next_step_handler(sent, process_outline_stock, p)
        return
    db = load_db(STOCK_FILE)
    if p not in db: db[p] = []
    for key in keys:
        db[p].append({"data": key, "timestamp": time.time()})
    save_db(STOCK_FILE, db)
    product_name = PROD_INFO.get(p, (E_OUTLINE, p.upper(), ""))[1]
    plan_desc = PROD_INFO.get(p, (E_OUTLINE, "", ""))[2]
    reply = f"✅ Added <b>{len(keys)}</b> Outline key(s) to <b>{product_name} — {plan_desc}</b>.\nTotal Available: {len(db[p])}"
    if invalid:
        reply += f"\n⚠️ Skipped {invalid} line(s) that did not start with ss://"
    bot.reply_to(m, reply, parse_mode="HTML")

def process_stock(m, p):
    if not is_admin(m.from_user.id):
        return
    db = load_db(STOCK_FILE)
    if p not in db: db[p] = []
    
    db[p].append({
        "data": m.text,
        "timestamp": time.time()
    })
    
    save_db(STOCK_FILE, db)
    product_name = PROD_INFO.get(p, (E_STORE, p.upper(), ""))[1]
    bot.reply_to(m, f"✅ Stock successfully added to <b>{product_name}</b>.\nTotal Available: {len(db[p])}", parse_mode="HTML")

def process_stock_file(m, p):
    if not is_admin(m.from_user.id):
        return
    if m.content_type != 'document':
        sent = bot.reply_to(m, "⚠️ Please send the account as a <b>File/Document</b> (not text or photo). Try again:", parse_mode="HTML")
        bot.register_next_step_handler(sent, process_stock_file, p)
        return

    db = load_db(STOCK_FILE)
    if p not in db: db[p] = []

    db[p].append({
        "file_id": m.document.file_id,
        "file_name": m.document.file_name,
        "timestamp": time.time()
    })

    save_db(STOCK_FILE, db)
    package_name = PROD_INFO.get(p, (E_TGACC, p.upper(), ""))[2] or p.upper()
    bot.reply_to(m, f"✅ Stock file successfully added to <b>{package_name}</b>.\nTotal Available: {len(db[p])}", parse_mode="HTML")

@bot.message_handler(content_types=['photo'])
def handle_payment_slip(message):
    uid = message.from_user.id
    if not check_access(uid): return
    
    pending = load_db(PENDING_FILE)
    user_orders = [oid for oid, val in pending.items() if val.get('uid') == uid]
    if not user_orders:
        return 
        
    order_id = user_orders[-1]
    
    for old_oid in user_orders[:-1]:
        del pending[old_oid]
    save_db(PENDING_FILE, pending)

    order = pending[order_id]
    prod_type = order.get('product', '')

    if prod_type == "balance_topup":
        markup = {"inline_keyboard": []}
    else:
        markup = {"inline_keyboard": [[
            {"text": "Approve", "callback_data": f"approve_{order_id}", "icon_custom_emoji_id": E_VERIFIED_ID, "style": "success"},
            {"text": "Reject", "callback_data": f"reject_{order_id}", "icon_custom_emoji_id": E_VERIFIED_ID, "style": "danger"}
        ]]}
    
    if prod_type == "balance_topup":
        prod_desc = "Balance Top-up"
    elif isinstance(prod_type, str) and prod_type.startswith("outline_"):
        product_info = PROD_INFO.get(prod_type, (E_OUTLINE, "Outline VPN", ""))
        prod_desc = f"{product_info[1]} - {product_info[2]}"
    elif prod_type == "hid":
        prod_desc = f"Hiddify {outline_server_label(order.get('server'))} {order.get('gb', 0)}GB 1mo"
    else:
        product_info = PROD_INFO.get(prod_type, ("", prod_type.title(), ""))
        prod_desc = product_info[1]
        if product_info[2]:
            prod_desc += f" - {product_info[2]}"
        if 'total' in order:
            prod_desc += f" {order['total']:,} MMK"

    username = order.get('username') or message.from_user.username or message.from_user.first_name or "No username"
    username_display = f"@{username}" if message.from_user.username else username
    payment_method = order.get('payment_method', 'Not selected')

    caption = f"{tg_emoji('5458603043203327669', '🔔')} <b>New Payment Slip!</b>\n\n"
    caption += f"{tg_emoji('5258011929993026890', '👤')} Username: <b>{username_display}</b>\n"
    caption += f"{E_BALANCE_USER} User ID: <code>{uid}</code>\n"
    caption += f"{tg_emoji('5409048419211682843', '💰')} Total: {order['total']:,} MMK\n"
    caption += f"{E_KPAY} Payment Method: <b>{payment_method}</b>\n"
    caption += f"{tg_emoji('4960766907113276588', '📦')} Product: {prod_desc} (Qty: {order['qty']})"
    if prod_type == "balance_topup":
        caption += f"\n\n{E_TOPUP} <b>Balance top-up:</b> Use <code>/add {uid} {order['total']}</code> after verifying this payment."

    for _admin_id in ADMIN_IDS:
        try:
            send_photo_with_raw_keyboard(_admin_id, message.photo[-1].file_id, caption, markup)
        except Exception as error:
            print(f"[admin] payment slip to {_admin_id} failed: {error}")
    bot.reply_to(message, "⏳ <b>Verifying your receipt...</b>\nPlease wait a moment while the admin checks your payment.", parse_mode="HTML")
    
    tz = pytz.timezone('Asia/Yangon')
    date_str = datetime.now(tz).strftime('%Y-%m-%d')
    add_order_history(uid, order_id, prod_desc, "pending", date_str)

# --- Resilient Bot Polling ---
# A temporary network delay to api.telegram.org must not stop the bot.
POLLING_TIMEOUT = 60
LONG_POLLING_TIMEOUT = 30
RECONNECT_DELAY_SECONDS = 5

if __name__ == "__main__":
    print(f"[data] balances/history/stock folder: {DATA_DIR}")
    if not _group_configured():
        print("[group] WARNING: fill GROUP_USERNAME and GROUP_CHAT_ID, and add the bot to the group as admin")
    while True:
        try:
            bot.infinity_polling(
                timeout=POLLING_TIMEOUT,
                long_polling_timeout=LONG_POLLING_TIMEOUT,
                skip_pending=False
            )
        except requests.exceptions.RequestException as error:
            print(f"Temporary Telegram connection error: {error}")
            print(f"Retrying in {RECONNECT_DELAY_SECONDS} seconds...")
            time.sleep(RECONNECT_DELAY_SECONDS)
        except Exception as error:
            print(f"Unexpected bot polling error: {error}")
            traceback.print_exc()
            print(f"Retrying in {RECONNECT_DELAY_SECONDS} seconds...")
            time.sleep(RECONNECT_DELAY_SECONDS)