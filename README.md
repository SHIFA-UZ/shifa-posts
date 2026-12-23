# Shifa daily posts

Posts one prepared post a day to the Telegram channel and to Instagram, for the 60-day plan.

- `posts/NN/1.jpg …` the slides of day NN (1080×1350 JPEG, in carousel order)
- `captions.md` the text under each day's post (`## N` starts day N)
- `schedule.json` start date, days on hold, Telegram polls, hashtags
- `state.json` what was already posted (written by the workflow; prevents a second posting)
- `post.py` the script; `.github/workflows/daily-post.yml` runs it every day at about 20:00 Tashkent time (two starts, 19:53 and 20:23)

## Rules the script follows

- On `start_date` in `schedule.json` each channel gets its `first_post` (Telegram 3, Instagram 1), then one post a day.
- A day listed under `hold`, or whose caption still has a `[placeholder]`, is never posted. The admin gets a
  Telegram message the evening before and on the day. To release a day: put the real text into `captions.md`,
  replace its images in `posts/NN/`, and delete its line from `hold`.
- Poll days: Telegram gets the image and a real poll; Instagram gets the image and a line pointing to the channel.
- A missed or failed day is not caught up automatically. Run the workflow by hand with the day number.

## Set up once

1. Telegram: create a bot with @BotFather, add it to the channel as an administrator with the right to post.
   Secrets: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL` (`@channelname`), `TELEGRAM_ADMIN_CHAT_ID` (your own chat id;
   write to the bot once first, so it may message you).
2. Instagram: the account must be a professional (business or creator) account. Create an app at
   developers.facebook.com with the Instagram product, add the account, and generate a long-lived token with the
   right to publish content. Secrets: `IG_USER_ID`, `IG_ACCESS_TOKEN`. A long-lived token lasts 60 days: renew it
   before it runs out.
3. Instagram reads each image from a public web address. Variable `IMAGE_BASE_URL` is the folder that serves
   `NN/1.jpg`. Either this repository is public (`https://raw.githubusercontent.com/<owner>/<repo>/main/posts`), or
   set `FTP_HOST`, `FTP_USER`, `FTP_PASSWORD` (secrets) and `FTP_DIR` (variable): the script then copies the day's
   images to that web folder just before posting, and `IMAGE_BASE_URL` is that folder's address.
4. Try it: Actions → Daily post → Run workflow with "dry run" ticked, then with a day number.
