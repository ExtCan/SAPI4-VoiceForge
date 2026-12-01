import struct, sys
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled/streams/sam.vce/'
d = open(R + 'AltUnits.bin', 'rb').read()
sz = struct.unpack_from('<i', d, 0)[0]
data = d[4:4 + sz]
print('size', sz, len(d))
pos = 0
p = 0
while pos < len(data):
    cnt = struct.unpack_from('<i', data, pos)[0]; pos += 4
    for j in range(cnt):
        e = data.index(b'\0', pos); s = data[pos:e]; pos = e + 1
        flags = data[pos]; pos += 1
        opt = []
        for bit in (4, 8):
            if flags & bit:
                opt.append(data[pos:pos + 5]); pos += 5  # guess
        n16 = struct.unpack_from('<h', data, pos)[0]; pos += 2
        arr = struct.unpack_from('<%dh' % n16, data, pos); pos += 2 * n16
        e = data.index(b'\0', pos); s2 = data[pos:e]; pos = e + 1
        print('phone', p, 'rec', j, 'ctx', list(s), 'flags', flags, opt, 'n', n16, 'units', arr, 'tail', list(s2))
    p += 1
print('phones', p, 'end', pos)
