import os
import json
from motor.motor_asyncio import AsyncIOMotorClient

MONGO_URI = os.environ.get("MONGO_URI", "")
DB_NAME = os.environ.get("DB_NAME", "LinkProviderBot")

client = AsyncIOMotorClient(MONGO_URI)
db = client[DB_NAME]

users_col = db["users"]
admins_col = db["admins"]
channels_col = db["channels"]
fsub_col = db["fsub_channels"]
settings_col = db["settings"]
requests_col = db["join_requests"]

# --- USERS ---
async def add_user(user_id: int):
    await users_col.update_one({"_id": user_id}, {"$setOnInsert": {"_id": user_id}}, upsert=True)

async def get_all_users():
    return [doc["_id"] async for doc in users_col.find({})]

# --- ADMINS & PERMISSIONS ---
async def add_admin(user_id: int, perms: list):
    await admins_col.update_one({"_id": user_id}, {"$set": {"perms": perms}}, upsert=True)

async def remove_admin(user_id: int):
    return await admins_col.delete_one({"_id": user_id})

async def get_admin(user_id: int):
    return await admins_col.find_one({"_id": user_id})

# --- FORCE SUB ---
async def add_fsub(chat_id: int, title: str, invite_link: str, is_request: bool = True):
    await fsub_col.update_one(
        {"_id": chat_id},
        {"$set": {"title": title, "link": invite_link, "is_request": is_request}},
        upsert=True
    )

async def get_fsubs():
    return [doc async for doc in fsub_col.find({})]

async def get_fsub_channels():
    channels = []
    async for doc in fsub_col.find({}):
        try:
            channels.append(int(doc["_id"]))
        except (KeyError, ValueError, TypeError):
            continue
    return channels

async def remove_fsub(chat_id: int):
    return await fsub_col.delete_one({"_id": int(chat_id)})

async def save_join_request(chat_id: int, user_id: int):
    await requests_col.update_one(
        
        {"chat_id": chat_id, "user_id": user_id},
        {"$set": {"chat_id": chat_id, "user_id": user_id}},
        upsert=True
    )

async def has_join_request(chat_id: int, user_id: int) -> bool:
    doc = await requests_col.find_one({"chat_id": chat_id, "user_id": user_id})
    return bool(doc)

# --- CHANNELS & LINKS ---
async def save_channel(slug: str, chat_id: int, title: str, pfp_file_id: str = None, is_req: bool = True):
    await channels_col.update_one(
        {"_id": slug},
        {"$set": {"chat_id": chat_id, "title": title, "pfp": pfp_file_id, "is_req": is_req}},
        upsert=True
    )

async def get_channel(slug: str):
    return await channels_col.find_one({"_id": slug})

# --- SETTINGS (Customization) ---
async def get_setting(key: str, default=None):
    doc = await settings_col.find_one({"_id": key})
    return doc["value"] if doc else default

async def set_setting(key: str, value):
    await settings_col.update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)

# --- BACKUP & RESTORE ---
async def export_backup():
    data = {
        "users": [d async for d in users_col.find({})],
        "admins": [d async for d in admins_col.find({})],
        "channels": [d async for d in channels_col.find({})],
        "fsub": [d async for d in fsub_col.find({})],
        "settings": [d async for d in settings_col.find({})],
    }
    return json.dumps(data, indent=2)

async def import_backup(json_str: str):
    data = json.loads(json_str)
    for col, key in [
        (users_col, "users"), (admins_col, "admins"),
        (channels_col, "channels"), (fsub_col, "fsub"), (settings_col, "settings")
    ]:
        if key in data and data[key]:
            await col.delete_many({})
            await col.insert_many(data[key])
