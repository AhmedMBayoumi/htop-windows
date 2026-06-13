"""Generate Images/icon.png (htop-style meter bars) using only the stdlib."""
import os, struct, zlib

W = H = 64
BG = (13, 13, 13)
GREEN = (0, 205, 0); YELLOW = (205, 205, 0); RED = (205, 0, 0); CYAN = (0, 205, 205)

# build rows of RGB pixels
px = [[BG for _ in range(W)] for _ in range(H)]

# draw 5 horizontal "meters", each filled to a different level with g/y/r
bars = [(10, 0.55), (20, 0.85), (30, 0.40), (40, 0.95), (50, 0.70)]
for top, frac in bars:
    fill = int((W - 12) * frac)
    for x in range(6, W - 6):
        on = x - 6 < fill
        pos = (x - 6) / float(W - 12)
        col = (GREEN if pos < 0.55 else YELLOW if pos < 0.8 else RED) if on else (40, 40, 40)
        for y in range(top, top + 6):
            if 0 <= y < H:
                px[y][x] = col

# top cyan title strip
for x in range(4, W - 4):
    for y in range(3, 7):
        px[y][x] = CYAN

# encode PNG (truecolor, 8-bit)
raw = bytearray()
for y in range(H):
    raw.append(0)  # filter type 0
    for x in range(W):
        raw += bytes(px[y][x])

def chunk(tag, data):
    c = tag + data
    return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xffffffff)

png = b"\x89PNG\r\n\x1a\n"
png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
png += chunk(b"IEND", b"")

out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Images")
os.makedirs(out_dir, exist_ok=True)
with open(os.path.join(out_dir, "icon.png"), "wb") as f:
    f.write(png)
print("wrote", os.path.join(out_dir, "icon.png"), len(png), "bytes")
