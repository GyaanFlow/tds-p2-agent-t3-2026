"""Make your Telegram session string (the value of TG_SESSION_STRING in Railway).

    python -m pip install telethon
    python make_session.py

Run it on YOUR OWN computer. It talks only to Telegram and saves nothing to disk.
The session string is full access to your Telegram account: paste it only into Railway Variables.
"""
import asyncio
import getpass
import re
import subprocess
import sys

try:
    from telethon import TelegramClient, errors
    from telethon.sessions import StringSession
except ImportError:
    sys.exit("Telethon is missing. Run this first:  python -m pip install telethon")


def ask(question, pattern, hint):
    """Keep asking until the answer looks right."""
    while True:
        answer = input(question).strip()
        if re.fullmatch(pattern, answer):
            return answer
        print("   That does not look right:", hint)


def copy(text):
    """Put text on the clipboard. False if this computer has no clipboard tool."""
    tools = {"win32": [["clip"]], "darwin": [["pbcopy"]]}
    for tool in tools.get(sys.platform, [["wl-copy"], ["xclip", "-selection", "clipboard"]]):
        try:
            data = text.encode("utf-16-le" if tool == ["clip"] else "utf-8")
            subprocess.run(tool, input=data, check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


async def make_string(api_id, api_hash, phone):
    client = TelegramClient(StringSession(), api_id, api_hash)
    try:
        await client.start(phone=phone,
                           code_callback=lambda: input("4. Code from your Telegram app: ").strip(),
                           password=lambda: getpass.getpass("5. Two-step password (stays invisible while you type): "))
        return client.session.save()
    finally:
        await client.disconnect()      # never stay connected: from now on only Railway uses this login


def main():
    print("Type the answers here only. Never send them to anyone, not even in a chat with an AI.\n")
    api_id = int(ask("1. api_id (only digits): ", r"\d{4,12}", "copy 'App api_id' from https://my.telegram.org"))
    api_hash = ask("2. api_hash (32 characters): ", r"[0-9a-f]{32}", "copy 'App api_hash' from https://my.telegram.org")
    phone = ask("3. Phone number with country code, like +919876543210: ", r"\+\d[\d ]{6,17}", "start with + and your country code")
    try:
        text = asyncio.run(make_string(api_id, api_hash, phone.replace(" ", "")))
    except errors.ApiIdInvalidError:
        sys.exit("\nTelegram says api_id and api_hash do not belong together. Copy both again from https://my.telegram.org")
    except errors.PhoneNumberInvalidError:
        sys.exit("\nTelegram does not know this phone number. Check the country code and run the script again.")
    except errors.FloodWaitError as e:
        sys.exit(f"\nToo many tries. Telegram asks you to wait {e.seconds // 60 + 1} minutes, then run the script again.")
    except (errors.RPCError, RuntimeError) as e:
        sys.exit(f"\nLogin did not work ({type(e).__name__}). Run the script again and type the newest code.")
    if not copy(text):
        print("\nNo clipboard here. Copy the next line into the Railway variable TG_SESSION_STRING, then close this window:\n")
        print(text)
        return
    print("\nDONE! Your session string is copied (it is secret, so it is not shown here).")
    print("Now go to Railway -> Variables and press Ctrl+V as the value of TG_SESSION_STRING.")
    input("After you have pasted it, come back and press Enter to empty the clipboard... ")
    copy(" ")
    print("Clipboard emptied. You can close this window.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Nothing was saved.")
