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

## Reliable 8:00 AM delivery (external pinger) — set this up once

GitHub's own `schedule` trigger is best-effort: under load it can
run hours late or be **dropped entirely** (this is what happened on
15 Dec 2026 — no run was ever created). So the real 8:00 AM trigger
is a free external timer (cron-job.org) calling GitHub's
`workflow_dispatch` API. The GitHub cron stays as a fallback, and
`news_agent.py` refuses to send twice in one IST day (tick **force**
on a manual run, or pass `--force` locally, to override), so both
triggers firing on the same morning still sends only once.

1. **Create a scoped GitHub token** (never share it, never commit it):
   GitHub → avatar → **Settings → Developer settings → Personal
   access tokens → Fine-grained tokens → Generate new token** →
   Repository access: **Only select repositories → `Newz_Agent`** →
   Permissions: **Actions: Read and write** (the only permission
   needed) → set the longest expiry you can and note the renewal
   date (if it expires, the pinger gets a 401 and news stops).
2. **Create a free cron-job.org account** and a new cronjob:
   - **URL:** `https://api.github.com/repos/rhsunasara429/Newz_Agent/actions/workflows/daily-news.yml/dispatches`
   - **Method:** `POST`
   - **Headers** (one per line):
     ```
     Authorization: Bearer YOUR_TOKEN
     Accept: application/vnd.github+json
     Content-Type: application/json
     ```
   - **Body:** `{"ref":"main"}`
   - **Schedule:** daily at **08:00**, timezone **Asia/Kolkata**
   - Expected response is **204 No Content** (that's success for
     this API) — set that as the expected status if asked.
3. **Test it:** press the job's "execute now" — a run should appear
   in the repo's Actions tab within a minute. If today's news was
   already sent, the run logs `Already sent today's Top 10 …
   skipping` and sends nothing twice (proof the guard works); tick
   **force** on a manual Actions run to test the full send.
4. **Optional backup ping:** add a second job at **08:15** with the
   same settings (e.g. UptimeRobot) in case cron-job.org is down.
   The double-send guard makes a second ping harmless.

Troubleshooting: `401/403` in cron-job.org's history → token
expired or missing the Actions permission (reissue it);
`404` → URL or workflow filename doesn't match exactly.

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
