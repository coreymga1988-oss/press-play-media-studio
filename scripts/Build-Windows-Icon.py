#!/usr/bin/env python3
"""Convert a Windows .ico file into a minimal amd64 COFF .syso resource object.

Uses only the Python standard library so Windows builds do not need windres,
Resource Hacker, Pillow, or another system-wide resource compiler.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

COFF_MACHINE_AMD64 = 0x8664
IMAGE_REL_AMD64_ADDR32NB = 0x0003
IMAGE_SCN_CNT_INITIALIZED_DATA = 0x00000040
IMAGE_SCN_MEM_READ = 0x40000000
RT_ICON = 3
RT_GROUP_ICON = 14
LANG_NEUTRAL_US_ENGLISH = 0x0409


def align(value: int, boundary: int = 4) -> int:
    return (value + boundary - 1) & ~(boundary - 1)


def parse_ico(data: bytes) -> list[dict[str, object]]:
    if len(data) < 6:
        raise ValueError('ICO file is truncated')
    reserved, kind, count = struct.unpack_from('<HHH', data, 0)
    if reserved != 0 or kind != 1 or count < 1:
        raise ValueError('Input is not a valid Windows icon (.ico) file')
    if len(data) < 6 + count * 16:
        raise ValueError('ICO directory is truncated')

    entries = []
    for i in range(count):
        off = 6 + i * 16
        width, height, colors, _reserved, planes, bits, size, offset = struct.unpack_from('<BBBBHHII', data, off)
        end = offset + size
        if size <= 0 or offset < 6 + count * 16 or end > len(data):
            raise ValueError(f'ICO image entry {i + 1} has an invalid data range')
        image = data[offset:end]
        entries.append({
            'width': width,
            'height': height,
            'colors': colors,
            'planes': planes or 1,
            'bits': bits,
            'data': image,
        })
    return entries


def resource_directory(entries: list[tuple[int, int]]) -> bytes:
    # IMAGE_RESOURCE_DIRECTORY + IMAGE_RESOURCE_DIRECTORY_ENTRY[]
    header = struct.pack('<IIHHHH', 0, 0, 0, 0, 0, len(entries))
    return header + b''.join(struct.pack('<II', resource_id, target) for resource_id, target in entries)


def build_resource_object(ico_bytes: bytes) -> bytes:
    icons = parse_ico(ico_bytes)
    count = len(icons)

    # Lay out the resource directory tree and data-entry table.
    root_off = 0
    icon_type_off = 16 + 2 * 8
    icon_type_size = 16 + count * 8
    next_off = icon_type_off + icon_type_size

    icon_id_dirs: list[int] = []
    for _ in icons:
        icon_id_dirs.append(next_off)
        next_off += 16 + 8

    group_type_off = next_off
    group_id_off = group_type_off + 16 + 8
    data_entries_off = group_id_off + 16 + 8
    data_entry_offsets = [data_entries_off + 16 * i for i in range(count + 1)]
    payload_off = align(data_entries_off + 16 * (count + 1))

    # Resource data payload: individual image blobs followed by RT_GROUP_ICON.
    payloads: list[bytes] = [item['data'] for item in icons]  # type: ignore[list-item]
    group = bytearray(struct.pack('<HHH', 0, 1, count))
    for idx, item in enumerate(icons, start=1):
        group.extend(struct.pack(
            '<BBBBHHIH',
            int(item['width']), int(item['height']), int(item['colors']), 0,
            int(item['planes']), int(item['bits']), len(item['data']), idx,  # type: ignore[arg-type]
        ))
    payloads.append(bytes(group))

    data_offsets: list[int] = []
    cursor = payload_off
    for blob in payloads:
        data_offsets.append(cursor)
        cursor = align(cursor + len(blob))
    section = bytearray(cursor)

    # Root directory: RT_ICON and RT_GROUP_ICON.
    section[root_off:root_off + 32] = resource_directory([
        (RT_ICON, 0x80000000 | icon_type_off),
        (RT_GROUP_ICON, 0x80000000 | group_type_off),
    ])

    # RT_ICON type -> one numeric ID directory per image.
    icon_type_entries = []
    for idx, directory_off in enumerate(icon_id_dirs, start=1):
        icon_type_entries.append((idx, 0x80000000 | directory_off))
    section[icon_type_off:icon_type_off + icon_type_size] = resource_directory(icon_type_entries)

    # Each icon ID -> English (US) language -> resource data entry.
    for idx, directory_off in enumerate(icon_id_dirs):
        section[directory_off:directory_off + 24] = resource_directory([
            (LANG_NEUTRAL_US_ENGLISH, data_entry_offsets[idx]),
        ])

    section[group_type_off:group_type_off + 24] = resource_directory([
        (1, 0x80000000 | group_id_off),
    ])
    section[group_id_off:group_id_off + 24] = resource_directory([
        (LANG_NEUTRAL_US_ENGLISH, data_entry_offsets[-1]),
    ])

    # Data entries hold section-relative offsets; COFF ADDR32NB relocations add
    # the eventual .rsrc section RVA when the Go linker lays out the PE image.
    relocation_offsets = []
    for idx, (entry_off, data_off, blob) in enumerate(zip(data_entry_offsets, data_offsets, payloads)):
        struct.pack_into('<IIII', section, entry_off, data_off, len(blob), 0, 0)
        relocation_offsets.append(entry_off)

    for data_off, blob in zip(data_offsets, payloads):
        section[data_off:data_off + len(blob)] = blob

    # COFF file header, one .rsrc section, and one section symbol + aux record.
    file_header_size = 20
    section_header_size = 40
    raw_pointer = file_header_size + section_header_size
    reloc_pointer = raw_pointer + len(section)
    relocations = b''.join(struct.pack('<IIH', off, 0, IMAGE_REL_AMD64_ADDR32NB) for off in relocation_offsets)
    symbol_pointer = reloc_pointer + len(relocations)

    coff_header = struct.pack(
        '<HHIIIHH', COFF_MACHINE_AMD64, 1, 0, symbol_pointer, 2, 0, 0,
    )
    section_header = struct.pack(
        '<8sIIIIIIHHI',
        b'.rsrc\0\0\0', 0, 0, len(section), raw_pointer,
        reloc_pointer, 0, len(relocation_offsets), 0,
        IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ,
    )
    section_symbol = struct.pack('<8sIhHBB', b'.rsrc\0\0\0', 0, 1, 0, 3, 1)
    aux_symbol = struct.pack('<IHHIHB3s', len(section), len(relocation_offsets), 0, 0, 0, 0, b'\0\0\0')

    return bytes(coff_header + section_header + section + relocations + section_symbol + aux_symbol + struct.pack('<I', 4))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ico', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()

    ico_bytes = args.ico.read_bytes()
    obj = build_resource_object(ico_bytes)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(obj)
    print(f'Created {args.output} ({len(obj):,} bytes) from {args.ico.name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
