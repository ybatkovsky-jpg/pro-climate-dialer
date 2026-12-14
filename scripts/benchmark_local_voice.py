#!/usr/bin/env python3
"""Run the real local providers on a consented, pre-segmented test utterance.

Usage (repository root):
  python -m scripts.benchmark_local_voice --help
No models are downloaded, no calls are made, no transcripts are printed.
"""
import argparse
import asyncio
import json
from pathlib import Path
import time
import wave

from core.ollama_streaming import OllamaStreamingLLM
from core.pcm_resampler import TelephoneTTS
from core.qwen_omni_tts import QwenOmniStreamingTTS
from core.tone_streaming import ToneStreamingSTT
from core.voice_benchmark import benchmark_turn
from core.latency_metrics import LatencySamples
from core.voice_usage import UsageLedger


async def wav_audio(path, paced=True):
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (8000, 1, 2, "NONE"):
            raise ValueError("input must be mono uncompressed PCM16 WAV 8 kHz")
        if not 0 < wav.getnframes() <= 60 * 8000:
            raise ValueError("input must contain 0–60 seconds of speech")
        began = time.monotonic()
        frames = 0
        while True:
            chunk = wav.readframes(160)
            if not chunk:
                break
            if len(chunk) % 2:
                raise ValueError("truncated WAV")
            frames += len(chunk) // 2
            if paced:
                await asyncio.sleep(max(0, began + frames / 8000 - time.monotonic()))
            yield chunk
        if frames != wav.getnframes():
            raise ValueError("WAV shorter than declared")


async def run(args):
    from tone.pipeline import StreamingCTCPipeline
    model_dir = Path(args.tone_dir)
    for name in ("model.onnx", "kenlm.bin"):
        if not (model_dir / name).is_file():
            raise ValueError(f"T-one artifact missing: {name}")
    pipeline = await asyncio.to_thread(StreamingCTCPipeline.from_local, model_dir)
    results = []
    for _ in range(args.runs):
        usage = UsageLedger()
        stt = ToneStreamingSTT(pipeline, usage=usage)
        llm = OllamaStreamingLLM(
            args.llm_model,
            "Отвечай кратко, одним или двумя предложениями на русском языке. "
            "Это испытание голосовой системы. Не называй цены и не обещай услуги.",
            base_url=args.ollama_url, usage=usage,
        )
        tts = TelephoneTTS(QwenOmniStreamingTTS(
            args.tts_model, args.voice, base_url=args.tts_url, usage=usage,
        ))
        try:
            result = await benchmark_turn(stt, llm, tts, wav_audio(args.wav, not args.unpaced))
        except Exception as exc:
            # Retain partial usage even if the run failed, without raw provider errors.
            print(json.dumps({"mode": "failed_local_run", "error_type": type(exc).__name__,
                              "usage": usage.snapshot()}, ensure_ascii=False))
            raise SystemExit(2) from None
        result["usage"] = usage.snapshot()
        results.append(result)
    aggregates = {}
    for key in ("first_final_phrase_ms", "stt_tail_ms", "llm_first_text_ms",
                "tts_first_pcm_from_first_text_ms", "end_input_to_first_sink_ms", "total_ms"):
        samples = LatencySamples()
        for row in results:
            if row[key] is not None:
                samples.add(row[key])
        aggregates[key] = samples.summary()
    print(json.dumps({
        "mode": "local_single_utterance_count_only",
        "paced_input": not args.unpaced,
        "runs": results,
        "latency_summary": aggregates,
        "warning": "Not audible call latency; no turn detection or concurrency test. Includes cold starts.",
    }, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", required=True, help="consented 8 kHz PCM16 mono WAV")
    parser.add_argument("--tone-dir", required=True, help="local model.onnx and kenlm.bin directory")
    parser.add_argument("--llm-model", required=True, help="preinstalled Ollama model")
    parser.add_argument("--tts-model", required=True, help="served Qwen3-TTS model identifier")
    parser.add_argument("--voice", required=True, help="supported TTS voice")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--tts-url", default="http://127.0.0.1:8091")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--unpaced", action="store_true", help="measure compute throughput, not real-time input")
    args = parser.parse_args()
    if not 1 <= args.runs <= 30:
        parser.error("--runs must be between 1 and 30")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
