#!/usr/bin/env python3
"""Yandex SpeechKit STT + TTS integration for Pro Climate Dialer
=============================================================

Architecture:
  - Streaming STT via gRPC (Yandex stt.api.cloud.yandex.net)
  - Fast TTS via HTTP API (Yandex tts.api.cloud.yandex.net)

Required environment variables:
  YC_API_KEY     — API key from Yandex Cloud service account
  YC_FOLDER_ID   — Yandex Cloud folder ID

Setup:
  1. Create account at console.yandex.cloud
  2. Create folder → copy Folder ID
  3. Create service account with roles: ai.speechkit-tts.user, ai.stt.user
  4. Create API key for the service account
  5. Export YC_API_KEY and YC_FOLDER_ID
"""

import os
import sys
import json
import time
import struct
import logging
import asyncio
import subprocess
import wave
import tempfile
from pathlib import Path

import requests
import grpc

# Yandex SpeechKit imports
try:
    import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
    import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc
except ImportError:
    stt_pb2 = None
    stt_pb2_grpc = None

log = logging.getLogger("yandex-speechkit")

# --- Config ---
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")

STT_ENDPOINT = "stt.api.cloud.yandex.net:443"
TTS_ENDPOINT = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"

# Default voice for TTS (good Russian female voice)
TTS_VOICE = os.getenv("TTS_VOICE", "alena")
TTS_SPEED = float(os.getenv("TTS_SPEED", "1.1"))
TTS_FORMAT = os.getenv("TTS_FORMAT", "lpcm")  # lpcm for raw PCM, mp3opus for compressed

TMP_DIR = "/tmp/ai-caller"
os.makedirs(TMP_DIR, exist_ok=True)


def check_config():
    """Check if Yandex SpeechKit is configured"""
    if not YC_API_KEY:
        log.error("YC_API_KEY not set! Export it: export YC_API_KEY=<your-key>")
        return False
    if not YC_FOLDER_ID:
        log.error("YC_FOLDER_ID not set! Export it: export YC_FOLDER_ID=<your-folder-id>")
        return False
    return True


# ============================================================
# STT: Streaming recognition via gRPC
# ============================================================

