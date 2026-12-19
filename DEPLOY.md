# Deploy your own P2 agent, step by step

You'll put an agent on the internet that answers `@tdsiitmbot` from **your** Telegram account, even while you sleep
and your computer is off. You don't need to know how to code. You'll copy, paste and click, all in your browser.

**Time:** about 30 minutes. **Cost:** free to start ([details](#what-does-it-cost)).

| Step | What you do | Where |
|---|---|---|
| [1](#step-1-copy-this-project-2-min) | Copy this project to your GitHub | browser |
| [2](#step-2-get-your-telegram-api-id-and-hash-5-min) | Get your Telegram API id and hash | browser |
| [3](#step-3-get-a-free-ai-key-2-min) | Get a free AI key | browser |
| [4](#step-4-set-up-railway-8-min) | Set up Railway | browser |
| [5](#step-5-make-your-telegram-session-string-8-min) | Make your Telegram session string | browser (Google Colab) |
| [6](#step-6-start-it-2-min) | Start it | browser |
| [7](#step-7-test-it-2-min) | Test it | Telegram |

If something goes wrong, stop and look in [Problems and fixes](#problems-and-fixes).

> **Three safety rules**
> 1. **Never send your keys, codes, password or session string to anyone**: not to a friend, a WhatsApp group, or an AI
>    chat. Type them only into the pages this guide names.
> 2. **Your session string opens your whole Telegram account.** Treat it like your password.
> 3. **Run only one copy.** When the agent runs on Railway, don't also start it on your computer.

---

## Step 1: Copy this project (2 min)
1. Make a free account at https://github.com if you don't have one.
2. Open https://github.com/GyaanFlow/tds-p2-agent-t3-2026 and click **Fork** (top right), then **Create fork**.

✅ **Done when** you see the project under your own GitHub name.

## Step 2: Get your Telegram API id and hash (5 min)
1. Open https://my.telegram.org and type your phone number with country code, like `+919876543210`.
2. The code comes **inside the Telegram app**, not by SMS. Type it on that website.
3. Click **API development tools**.
4. App title: `p2agent`. Short name: `p2agent` plus a few digits. Platform: **Desktop**. Click **Create application**.

✅ **Done when** you see **App api_id** (only digits) and **App api_hash** (32 letters and digits).
**Keep this page open.** You'll need both twice.

## Step 3: Get a free AI key (2 min)
1. Open https://aipipe.org/login and sign in with your **IITM Google account**.
2. Copy the token.

✅ **Done when** your token starts with `eyJ` and has two dots in it. **Keep this page open too.**

Have a paid OpenAI or Claude key? You can use it instead, or add it as a backup in step 4.

## Step 4: Set up Railway (8 min)
Railway is the computer on the internet that runs your agent.

1. Open https://railway.com/new and sign in **with GitHub**.
2. Click **Deploy from GitHub repo** and choose your fork. If it isn't in the list, click **Configure GitHub App** and
   allow access to it.
3. A box appears for your agent and it starts building. **It will probably turn red or say "Crashed". That's normal:**
   it has no settings yet.
4. Click the box, open **Variables**, then **RAW Editor**. Copy this whole block and paste it there:
   ```
   APP_ROLE=userbot
   TG_API_ID=PUT_YOUR_API_ID_HERE
   TG_API_HASH=PUT_YOUR_API_HASH_HERE
   AIPIPE_TOKEN=PUT_YOUR_AIPIPE_TOKEN_HERE
   SANDBOX_ISOLATION=process
   SANDBOX_MEM_MB=512
   RAILWAY_RUN_UID=0
   RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0
   RAILWAY_DEPLOYMENT_DRAINING_SECONDS=10
   ```
5. Replace the three `PUT_YOUR_..._HERE` parts with your own values from steps 2 and 3. Don't add spaces or quotes.
   Leave the other lines as they are. Click **Update Variables**.
   - Other AI keys go on their own lines: `OPENAI_API_KEY=...` or `ANTHROPIC_API_KEY=...`
6. Give the agent a memory. Right-click the empty background of the project page, choose **Volume**, pick your agent,
   and type this as the mount path:
   ```
   /data
   ```

✅ **Done when** Variables lists your settings and the box shows a volume. **Don't click Deploy yet.** One setting is missing.

## Step 5: Make your Telegram session string (8 min)
The agent needs to log in to Telegram as you. You log in **once**, and a small program turns that login into one long
line of text: the **session string**. Railway keeps it, so you stay logged in after every restart.

You do this in **Google Colab**, a free Google page that runs the code for you. **There's nothing to install.**

**5.1 Open it.** Click this button and sign in with your Google account:

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/GyaanFlow/tds-p2-agent-t3-2026/blob/main/notebooks/make_session.ipynb)

**5.2 Press the round Run ▶ button.** Google warns that the notebook comes from GitHub. Check that it names
`GyaanFlow/tds-p2-agent-t3-2026`, then click **Run anyway**.

**5.3 Answer the questions** and press Enter after each one:

| It asks | You type |
|---|---|
| `1. api_id` | your App api_id from step 2 |
| `2. api_hash` | your App api_hash from step 2 |
| `3. Phone number` | your number with country code, like `+919876543210` |
| `4. Code` | the code that just arrived **in your Telegram app** |
| `5. Two-step password` | only asked if you set one. Nothing shows while you type: that's normal |

Telegram warns you not to give the code to anyone. Typing it into this page yourself is how you log in; sending it to a
person is never OK. Telegram may also tell you about a new login from another country: that's Google's computer.

**5.4 Put it in Railway.**
1. Click **📋 Copy session string**.
2. Go to Railway -> your agent -> **Variables** -> **New Variable**. Type this as the name:
   ```
   TG_SESSION_STRING
   ```
3. Click the value box, press **Ctrl+V** (Mac: **Cmd+V**), and click **Add**.
4. Go back to Colab, click the input box and press **Enter**. It wipes the page and deletes the temporary computer.
5. Copy any other word, so the string leaves your clipboard. If you use Windows clipboard history, also press **Win+V** and
   choose **Clear all**.

✅ **Done when** `TG_SESSION_STRING` is in the Variables list.

**Colab not working, or you'd rather not log in on Google's computer?** Use the
[backup method on your own computer](#backup-make-it-on-your-own-computer).

<details>
<summary><b>See the Colab code</b></summary>

Use the button above instead of pasting this into an empty notebook: ours is set so that Google doesn't save the output.

```python
#@title ▶ Press the round Run button on the left, then answer the questions below
%pip install -q telethon
import getpass, html, re
from IPython.display import HTML, clear_output, display
from telethon import TelegramClient, errors
from telethon.sessions import StringSession


def ask(question, pattern, hint):
    """Keep asking until the answer looks right."""
    while True:
        answer = input(question).strip()
        if re.fullmatch(pattern, answer):
            return answer
        print("   That does not look right:", hint)


def copy_box(text):
    """A Copy button. The secret text stays hidden unless you open 'Button not working?'."""
    return HTML(f"""<div style="font:16px sans-serif">
<h2>✅ DONE! Your session string is ready</h2>
<textarea id="s" readonly style="position:absolute;left:-9999px">{html.escape(text)}</textarea>
<button style="font-size:18px;padding:10px 18px" onclick="const s=document.getElementById('s');s.focus();s.select();
s.setSelectionRange(0,s.value.length);this.textContent=document.execCommand('copy')?'Copied ✅':'Open the line below'">📋 Copy session string</button>
<p>Paste it in Railway → Variables → New Variable, with the name <b>TG_SESSION_STRING</b>.<br>
It opens your whole Telegram account: never send it to anyone, and take no screenshot.</p>
<details><summary>Button not working? Open this, then select and copy everything in the box</summary>
<textarea readonly rows="6" style="width:95%">{html.escape(text)}</textarea></details></div>""")


async def make_string():
    api_id = int(ask("1. api_id (only digits): ", r"\d{4,12}", "copy 'App api_id' from https://my.telegram.org"))
    api_hash = ask("2. api_hash (32 characters): ", r"[0-9a-f]{32}", "copy 'App api_hash' from https://my.telegram.org")
    phone = ask("3. Phone number with country code, like +919876543210: ", r"\+\d[\d ]{6,17}", "start with + and your country code")
    client = TelegramClient(StringSession(), api_id, api_hash)
    try:
        await client.start(phone=phone.replace(" ", ""),
                           code_callback=lambda: input("4. Code from your Telegram app: ").strip(),
                           password=lambda: getpass.getpass("5. Two-step password (stays hidden): "))
        return client.session.save()
    except errors.ApiIdInvalidError:
        print("\n❌ api_id and api_hash do not belong together. Copy both again, then press Run again.")
    except errors.PhoneNumberInvalidError:
        print("\n❌ Telegram does not know this phone number. Check the country code, then press Run again.")
    except errors.FloodWaitError as e:
        print(f"\n❌ Too many tries. Wait {e.seconds // 60 + 1} minutes, then press Run again.")
    except (errors.RPCError, RuntimeError) as e:
        print(f"\n❌ Login did not work ({type(e).__name__}). Press Run again and type the newest code.")
    finally:
        await client.disconnect()      # never stay connected: from now on only Railway uses this login


text = await make_string()
if text:
    clear_output()                     # remove your phone number and code from the page
    display(copy_box(text))
    input("After you have pasted it in Railway, click here and press Enter to wipe this page... ")
    del text
    clear_output()
    print("🧹 Wiped. You can close this tab. Next: click Deploy in Railway.")
    from google.colab import runtime
    runtime.unassign()                 # delete this temporary Google computer
```
</details>

## Step 6: Start it (2 min)
1. On the Railway project page, click the **Deploy** button in the "changes" banner. **Railway doesn't use new
   settings until you click it.**
2. Wait until the box turns green and says **Active**. This takes a few minutes.
3. Open your agent's **Settings** and check that **Serverless** is off (if you can change it) and **Replicas** is 1.

✅ **Done when** Telegram's **Saved Messages** shows **🟢 TDS P2 agent online**, about a minute after the box turns green.

## Step 7: Test it (2 min)
Open **Saved Messages** in Telegram (your chat with yourself) and send:
```
!selftest
```
The agent asks `@tdsiitmbot` for a practice task worth 0 marks, solves it and sends the answer.

✅ **Done when** you see **🧪✅ Live test PASSED**. 🎉 You can turn your computer off now.

Keep `@tdsiitmbot` unblocked and its notifications on, so tasks reach your account.

---

## What it does on its own
It answers tasks in the bot's chat and in your P2 team group, and checks uncertain answers a second time. If it's still
unsure, it sends you a draft in Saved Messages. If you don't reply, **it sends the draft itself** within 2 hours, or 30
minutes before the deadline if that's sooner. It can still be wrong, so read the 08:00 summary.

It watches the bot's verdict on every answer. If the bot says "Incorrect", it works the question out again and sends a
better answer. If a teammate **tags you in the P2 group** about a wrong answer, it re-checks that answer with their tip,
fixes it and replies to them. To turn that off, send `!set team_listen off`.

Before deciding, it reads the earlier messages in those two chats, and the AI provider sees them with secrets, emails,
phone numbers and names removed. To leave your teammates' messages out, send `!set history_teammates off`.

Want to approve every answer yourself? Send `!auto assist`.

## While you sleep
- Tasks in the @tdsiitmbot DM and in your team group are answered by the agent itself. A careful second solve checks
  uncertain answers. If the bot rejects an answer, the agent tries once more using the bot's feedback.
- Out of AIPipe budget? Your other keys (OpenAI, Claude) answer at once. All AI providers down? It tries again every
  10 minutes instead of sending anything wrong.
- Only tasks that ask for your own account or personal data wait for you. The 08:00 summary tells you what happened.

## Everyday use (type in Saved Messages)
| Command | What it does |
|---|---|
| `!status` | is it running, autonomy mode, last live test, AI providers, AIPipe budget |
| `!digest` | what the agent did in the last 24 h (also sent every morning at `DIGEST_DAILY`) |
| `!selftest` | full live test with the real bot |
| `!stop` / `!resume` | pause / continue everything (survives restarts) |
| `!list`, `!send <key>`, `!skip <key>` | see drafts (and when the agent sends each one itself), send one, drop one |
| `!edit <key> <answer>` | send YOUR answer instead of the draft |
| `!hold <key>` | the agent must not send this draft on its own |
| `!settings`, `!set <name> <value>` | see / change settings live (e.g. `!set fallback_minutes 30`) |
| `!auto full` / `!auto assist` | act alone (default) / drafts first |
| `!recommended` | put every automation setting back to the hands-off defaults (same as the dashboard button) |
| `!teams`, `!bindteam` | show the P2 team group / bind it (type `!bindteam` *inside* the right group) |

## Optional: your own dashboard
1. Railway -> your agent -> **Settings -> Networking -> Generate Domain**. If it asks for a port, type **8080**.
2. Make a password for it in your terminal:
   ```powershell
   python -c "import secrets;print(secrets.token_urlsafe(32))"
   ```
3. Add it in **Variables** with the name `STATUS_TOKEN`, then click **Deploy**.
4. Open your new Railway address and sign in with it.

You'll see drafts, results, settings and a log of what the agent did and why. Anyone with this password can control
your agent, so keep it secret.

## Optional: GitHub tasks
Some tasks ask you to publish a page or a repo. Make a **fine-grained** token at
https://github.com/settings/personal-access-tokens/new with **Administration**, **Contents** and **Pages** set to **Read
and write**. A separate GitHub account just for P2 is safest. Add the token in Variables as `GITHUB_TOKEN`, then
click **Deploy**.

## Getting the newest version
On your fork's GitHub page click **Sync fork -> Update branch**. Railway updates by itself and you stay logged in.

## What does it cost?
As listed by Railway in December 2026 ([free plan](https://docs.railway.com/pricing/free-plan),
[plans](https://docs.railway.com/pricing/plans)):
- **First 30 days:** a free trial with $5 of credit and no card.
- **After that:** the Free plan has $5 of usage every month and 0.5 GB of memory. Set `SANDBOX_MEM_MB=256` there. It puts
  *idle* services to sleep; this agent talks to Telegram all the time, so it should stay awake, but we haven't tested
  that plan. The always-on Hobby plan is $5 a month.
- When the credit runs out, the agent stops. Check **Usage** in Railway after the first day.
- **AIPipe** is free within a weekly budget. `!status` shows how much is left.

## When P2 is over
1. Telegram -> **Settings -> Devices**: end the agent's session.
2. Delete the project in Railway.
3. Delete the keys you made for this (GitHub, OpenAI, Claude).

---

## Problems and fixes
To see the agent's messages, open Railway -> your agent -> **Deployments -> View logs**.

**While making the session string**

| What you see | Fix |
|---|---|
| Colab: the **Copy** button does nothing | Open **"Button not working?"** under it, then select and copy everything in the box |
| Colab: you pressed Run and no question appears | Wait about 30 seconds, then look for a box under the code |
| Colab: it stopped, or you closed the page too early | Open the notebook again and press Run. A new string is fine |
| `python` is not recognized | Close PowerShell and open a new one. Still not? Try `py` instead of `python`. Still not? Install Python again and tick **"Add python.exe to PATH"** |
| `python` opens the Microsoft Store | Start menu -> **Manage app execution aliases** -> turn off `python.exe` and `python3.exe`, then open a new PowerShell |
| **Telethon is missing** | Run `python -m pip install telethon` again |
| No code arrives | Look inside the Telegram **app** (the chat named "Telegram"), not your SMS |
| **api_id and api_hash do not belong together** | Copy both again from https://my.telegram.org |
| **Too many tries** | Wait as long as it says, then run the script once more |
| You copied something else before pasting | Click **Copy** again in Colab, or run `python make_session.py` again |

**On Railway**

| What you see | Why | Fix |
|---|---|---|
| Crashed right after step 4.2 | It has no settings yet | Normal. Finish steps 4 to 6 |
| You changed a variable and nothing happened | Railway waits for your OK | Click **Deploy** in the "changes" banner |
| No **🟢 online** message after a few minutes | `APP_ROLE` is wrong or the deploy failed | Check that `APP_ROLE` is `userbot`, then read the logs |
| Logs: **"No Telegram session yet"** | `TG_SESSION_STRING` is missing | Do step 5, then click **Deploy** |
| Logs: **"not a valid session string"** | Only part of it was pasted | Do step 5 again and replace the old value |
| Logs: **`AuthKeyDuplicatedError`** or **"used from two places at once"** | Two copies used one login, so Telegram ended it for good | Stop any copy on your computer, check that `RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0` is set, then do step 5 again |
| Logs: **"Telegram refused this login"**, or the page says **"Telegram login needed"** | The login was ended in Telegram -> Devices, or it expired | Do step 5 again, replace `TG_SESSION_STRING` and click **Deploy** |
| Logged out after every redeploy | You logged in on the server instead of using a session string | Do step 5 |
| Your Railway address shows **502** | It's still waiting for the session string, or the port is wrong | Finish step 6 and set the domain's port to 8080 |
| Status page: **401** | Wrong `STATUS_TOKEN` | Copy it again exactly; it's 24+ characters |
| Team relay never posts | The P2 team group isn't bound yet | Type `!bindteam` inside the right group, then `!teams` |
| AIPipe tasks start failing late in the week | The weekly free budget is used up | `!status` shows the budget, and the agent warns at 80%. Add a second key for backup, or wait for the reset |

---

## Backup: make it on your own computer
This replaces steps 5.1 to 5.3. Your login stays between your computer and Telegram.

1. **Install Python** from https://www.python.org/downloads. On Windows, tick **"Add python.exe to PATH"** on the first screen.
2. **Open a new terminal.** Windows: press Start, type `powershell`, press Enter. Mac: open **Terminal**.
3. **Check Python:**
   ```powershell
   python --version
   ```
   You should see something like `Python 3.13.1`. If not, try `py --version`; if that works, type `py` instead of `python`
   below. On Mac and Linux, use `python3`.
4. **Run these lines one at a time.**

   Windows:
   ```powershell
   python -m pip install telethon
   ```
   ```powershell
   Invoke-WebRequest https://raw.githubusercontent.com/GyaanFlow/tds-p2-agent-t3-2026/main/scripts/make_session.py -OutFile make_session.py
   ```
   ```powershell
   python make_session.py
   ```
   Mac or Linux:
   ```bash
   python3 -m pip install telethon
   ```
   ```bash
   curl -fsSLO https://raw.githubusercontent.com/GyaanFlow/tds-p2-agent-t3-2026/main/scripts/make_session.py
   ```
   ```bash
   python3 make_session.py
   ```
5. Answer the same questions as in step 5.3. When it says **DONE**, the string is already copied: add it in Railway as
   `TG_SESSION_STRING`, then press **Enter** in the terminal to empty the clipboard. Continue with step 6.

<details>
<summary><b>See this script's code</b></summary>

It talks only to Telegram and saves nothing to disk.

```python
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
```
</details>

---

## For people who code
You don't need this to deploy. To check your keys or change the code on your own computer:
```powershell
git clone https://github.com/YOUR-NAME/tds-p2-agent-t3-2026.git
```
```powershell
cd tds-p2-agent-t3-2026
```
```powershell
pip install -r requirements.txt -r requirements-userbot.txt
```
```powershell
copy .env.example .env
```
Fill in `.env`, then check every key for free (this doesn't log in to Telegram):
```powershell
python scripts/check_env.py
```
With `.env` filled in, `python -m tdsagent.userbot login --string` also makes the session string.

| What you see | Why | Fix |
|---|---|---|
| `check_env` shows **AIPipe 401 "Invalid Compact JWS"** | That isn't an AIPipe token (no `eyJ` start, no dots) | Copy the token again from https://aipipe.org/login |
| `check_env` shows **404 "model … has been deprecated"** | OpenAI retired that model (for example `gpt-4.1-nano`, `gpt-5-nano`, `gpt-5-mini`) | The defaults are current. If you set `OPENAI_MODEL` or `AIPIPE_MODEL` yourself, change it or delete it |
| A key works in `check_env` but the agent still uses the old one | The same name appeared twice in `.env` | The **last** line now wins. Keep one line per name |
| `.env` lines like `TG_API_ID: 123` | Copied from a dashboard view | Accepted, but write `TG_API_ID=123` |

More: [README](README.md), [Railway notes](deploy/railway.md), [first-run checklist](RUNBOOK.md).
