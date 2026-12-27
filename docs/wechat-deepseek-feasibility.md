# WeChat DeepSeek feasibility — 2026-11-04

## Findings

- [Kemomi project README](https://github.com/kemomi/wechat-deepseek-bot) describes WeCom and text replies, while its [entry point](https://github.com/kemomi/wechat-deepseek-bot/blob/main/src/bot.py) uses itchat personal-account login. Its README lists persistence as future work. Personal-account login and media support were not tested.
- [DeepSeek vision](https://api-docs.deepseek.com/guides/vision/) documents JPEG, PNG, GIF, and WebP input for deepseek-flash; animated GIF interpretation and WeChat transport require separate verification.
- [Weixin agreement section 8.2.1.6](https://oper.my-qcloud.com/cgi-bin/readtemplate?cc=CN&lang=en_US&s=default&t=weixin_agreement) restricts automation through unauthorized third-party tools. Account-specific terms should be checked.
- [Weixin Group AI Bot](https://github.com/CharRic/weixin-group-ai-bot) claims group mentions, image understanding, and native sticker sending via Linux client automation. It identifies itself as experimental and only reads the first frame of animations. Claims have not been independently tested.
- [DeepSeek prices](https://api-docs.deepseek.com/quick_start/pricing/) are usage-based and hosting is additional.

## Assessment

A 24/7 personal-account group participant is technically plausible but depends on a working connector, ongoing login, account acceptance, and external service uptime. The linked repository does not demonstrate the complete requested feature set. Pilot privately before deciding whether the operational and account risks are acceptable.