class YandexStreamingSTT:
    """Streaming speech recognition using Yandex SpeechKit gRPC API.
    
    Usage:
        stt = YandexStreamingSTT()
        
        # Option 1: Stream audio chunks
        async with stt.stream() as session:
            await session.send_audio(chunk)
            result = await session.get_result()
        
        # Option 2: Transcribe a complete file
        text = await stt.transcribe_file("/path/to/audio.wav")
    """
    
    def __init__(self, language="ru-RU", sample_rate=16000):
        self.language = language
        self.sample_rate = sample_rate
        self._channel = None
        self._stub = None
    
    def _get_channel(self):
        """Create gRPC channel with API key auth"""
        if self._channel is None:
            if not check_config():
                raise RuntimeError("Yandex SpeechKit not configured")
            
            # Create secure channel with API key metadata
            ssl_creds = grpc.ssl_channel_credentials()
            self._channel = grpc.secure_channel(STT_ENDPOINT, ssl_creds)
            self._stub = stt_pb2_grpc.SttServiceStub(self._channel)
            log.info(f"[STT] gRPC channel created to {STT_ENDPOINT}")
        
        return self._channel, self._stub
    
    def _make_recognition_config(self):
        """Create recognition config for streaming"""
        return stt_pb2.RecognitionConfig(
            specification=stt_pb2.RecognitionSpec(
                language_code="ru-RU",
                sample_rate_hertz=self.sample_rate,
                audio_encoding=stt_pb2.RecognitionSpec.LINEAR16_PCM,
                partial_results=True,
                single_utterance=True,
                profanity_filter=False,
                literature_text=True,
            ),
            folder_id=YC_FOLDER_ID,
        )
    
    def _audio_chunk_generator(self, audio_iterator):
        """Generate gRPC requests: first config, then audio chunks"""
        # First message: config
        yield stt_pb2.StreamingRecognitionRequest(
            config=self._make_recognition_config()
        )
        
        # Subsequent messages: audio chunks
        for chunk in audio_iterator:
            yield stt_pb2.StreamingRecognitionRequest(
                audio_content=chunk
            )
    
    async def transcribe_stream(self, audio_source, on_partial=None, timeout=15):
        """Stream audio to Yandex STT and get real-time results.
        
        Args:
            audio_source: Async generator yielding raw PCM 16kHz 16-bit audio chunks
            on_partial: Callback for partial results (for real-time display)
            timeout: Maximum recognition time
            
        Returns:
            Final recognized text
        """
        if stt_pb2 is None:
            log.error("[STT] Yandex protobuf not available, falling back")
            return ""
        
        channel, stub = self._get_channel()
        
        final_text = ""
        try:
            # Create metadata with API key
            metadata = [
                ("authorization", f"Api-Key {YC_API_KEY}"),
                ("x-client-request-id", f"proklimat-{int(time.time())}"),
            ]
            
            # Convert async generator to sync for gRPC
            import queue
            import threading
            
            audio_queue = queue.Queue()
            done_event = threading.Event()
            
            def sync_audio_generator():
                yield stt_pb2.StreamingRecognitionRequest(
                    config=self._make_recognition_config()
                )
                while not done_event.is_set():
                    try:
                        chunk = audio_queue.get(timeout=0.1)
                        if chunk is None:  # Sentinel
                            break
                        yield stt_pb2.StreamingRecognitionRequest(
                            audio_content=chunk
                        )
                    except queue.Empty:
                        continue
            
            # Start streaming in a thread
            responses = stub.StreamingRecognize(
                sync_audio_generator(),
                metadata=metadata,
            )
            
            # Feed audio chunks
            start_time = time.time()
            async for chunk in audio_source:
                if time.time() - start_time > timeout:
                    break
                audio_queue.put(chunk)
            
            # Signal end of audio
            audio_queue.put(None)
            done_event.set()
            
            # Collect results
            for response in responses:
                for chunk in response.chunks:
                    text = chunk.alternatives[0].text if chunk.alternatives else ""
                    is_final = chunk.final
                    
                    if is_final:
                        final_text = text
                        log.info(f"[STT] Final: '{text}'")
                    elif on_partial and text:
                        on_partial(text)
                        log.info(f"[STT] Partial: '{text}'")
            
            if not final_text:
                log.warning("[STT] No final result from Yandex")
                
        except grpc.RpcError as e:
            log.error(f"[STT] gRPC error: {e.code()} - {e.details()}")
        except Exception as e:
            log.error(f"[STT] Error: {e}")
        
        return final_text
    
    def transcribe_file(self, wav_path, language="ru-RU"):
        """Transcribe a complete WAV file using Yandex STT (synchronous API).
        
        This is simpler than streaming but has higher latency since
        we wait for the full recording before sending.
        
        Args:
            wav_path: Path to WAV file (will be converted to 16kHz if needed)
            language: Language code (ru-RU, en-US, etc.)
            
        Returns:
            Recognized text string
        """
        if not check_config():
            return ""
        
        # Convert to 16kHz 16-bit mono PCM
        conv_path = self._ensure_16khz_pcm(wav_path)
        if not conv_path:
            return ""
        
        try:
            # Read audio data
            with open(conv_path, "rb") as f:
                audio_data = f.read()
            
            log.info(f"[STT] Sending {len(audio_data)} bytes to Yandex")
            
            # Use synchronous recognition API (simpler for complete files)
            # POST https://stt.api.cloud.yandex.net/speech/v1/stt:recognize
            url = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"
            headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
            params = {
                "lang": language,
                "folderId": YC_FOLDER_ID,
                "format": "lpcm",
                "sampleRateHertz": "16000",
            }
            
            resp = requests.post(
                url, headers=headers, params=params,
                data=audio_data, timeout=30
            )
            
            if resp.status_code == 200:
                result = resp.json()
                text = result.get("result", "").strip()
                log.info(f"[STT] Yandex result: '{text}'")
                return text
            else:
                log.error(f"[STT] Yandex error: {resp.status_code} {resp.text[:300]}")
                return ""
                
        except Exception as e:
            log.error(f"[STT] File transcription error: {e}")
            return ""
        finally:
            # Cleanup temp file
            if conv_path != wav_path and os.path.exists(conv_path):
                try:
                    os.remove(conv_path)
                except:
                    pass
    
    def _ensure_16khz_pcm(self, wav_path):
        """Convert WAV file to 16kHz 16-bit mono PCM if needed"""
        try:
            with wave.open(wav_path, "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                if sr == 16000 and ch == 1:
                    # Already correct format, read raw PCM (skip WAV header)
                    wf.close()
                    # Use ffmpeg to strip WAV header for raw PCM
                    conv_path = wav_path.replace(".wav", "_raw.pcm")
                    subprocess.run(
                        ["ffmpeg", "-y", "-i", wav_path, "-f", "s16le", "-acodec", "pcm_s16le", conv_path],
                        capture_output=True, timeout=15
                    )
                    return conv_path if os.path.exists(conv_path) else ""
                
        except Exception:
            pass
        
        # Need conversion
        conv_path = wav_path.replace(".wav", "_16k_raw.pcm")
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", wav_path, "-ar", "16000", "-ac", "1",
             "-f", "s16le", "-acodec", "pcm_s16le", conv_path],
            capture_output=True, timeout=15
        )
        if os.path.exists(conv_path) and os.path.getsize(conv_path) > 0:
            return conv_path
        return ""
    
    def close(self):
        if self._channel:
            self._channel.close()
            self._channel = None


