#!/usr/bin/env python3
"""Interactive local voice lab: real microphone, local STT/LLM/TTS and speaker.

No SIP or CRM. One utterance at a time; headphones recommended. Endpoints
must be loopback. Use only a trusted local server and synthetic test speech.
"""
import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import time

from core.ollama_streaming import OllamaStreamingLLM
from core.pcm_resampler import PCM24To8, TelephoneTTS
from core.qwen_omni_tts import QwenOmniStreamingTTS
from core.tone_streaming import ToneStreamingSTT
from core.voice_usage import UsageLedger


async def microphone(sd, args, metrics):
    import numpy as np
    # 20 ms frames, native 24 kHz to avoid requiring 8 kHz hardware.
    converter = PCM24To8() if args.mic_rate == 24000 else None
    frame = args.mic_rate // 50
    silent_frames = 0
    heard = False
    count = 0
    print("Говорите. Окончание фразы определяется по паузе.", flush=True)
    with sd.RawInputStream(samplerate=args.mic_rate, channels=1, dtype="int16",
                           blocksize=frame, device=args.input_device) as mic:
        for i in range(args.max_speech_s * 50):
            data, overflow = await asyncio.to_thread(mic.read, frame)
            if overflow:
                raise RuntimeError("microphone input overflow; STT too slow or device busy")
            raw = bytes(data)
            pcm = converter.feed(raw) if converter else raw
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
            rms = float(np.sqrt(np.mean(samples**2))) / 32768
            db = 20 * np.log10(max(rms, 1e-8))
            now = time.monotonic()
            count += 1
            if db >= args.speech_db:
                heard = True
                silent_frames = 0
                metrics["last_voice_at"] = now
            elif heard:
                silent_frames += 1
            # Forward leading silence and the full tail, not just voiced frames.
            yield pcm
            if heard and silent_frames >= args.pause_ms // 20:
                break
            if not heard and count >= 250:
                break
    if converter:
        converter.finish()
    metrics["capture_end_at"] = time.monotonic()
    metrics["heard"] = heard


