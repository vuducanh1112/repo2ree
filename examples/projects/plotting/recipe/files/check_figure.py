import struct

with open("figure.png", "rb") as figure:
    head = figure.read(24)
assert head[:8] == b"\x89PNG\r\n\x1a\n", "figure.png is not a PNG"
size = struct.unpack(">II", head[16:24])
assert size == (800, 600), f"figure.png is {size[0]}x{size[1]}, not 800x600"