class YandexSTTMixMonitor:
    """Integrate Yandex STT with Asterisk MixMonitor audio capture.
    
    Instead of waiting for the full recording to finish before transcription,
    we read the MixMonitor file in chunks and send them to Yandex STT
    via streaming gRPC for real-time recognition.
    
    This reduces STT latency from ~10s (file-based Whisper) to ~1-2s (streaming).
    """
    
    def __init__(self, channel_id, asterisk_channel_name="", peer_channel_name=""):
        self.channel_id = channel_id
        self.asterisk_channel_name = asterisk_channel_name
        self.peer_channel_name = peer_channel_name
        self.yandex_stt = YandexStreamingSTT()
        self._self_started_mixmonitor = False
    
    def _get_capture_channel(self):
        if self.peer_channel_name:
            return self.peer_channel_name
        output = self._asterisk_cli('core show channels concise')
        for line in output.split('\n'):
            if self.channel_id in line and line.strip():
                parts = line.split('!')
                if parts:
                    return parts[0].strip()
        return ""
    
    @staticmethod
    def _asterisk_cli(cmd):
        result = subprocess.run(
            ['asterisk', '-rx', cmd],
            capture_output=True, timeout=10
        )
        return result.stdout.decode('utf-8', errors='replace').strip()
    
    async def listen(self, timeout=12, max_silence=3.0):
        """Record and transcribe caller speech with Yandex STT.
        
        Two modes:
        1. If YC_API_KEY is set → use Yandex streaming STT (fast)
        2. Fallback → use file-based Yandex STT (still faster than Whisper)
        """
        if not check_config():
            log.warning("[STT] Yandex not configured, returning empty")
            return ""
        
        # Find or start MixMonitor recording
        rec_path = await self._start_capture()
        if not rec_path:
            return ""
        
        await asyncio.sleep(0.6)  # Let audio path settle
        
        # Try streaming approach first
        try:
            text = await self._streaming_transcribe(rec_path, timeout, max_silence)
            if text:
                return text
        except Exception as e:
            log.warning(f"[STT] Streaming failed, falling back to file-based: {e}")
        
        # Fallback: file-based approach (still uses Yandex, faster than Whisper)
        text = await self._file_based_transcribe(rec_path, timeout, max_silence)
        return text
    
    async def _start_capture(self):
        """Start MixMonitor or find existing recording"""
        import glob
        
        # Check for dialplan-started recording
        rec_pattern = f"/var/spool/asterisk/monitor/telphin_*.wav"
        rec_pattern2 = f"/var/spool/asterisk/monitor/novofon_*.wav"
        
        candidates = sorted(
            glob.glob(rec_pattern) + glob.glob(rec_pattern2),
            key=os.path.getmtime, reverse=True
        )
        
        for f in candidates[:5]:
            if time.time() - os.path.getmtime(f) < 120:
                log.info(f"[STT] Using dialplan recording: {f}")
                return f
        
        # Start our own MixMonitor
        capture_chan = self.peer_channel_name or self._get_capture_channel()
        if not capture_chan:
            log.error(f"[STT] Cannot resolve capture channel for {self.channel_id}")
            return ""
        
        rec_name = f"ystt_{self.channel_id[:8]}_{int(time.time())}"
        rec_path = f"/var/spool/asterisk/monitor/{rec_name}.wav"
        
        cmd = f'mixmonitor start {capture_chan} {rec_path} b'
        self._asterisk_cli(cmd)
        self._self_started_mixmonitor = True
        log.info(f"[STT] Started MixMonitor: {rec_path}")
        return rec_path
    
    async def _streaming_transcribe(self, rec_path, timeout, max_silence):
        """Streaming transcription: read file chunks → send to Yandex gRPC"""
        channel, stub = self.yandex_stt._get_channel()
        
        # Track file reading position
        last_offset = 44  # Skip WAV header
        start_time = time.time()
        silence_start = None
        speech_detected = False
        final_text = ""
        
        # Create gRPC stream
        metadata = [
            ("authorization", f"Api-Key {YC_API_KEY}"),
            ("x-client-request-id", f"proklimat-{self.channel_id[:8]}-{int(time.time())}"),
        ]
        
        # Prepare config
        config_request = stt_pb2.StreamingRecognitionRequest(
            config=stt_pb2.StreamingRecognitionConfig(
                config=stt_pb2.RecognitionConfig(
                    specification=stt_pb2.RecognitionSpec(
                        language_model="general",
                        language_code="ru-RU",
                        sample_rate_hertz=16000,
                        audio_encoding=stt_pb2.RecognitionSpec.RAW_PCM_S16LE,
                        partial_results=True,
                        single_utterance=False,
                        max_silence_gap_ms=int(max_silence * 1000),
                        profanity_filter=False,
                        literature_text=True,
                    ),
                    folder_id=YC_FOLDER_ID,
                ),
            ),
        )
        
        # Use a thread-based approach for gRPC (it's synchronous)
        import queue
        import threading
        
        audio_queue = queue.Queue()
        result_queue = queue.Queue()
        stream_done = threading.Event()
        
        def request_generator():
            yield config_request
            while not stream_done.is_set():
                try:
                    chunk = audio_queue.get(timeout=0.1)
                    if chunk is None:
                        break
                    yield stt_pb2.StreamingRecognitionRequest(audio_content=chunk)
                except queue.Empty:
                    continue
        
        def grpc_stream_reader():
            try:
                responses = stub.StreamingRecognize(request_generator(), metadata=metadata)
                for response in responses:
                    for chunk in response.chunks:
                        text = chunk.alternatives[0].text if chunk.alternatives else ""
                        is_final = chunk.final
                        result_queue.put((text, is_final))
            except grpc.RpcError as e:
                log.error(f"[STT-Stream] gRPC error: {e.code()} - {e.details()}")
                result_queue.put(("", True))
            except Exception as e:
                log.error(f"[STT-Stream] Error: {e}")
                result_queue.put(("", True))
        
        # Start gRPC reader thread
        reader_thread = threading.Thread(target=grpc_stream_reader, daemon=True)
        reader_thread.start()
        
        try:
            while time.time() - start_time < timeout:
                await asyncio.sleep(0.15)  # Check every 150ms
                
                if not os.path.exists(rec_path):
                    continue
                
                current_size = os.path.getsize(rec_path)
                if current_size <= last_offset:
                    # No new data
                    if speech_detected and silence_start is None:
                        silence_start = time.time()
                    elif speech_detected and silence_start:
                        silence_duration = time.time() - silence_start
                        if silence_duration > max_silence:
                            log.info(f"[STT-Stream] Silence after speech ({silence_duration:.1f}s)")
                            break
                    continue
                
                # Read new audio data
                new_data_size = current_size - last_offset
                if new_data_size > 0:
                    try:
                        with open(rec_path, 'rb') as f:
                            f.seek(last_offset)
                            new_audio = f.read(new_data_size)
                        last_offset = current_size
                    except Exception:
                        continue
                    
                    if new_audio and len(new_audio) > 100:
                        # Resample 8kHz → 16kHz for Yandex STT
                        import audioop
                        raw = new_audio
                        if last_offset <= 44 + len(new_audio) and raw[:4] == b'RIFF':
                            raw = raw[44:]
                        
                        try:
                            resampled, _ = audioop.ratecv(raw, 2, 1, 8000, 16000, None)
                            if resampled:
                                audio_queue.put(resampled)
                                if not speech_detected:
                                    speech_detected = True
                                    log.info("[STT-Stream] Speech detected, streaming to Yandex...")
                                    silence_start = None
                                else:
                                    silence_start = None
                        except Exception as e:
                            log.warning(f"[STT-Stream] Resample error: {e}")
                
                # Check for results from gRPC
                while not result_queue.empty():
                    try:
                        text, is_final = result_queue.get_nowait()
                        if is_final and text:
                            final_text = text
                            log.info(f"[STT-Stream] Final result: '{text}'")
                        elif text:
                            log.info(f"[STT-Stream] Partial: '{text}'")
                    except:
                        break
            
            # Signal end of audio
            audio_queue.put(None)
            stream_done.set()
            
            # Wait a bit for final results
            await asyncio.sleep(0.5)
            while not result_queue.empty():
                try:
                    text, is_final = result_queue.get_nowait()
                    if text:
                        final_text = text
                        log.info(f"[STT-Stream] Late final: '{text}'")
                except:
                    break
        
        finally:
            stream_done.set()
            audio_queue.put(None)
        
        # Stop MixMonitor if we started it
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self._get_capture_channel()
            if capture_chan:
                self._asterisk_cli(f'mixmonitor stop {capture_chan}')
        
        return final_text
    
    async def _file_based_transcribe(self, rec_path, timeout, max_silence):
        """Fallback: wait for recording to finish, then send entire file to Yandex"""
        # Wait for speech and silence
        initial_size = 0
        if os.path.exists(rec_path):
            initial_size = os.path.getsize(rec_path)
        
        start_time = time.time()
        last_size = initial_size
        silence_start = None
        speech_detected = False
        
        while time.time() - start_time < timeout:
            await asyncio.sleep(0.5)
            if not os.path.exists(rec_path):
                continue
            
            current_size = os.path.getsize(rec_path)
            new_bytes = current_size - initial_size
            
            if new_bytes > 2000:
                if not speech_detected:
                    speech_detected = True
                    log.info(f"[STT-File] Speech detected")
                if current_size > last_size + 500:
                    silence_start = None
                    last_size = current_size
                else:
                    if silence_start is None:
                        silence_start = time.time()
                    elif time.time() - silence_start > max_silence:
                        break
            else:
                last_size = current_size
        
        # Stop MixMonitor
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self._get_capture_channel()
            if capture_chan:
                self._asterisk_cli(f'mixmonitor stop {capture_chan}')
        
        await asyncio.sleep(0.5)
        
        if not os.path.exists(rec_path) or os.path.getsize(rec_path) < 1000:
            return ""
        
        # Transcribe with Yandex (synchronous API - still fast, ~1-2s)
        return self.yandex_stt.transcribe_file(rec_path)


