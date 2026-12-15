"""F07 original audio container checks, not decoding or QC.

Only narrow PCM16 RIFF/WAVE and Chromium-style single-track WebM/Opus
are admitted. No external process, codecs, URL fetch or normalization.
"""
import struct
from fractions import Fraction

MAX_BYTES = 20 * 1024 * 1024
MAX_MS = 60_000


class InvalidAudio(ValueError):
    pass


def fail():
    raise InvalidAudio("unsupported or malformed original audio")


def wav(data):
    if len(data)<44 or data[:4]!=b"RIFF" or data[8:12]!=b"WAVE":
        fail()
    if struct.unpack_from("<I",data,4)[0]+8!=len(data):
        fail()
    pos=12
    fmt=payload=None
    chunks=0
    while pos<len(data):
        chunks+=1
        if chunks>1000 or pos+8>len(data):
            fail()
        kind,size=struct.unpack_from("<4sI",data,pos)
        start=pos+8
        end=start+size
        pos=end+(size&1)
        if pos>len(data):
            fail()
        if kind==b"fmt ":
            if fmt is not None or size!=16:
                fail()
            fmt=struct.unpack_from("<HHIIHH",data,start)
        elif kind==b"data":
            if payload is not None or fmt is None:
                fail()
            payload=size
        elif kind not in {b"LIST",b"JUNK",b"bext",b"fact"}:
            fail()
    if fmt is None or not payload:
        fail()
    code,channels,rate,byte_rate,align,bits=fmt
    if (code!=1 or channels not in (1,2) or not 8000<=rate<=96000 or bits!=16
            or align!=channels*2 or byte_rate!=rate*align or payload%align):
        fail()
    duration=Fraction(payload*1000,byte_rate)
    if duration>MAX_MS:
        fail()
    return "audio/wav", max(1,-(-duration.numerator//duration.denominator))


# EBML element IDs and lengths use different variable-width encodings.
def vint(data,pos,end,*,identifier=False):
    if pos>=end or data[pos]==0:
        fail()
    first=data[pos]
    width=9-first.bit_length()
    if width>(4 if identifier else 8) or pos+width>end:
        fail()
    value=int.from_bytes(data[pos:pos+width],"big")
    if identifier:
        return value,pos+width
    value ^= 1<<(7*width)
    return (None if value==(1<<(7*width))-1 else value),pos+width


def elements(data,start,end,*,unknown=()):
    pos=start
    count=0
    while pos<end:
        count+=1
        if count>20000:
            fail()
        ident,pos=vint(data,pos,end,identifier=True)
        size,pos=vint(data,pos,end)
        if size is None:
            if ident not in unknown:
                fail()
            finish=end
        else:
            finish=pos+size
        if finish>end:
            fail()
        yield ident,pos,finish
        pos=finish


# Unknown-length streaming clusters end at the next segment-level element,
# not at EOF. Walk EBML child boundaries; never search for an ID byte pattern
# inside compressed audio. Global Void/CRC belong to the current level.
SEGMENT_LEVEL = frozenset({0x114D9B74,0x1549A966,0x1654AE6B,0x1F43B675,
                           0x1C53BB6B,0x1254C367,0x1043A770,0x1941A469})


def segment_elements(data,start,end):
    pos=start
    count=0
    while pos<end:
        count+=1
        if count>20000:
            fail()
        ident,pos=vint(data,pos,end,identifier=True)
        size,pos=vint(data,pos,end)
        if size is not None:
            finish=pos+size
            if finish>end:
                fail()
        else:
            if ident!=0x1F43B675:
                fail()
            finish=pos
            children=0
            while finish<end:
                child,next_pos=vint(data,finish,end,identifier=True)
                if child in SEGMENT_LEVEL:
                    break
                children+=1
                if children>20000:
                    fail()
                child_size,next_pos=vint(data,next_pos,end)
                if child_size is None or next_pos+child_size>end:
                    fail()
                finish=next_pos+child_size
        yield ident,pos,finish
        pos=finish


def uint(data,a,b):
    if not 1<=b-a<=8:
        fail()
    return int.from_bytes(data[a:b],"big")


def packet_ms(packet):
    # RFC 6716 TOC duration and basic packet framing. Full decoding and
    # acoustic validation deliberately deferred to F08.
    if not 1<=len(packet)<=1276*48+64:
        fail()
    toc=packet[0]
    cfg,code=toc>>3,toc&3
    frame=([10,20,40,60][cfg&3] if cfg<12 else
           [10,20][cfg&1] if cfg<16 else [Fraction(5,2),5,10,20][cfg&3])
    pos=1
    end=len(packet)
    if code==0:
        count=1
        lengths=[end-pos]
    elif code==1:
        count=2
        if (end-pos)%2:
            fail()
        lengths=[(end-pos)//2]*2
    else:
        def length_at():
            nonlocal pos
            if pos>=end:
                fail()
            n=packet[pos];pos+=1
            if n>=252:
                if pos>=end:
                    fail()
                n+=4*packet[pos];pos+=1
            return n
        if code==2:
            count=2
            n=length_at()
            lengths=[n,end-pos-n]
        else:
            if pos>=end:
                fail()
            flags=packet[pos];pos+=1
            count=flags&63
            if not 1<=count<=48:
                fail()
            if flags&64:
                padding=0
                while True:
                    if pos>=end:
                        fail()
                    n=packet[pos];pos+=1
                    padding+=254 if n==255 else n
                    if n!=255:
                        break
                end-=padding
                if end<pos:
                    fail()
            if flags&128:
                lengths=[length_at() for _ in range(count-1)]
                lengths.append(end-pos-sum(lengths))
            else:
                if (end-pos)%count:
                    fail()
                lengths=[(end-pos)//count]*count
    if any(n<0 or n>1275 for n in lengths) or sum(lengths)<=0 or frame*count>120:
        fail()
    return frame*count


def webm(data):
    top=iter(elements(data,0,len(data),unknown=(0x18538067,)))
    header=next(top,None)
    segment=next(top,None)
    if not header or header[0]!=0x1A45DFA3 or not segment or segment[0]!=0x18538067 or next(top,None):
        fail()
    docs=[data[a:b] for i,a,b in elements(data,header[1],header[2]) if i==0x4282]
    if docs!=[b"webm"]:
        fail()
    track=None
    scale=1_000_000
    info_seen=False
    total=Fraction(0)
    last=None
    first=None
    blocks=0
    for ident,a,b in segment_elements(data,segment[1],segment[2]):
        if ident==0x1549A966:
            if info_seen or blocks:
                fail()
            info_seen=True
            vals=[uint(data,x,y) for i,x,y in elements(data,a,b) if i==0x2AD7B1]
            if len(vals)>1:
                fail()
            if vals:
                scale=vals[0]
            if not 1<=scale<=1_000_000_000:
                fail()
        elif ident==0x1654AE6B:
            if track is not None or blocks:
                fail()
            entries=list(elements(data,a,b))
            if len(entries)!=1 or entries[0][0]!=0xAE:
                fail()
            fields={}
            for i,x,y in elements(data,entries[0][1],entries[0][2]):
                if i in fields:
                    fail()
                fields[i]=(x,y)
            if not all(i in fields for i in (0xD7,0x83,0x86,0x63A2)):
                fail()
            track=uint(data,*fields[0xD7])
            x,y=fields[0x86]
            p,q=fields[0x63A2]
            head=data[p:q]
            if (not 1<=track<=126 or uint(data,*fields[0x83])!=2 or data[x:y]!=b"A_OPUS"
                    or len(head)!=19 or head[:8]!=b"OpusHead" or head[8]!=1
                    or head[9] not in (1,2) or head[18]!=0):
                fail()
        elif ident==0x1F43B675:
            if track is None:
                fail()
            stamp=None
            for i,x,y in elements(data,a,b):
                if i==0xE7:
                    if stamp is not None:
                        fail()
                    stamp=uint(data,x,y)
                elif i==0xA3:
                    if stamp is None:
                        fail()
                    tr,pos=vint(data,x,y)
                    if tr!=track or pos+3>=y:
                        fail()
                    offset,flags=struct.unpack_from(">hB",data,pos)
                    if flags&0x06:  # no laced blocks
                        fail()
                    t=Fraction((stamp+offset)*scale,1_000_000)
                    if t<0 or (last is not None and t<last):
                        fail()
                    first=t if first is None else first
                    duration=packet_ms(data[pos+3:y])
                    total+=duration
                    last=t
                    blocks+=1
                    if total>MAX_MS or t+duration>MAX_MS or blocks>24000:
                        fail()
                elif i not in (0xEC,0xBF,0xA7,0xAB):
                    fail()
        elif ident not in (0x114D9B74,0x1C53BB6B,0x1254C367,0xEC,0xBF):
            fail()
    if not blocks or not total:
        fail()
    duration=max(total,last-first+duration)
    return "audio/webm",max(1,-(-duration.numerator//duration.denominator))


def inspect_audio(data):
    if not data or len(data)>MAX_BYTES:
        fail()
    if data.startswith(b"RIFF"):
        return wav(data)
    if data.startswith(bytes.fromhex("1a45dfa3")):
        return webm(data)
    fail()
