import os
import asyncio

try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from flask import Flask
from pyrogram import Client, filters, enums, raw
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery,
)
from pyrogram.errors import UserNotParticipant, FloodWait, PeerIdInvalid, ChannelPrivate

import database as db

API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
PORT = int(os.environ.get("PORT", 8080))

client_kwargs = dict(
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
)
if SESSION_STRING:
    app = Client("LinkBot", session_string=SESSION_STRING, **client_kwargs)
else:
    app = Client("LinkBot", in_memory=True, **client_kwargs)

# Keep-Alive Web Server for Render Free Tier
web = Flask(__name__)


@web.route("/")
def home():
    return "Bot is Running 24/7!"


def run_web():
    web.run(host="0.0.0.0", port=PORT)


# Broadcast State
broadcast_state = {"active": False, "paused": False, "cancelled": False}

ALLOWED_FSUB_STATUSES = {
    enums.ChatMemberStatus.OWNER,
    enums.ChatMemberStatus.ADMINISTRATOR,
    enums.ChatMemberStatus.MEMBER,
    enums.ChatMemberStatus.RESTRICTED,
}


# --- PERMISSION CHECKER ---
async def has_perm(user_id: int, perm: str) -> bool:
    if user_id == OWNER_ID:
        return True
    admin = await db.get_admin(user_id)
    if not admin:
        return False
    perms = admin.get("perms", [])
    return perm in perms or "all" in perms


# --- PEER / FORCE SUB HELPERS ---
def _to_channel_raw_id(chat_id: int) -> int | None:
    s = str(chat_id)
    if s.startswith("-100") and len(s) > 4:
        try:
            return int(s[4:])
        except ValueError:
            return None
    return None


async def warm_peer(client: Client, chat_id: int) -> bool:
    chat_id = int(chat_id)
    try:
        await client.resolve_peer(chat_id)
        return True
    except Exception:
        pass

    try:
        await client.get_chat(chat_id)
        return True
    except Exception:
        pass

    raw_id = _to_channel_raw_id(chat_id)
    if raw_id is not None:
        try:
            await client.invoke(
                raw.functions.channels.GetChannels(
                    id=[raw.types.InputChannel(channel_id=raw_id, access_hash=0)]
                )
            )
            await client.resolve_peer(chat_id)
            return True
        except Exception as e:
            print(f"[PEER WARM ERR] {chat_id}: {e}")
    return False


async def check_fsub(client: Client, user_id: int):
    fsubs = await db.get_fsubs()
    not_joined = []

    for ch in fsubs:
        raw_cid = ch.get("_id", ch.get("chat_id"))
        if raw_cid is None:
            continue
        chat_id = int(raw_cid)
        is_request = bool(ch.get("is_request"))
        joined = False

        if is_request and await db.has_join_request(chat_id, user_id):
            joined = True

        if not joined:
            try:
                member = await client.get_chat_member(chat_id, user_id)
                if member.status in ALLOWED_FSUB_STATUSES:
                    joined = True
            except UserNotParticipant:
                joined = False
            except Exception as e:
                err_text = str(e).upper()
                print(f"[FSUB CHECK ERR] {chat_id} user={user_id}: {e}")
                if "PEER_ID_INVALID" in err_text or "PEER ID INVALID" in err_text:
                    if await warm_peer(client, chat_id):
                        try:
                            member = await client.get_chat_member(chat_id, user_id)
                            if member.status in ALLOWED_FSUB_STATUSES:
                                joined = True
                        except UserNotParticipant:
                            joined = False
                        except Exception:
                            joined = False
                else:
                    joined = False

        if not joined:
            not_joined.append(ch)

    return not_joined


# --- TRACK JOIN REQUESTS ---
@app.on_chat_join_request()
async def on_join_req(client: Client, req):
    if req.chat and req.from_user:
        await db.save_join_request(int(req.chat.id), int(req.from_user.id))


