"""satellite/webcam_keep_bad_frames.py: V4L2 struct layout and ioctl numbers (64-bit Linux)."""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "satellite"))
import webcam_keep_bad_frames as kbf  # noqa: E402


def test_struct_sizes_and_ioctl_numbers_match_the_kernel_headers():
    assert kbf.BUF_SIZE == 88
    assert struct.calcsize(kbf.REQBUFS_FMT) == 20
    assert (kbf.VIDIOC_REQBUFS, kbf.VIDIOC_QUERYBUF) == (0xC0145608, 0xC0585609)
    assert (kbf.VIDIOC_QBUF, kbf.VIDIOC_DQBUF) == (0xC058560F, 0xC0585611)
    assert (kbf.VIDIOC_STREAMON, kbf.VIDIOC_STREAMOFF) == (0x40045612, 0x40045613)


def test_unpack_reads_the_fields_at_their_kernel_offsets():
    b = bytearray(88)
    struct.pack_into("I", b, 0, 2)            # index
    struct.pack_into("I", b, 8, 123456)       # bytesused
    struct.pack_into("I", b, 12, 0x12041)     # flags, error bit 0x40 set
    struct.pack_into("2q", b, 24, 597415, 206782)
    struct.pack_into("I", b, 56, 91)          # sequence
    struct.pack_into("I", b, 64, 4096)        # m.offset
    struct.pack_into("I", b, 72, 4147200)     # length
    info = kbf.unpack_buf(b)
    assert info == {"index": 2, "bytesused": 123456, "flags": 0x12041, "ts": 597415.206782,
                    "sequence": 91, "offset": 4096, "length": 4147200}
    assert info["flags"] & kbf.FLAG_ERROR
