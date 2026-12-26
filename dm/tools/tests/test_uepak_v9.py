"""Pak v9's frozen memory image and optional legacy index, using synthetic files only."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/gfx/tools'), str(Path(__file__).parent)]
import uepak
import test_uepak_iostore as iostore
from test_uepak_v8 import entry, pak as pak8
from test_uepak_key import aes_encrypt

ss = iostore.ss


def frozen_pak(path, files, key=None, mount='../../../'):
    """Build a UE4 memory image with holes in both sparse maps and backward string pointers.
    files = [(path, raw bytes, compress)]; file data has serialized headers, never frozen headers."""
    body, index, labels = bytearray(), bytearray(88), {}

    def alloc(data):
        index.extend(bytes(-len(index) % 8))
        at = len(index); index.extend(data)
        return at
    def ptr(at, target):
        struct.pack_into('<q', index, at, ((target - at) << 1) | 1)
    def array(at, target, n):
        ptr(at, target); struct.pack_into('<ii', index, at + 8, n, n)
    def string(at, text):
        raw = (text + '\0').encode('utf-16-le')
        array(at, alloc(raw), len(raw) // 2)
    def sparse(at, stride, count):
        # Slot 0 is free and deliberately contains invalid pointers and indices.
        target = alloc(bytes([255]) * stride + bytes(stride * count))
        array(at, target, count + 1)
        bits = alloc(struct.pack('<I', ((1 << count) - 1) << 1))
        ptr(at + 16, bits)
        struct.pack_into('<iiii', index, at + 24, count + 1, 32, 0, 1)
        return [target + stride * (i + 1) for i in range(count)]

    string(0, mount)
    entries = alloc(bytes(80 * len(files))); array(16, entries, len(files))
    directories = {}
    for i, (name, data, comp) in enumerate(files):
        off, blocks = len(body), []
        chunks = [zlib.compress(data[j:j + 64]) for j in range(0, len(data), 64)] if comp else []
        cur = 53 + (4 + 16 * len(chunks) if comp else 0)
        for chunk in chunks: blocks.append((cur, cur + len(chunk))); cur += len(chunk)
        stored = b''.join(chunks) if comp else data
        body.extend(entry(off, len(stored), len(data), int(comp), blocks, 64 if comp else 0) + stored)
        at = entries + i * 80
        struct.pack_into('<qqq', index, at, off, len(stored), len(data))
        if blocks: array(at + 48, alloc(b''.join(struct.pack('<qq', *b) for b in blocks)), len(blocks))
        struct.pack_into('<IiB', index, at + 64, 64 if comp else 0, int(comp), 0)
        dn, fn = name.rsplit('/', 1)
        directories.setdefault(dn + '/', []).append((fn, i))
    for at, (dn, names) in zip(sparse(32, 80, len(directories)), directories.items()):
        string(at, dn)
        # Allocate names first to force signed backward pointer displacements.
        strings = [alloc((fn + '\0').encode('utf-16-le')) for fn, _ in names]
        for item, text, (fn, i) in zip(sparse(at + 16, 32, len(names)), strings, names):
            array(item, text, len((fn + '\0').encode('utf-16-le')) // 2)
            struct.pack_into('<i', index, item + 16, i)
            labels[dn + fn] = item
    raw = bytes(index)
    encoded = aes_encrypt(key, raw + bytes(-len(raw) % 16)) if key else raw
    names = b'Zlib'.ljust(32, b'\0') + bytes(32 * 4)
    footer = bytes(16) + bytes([bool(key)]) + struct.pack('<IIQQ', uepak.PAK_MAGIC, 9, len(body), len(raw)) + bytes(20) + b'\1' + names
    path.write_bytes(body + encoded + footer)
    return raw, labels


def shader_record():
    code = ss.GFX_MAGIC + bytes(0x7c)
    ctl = bytearray(0x880)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x704, len(code))
    return b'LSLGSP' + struct.pack('<I', len(code)) + code + struct.pack('<I', len(ctl)) + ctl


class Version9(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name) / 'pakchunk0-Switch.pak'
        self.data = b'LSLG' + bytes(range(256)) * 3
        self.files = [('Game/Content/\u706b.uexp', self.data, True), ('Engine/Config/a.ini', b'[x]\n', False)]
        self.index, self.labels = frozen_pak(self.p, self.files)

    def test_footer(self):
        with self.p.open('rb') as f:
            enc, _, _, methods, ver = uepak.footer(f)
            self.assertTrue(uepak.frozen_index(f, ver))
        self.assertEqual((enc, ver, methods), (0, 9, ['Zlib', '', '', '', '']))

    def test_sparse_maps_utf16_and_multiblock_files(self):
        p = uepak.Pak(str(self.p)); self.addCleanup(p.f.close)
        self.assertEqual(p.mount, '../../../')
        self.assertEqual(set(p.files), {f[0] for f in self.files})
        for name, data, _ in self.files: self.assertEqual(p.read(name), data)
        self.assertTrue(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=True), [str(self.p)])

    def test_nonfrozen_v9_still_uses_serialized_entries(self):
        pak8(self.p, self.files)
        data = bytearray(self.p.read_bytes())
        struct.pack_into('<I', data, len(data) - 200, 9)
        data[-160:-160] = b'\0'
        self.p.write_bytes(data)
        p = uepak.Pak(str(self.p)); self.addCleanup(p.f.close)
        for name, raw, _ in self.files: self.assertEqual(p.read(name), raw)

    def test_bad_frozen_flag_and_wrong_footer_layout(self):
        original = self.p.read_bytes()
        for pos, value in ((len(original) - 161, 2), (len(original) - 201, 8)):
            with self.subTest(pos=pos):
                data = bytearray(original); data[pos] = value; self.p.write_bytes(data)
                with self.p.open('rb') as f, self.assertRaises(ValueError): uepak.footer(f)

    def test_damaged_pointer_array_bitmap_and_file_reference(self):
        changes = [(0, '<q', 0), (0, '<q', (len(self.index) << 2) | 1), (24, '<i', -1), (56, '<i', 0),
                   (self.labels[self.files[0][0]] + 16, '<i', 500)]
        for at, fmt, value in changes:
            with self.subTest(at=at, value=value):
                data = bytearray(self.index); struct.pack_into(fmt, data, at, value)
                with self.assertRaises(ValueError): uepak.frozen_pak_index(data, ['Zlib'], 'synthetic index')

    def test_shader_archive_and_audio_classification(self):
        frozen_pak(self.p, [('Engine/ShaderArchive-Global.ushaderbytecode', b'library', False)])
        self.assertIs(uepak.inline_shaders(str(self.p)), False)
        frozen_pak(self.p, [('Stream/demo.awb', b'audio', False)])
        self.assertIsNone(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=False), [])

    def test_inline_iostore_without_a_global_cache_name(self):
        frozen_pak(self.p, [])
        record = shader_record()
        chunk = iostore.chunk_id(1, uepak.IO_EXPORT_BUNDLE_427)
        toc = iostore.container(self.p.parent, self.p.with_suffix('.utoc').name,
                                [(chunk, struct.pack('<I', len(record)) + record)], version=2)
        self.addCleanup(ss._PAKS.pop, str(toc), None)
        jobs, _ = ss.ue_legacy_jobs([(str(p), p.name) for p in (self.p, toc)])
        self.assertEqual(jobs, [(str(toc), toc.name, (ss.UE_IO, (0,)))])
        _, shaders, _, _ = ss.scan_file(jobs[0])
        self.assertEqual([s[1] for s in shaders.values()], ['ps'])

    def test_unscheduled_ue_containers_are_skipped_without_reading_whole(self):
        # Non-inline UE games keep multi-GB .ucas and .pak files out of ue_legacy_jobs; scan_file must skip them instead of reading them whole.
        record = shader_record()
        frozen_pak(self.p, [('Game/ShaderArchive-Global.ushaderbytecode', record, False)])
        toc = iostore.container(self.p.parent, self.p.with_suffix('.utoc').name,
                                [(iostore.chunk_id(1, uepak.IO_EXPORT_BUNDLE_427), record)], version=2)
        ucas = toc.with_suffix('.ucas')
        part = toc.with_name(toc.stem + '_s1.ucas')
        part.write_bytes(record)
        for path in (self.p, toc, ucas, part):
            with self.subTest(path=path.name):
                _, shaders, _, _ = ss.scan_file((str(path), path.name))
                self.assertEqual(shaders, {})

    def test_mixed_pak_supplies_both_shader_sources(self):
        cache = 'Engine/GlobalShaderCache-GLSL_SWITCH.bin'
        archive = 'ShaderArchive-Game.ushaderbytecode'
        record = shader_record()
        frozen_pak(self.p, [(cache, struct.pack('<I', len(record)) + record, True),
                            (f'Game/{archive}', iostore.IoStore.decoded_archive([(record, 3)]), True)])
        self.addCleanup(ss._PAKS.pop, str(self.p), None)
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=True), [str(self.p)])
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=False), [str(self.p)])
        jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, (cache,)))])
        _, shaders, _, _ = ss.scan_file(jobs[0])
        self.assertEqual([s[1] for s in shaders.values()], ['ps'])
        work, out = self.p.parent / 'work', self.p.parent / 'ue_shaders'
        listing, need_oodle = uepak.job(self.tmp.name, 'unused-main', str(work))
        self.assertEqual(([entry['name'] for entry in listing], need_oodle), ([archive], 0))
        self.assertEqual(uepak.finish(str(work), str(out)), [archive])
        self.assertEqual([s[1] for s in ss.ue_shaders((out / archive).read_bytes(), archive)], ['ps'])

    def test_empty_and_deleted_files(self):
        frozen_pak(self.p, [])
        self.assertIsNone(uepak.inline_shaders(str(self.p)))
        index, _ = frozen_pak(self.p, [('Game/gone.uexp', b'', False)])
        data = bytearray(index)
        entries = 16 + (struct.unpack_from('<q', data, 16)[0] >> 1)
        data[entries + 72] = 2
        self.assertEqual(uepak.frozen_pak_index(data, ['Zlib'], 'index'), ('../../../', {}))

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_encrypted_index_and_key_search(self):
        key = bytes(range(32))
        frozen_pak(self.p, self.files, key)
        self.assertFalse(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.find_key(b'', 0, 0, str(self.p), first=[bytes(32), key]), key)
        self.assertEqual(uepak.find_key(bytes(64) + key + bytes(64), 0, 160, str(self.p)), key)
        p = uepak.Pak(str(self.p), key); self.addCleanup(p.f.close)
        self.assertEqual(p.read(self.files[0][0]), self.data)
        self.assertTrue(uepak.inline_shaders(str(self.p), key))

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_encrypted_utf16_mount_is_discovered_by_the_split(self):
        key = bytes(range(32))
        frozen_pak(self.p, self.files[:1], key, mount='/\u30b2\u30fc\u30e0\u3000Data/')
        with patch.object(uepak, 'nso_image', return_value=(bytes(64) + key + bytes(64), 0, 160)):
            jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)], mains=['main'])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, (self.files[0][0],), key))])


# --- Guilty Gear Strive's pak shape (universal workflow): version 9, encrypted index, lowercase 'zstd' ---
# Synthetic paks only; the key forms and method dispatch the first runs broke on.
import base64 as _base64
import gzip as _gzip
import os as _os

_METHODS9 = ['Zlib', 'Gzip', 'Oodle', 'LZ4', 'Zstd']

def _lslg_record():
    code = bytes(range(64))
    ctl = bytearray(0x880)
    ctl[:4] = b'\x34\x12\x76\x98'
    struct.pack_into('<I', ctl, 0x704, len(code))
    return b'LSLGSP' + b'\0' * 10 + struct.pack('<I', len(code)) + code + struct.pack('<I', len(ctl)) + bytes(ctl)

def _entry_head(off, size, raw, meth, blocks, flags=0, bsz=0):
    b = struct.pack('<qqqi', off, size, raw, meth) + bytes(20)
    if meth:
        b += struct.pack('<i', len(blocks)) + b''.join(struct.pack('<qq', s, e) for s, e in blocks)
    return b + struct.pack('<BI', flags, bsz)

def _data_section(files):
    out, entries = bytearray(), []
    for name, raw, meth in files:
        stored = zlib.compress(raw) if meth == 1 else raw
        off = len(out)
        blocks = [(53 + 4 + 16, 53 + 4 + 16 + len(stored))] if meth else []
        out += _entry_head(off, len(stored), len(raw), meth, blocks, bsz=len(raw) if meth else 0) + stored
        entries.append((name, off, len(stored), len(raw), meth, blocks, len(raw) if meth else 0))
    return bytes(out), entries

def _footer9(version, ioff, isz, frozen=0, methods=_METHODS9, enc=0, guid=bytes(16)):
    names = b''.join(m.encode().ljust(32, b'\0') for m in methods)
    b = guid + bytes([enc]) + struct.pack('<IIQQ', uepak.PAK_MAGIC, version, ioff, isz) + bytes(20)
    if version == 9:
        b += bytes([frozen])
    return b + names

def _fstr(s):
    b = s.encode() + b'\0'
    return struct.pack('<i', len(b)) + b

def _fstr16(s):
    return struct.pack('<i', -(len(s) + 1)) + (s + '\0').encode('utf-16-le')

def _legacy_pak(root, version=9, frozen=0, key=None, mount='../../../', mount_utf16=False, guid=bytes(16)):
    uexp = struct.pack('<i', len(zlib.compress(_lslg_record()))) + zlib.compress(_lslg_record())
    files = [('RED/Content/Mat.uexp', uexp, 0),
             ('Engine/GlobalShaderCache-GLSL_SWITCH.bin', _lslg_record() * 3, 1)]
    data, entries = _data_section(files)
    index = (_fstr16(mount) if mount_utf16 else _fstr(mount)) + struct.pack('<i', len(entries))
    for name, off, size, raw, meth, blocks, bsz in entries:
        index += _fstr(name) + _entry_head(off, size, raw, meth, blocks, bsz=bsz)
    path = root / 'pakchunk0-Switch.pak'
    if key is not None:
        index = uepak._aes_ecb(key, index + bytes(-len(index) % 16), encrypt=True)
    path.write_bytes(data + index + _footer9(version, len(data), len(index), frozen, enc=bool(key), guid=guid))
    return path, files

class _FrozenBuilder:
    def __init__(self, root_size=88):
        self.b = bytearray(root_size)
    def alloc(self, data, align=8):
        while len(self.b) % align:
            self.b += b'\0'
        at = len(self.b); self.b += data; return at
    def header(self, at, data, num, align=8):
        data_at = self.alloc(data, align)
        struct.pack_into('<qii', self.b, at, ((data_at - at) << 1) | 1, num, num)
    def string(self, at, s):
        raw = (s + '\0').encode('utf-16-le')
        self.header(at, raw, len(s) + 1, align=2)
    def sparse(self, at, slots, stride):
        bits = 0
        for i, (live, _) in enumerate(slots):
            if live: bits |= 1 << i
        data_at = self.alloc(bytes(stride * len(slots)))
        struct.pack_into('<qii', self.b, at, ((data_at - at) << 1) | 1, len(slots), len(slots))
        self.header(at + 16, struct.pack('<I', bits), len(slots), align=4)
        struct.pack_into('<ii', self.b, at + 32, -1, 0)
        for i, (_, slot) in enumerate(slots):
            if slot: self.b[data_at + stride * i:data_at + stride * i + len(slot)] = slot
        return data_at

def _frozen_pak(root, key=None):
    uexp = struct.pack('<i', len(zlib.compress(_lslg_record()))) + zlib.compress(_lslg_record())
    files = [('RED/Content/Mat.uexp', uexp, 0),
             ('Engine/GlobalShaderCache-GLSL_SWITCH.bin', _lslg_record() * 3, 1)]
    data, entries = _data_section(files)
    img = _FrozenBuilder()
    img.string(0, '../../../')
    ent_at = img.alloc(bytes(80 * len(entries)))
    struct.pack_into('<qii', img.b, 16, ((ent_at - 16) << 1) | 1, len(entries), len(entries))
    for i, (name, off, size, raw, meth, blocks, bsz) in enumerate(entries):
        at = ent_at + 80 * i
        struct.pack_into('<qqq', img.b, at, off, size, raw)
        img.header(at + 48, b''.join(struct.pack('<qq', s, e) for s, e in blocks), len(blocks))
        struct.pack_into('<IiB', img.b, at + 64, bsz, meth, 0)
    outer_at = img.sparse(32, [(True, None), (False, None), (True, None)], 80)
    for slot, item in enumerate([('RED/Content/', 'Mat.uexp', 0), None,
                                 ('Engine/', 'GlobalShaderCache-GLSL_SWITCH.bin', 1)]):
        if item is None: continue
        dn, fn, idx = item
        at = outer_at + 80 * slot
        img.string(at, dn)
        inner_at = img.sparse(at + 16, [(True, None)], 32)
        img.string(inner_at, fn)
        struct.pack_into('<i', img.b, inner_at + 16, idx)
    index = bytes(img.b)
    path = root / 'pakchunk0-Switch.pak'
    stored = uepak._aes_ecb(key, index + bytes(-len(index) % 16), encrypt=True) if key else index
    path.write_bytes(data + stored + _footer9(9, len(data), len(index), frozen=1, enc=bool(key)))
    return path, files

class PakV9GuiltyGearShape(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
    def check_pak(self, path, files):
        self.assertTrue(uepak.inline_shaders(str(path)))
        pk = uepak.Pak(str(path)); self.addCleanup(pk.f.close)
        self.assertEqual(pk.version, 9)
        self.assertEqual(pk.mount, '../../../')
        self.assertEqual(sorted(pk.files), sorted(n for n, _, _ in files))
        for name, raw, meth in files:
            self.assertEqual(pk.read(name), raw, name)
            self.assertEqual(pk.entry(name)['method'], 'Zlib' if meth else '')
        diag = uepak.pak_diagnostic(str(path))
        self.assertIn('pak version 9', diag); self.assertIn('Zlib', diag)
        return diag
    def test_v9_legacy_index(self):
        path, files = _legacy_pak(self.root, version=9, frozen=0)
        self.assertNotIn('frozen', self.check_pak(path, files))
    def test_v9_frozen_index(self):
        path, files = _frozen_pak(self.root)
        self.assertIn('frozen', self.check_pak(path, files))
    def test_v8_legacy_index(self):
        path, files = _legacy_pak(self.root, version=8)
        pk = uepak.Pak(str(path)); self.addCleanup(pk.f.close)
        self.assertEqual(pk.version, 8)
        self.assertEqual(pk.read(files[1][0]), files[1][1])
    def test_unsupported_version_is_loud(self):
        path, _ = _legacy_pak(self.root, version=10)
        with self.assertRaises(uepak.UnsupportedPak): uepak.inline_shaders(str(path))
        with self.assertRaises(uepak.UnsupportedPak): uepak.Pak(str(path))
        jobs, taken = ss.ue_legacy_jobs([(str(path), 'pakchunk0-Switch.pak')])
        self.assertEqual(jobs, []); self.assertIn(str(path), taken)   # taken out of the loose files, never scanned whole
        self.assertEqual(ss.scan_file((str(path), 'pakchunk0-Switch.pak'))[1], {})
    def test_v9_wrong_magic_place_is_loud(self):
        path, _ = _legacy_pak(self.root, version=9)
        b = bytearray(path.read_bytes())
        b[-0xcd:-0xcd + 4] = b'\0' * 4
        struct.pack_into('<II', b, len(b) - 0xcc, uepak.PAK_MAGIC, 9)
        path.write_bytes(bytes(b))
        with self.assertRaises(uepak.UnsupportedPak): uepak.Pak(str(path))
    def test_v9_encrypted_index_key_from_main(self):
        key = bytes(range(32))
        for make in (lambda: _legacy_pak(self.root, version=9, key=key), lambda: _frozen_pak(self.root, key=key)):
            path, files = make()
            with self.assertRaisesRegex(ValueError, 'index is encrypted and no key'): uepak.Pak(str(path))
            with self.assertRaisesRegex(ValueError, 'no candidate key decrypts it'):
                uepak.open_pak(str(path), [('main', bytes(4096), 0, 4096)])
            img = bytearray(4096); img[1024:1056] = key
            pk, source = uepak.open_pak(str(path), [('main', bytes(img), 0, len(img))])
            self.assertIn('AES key found in main', source)
            self.assertNotIn(key.hex(), source)
            self.assertEqual(sorted(pk.files), sorted(n for n, _, _ in files))
            self.assertEqual(pk.read(files[0][0]), files[0][1])
            pk.f.close()
            self.assertIn('index encrypted', uepak.pak_diagnostic(str(path)))
    def test_shader_split_jobs_carry_the_key(self):
        key = bytes(range(32, 64))
        path, files = _legacy_pak(self.root, version=9, key=key)
        img = bytearray(4096); img[2048:2080] = key
        with patch.object(uepak, 'nso_image', return_value=(bytes(img), 0, len(img))):
            jobs, taken = ss.ue_legacy_jobs([(str(path), 'RED/Content/Paks/pakchunk0-Switch.pak')], mains=['ExeFS/main'])
        self.assertIn(str(path), taken)
        self.assertTrue(jobs)
        self.assertTrue(all(j[2][0] == ss.UE_LEGACY and j[2][2] == key for j in jobs))
        seen = []
        with patch.object(ss, 'ue_inline_shaders', lambda d, label, out: seen.append((label, d))):
            for j in jobs: ss.ue_legacy_shaders(str(path), 'RED/Content/Paks/pakchunk0-Switch.pak', j[2][1], [], j[2][2])
        self.assertEqual(sorted(label.rsplit('#', 1)[1] for label, _ in seen), sorted(n for n, _, _ in files))

def _adrp(rd, pc, target):
    imm = ((target & ~0xFFF) - (pc & ~0xFFF)) >> 12
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7FFFF) << 5) | rd
def _ldr_q(rt, rn, off): return 0x3DC00000 | ((off // 16) << 10) | (rn << 5) | rt
def _str_q(rt, rn, off): return 0x3D800000 | ((off // 16) << 10) | (rn << 5) | rt
def _stp_q(rt, rt2, rn, off=0): return 0xAD000000 | (((off // 16) & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt
def _ldr_x(rt, rn, off): return 0xF9400000 | ((off // 8) << 10) | (rn << 5) | rt
def _stp_x(rt, rt2, rn, off=0): return 0xA9000000 | (((off // 8) & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt
def _module_image(code, ro):
    img = bytearray(0x1000 + len(ro))
    for i, ins in enumerate(code): struct.pack_into('<I', img, 4 * i, ins)
    img[0x1000:] = ro
    return bytes(img), 0x1000, len(img)
def _nso_file(path, text, ro, data):
    segs = [text.ljust(0x1000, b'\0')[:0x1000], ro.ljust(0x1000, b'\0')[:0x1000], data.ljust(0x1000, b'\0')[:0x1000]]
    head = bytearray(0x100); head[:4] = b'NSO0'
    for i, seg in enumerate(segs):
        struct.pack_into('<III', head, 0x10 + 0x10 * i, 0x100 + 0x1000 * i, 0x1000 * i, len(seg))
        struct.pack_into('<I', head, 0x60 + 4 * i, len(seg))
    Path(path).write_bytes(bytes(head) + b''.join(segs))

class EncryptedKeyForms(unittest.TestCase):
    """Run #4: main was given and no contiguous window decrypted the index, so the key's other embedded forms are searched."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
    def test_aes_provider_self_test(self):
        self.assertTrue(uepak.aes_provider())
    def test_aes_backend_is_platform_gated(self):
        self.assertEqual(uepak._aes_backend('linux'), 'openssl')
        self.assertEqual(uepak._aes_backend('darwin'), 'commoncrypto')
        self.assertEqual(uepak._aes_backend('win32'), 'cng-shim')
        if sys.platform.startswith('linux'):
            self.assertIn(uepak.aes_provider(), ('OpenSSL libcrypto', 'cryptography package'))
    def test_aes_provider_under_linux_shim_has_no_windll(self):
        if not sys.platform.startswith('linux'): self.skipTest('Linux shim shape')
        import subprocess
        env = dict(_os.environ, NXW_LINUX='1',
                   PYTHONPATH=_os.pathsep.join([str(REPO / 'win/pyshim'), str(REPO / 'dm/gfx/tools'), str(REPO / 'dm/tools')]))
        code = 'import ctypes\nassert not hasattr(ctypes, "WinDLL")\nimport uepak\nprint(uepak.aes_provider())\n'
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(r.stdout.strip(), ('OpenSSL libcrypto', 'cryptography package'))
        self.assertNotIn('WinDLL', r.stderr)
    def test_split_q_literals(self):
        key = bytes(range(32, 64))
        ro = bytearray(0x1000); ro[0x200:0x210] = key[:16]; ro[0x800:0x810] = key[16:]
        code = [_adrp(8, 0, 0x1200), _ldr_q(0, 8, 0x200), _adrp(9, 8, 0x1800), _ldr_q(1, 9, 0x800), _stp_q(0, 1, 0), 0xD65F03C0]
        img, lo, hi = _module_image(code, bytes(ro))
        self.assertNotIn(key, img)
        for make in (lambda: _legacy_pak(self.root, version=9, key=key), lambda: _frozen_pak(self.root, key=key)):
            path, files = make()
            pk, source = uepak.open_pak(str(path), [('main', img, lo, hi)])
            self.assertIn('code literals', source); self.assertNotIn(key.hex(), source)
            self.assertEqual(sorted(pk.files), sorted(n for n, _, _ in files)); pk.f.close()
    def test_separate_q_stores_through_alias(self):
        key = bytes(range(64, 96))
        ro = bytearray(0x1000); ro[0x100:0x110] = key[16:]; ro[0x300:0x310] = key[:16]
        code = [0xAA0003E0 | 19, _adrp(8, 4, 0x1100), _ldr_q(0, 8, 0x100), _str_q(0, 19, 16),
                _adrp(8, 16, 0x1300), _ldr_q(0, 8, 0x300), _str_q(0, 19, 0), 0xD65F03C0]
        img, lo, hi = _module_image(code, bytes(ro))
        path, _ = _legacy_pak(self.root, version=9, key=key)
        pk, source = uepak.open_pak(str(path), [('main', img, lo, hi)])
        self.assertIn('code literals', source); pk.f.close()
    def test_split_x_literals(self):
        key = bytes(range(96, 128))
        ro = bytearray(0x1000)
        for i in range(4): ro[0x100 + 0x100 * i:0x108 + 0x100 * i] = key[8 * i:8 * i + 8]
        code = []
        for i in range(4): code += [_adrp(8 + i, 8 * i, 0x1100 + 0x100 * i), _ldr_x(12 + i, 8 + i, 0x100 + 0x100 * i)]
        code += [_stp_x(12, 13, 0, 0), _stp_x(14, 15, 0, 16), 0xD65F03C0]
        img, lo, hi = _module_image(code, bytes(ro))
        path, _ = _legacy_pak(self.root, version=9, key=key)
        pk, source = uepak.open_pak(str(path), [('main', img, lo, hi)])
        self.assertIn('code literals', source); pk.f.close()
    def test_encoded_copies(self):
        key = bytes(range(128, 160))
        for encoded in (_base64.b64encode(key), key.hex().encode(), key.hex().encode('utf-16-le'),
                        _base64.b64encode(key).decode().encode('utf-16-le')):
            ro = bytearray(0x1000); ro[0x200:0x200 + len(encoded)] = encoded
            img, lo, hi = _module_image([0xD65F03C0], bytes(ro))
            self.assertNotIn(key, img)
            path, _ = _legacy_pak(self.root, version=9, key=key)
            pk, source = uepak.open_pak(str(path), [('main', img, lo, hi)])
            self.assertIn('encoded copy', source); self.assertNotIn(key.hex(), source); pk.f.close()
    def test_custom_and_utf16_mount(self):
        key = bytes(range(160, 192))
        img = bytearray(4096); img[1024:1056] = key
        for kw in ({'mount': 'Game/Content/'}, {'mount': '../../../', 'mount_utf16': True}):
            path, files = _legacy_pak(self.root, version=9, key=key, **kw)
            pk, source = uepak.open_pak(str(path), [('main', bytes(img), 0, len(img))])
            self.assertIn('contiguous window', source)
            self.assertEqual(sorted(pk.files), sorted(n for n, _, _ in files)); pk.f.close()
    def test_nonzero_guid_diagnostic(self):
        path, _ = _legacy_pak(self.root, version=9, key=bytes(range(32)), guid=bytes(range(1, 17)))
        self.assertIn('key GUID nonzero', uepak.pak_diagnostic(str(path)))
    def test_sibling_module_key(self):
        key = bytes(range(192, 224))
        exefs = self.root / 'ExeFS'; exefs.mkdir()
        _nso_file(exefs / 'main', b'', b'', b'')
        ro = bytearray(0x1000); ro[0x200:0x220] = key
        _nso_file(exefs / 'subsdk0', b'', bytes(ro), b'')
        _nso_file(exefs / 'sdk', b'', b'', b'')
        path, files = _legacy_pak(self.root, version=9, key=key)
        pk, source = uepak.open_pak(str(path), [str(exefs / 'main')])
        self.assertIn('AES key found in subsdk0', source)
        self.assertEqual(sorted(pk.files), sorted(n for n, _, _ in files)); pk.f.close()
    def test_failure_diagnostic_is_decisive_and_key_free(self):
        key = bytes(range(224, 256))
        path, _ = _legacy_pak(self.root, version=9, key=key)
        with self.assertRaises(ValueError) as cm:
            uepak.open_pak(str(path), [('main', bytes(8192), 4096, 8192)])
        msg = str(cm.exception)
        for want in ('pak version 9', 'index encrypted', 'key GUID zero', 'Zlib', 'AES provider', 'self-test ok',
                     'main image 8192 bytes', 'code literals 0', 'windows 0', 'encoded 0'):
            self.assertIn(want, msg)
        self.assertNotIn(key.hex(), msg)