# --- START & DEEP-LINK HANDLER ---
async def run_start_flow(
    client: Client,
    chat_id_target: int,
    user_id: int,
    payload: str | None,
    reply_to: Message | None = None,
):
    await db.add_user(user_id)

    not_joined = await check_fsub(client, user_id)
    if not_joined:
        buttons = [
            [InlineKeyboardButton(f"📢 Join {ch['title']}", url=ch["link"])]
            for ch in not_joined
        ]
        cb_data = f"check_{payload}" if payload else "check_start"
        buttons.append([InlineKeyboardButton("✅ Joined / Try Again", callback_data=cb_data)])
        text = "**⚠️ Pehle niche diye gaye sabhi channels join/request karein, uske baad hi aapko link milegi!**"
        markup = InlineKeyboardMarkup(buttons)
        if reply_to:
            return await reply_to.reply_text(text, reply_markup=markup)
        return await client.send_message(chat_id_target, text, reply_markup=markup)

    if payload:
        await send_channel_link(client, chat_id_target, payload, reply_to=reply_to)
        return

    start_msg = await db.get_setting(
        "start_msg",
        "👋 **Jaldi bol kya kaam hai!**\n\nTere lover ne छोड़ diya kya 😂",
    )
    start_img = await db.get_setting("start_img", None)

    if start_img:
        if reply_to:
            await reply_to.reply_photo(photo=start_img, caption=start_msg)
        else:
            await client.send_photo(chat_id_target, photo=start_img, caption=start_msg)
    else:
        if reply_to:
            await reply_to.reply_text(start_msg)
        else:
            await client.send_message(chat_id_target, start_msg)


@app.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    if not message.from_user:
        return
    payload = message.command[1] if len(message.command) > 1 else None
    await run_start_flow(
        client=client,
        chat_id_target=message.chat.id,
        user_id=message.from_user.id,
        payload=payload,
        reply_to=message,
    )


async def send_channel_link(
    client: Client,
    chat_id_target: int,
    slug: str,
    reply_to: Message | None = None,
):
    ch = await db.get_channel(slug)
    if not ch:
        msg = "Channel link expire ho chuki hai ya exist nahi karti."
        return await (
            reply_to.reply_text(msg)
            if reply_to
            else client.send_message(chat_id_target, msg)
        )

    chat_id = int(ch["chat_id"])
    invite_url = None

    try:
        await warm_peer(client, chat_id)
        link_obj = await client.create_chat_invite_link(
            chat_id=chat_id,
            creates_join_request=bool(ch.get("is_req", True)),
            expire_date=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        invite_url = link_obj.invite_link
    except (PeerIdInvalid, ChannelPrivate) as e:
        invite_url = ch.get("invite_link")
        if not invite_url:
            err = (
                f"❌ Link generate karne mein error aaya (`{e}`).\n"
                f"Channel `{chat_id}` mein bot ko **remove karke dobara Admin** (Invite Users permission on) banayein, "
                "ya channel ID verify karein."
            )
            return await (
                reply_to.reply_text(err)
                if reply_to
                else client.send_message(chat_id_target, err)
            )
    except Exception as e:
        invite_url = ch.get("invite_link")
        if not invite_url:
            err = f"❌ Link generate karne mein error aaya (Bot ko Admin banayein): `{e}`"
            return await (
                reply_to.reply_text(err)
                if reply_to
                else client.send_message(chat_id_target, err)
            )

    btn = InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"🔗 Join {ch['title']}", url=invite_url)]]
    )
    caption = (
        f"🎬 **{ch['title']}**\n\n"
        "⏳ *Yeh temporary link sirf 10 minute ke liye valid hai.*"
    )

    pfp = ch.get("pfp") or await db.get_setting("start_img", None)
    try:
        if pfp:
            if reply_to:
                await reply_to.reply_photo(photo=pfp, caption=caption, reply_markup=btn)
            else:
                await client.send_photo(
                    chat_id_target, photo=pfp, caption=caption, reply_markup=btn
                )
        else:
            if reply_to:
                await reply_to.reply_text(caption, reply_markup=btn)
            else:
                await client.send_message(chat_id_target, caption, reply_markup=btn)
    except Exception:
        if reply_to:
            await reply_to.reply_text(caption, reply_markup=btn)
        else:
            await client.send_message(chat_id_target, caption, reply_markup=btn)


@app.on_callback_query(filters.regex("^check_"))
async def recheck_fsub(client: Client, cq: CallbackQuery):
    payload = cq.data.replace("check_", "", 1)
    user_id = cq.from_user.id
    chat_id_target = cq.message.chat.id if cq.message else user_id

    not_joined = await check_fsub(client, user_id)
    if not_joined:
        return await cq.answer(
            "❌ Pehle saare channels join karlo mere ❤️babu❤️ mere 💋sona💋!",
            show_alert=True,
        )

    if cq.message:
        try:
            await cq.message.delete()
        except Exception:
            pass

    await cq.answer()
    if payload == "start":
        await run_start_flow(client, chat_id_target, user_id, payload=None)
    else:
        await send_channel_link(client, chat_id_target, payload)


