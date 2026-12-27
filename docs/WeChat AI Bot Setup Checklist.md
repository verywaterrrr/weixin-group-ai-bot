# WeChat AI Bot Setup Checklist

## 1. Prepare

- [ ] Choose an always-on Linux **x86-64 (amd64)** computer or server.
- [ ] Install Git, Docker, Docker Compose v2, and Python 3.10+ with `venv`.
- [ ] Prepare a dedicated WeChat account for the bot and a private test group.
- [ ] Create a [DeepSeek API key](https://platform.deepseek.com/) and add API credit if needed.
- [ ] Tell group members that the bot processes messages and images using AI.
- [ ] Accept that unofficial WeChat automation can cause account restrictions and may break after updates.

## 2. Download and configure

On the Linux machine:

```bash
git clone https://github.com/verywaterrrr/weixin-group-ai-bot.git
cd weixin-group-ai-bot
cp .env.example .env
cp ai.json.example ai.json
cp bot.json.example bot.json
chmod 600 .env ai.json bot.json
```

- [ ] Edit `.env`: set `WECHAT_WEB_PASSWORD` to a long, unique password.
- [ ] Edit `ai.json`: add your DeepSeek API key; set `base_url` to `https://api.deepseek.com` and verify model access for the models in `ai.json.example`.
- [ ] Keep API keys, passwords, account data, and logs private.

## 3. Start WeChat

- [ ] Start the desktop:

```bash
docker compose up -d
```

- [ ] If the machine is remote, run this on your Mac, substituting your SSH username and server address; leave the terminal open:

```bash
ssh -N -L 18080:127.0.0.1:18080 your-user@your-server
```

- [ ] Open `http://127.0.0.1:18080` in your browser; log in as `weixin` with the password from `.env`.
- [ ] Sign in to the bot's WeChat account in the desktop.
- [ ] Keep the desktop ports private; access a remote server through the SSH tunnel.

## 4. Connect and test

- [ ] On the Linux machine, in the project directory, initialize database access:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python wechat_db.py
```

- [ ] In `bot.json`, set `bot_id` to the bot account's WeChat ID and keep `"mode": "preview"`.
- [ ] Invite the bot account to the test group; send a message so the desktop client syncs the group.
- [ ] @mention the bot and check that preview detects the intended message:

```bash
docker compose logs -f desktop
```

- [ ] Change `"mode"` to `"send"`; restart only the bot subservice or wait for it to restart, as described in the [project instructions](https://github.com/verywaterrrr/weixin-group-ai-bot#快速开始).
- [ ] @mention the bot again and confirm its reply appears in the correct group.

## 5. Test features

- [ ] Send several messages and confirm the bot remembers the relevant conversation.
- [ ] Send a photo, then @mention the bot with a question; also test quoting a photo.
- [ ] Ask the bot to send a native WeChat sticker or animated sticker.
- [ ] Edit `persona.txt` if you want to change its style; restart only the bot subservice.
- [ ] Review `social_memory_enabled` in `bot.json` and choose whether to retain member summaries.
- [ ] For OCR, install the packages in the [project's OCR instructions](https://github.com/verywaterrrr/weixin-group-ai-bot#ocr-与视觉双通道) and test an image containing text.

## 6. Keep it available

- [ ] Leave the Linux machine running with internet access and a funded DeepSeek account.
- [ ] Check the bot after restarts and monitor logs for errors or a WeChat logout.
- [ ] Reauthenticate when required and retest after WeChat or project updates.
- [ ] Back up configuration and necessary runtime data securely; protect account and database keys.
