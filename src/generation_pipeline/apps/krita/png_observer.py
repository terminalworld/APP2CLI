from __future__ import annotations
import hashlib,struct,zlib
from pathlib import Path
def observe_bytes(data):
    if data[:8]!=b'\x89PNG\r\n\x1a\n': raise ValueError("not PNG")
    pos=8; chunks=[]; width=height=depth=color=interlace=None
    while pos<len(data):
        size=struct.unpack('>I',data[pos:pos+4])[0]; kind=data[pos+4:pos+8]; body=data[pos+8:pos+8+size]; pos+=12+size
        if kind==b'IHDR': width,height,depth,color,_,_,interlace=struct.unpack('>IIBBBBB',body)
        if kind==b'IDAT': chunks.append(body)
        if kind==b'IEND': break
    if depth!=8 or color!=6 or interlace!=0: raise ValueError("observer requires RGBA8 non-interlaced PNG")
    raw=zlib.decompress(b''.join(chunks)); stride=width*4; previous=bytearray(stride); pixels=bytearray(); offset=0
    def paeth(a,b,c):
        p=a+b-c; pa=abs(p-a); pb=abs(p-b); pc=abs(p-c); return a if pa<=pb and pa<=pc else b if pb<=pc else c
    for _ in range(height):
        mode=raw[offset]; scan=bytearray(raw[offset+1:offset+1+stride]); offset+=stride+1
        for i in range(stride):
            left=scan[i-4] if i>=4 else 0; up=previous[i]; upper_left=previous[i-4] if i>=4 else 0
            if mode==1: scan[i]=(scan[i]+left)&255
            elif mode==2: scan[i]=(scan[i]+up)&255
            elif mode==3: scan[i]=(scan[i]+((left+up)//2))&255
            elif mode==4: scan[i]=(scan[i]+paeth(left,up,upper_left))&255
            elif mode!=0: raise ValueError("invalid PNG filter")
        pixels.extend(scan); previous=scan
    return {"width":width,"height":height,"rgba_sha256":hashlib.sha256(pixels).hexdigest(),"nonzero_bytes":sum(value!=0 for value in pixels)}
def observe(path): return observe_bytes(Path(path).read_bytes())
