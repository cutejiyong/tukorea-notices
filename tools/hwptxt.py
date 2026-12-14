"""HWP(5.x) 파일에서 본문 텍스트만 뽑아 출력합니다. 사용법: python tools/hwptxt.py 파일.hwp  (pip install olefile)"""
import sys, zlib, struct, olefile
f = olefile.OleFileIO(sys.argv[1])
hdr = f.openstream('FileHeader').read(); comp = hdr[36] & 1
secs = sorted([e for e in f.listdir() if e[0]=='BodyText'], key=lambda e:int(e[1][7:]))
for s in secs:
    d = f.openstream(s).read()
    if comp: d = zlib.decompress(d, -15)
    i = 0
    while i < len(d):
        h = struct.unpack_from('<I', d, i)[0]; i += 4
        tag, lvl, size = h & 0x3ff, (h>>10)&0x3ff, h>>20
        if size == 0xfff: size = struct.unpack_from('<I', d, i)[0]; i += 4
        if tag == 67:
            raw = d[i:i+size]; out=[]; j=0
            while j < len(raw):
                c = struct.unpack_from('<H', raw, j)[0]
                if c < 32:
                    if c in (1,2,3,4,5,6,7,8,11,12,14,15,16,17,18,19,20,21,22,23): j += 16; continue
                    if c == 9: out.append('\t')
                    j += 2; continue
                out.append(chr(c)); j += 2
            print(''.join(out))
        i += size
