# WhatsApp Desk: setup with Meta, and App Review

The ATS uses Meta's WhatsApp Cloud API directly (`modules/wa_desk.py`, page `/wa-inbox`).
Never put a token or the App Secret in chat, e-mail or this repository.

## A. Test number (no Meta approval needed)

1. developers.facebook.com > My Apps > Create App > add **WhatsApp**. Meta gives a test number.
2. WhatsApp > **API Setup**: under "To", add and verify up to 5 of your own phones. A test number
   can only write to these. Never use it for real candidates.
3. Render > the ATS service > Environment, add:
   - `META_APP_SECRET`: Meta app > Settings > Basic > App secret
   - `WA_VERIFY_TOKEN`: any long word you make up
4. Meta > WhatsApp > **Configuration** > Webhook: callback `https://<your ATS>/api/wa/webhook`, the same
   verify word, then subscribe to **messages**.
5. ATS > **WhatsApp > Setup**: paste the WhatsApp Business Account ID and the access token.
   - The token shown on API Setup ends after about a day. For one that stays: business.facebook.com >
     Settings > Users > System users > add one > assign the app and the WhatsApp account > Generate token
     with `whatsapp_business_messaging` and `whatsapp_business_management`.
6. Give the number to a caller, press **Send a test**, then send the three templates to Meta.

Do **not** register a caller's working SIM here. That can log its phone app out. Real numbers join in
Phase 3 through Coexistence. Templates made on the test account must be sent again on the real one.

## B. App Review: what to record

Ask only for these two permissions. Meta wants a screen recording of each, from the ATS side.

**whatsapp_business_management** (about 1 minute)
1. Sign in to the ATS. Open WhatsApp > Setup. Show the connected account and its numbers.
2. Change a few words in "First message" and press **Send changed text to Meta**.
3. Show "With Meta for approval", then the same template in WhatsApp Manager.

> HireLab Screener is a recruitment system. An admin creates the message templates recruiters use
> to contact job candidates, sees their approval state, and assigns each business number to a recruiter.

**whatsapp_business_messaging** (about 1 minute; keep the phone in view)
1. Open a test candidate whose phone is one of your 5 test phones. Press **WhatsApp chat**.
2. Press **Send this message**. Show it arriving on the phone.
3. Reply from the phone. Show the reply in the ATS, then answer it from the ATS.
4. Reply STOP. Show that the ATS can no longer send.

> Recruiters send a job message to a candidate, read the reply and answer it inside the ATS.
> Candidates can reply STOP at any time, after which no number of the company can message them.

Also needed: Business Verification, an app icon, a category, and the privacy policy URL
`https://<your ATS>/privacy`. Use made-up candidates in the videos, never real ones.

## C. Rules built in

- First message, or after 24 hours of silence: an approved template only. Otherwise free text.
- One first message per candidate chat. A failed one can be sent again.
- STOP blocks all numbers of the company for that person, until they reply START.
- A chat is seen by the candidate's caller, the position owner and admins. A handover moves it whole.
- No AI answers in these chats. That is Phase 4.

Optional: `WA_GRAPH_VERSION` (default `v25.0`). Tests: `pytest test_wa_desk.py`.