async def respond(sd, args, llm, tts, transcript, metrics):
    # Independently consume LLM deltas while TTS and the speaker are busy.
    queue = asyncio.Queue(maxsize=32)
    sentinel = object()
    answer = []
    chars = 0
    async def produce():
        nonlocal chars
        async with aclosing(llm.generate(transcript)) as stream:
            async for delta in stream:
                if delta.text:
                    metrics.setdefault("first_text_at", time.monotonic())
                    chars += len(delta.text)
                    if chars > 4000:
                        raise ValueError("answer exceeds lab limit")
                    answer.append(delta.text)
                    await queue.put(delta.text)
        await queue.put(sentinel)

    async def text():
        while True:
            item = await queue.get()
            if item is sentinel:
                return
            yield item

    rate = tts.output_format.sample_rate
    received = 0
    # Use device-native blocking writes in a worker. For the phone-quality
    # comparison, 8 kHz PCM is resampled by the audio device if supported.
    speaker = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16",
                                 blocksize=rate // 50, device=args.output_device)
    speaker.start()
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(produce())
            async with aclosing(text()) as source, aclosing(tts.synthesize(source)) as stream:
                async for pcm in stream:
                    if not pcm:
                        continue
                    if len(pcm) % 2:
                        raise ValueError("unaligned PCM")
                    received += len(pcm)
                    if received > rate * 2 * 60:
                        raise ValueError("audio output exceeds lab limit")
                    metrics.setdefault("first_pcm_at", time.monotonic())
                    for offset in range(0, len(pcm), rate // 25):
                        underrun = await asyncio.to_thread(speaker.write, pcm[offset:offset+rate//25])
                        metrics.setdefault("first_device_write_at", time.monotonic())
                        if underrun:
                            metrics["output_underflows"] = metrics.get("output_underflows", 0) + 1
        if not received:
            raise ValueError("no response PCM")
        await asyncio.to_thread(speaker.stop)
    finally:
        if speaker.active:
            speaker.abort()
        speaker.close()
    return "".join(answer)


def report(metrics):
    def delta(end, begin):
        if end not in metrics or begin not in metrics:
            return None
        return round((metrics[end] - metrics[begin]) * 1000)
    return {
        "endpoint_pause_and_capture_ms": delta("capture_end_at", "last_voice_at"),
        "stt_tail_ms": delta("stt_end_at", "capture_end_at"),
        "llm_first_text_ms": delta("first_text_at", "stt_end_at"),
        "first_pcm_from_text_ms": delta("first_pcm_at", "first_text_at"),
        "speech_end_to_first_device_write_ms": delta("first_device_write_at", "last_voice_at"),
        "output_underflows": metrics.get("output_underflows", 0),
        "note": "Device write completion is not acoustic measurement.",
    }


async def run(args):
    import sounddevice as sd
    from tone.pipeline import StreamingCTCPipeline
    directory = Path(args.tone_dir)
    for name in ("model.onnx", "kenlm.bin"):
        if not (directory / name).is_file():
            raise ValueError("missing T-one artifact: " + name)
    sd.check_input_settings(device=args.input_device, channels=1, dtype="int16", samplerate=args.mic_rate)
    sd.check_output_settings(device=args.output_device, channels=1, dtype="int16",
                             samplerate=8000 if args.phone_quality else 24000)
    print("Загрузка T-one...", flush=True)
    pipeline = await asyncio.to_thread(StreamingCTCPipeline.from_local, directory)
    history = []
    print("Стенд готов. Enter — начать реплику, q — выйти. Без звонков и CRM.", flush=True)
    while True:
        command = await asyncio.to_thread(input, ">>> ")
        if command.strip().lower() == "q":
            return
        metrics = {}
        usage = UsageLedger()
        stt = ToneStreamingSTT(pipeline, usage=usage)
        llm = OllamaStreamingLLM(args.llm_model,
            "Ты тестовый голосовой менеджер Про Климат. Говори по-русски кратко, естественно, "
            "один вопрос за раз. Узнай площадь, задачу, город и удобное время. "
            "Не выдумывай цены, наличие или скидки. Не обещай заказ или звонок. "
            "Контекст предыдущих реплик передан только как диалог.", usage=usage)
        native = QwenOmniStreamingTTS(args.tts_model, args.voice, usage=usage)
        tts = TelephoneTTS(native) if args.phone_quality else native
        parts = []
        # Failure ends the process: do not reuse a quarantined native pipeline.
        async with asyncio.timeout(90):
            async with aclosing(microphone(sd, args, metrics)) as source, aclosing(stt.recognize(source)) as stream:
                async for item in stream:
                    if item.final and item.text.strip():
                        parts.append(item.text.strip())
            metrics["stt_end_at"] = time.monotonic()
            transcript = " ".join(parts)
            if not transcript or not metrics.get("heard"):
                print("Речь не распознана. Повторите или проверьте микрофон.")
                continue
            print("Вы:", transcript, flush=True)
            # Bounded conversational context for this interactive test only.
            context = ("\n".join(history[-6:]) + "\nКлиент: " + transcript)[-4000:]
            answer = await respond(sd, args, llm, tts, context, metrics)
            history.extend(["Клиент: " + transcript[:600], "Менеджер: " + answer[:600]])
            history = history[-6:]
            print("ИИ:", answer)
            print(json.dumps({"latency": report(metrics), "usage": usage.snapshot()},
                             ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--devices", action="store_true", help="list audio devices")
    parser.add_argument("--tone-dir")
    parser.add_argument("--llm-model")
    parser.add_argument("--tts-model")
    parser.add_argument("--voice", default="vivian")
    parser.add_argument("--input-device", type=int)
    parser.add_argument("--output-device", type=int)
    parser.add_argument("--mic-rate", type=int, choices=[8000, 24000], default=24000)
    parser.add_argument("--phone-quality", action="store_true")
    parser.add_argument("--pause-ms", type=int, default=600)
    parser.add_argument("--speech-db", type=float, default=-38)
    parser.add_argument("--max-speech-s", type=int, default=15)
    args = parser.parse_args()
    if args.devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    if not all((args.tone_dir, args.llm_model, args.tts_model)):
        parser.error("--tone-dir, --llm-model and --tts-model are required")
    if not 200 <= args.pause_ms <= 2000 or not -70 <= args.speech_db <= -10 or not 1 <= args.max_speech_s <= 30:
        parser.error("invalid VAD settings")
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Local diagnostic only; avoid raw provider messages or transcripts.
        print("Ошибка стенда:", type(exc).__name__)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