# --- ADMIN MANAGEMENT ---
@app.on_message(filters.command("addadmin") & filters.user(OWNER_ID))
async def add_admin_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        return await message.reply_text(
            "Usage: `/addadmin <user_id> <perms>`\n"
            "Example: `/addadmin 123456789 broadcast,fsub,channels` (ya `all`)"
        )
    try:
        uid = int(message.command[1])
    except ValueError:
        return await message.reply_text("❌ `user_id` numeric hona chahiye.")
    perms = [p.strip() for p in message.command[2].split(",") if p.strip()]
    await db.add_admin(uid, perms)
    await message.reply_text(f"✅ Admin `{uid}` added with perms: `{', '.join(perms)}`")


@app.on_message(filters.command(["remadmin", "readmin"]) & filters.user(OWNER_ID))
async def rem_admin_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text("Usage: `/readmin <user_id>`")
    try:
        uid = int(message.command[1])
    except ValueError:
        return await message.reply_text("`user_id` numeric hona chahiye.")
    res = await db.remove_admin(uid)
    if getattr(res, "deleted_count", 0):
        await message.reply_text(f"Admin `{uid}` removed.")
    else:
        await message.reply_text(f"Admin `{uid}` DB mein nahi mila.")


# --- FSUB MANAGEMENT ---
@app.on_message(filters.command("addfsub") & filters.private)
async def add_fsub_cmd(client: Client, message: Message):
    if not message.from_user:
        return
    if not await has_perm(message.from_user.id, "fsub"):
        return await message.reply_text("❌ Aapke paas `fsub` permission nahi hai.")

    parts = message.text.split()
    if len(parts) < 4:
        return await message.reply_text(
            "Usage: `/addfsub <chat_id> <title_no_space> <invite_link> [request]`\n"
            "Example: `/addfsub -1001234567890 Main_Channel https://t.me/+xxxx request`"
        )

    try:
        cid = int(parts[1])
    except ValueError:
        return await message.reply_text(
            "❌ `chat_id` numeric hona chahiye (jaise `-1001234567890`)."
        )

    title = parts[2].replace("_", " ").strip()
    invite_link = parts[3].strip()
    if not invite_link.startswith(("https://t.me/", "http://t.me/")):
        return await message.reply_text("❌ Valid `https://t.me/...` invite link dein.")

    mode_arg = parts[4].lower() if len(parts) > 4 else ""
    is_request = mode_arg in {"request", "req", "true", "1"} or (
        "+" in invite_link and mode_arg != "normal"
    )

    await warm_peer(client, cid)
    await db.add_fsub(cid, title, invite_link, is_request=is_request)
    mode_label = "Request" if is_request else "Normal"
    await message.reply_text(f"✅ FSub added: **{title}** (`{cid}`) — `{mode_label}`")


@app.on_message(filters.command("remfsub"))
async def rem_fsub_cmd(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "fsub"):
        return
    if len(message.command) < 2:
        return await message.reply_text("Usage: /remfsub <chat_id>")
    try:
        cid = int(message.command[1])
    except ValueError:
        return await message.reply_text("chat_id numeric hona chahiye.")
    res = await db.remove_fsub(cid)
    if getattr(res, "deleted_count", 0):
        await message.reply_text(f"Force Sub channel {cid} removed.")
    else:
        await message.reply_text(f"Channel {cid} DB mein nahi mila.")


@app.on_message(filters.command("listfsub"))
async def list_fsub_cmd(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "fsub"):
        return
    fsubs = await db.get_fsubs()
    if not fsubs:
        return await message.reply_text("Koi Force Sub channel saved nahi hai.")
    lines = []
    for i, ch in enumerate(fsubs, start=1):
        cid = ch.get("_id")
        title = ch.get("title", "Unknown")
        req_flag = "Request" if ch.get("is_request") else "Normal"
        lines.append(f"{i}. **{title}** — `{cid}` ({req_flag})")
    await message.reply_text("**Saved FSub Channels:**\n" + "\n".join(lines))


# --- CHANNEL LINK GENERATOR ---
@app.on_message(filters.command("addch"))
async def add_ch_cmd(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "channels"):
        return
    if len(message.command) < 4:
        return await message.reply_text(
            "Usage: `/addch <slug> <chat_id> <Channel_Name>` (Photo ko reply karein custom PFP ke liye)"
        )
    slug = message.command[1].strip()
    try:
        cid = int(message.command[2])
    except ValueError:
        return await message.reply_text("❌ `chat_id` numeric hona chahiye.")
    title = " ".join(message.command[3:]).replace("_", " ").strip()
    pfp = (
        message.reply_to_message.photo.file_id
        if (message.reply_to_message and message.reply_to_message.photo)
        else None
    )
    warmed = await warm_peer(client, cid)
    await db.save_channel(slug, cid, title, pfp)
    me = await client.get_me()
    warn = (
        ""
        if warmed
        else "\n⚠️ Peer abhi cache nahi hua; channel mein bot ko remove karke re-add karein."
    )
    await message.reply_text(
        f"✅ Channel Link Saved!\n\n🔗 **Deep Link:** `https://t.me/{me.username}?start={slug}`{warn}"
    )


