# Newz Agent — Daily Top 10 News on Telegram

Sends your Top 10 headlines (headline + 1-line summary + link) at
**8:00 AM IST, every day**, ranked for you:

- **Career:** B.Tech CSE (AI/ML), 1st year
- **Interests:** AI tools invented/released in India (top focus), self development, startups, business tips
- **Region/language:** English — **India only** for news (global stories filtered out in code); the 2 reserved self-development slots may be global evergreen articles (last 30 days), since Indian publishers rarely run such stories

It runs on **GitHub Actions** (cron `30 2 * * *` UTC = 8:00 AM IST),
so it keeps working **even when your PC is off**.

> Note: GitHub's scheduled runners can start a few minutes late when
> busy, so expect the message between ~8:00–8:30 AM IST.

## 1. Create the Telegram bot (2 minutes)

1. Open Telegram, search **@BotFather**, press Start.
2. Send `/newbot`, then follow prompts: pick a display name and a
   username ending in `bot` (e.g. `rashid_newz_agent_bot`).
3. BotFather replies with your **bot token** — copy it.
   ⚠️ Never share this token in chat or commit it to GitHub.
4. Search for your new bot by its username, open it, press **Start**.
5. Get your **Chat ID**: open this URL in your browser
   (replace `YOUR_TOKEN` with your token):
   `https://api.telegram.org/botYOUR_TOKEN/getUpdates`
   Look for `"chat":{"id": 123456789}` — that number is your Chat ID.

## 2. Create the private GitHub repo and push this folder

Option A — GitHub website: create a private repo named `newz-agent`,
then push this folder (Git for Windows or `gh` CLI both work):

```powershell
cd "C:\Users\Rashidali\Desktop\PERSONAL\Newz Agent"
git init
git add .
git commit -m "Newz Agent: daily top 10 news on Telegram"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/newz-agent.git
git push -u origin main
```

(If `git` says "not a git repository" later on a scheduled run, that's
fine — the schedule lives inside `.github/workflows/daily-news.yml`.)

## 3. Add secrets (never put tokens in code)

On GitHub: repo → **Settings → Secrets and variables → Actions → New repository secret**

| Secret name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | token from BotFather |
| `TELEGRAM_CHAT_ID` | your chat ID from step 1 |

## 4. Test before waiting for 8 AM

1. GitHub repo → **Actions** tab → **Daily News Agent** → **Run workflow**
2. Wait ~1 minute → check Telegram. You should get the Top 10.

## 5. Local testing (optional, on your PC)

```powershell
pip install -r requirements.txt
python news_agent.py --dry-run          # preview, sends nothing
copy .env.example .env                  # then fill in your token/chat id
python news_agent.py --test-telegram    # short test message
python news_agent.py                    # real send
```

## Customising

Edit `config.json` — keywords, categories, and feeds. Changes take
effect on the next run (and the next 8 AM send) after you push.

## Files

| File | Purpose |
|---|---|
| `news_agent.py` | fetch → rank → dedupe → Telegram send |
| `config.json` | your profile, keywords, feeds |
| `.github/workflows/daily-news.yml` | 8:00 AM IST cloud schedule |
| `sent_history.json` | stories already sent — workflow commits it back daily so briefings don't repeat |
| `latest_news.md` | backup of last sent Top 10 (generated) |
| `logs/` | run logs (generated, local only) |
