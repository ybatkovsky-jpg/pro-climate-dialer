#!/usr/bin/env python3
"""
Generate audio cache for common phrases.

Pre-generates TTS audio for frequently used phrases (greetings,
farewells, reprompts) to reduce TTFA and avoid repeated API calls.

Uses Yandex TTS API for generation, saves as WAV files.

Usage: python scripts/generate_audio_cache.py [--force]
  --force: Regenerate all cached files
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

AUDIO_CACHE_DIR = os.environ.get("AUDIO_CACHE_DIR", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "audio_cache"
))

# Common phrases to cache
CACHE_PHRASES = {
    "greeting_cold_call": "Здравствуйте! Меня зовут Женя, компания Про Климат. Вас беспокою по поводу специальных условий на климатическое оборудование. Удобно говорить?",
    "greeting_follow_up": "Здравствуйте! Это Женя из Про Климат. Вы ранее интересовались нашим оборудованием, звоню узнать — есть ли вопросы?",
    "greeting_confirmation": "Здравствуйте! Это Женя, Про Климат. Звоню подтвердить нашу встречу на завтра. Вы готовы?",
    "reprompt": "Вас не слышно. Вы ещё на линии?",
    "farewell_positive": "Отлично! Наш специалист свяжется с вами для подтверждения. До свидания!",
    "farewell_negative": "Понимаю, спасибо за ваше время. Хорошего дня!",
    "transfer": "Соединяю со специалистом, он поможет подробнее.",
}


async def generate_phrase(phrase_key: str, text: str, force: bool = False):
    """Generate TTS audio for a phrase and save to cache."""
    import aiohttp
    from core.audio_utils import wav_to_pcm, pcm_to_wav

    filename = f"{phrase_key}.wav"
    filepath = os.path.join(AUDIO_CACHE_DIR, filename)

    if os.path.exists(filepath) and not force:
        print(f"  ⏭️  Skip (exists): {phrase_key}")
        return

    # Use Yandex TTS API
    api_key = os.environ.get("YANDEX_API_KEY", "")
    folder_id = os.environ.get("YANDEX_FOLDER_ID", "")

    if not api_key:
        print(f"  ⚠️  Skip (no API key): {phrase_key}")
        return

    try:
        async with aiohttp.ClientSession() as session:
            url = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
            headers = {"Authorization": f"Api-Key {api_key}"}
            data = {
                "text": text,
                "voice": "jane",
                "emotion": "cheerful",
                "format": "lpcm",
                "sampleRateHertz": "8000",
                "folderId": folder_id,
            }

            async with session.post(url, headers=headers, data=data) as resp:
                if resp.status == 200:
                    pcm_data = await resp.read()
                    # Convert PCM to WAV and save
                    wav_data = pcm_to_wav(pcm_data)
                    os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
                    with open(filepath, "wb") as f:
                        f.write(wav_data)
                    print(f"  ✅ Generated: {phrase_key} ({len(wav_data)} bytes)")
                else:
                    error = await resp.text()
                    print(f"  ❌ Error ({phrase_key}): {error[:100]}")
    except Exception as e:
        print(f"  ❌ Exception ({phrase_key}): {e}")


async def main():
    force = "--force" in sys.argv
    print(f"Generating audio cache (force={force})...")
    print(f"Cache dir: {AUDIO_CACHE_DIR}\n")

    for phrase_key, text in CACHE_PHRASES.items():
        await generate_phrase(phrase_key, text, force=force)

    # Count total cached files
    if os.path.isdir(AUDIO_CACHE_DIR):
        cached = [f for f in os.listdir(AUDIO_CACHE_DIR) if f.endswith(".wav")]
        print(f"\n✅ {len(cached)} audio files in cache")


if __name__ == "__main__":
    asyncio.run(main())
