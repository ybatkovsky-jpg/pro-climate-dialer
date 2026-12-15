"""F08 decoder/QC regressions; real Chromium prefix from F07, no external services."""
import io
import math
import struct
import wave
import pytest
from voice_studio.pcm import decode, quality, DecodeInvalid, DecoderUnavailable, RATE
from tests.integration.test_f07_recording import CHROMIUM_STREAM_PREFIX

def signal(n, amplitude=12000):
    return struct.pack("<"+"h"*n, *(round(amplitude*math.sin(2*math.pi*400*i/RATE)) for i in range(n)))

def wav(rate=8000, channels=1, seconds=1):
    out=io.BytesIO()
    raw=struct.pack("<"+"h"*int(rate*seconds), *(round(12000*math.sin(2*math.pi*400*i/rate)) for i in range(int(rate*seconds))))
    if channels==2:
        raw=b"".join(raw[i:i+2]*2 for i in range(0,len(raw),2))
    with wave.open(out,"wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(raw)
    return out.getvalue()

@pytest.mark.parametrize("rate,channels",[(8000,1),(44100,1),(48000,2),(96000,2)])
def test_wav_real_decode(rate,channels):
    pcm=decode(wav(rate,channels),"audio/wav")
    assert len(pcm.data)==16000
    assert pcm.duration_ms==1000
    q=quality(pcm.data)
    assert q["qc_state"]=="passed",q
    assert 5000<q["peak"]<20000
    assert q["sample_rate"]==8000 and q["channels"]==1

def test_real_chromium_opus_decode():
    pcm=decode(CHROMIUM_STREAM_PREFIX,"audio/webm")
    assert 400<=pcm.duration_ms<=480
    assert len(pcm.data)%2==0
    assert quality(pcm.data)["qc_state"]=="failed"
    assert "silence" in quality(pcm.data)["reasons"]

@pytest.mark.parametrize("raw,reason",[(b"\x00"*16000,"silence"),(struct.pack("<h",32767)*8000,"clipping"),(signal(2399),"too_short"),(signal(8000,400),"low_peak"),(b"x","format"),(b"","format")],ids=["silence","clip","short","low-peak","odd","empty"])
def test_qc_reject(raw,reason):
    q=quality(raw)
    assert q["qc_state"]=="failed" and reason in q["reasons"]

def test_qc_boundaries():
    assert quality(signal(2400))["qc_state"]=="passed"
    assert quality(signal(480000))["qc_state"]=="passed"
    assert quality(signal(480001))["reasons"]==["format"]
    assert quality(struct.pack("<h",-32768)*8000)["peak"]==32768
    raw=struct.pack("<h",32767)*40+signal(7960)
    assert "clipping" in quality(raw)["reasons"]

@pytest.mark.parametrize("raw,media",[(b"bad","audio/wav"),(b"bad","audio/webm"),(b"x","audio/mp3"),(b"","audio/wav")],ids=["bad-wav","bad-webm","wrong-type","empty"])
def test_decode_invalid(raw,media):
    with pytest.raises(DecodeInvalid):
        decode(raw,media)

def test_decoder_version_guard(monkeypatch):
    import av
    monkeypatch.setattr(av,"__version__","0.0")
    with pytest.raises(DecoderUnavailable):
        decode(wav(),"audio/wav")