# --- CUSTOMIZATION ---
@app.on_message(filters.command("setstartmsg"))
async def set_start_msg(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "settings"):
        return
    if not message.reply_to_message or not message.reply_to_message.text:
        return await message.reply_text(
            "Kisi text message ko reply karke `/setstartmsg` bhejein."
        )
    await db.set_setting("start_msg", message.reply_to_message.text.html)
    await message.reply_text("✅ Custom Start Message updated!")


@app.on_message(filters.command("setstartimg"))
async def set_start_img(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "settings"):
        return
    if not (message.reply_to_message and message.reply_to_message.photo):
        return await message.reply_text(
            "Kisi photo ko reply karke `/setstartimg` bhejein."
        )
    await db.set_setting("start_img", message.reply_to_message.photo.file_id)
    await message.reply_text("✅ Custom Start Image updated!")


# --- BROADCAST WITH PAUSE / RESUME / CANCEL ---
@app.on_message(filters.command("broadcast"))
async def broadcast_cmd(client: Client, message: Message):
    if not message.from_user or not await has_perm(message.from_user.id, "broadcast"):
        return
    if not message.reply_to_message:
        return await message.reply_text(
            "Jis message (with buttons/media) ko broadcast karna hai, use reply karke `/broadcast` likhein."
        )
    if broadcast_state["active"]:
        return await message.reply_text("⚠️ Ek broadcast pehle se chal raha hai!")

    users = await db.get_all_users()
    broadcast_state.update({"active": True, "paused": False, "cancelled": False})

    controls = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⏸ Pause", callback_data="bc_pause"),
                InlineKeyboardButton("▶ Resume", callback_data="bc_resume"),
                InlineKeyboardButton("❌ Cancel", callback_data="bc_cancel"),
            ]
        ]
    )
    status_msg = await message.reply_text(
        f"📢 **Broadcast Started...**\nTotal Users: `{len(users)}`",
        reply_markup=controls,
    )

    done, success, failed = 0, 0, 0
    for uid in users:
        if broadcast_state["cancelled"]:
            break
        while broadcast_state["paused"]:
            await asyncio.sleep(1)
            if broadcast_state["cancelled"]:
                break
        try:
            await message.reply_to_message.copy(chat_id=uid)
            success += 1
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception:
            failed += 1
        done += 1
        if done % 20 == 0:
            try:
                await status_msg.edit_text(
                    f"📢 **Live Broadcast Progress**\n✅ Success: `{success}`\n❌ Failed: `{failed}`\n📊 Progress: `{done}/{len(users)}`",
                    reply_markup=controls,
                )
            except Exception:
                pass
        await asyncio.sleep(0.05)

    broadcast_state["active"] = False
    await status_msg.edit_text(
        f"✅ **Broadcast Finished!**\nSuccess: `{success}` | Failed: `{failed}` | Total: `{done}/{len(users)}`"
    )


@app.on_callback_query(filters.regex("^bc_"))
async def bc_controls(client: Client, cq: CallbackQuery):
    if not await has_perm(cq.from_user.id, "broadcast"):
        return await cq.answer("No permission!", show_alert=True)
    if cq.data == "bc_pause":
        broadcast_state["paused"] = True
        await cq.answer("⏸ Broadcast Paused")
    elif cq.data == "bc_resume":
        broadcast_state["paused"] = False
        await cq.answer("▶ Broadcast Resumed")
    elif cq.data == "bc_cancel":
        broadcast_state["cancelled"] = True
        broadcast_state["paused"] = False
        await cq.answer("❌ Broadcast Cancelled")


# --- BACKUP & RESTORE ---
@app.on_message(filters.command("backup") & filters.user(OWNER_ID))
async def backup_cmd(client: Client, message: Message):
    json_data = await db.export_backup()
    buf = BytesIO(json_data.encode("utf-8"))
    buf.name = "bot_backup.json"
    await message.reply_document(buf, caption="💾 **Complete Bot Backup**")


@app.on_message(filters.command("restore") & filters.user(OWNER_ID))
async def restore_cmd(client: Client, message: Message):
    if not message.reply_to_message or not message.reply_to_message.document:
        return await message.reply_text("`bot_backup.json` file ko reply karke `/restore` bhejein.")
    file_path = await message.reply_to_message.download()
    with open(file_path, "r", encoding="utf-8") as f:
        await db.import_backup(f.read())
    os.remove(file_path)
    await message.reply_text("✅ **Complete Data Restored Successfully!**")


if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    app.run()