# ============================================================
# TTS: Yandex SpeechKit
# ============================================================

class YandexTTS:
    """Text-to-speech using Yandex SpeechKit HTTP API.
    
    Much faster than Piper (~200-500ms vs ~2s) and better quality.
    Supports multiple voices and SSML markup.
    
    Usage:
        tts = YandexTTS()
        wav_path = tts.synthesize("Привет!", "greeting_001")
        # wav_path = /var/lib/asterisk/sounds/custom/greeting_001.wav
    """
    
    def __init__(self, voice=None, speed=None):
        self.voice = voice or TTS_VOICE
        self.speed = speed or TTS_SPEED
        self.sounds_dir = "/var/lib/asterisk/sounds/custom"
        self.tmp_dir = TMP_DIR
        os.makedirs(self.sounds_dir, exist_ok=True)
    
    def synthesize(self, text, sound_name):
        """Synthesize speech and save as Asterisk-compatible audio.
        
        Args:
            text: Text to synthesize
            sound_name: Name for the audio file (without extension)
            
        Returns:
            Media path like "custom/sound_name" for ARI playback,
            or empty string on error
        """
        if not check_config():
            log.error("[TTS] Yandex not configured")
            return ""
        
        if not text.strip():
            return ""
        
        out_wav = os.path.join(self.sounds_dir, f"{sound_name}.wav")
        tmp_raw = os.path.join(self.tmp_dir, f"{sound_name}_raw.pcm")
        
        try:
            # Request TTS from Yandex
            # Use LPCM format for best quality, then convert to 8kHz for Asterisk
            headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
            params = {
                "text": text,
                "lang": "ru-RU",
                "voice": self.voice,
                "speed": str(self.speed),
                "format": "lpcm",  # Raw PCM
                "sampleRateHertz": "16000",
                "folderId": YC_FOLDER_ID,
            }
            
            log.info(f"[TTS] Synthesizing: '{text[:50]}...' (voice={self.voice})")
            
            resp = requests.post(
                TTS_ENDPOINT,
                headers=headers,
                params=params,
                timeout=10
            )
            
            if resp.status_code != 200:
                log.error(f"[TTS] Yandex error: {resp.status_code} {resp.text[:300]}")
                return ""
            
            # Save raw PCM
            with open(tmp_raw, "wb") as f:
                f.write(resp.content)
            
            log.info(f"[TTS] Raw PCM: {len(resp.content)} bytes")
            
            # Convert to 8kHz WAV for Asterisk
            subprocess.run(
                ['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                 '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                 '-acodec', 'pcm_s16le', out_wav],
                capture_output=True, timeout=15
            )
            
            # Also create ulaw/alaw formats for Asterisk
            stem = os.path.join(self.sounds_dir, sound_name)
            subprocess.run(
                ['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                 '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                 '-f', 'mulaw', f'{stem}.ulaw'],
                capture_output=True, timeout=15
            )
            subprocess.run(
                ['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                 '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                 '-f', 'alaw', f'{stem}.alaw'],
                capture_output=True, timeout=15
            )
            
            # Set permissions
            os.chmod(out_wav, 0o644)
            for extra in [f'{stem}.ulaw', f'{stem}.alaw']:
                try:
                    os.chmod(extra, 0o644)
                except:
                    pass
            
            try:
                import pwd, grp
                uid = pwd.getpwnam('asterisk').pw_uid
                gid = grp.getgrnam('asterisk').gr_gid
                os.chown(out_wav, uid, gid)
            except:
                pass
            
            log.info(f"[TTS] Saved: {out_wav} ({os.path.getsize(out_wav)} bytes)")
            return f"custom/{sound_name}"
            
        except Exception as e:
            log.error(f"[TTS] Error: {e}")
            return ""
        finally:
            # Cleanup temp file
            try:
                os.remove(tmp_raw)
            except:
                pass
    
    def synthesize_mp3(self, text, sound_name):
        """Alternative: synthesize as MP3 (smaller but needs decoding).
        Use this if raw PCM doesn't work well with your Asterisk setup."""
        if not check_config():
            return ""
        
        out_wav = os.path.join(self.sounds_dir, f"{sound_name}.wav")
        tmp_mp3 = os.path.join(self.tmp_dir, f"{sound_name}.mp3")
        
        try:
            headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
            data = {
                "text": text,
                "lang": "ru-RU",
                "voice": self.voice,
                "speed": str(self.speed),
                "format": "mp3",
                "folderId": YC_FOLDER_ID,
            }
            
            resp = requests.post(TTS_ENDPOINT, headers=headers, data=data, timeout=10)
            
            if resp.status_code != 200:
                return ""
            
            with open(tmp_mp3, "wb") as f:
                f.write(resp.content)
            
            # Convert MP3 → 8kHz WAV for Asterisk
            subprocess.run(
                ['ffmpeg', '-y', '-i', tmp_mp3, '-ar', '8000', '-ac', '1',
                 '-acodec', 'pcm_s16le', out_wav],
                capture_output=True, timeout=15
            )
            
            stem = os.path.join(self.sounds_dir, sound_name)
            subprocess.run(
                ['ffmpeg', '-y', '-i', tmp_mp3, '-ar', '8000', '-ac', '1',
                 '-f', 'mulaw', f'{stem}.ulaw'],
                capture_output=True, timeout=15
            )
            subprocess.run(
                ['ffmpeg', '-y', '-i', tmp_mp3, '-ar', '8000', '-ac', '1',
                 '-f', 'alaw', f'{stem}.alaw'],
                capture_output=True, timeout=15
            )
            
            os.chmod(out_wav, 0o644)
            try:
                import pwd, grp
                uid = pwd.getpwnam('asterisk').pw_uid
                gid = grp.getgrnam('asterisk').gr_gid
                os.chown(out_wav, uid, gid)
            except:
                pass
            
            return f"custom/{sound_name}"
            
        except Exception as e:
            log.error(f"[TTS-MP3] Error: {e}")
            return ""
        finally:
            try:
                os.remove(tmp_mp3)
            except:
                pass


# ============================================================
# Quick test
# ============================================================

def test_tts():
    """Test Yandex TTS"""
    tts = YandexTTS()
    result = tts.synthesize("Привет! Это тест Яндекс Спичкит.", "test_yandex")
    print(f"TTS result: {result}")


def test_stt():
    """Test Yandex STT with a WAV file"""
    import sys
    if len(sys.argv) < 2:
        print("Usage: python yandex_speechkit.py test-stt <file.wav>")
        return
    
    stt = YandexStreamingSTT()
    text = stt.transcribe_file(sys.argv[1])
    print(f"STT result: '{text}'")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python yandex_speechkit.py test-tts")
        print("  python yandex_speechkit.py test-stt <file.wav>")
        sys.exit(1)
    
    cmd = sys.argv[1]
    if cmd == "test-tts":
        test_tts()
    elif cmd == "test-stt":
        test_stt()
    else:
        print(f"Unknown command: {cmd}")
