"""Makes a compressed model count exactly on every processor.

Its numbers are stored as signed bytes. Processors without the VNNI instructions (Intel before about 2021, AMD before
Ryzen 7000) multiply those with an intermediate result that is too small for them, and the recognizer then hears
something else. Unsigned bytes do not have this problem. Moving every number and its zero up by 128 does not change what
the model computes, and the file keeps its size.
"""
from __future__ import annotations

import mmap
from collections.abc import Iterator
from pathlib import Path

import numpy as np

_INT8, _UINT8 = 3, 2  # TensorProto.DataType


def _varint(b: mmap.mmap, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        c = b[at]
        at += 1
        value |= (c & 0x7F) << shift
        if c < 0x80:
            return value, at
        shift += 7


def _fields(b: mmap.mmap, at: int, end: int) -> Iterator[tuple[int, int, int, int]]:
    """(number of the field, where it begins, where its content begins, where it ends) in a protobuf message."""
    while at < end:
        began = at
        key, at = _varint(b, at)
        kind = key & 7
        if kind == 0:
            start, (_, at) = at, _varint(b, at)
        elif kind == 2:
            size, start = _varint(b, at)
            at = start + size
        elif kind in (1, 5):
            start, at = at, at + (8 if kind == 1 else 4)
        else:
            raise ValueError("not a model")
        yield key >> 3, began, start, at
    if at != end:
        raise ValueError("not a model")


def unsigned(path: Path) -> int:
    """Rewrite the weights of all MatMulInteger steps in place. Returns how many there were to do."""
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as b:
        graph = [(start, end) for n, _, start, end in _fields(b, 0, len(b)) if n == 7][0]
        weights, zeros, tensors = set(), set(), []
        for n, _, start, end in _fields(b, *graph):
            if n == 1:  # a step
                parts = [(k, b[s:e]) for k, _, s, e in _fields(b, start, end) if k in (1, 4)]
                inputs = [v for k, v in parts if k == 1]
                if (4, b"MatMulInteger") in parts:
                    if len(inputs) != 4:
                        raise ValueError("a zero is missing")
                    weights.add(inputs[1])
                    zeros.add(inputs[3])
            elif n == 5:  # stored numbers
                tensors.append((start, end))
        plan = []
        for start, end in tensors:
            at = {k: (began, s, e) for k, began, s, e in _fields(b, start, end)}
            name = b[at[8][1] : at[8][2]] if 8 in at else b""
            if name not in weights | zeros or b[at[2][1]] != _INT8:
                continue
            if name in weights and 9 in at:
                plan.append((at[2][1], at[9]))
            elif name in zeros and 5 in at and 9 not in at and b[at[5][0]] == 5 << 3 | 2 and not np.frombuffer(b, np.uint8, at[5][2] - at[5][1], at[5][1]).any():
                plan.append((at[2][1], at[5]))  # a list of zeros takes one byte each, like the bytes that replace it
            else:
                raise ValueError("stored in another way")
        for kind, (began, start, end) in plan:
            values = np.frombuffer(b, np.uint8, end - start, start)
            values ^= 0x80
            del values  # the file cannot be closed while something looks into it
            b[kind] = _UINT8
            b[began] = 9 << 3 | 2  # raw bytes
        b.flush()
        return len(plan)


__all__ = ["unsigned"]
