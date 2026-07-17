# Per-subscription Content Translation

RSStT can add a translated copy of each post to selected subscriptions. The translated title is used as the post title. The original title appears on the next line as regular body text, followed by the translated body, a separator, and the original body in a Telegram expandable blockquote. The translated body retains links and supported formatting. Telegram permits only selected formatting entities inside blockquotes, so nested blockquotes, links, and code formatting in the collapsed original are rendered as plain text.

## Configure the bot

RSStT supports DeepL and Google Translate. Configure one provider in the bot's deployment environment and restart the bot. API keys are used only in provider request headers and are not stored in the database.

For DeepL:

```dotenv
TRANSLATION_PROVIDER=deepl
DEEPL_AUTH_KEY=<your-deepl-api-key>
```

DeepL API Free keys use `api-free.deepl.com`; other keys use `api.deepl.com`. Translation requests use DeepL HTML tag handling v2. Requests larger than DeepL's 128 KiB limit fall back to the original post.

For the Google `translateHtml` web interface described in [py-googletrans#268](https://github.com/ssut/py-googletrans/issues/268) and [kiss-translator#225](https://github.com/fishjar/kiss-translator/issues/225#issuecomment-2810950717):

```dotenv
TRANSLATION_PROVIDER=google
```

Google requests use `https://translate-pa.googleapis.com/v1/translateHtml`, the JSON protobuf request format, and the fixed public web-client API key used by this interface. No deployment credential is required. RSStT applies a 100 KiB request safety limit. The interface is undocumented and can change; failures fall back to the original post.

`TRANSLATION_PROVIDER` can be omitted for DeepL when `DEEPL_AUTH_KEY` is configured. Set it to `google` to enable the built-in Google adapter.

## Configure a subscription

Open `/set`, choose a subscription, and select **Translation**. The inline menu provides an enable/disable toggle and common target languages. Select **Custom language code…** for any other language code supported by the configured provider, such as `EN-US`. For Google, RSStT maps regional codes such as `ZH-HANS`, `ZH-HANT`, and `EN-US` to the corresponding web interface target language.

The equivalent command is:

```text
/set_translation sub_id target_language
```

Disable translation with:

```text
/set_translation sub_id off
```

If the translation provider is unavailable, times out, rejects the target language, or exhausts its quota, RSStT sends the original post and records the failure in the bot log.
