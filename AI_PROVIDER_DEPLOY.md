# AI provider: DeepSeek or Gemini

All AI features (parsing, matching, call analysis, drafts, Academy, BD, WhatsApp agent ...)
can now run on **Gemini** instead of DeepSeek. Gemini can be paid by UPI (Google Cloud prepay).

## Switch to Gemini
1. Get a key at https://aistudio.google.com/apikey and set up billing (prepay) on that project.
   Do not use the free tier: Google may use free-tier data to improve its products, and the ATS
   sends CVs and phone numbers.
2. In the ATS: **Settings → AI API Keys**
   - paste the key in **Gemini API Key** (or set `GEMINI_API_KEY` on Render; the env var wins)
   - set **AI provider** to **Gemini**
   - leave **Gemini model** blank (default `gemini-flash-lite-latest`), or type another model id
3. Save. The "now using" label shows which provider runs.

Env vars (optional, override Settings): `AI_PROVIDER` = `deepseek` | `gemini`,
`GEMINI_CHAT_MODEL` = a Gemini model id.

**Auto** (the default) uses DeepSeek when a DeepSeek key is set, else Gemini when a Gemini key is set.
If `DEEPSEEK_API_KEY` is still set on Render, Auto keeps using DeepSeek: choose Gemini explicitly.

## How it works
- `call_deepseek()` (server.py) sends the same payload to Gemini's OpenAI-compatible endpoint
  (`generativelanguage.googleapis.com/v1beta/openai/chat/completions`) and returns the answer in
  the same shape, so no feature changed.
- With Gemini chosen, `get_setting('deepseek_api_key')` returns the Gemini key, so every
  "is AI set up?" check keeps working. The UI checks `aiKey()` (`ai_key` from `/api/settings`).
- Thinking: first `reasoning_effort: none` (Gemini 2.5 models). Gemini 3 models cannot switch
  thinking off and answer 400 "invalid argument", so on a 400 the call is retried with `low`,
  then with the model's default, then without `response_format`. The first variant that works is
  remembered per model. When thinking is on, `max_tokens` gets +1024 room, and an empty answer
  cut by the token limit is retried once with more room.
- The AI cost meter logs these calls as `gemini` with the model name. Rates are estimates in
  `GEMINI_CHAT_PRICING` (Flash-Lite $0.30 / $2.50 per 1M tokens in/out); check
  https://ai.google.dev/gemini-api/docs/pricing and adjust.
- The WhatsApp agent now goes through `call_deepseek()` too. Its intent prompt had unescaped
  `{ }`, so classification crashed whenever a key was set; fixed.

Tests: `pytest test_ai_provider.py -q`
