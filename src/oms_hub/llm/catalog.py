# Offered in Settings when the OpenAI model list cannot be fetched (no key yet,
# or the request failed). A custom model ID can always be typed instead.
FALLBACK_MODELS: tuple[str, ...] = (
    "gpt-5.2",
    "gpt-5.2-mini",
    "gpt-5.1",
    "gpt-4.1",
)
