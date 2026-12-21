"""Bounded fragmented-MP4 protocol for the camera-only video connection.

FFmpeg emits a single H.264 track, one independent keyframe-led media fragment
per GOP. Send the initialization pair and each moof/mdat pair as one message.
No video is written to disk.
"""
import asyncio
import struct

MAX_INIT = 256 * 1024
MAX_FRAGMENT = 512 * 1024


def boxes(data: bytes):
    offset = 0
    result = []
    while offset < len(data):
        if len(data) - offset < 8:
            raise ValueError("Incomplete MP4 box")
        size, kind = struct.unpack_from(">I4s", data, offset)
        header = 8
        if size == 1:
            if len(data) - offset < 16:
                raise ValueError("Incomplete extended MP4 box")
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            header = 16
        if size < header or offset + size > len(data):
            raise ValueError("Invalid MP4 box size")
        result.append((kind, offset, offset + size))
        offset += size
    return result


def initialization_mime(data: bytes):
    if not 16 <= len(data) <= MAX_INIT or [b[0] for b in boxes(data)] != [b"ftyp", b"moov"]:
        raise ValueError("Expected bounded ftyp + moov")
    # Read the actual AVC decoder configuration (profile, compatibility,
    # level) from FFmpeg's avcC box, not an assumed device codec.
    index = data.find(b"avcC")
    if index < 4 or index + 8 > len(data):
        raise ValueError("Missing H.264 decoder configuration")
    size = struct.unpack_from(">I", data, index - 4)[0]
    if size < 15 or index - 4 + size > len(data) or data[index + 4] != 1:
        raise ValueError("Invalid H.264 decoder configuration")
    codec = data[index + 5:index + 8].hex().upper()
    if data[index + 5] != 66:  # constrained baseline for mobile compatibility
        raise ValueError("Expected H.264 baseline video")
    return 'video/mp4; codecs="avc1.' + codec + '"'


def validate_fragment(data: bytes):
    if not 16 <= len(data) <= MAX_FRAGMENT or [b[0] for b in boxes(data)] != [b"moof", b"mdat"]:
        raise ValueError("Expected bounded moof + mdat")


async def read_box(reader, limit):
    head = await reader.readexactly(8)
    size, kind = struct.unpack(">I4s", head)
    if size == 1:
        ext = await reader.readexactly(8)
        head += ext
        size = struct.unpack(">Q", ext)[0]
    if size < len(head) or size > limit:
        raise ValueError("Unexpected MP4 box length")
    return kind, head + await reader.readexactly(size - len(head))


async def read_pair(reader, expected, limit):
    kind1, first = await read_box(reader, limit)
    kind2, second = await read_box(reader, limit - len(first))
    if (kind1, kind2) != expected:
        raise ValueError("Unexpected MP4 box sequence")
    return first + second