class MethodDispatchTests(unittest.TestCase):
    """Compression method dispatch is case-insensitive: Guilty Gear Strive's footer spells it lowercase 'zstd'."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
    def pak(self, methods, files):
        out, entries = bytearray(), []
        for name, raw, stored, meth in files:
            off = len(out)
            blocks = [(53 + 4 + 16, 53 + 4 + 16 + len(stored))] if meth else []
            out += _entry_head(off, len(stored), len(raw), meth, blocks, bsz=len(raw) if meth else 0) + stored
            entries.append((name, off, len(stored), len(raw), meth, blocks, len(raw) if meth else 0))
        index = _fstr('../../../') + struct.pack('<i', len(entries))
        for name, off, size, raw, meth, blocks, bsz in entries:
            index += _fstr(name) + _entry_head(off, size, raw, meth, blocks, bsz=bsz)
        path = self.root / 'pakchunk0-Switch.pak'
        path.write_bytes(bytes(out) + index + _footer9(9, len(out), len(index), methods=(methods + [''] * 5)[:5]))
        return uepak.Pak(str(path))
    def test_lowercase_zstd_decodes_in_process(self):
        try:
            from compression import zstd
        except ImportError:
            try:
                from backports import zstd
            except ImportError:
                self.skipTest('no zstd module (pip install backports.zstd before Python 3.14)')
        raw = _lslg_record() * 3
        for spelling in ('zstd', 'Zstd', 'ZStandard'):
            pk = self.pak([spelling], [('RED/Content/Mat.uexp', raw, zstd.compress(raw), 1)])
            calls = []
            self.assertEqual(pk.read('RED/Content/Mat.uexp', decode=lambda b, k: calls.append(b)), raw, spelling)
            self.assertEqual(calls, [], spelling)
            self.assertEqual(pk.entry('RED/Content/Mat.uexp')['method'], spelling)
            pk.f.close()
    def test_mixed_case_builtin_methods(self):
        import lz4.block
        raw = bytes(range(256)) * 4
        pk = self.pak(['ZLIB', 'gZip', 'lz4', 'Oodle', 'Brotli'],
                      [('a.uexp', raw, zlib.compress(raw), 1),
                       ('b.uexp', raw, _gzip.compress(raw), 2),
                       ('c.uexp', raw, lz4.block.compress(raw, store_size=False), 3)])
        for name in ('a.uexp', 'b.uexp', 'c.uexp'):
            self.assertEqual(pk.read(name), raw, name)
        pk.f.close()
    def test_unknown_method_refused_by_name(self):
        raw = b'x' * 100
        pk = self.pak(['Brotli'], [('a.uexp', raw, raw, 1)])
        with self.assertRaises(ValueError) as cm:
            pk.read('a.uexp', decode=lambda b, k: b)
        self.assertIn("'Brotli'", str(cm.exception)); self.assertIn('not read', str(cm.exception))
        pk.f.close()
    def test_decoder_methods_route_to_the_game_decoder(self):
        raw = b'y' * 100
        for spelling in ('Oodle', 'oodle', 'LZ5', 'Custom'):
            pk = self.pak([spelling], [('a.uexp', raw, raw, 1)])
            seen = []
            self.assertEqual(pk.read('a.uexp', decode=lambda b, k: seen.append((b, k)) or b), raw, spelling)
            self.assertEqual(seen, [(raw, len(raw))], spelling)
            with self.assertRaises(ValueError) as cm: pk.read('a.uexp')
            self.assertIn("game's own decoder", str(cm.exception), spelling)
            pk.f.close()


if __name__ == '__main__': unittest.main()
