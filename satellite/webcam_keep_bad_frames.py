#!/usr/bin/env python3
"""Capture every frame a UVC webcam delivers, including those the driver flags as bad (V4L2_BUF_FLAG_ERROR).

v4l2-ctl leaves error-flagged buffers out of its output, so this talks to V4L2 directly (standard library only,
64-bit Linux). Set the size and frame rate first with v4l2-ctl; the driver keeps them. Frames are only flagged
instead of dropped when uvcvideo's nodrop parameter is 1 (root: /sys/module/uvcvideo/parameters/nodrop).

Usage: webcam_keep_bad_frames.py DEVICE COUNT OUT_PREFIX
Writes OUT_PREFIX.mjpg (frames back to back) and OUT_PREFIX.csv (index, seq, bytesused, flags, error, ts_s, offset).
"""
import fcntl
import mmap
import os
import struct
import sys

BUF_TYPE_VIDEO_CAPTURE = 1
MEMORY_MMAP = 1
FLAG_ERROR = 0x40

# struct v4l2_requestbuffers: count, type, memory, capabilities, flags + reserved[3] bytes -> 20 bytes
REQBUFS_FMT = "5I"
# struct v4l2_buffer on 64-bit: index type bytesused flags field (pad) timeval(2q) timecode(16s) sequence memory
# m(offset as u64 union) length reserved2 request_fd -> 88 bytes
BUF_FMT = "5I4x2q16s2IQ2Ii4x"


def _iowr(nr, size):
    return (3 << 30) | (size << 16) | (ord("V") << 8) | nr


def _iow(nr, size):
    return (1 << 30) | (size << 16) | (ord("V") << 8) | nr


BUF_SIZE = struct.calcsize(BUF_FMT)
VIDIOC_REQBUFS = _iowr(8, struct.calcsize(REQBUFS_FMT))
VIDIOC_QUERYBUF = _iowr(9, BUF_SIZE)
VIDIOC_QBUF = _iowr(15, BUF_SIZE)
VIDIOC_DQBUF = _iowr(17, BUF_SIZE)
VIDIOC_STREAMON = _iow(18, 4)
VIDIOC_STREAMOFF = _iow(19, 4)


def pack_buf(index=0):
    return bytearray(struct.pack(BUF_FMT, index, BUF_TYPE_VIDEO_CAPTURE, 0, 0, 0, 0, 0, b"\0" * 16, 0,
                                 MEMORY_MMAP, 0, 0, 0, 0))


def unpack_buf(b):
    (index, _type, bytesused, flags, _field, sec, usec, _tc, sequence, _mem, offset, length, _r2,
     _rfd) = struct.unpack(BUF_FMT, bytes(b))
    return {"index": index, "bytesused": bytesused, "flags": flags, "ts": sec + usec / 1e6,
            "sequence": sequence, "offset": offset, "length": length}


def main():
    assert BUF_SIZE == 88, BUF_SIZE
    dev, count, prefix = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    fd = os.open(dev, os.O_RDWR)
    req = bytearray(struct.pack(REQBUFS_FMT, 4, BUF_TYPE_VIDEO_CAPTURE, MEMORY_MMAP, 0, 0))
    fcntl.ioctl(fd, VIDIOC_REQBUFS, req)
    nbuf = struct.unpack(REQBUFS_FMT, req)[0]
    maps = []
    for i in range(nbuf):
        b = pack_buf(i)
        fcntl.ioctl(fd, VIDIOC_QUERYBUF, b)
        info = unpack_buf(b)
        maps.append(mmap.mmap(fd, info["length"], mmap.MAP_SHARED, mmap.PROT_READ, offset=info["offset"]))
        fcntl.ioctl(fd, VIDIOC_QBUF, b)
    fcntl.ioctl(fd, VIDIOC_STREAMON, struct.pack("i", BUF_TYPE_VIDEO_CAPTURE))
    off = 0
    with open(prefix + ".mjpg", "wb") as fv, open(prefix + ".csv", "w") as fc:
        fc.write("index,seq,bytesused,flags,error,ts_s,offset\n")
        try:
            for k in range(count):
                b = pack_buf()
                fcntl.ioctl(fd, VIDIOC_DQBUF, b)
                info = unpack_buf(b)
                n = info["bytesused"]
                fv.write(maps[info["index"]][:n])
                fc.write("%d,%d,%d,0x%x,%d,%.6f,%d\n" % (k, info["sequence"], n, info["flags"],
                                                         1 if info["flags"] & FLAG_ERROR else 0, info["ts"], off))
                off += n
                fcntl.ioctl(fd, VIDIOC_QBUF, b)
        finally:
            fcntl.ioctl(fd, VIDIOC_STREAMOFF, struct.pack("i", BUF_TYPE_VIDEO_CAPTURE))
            for m in maps:
                m.close()
            os.close(fd)


if __name__ == "__main__":
    main()
